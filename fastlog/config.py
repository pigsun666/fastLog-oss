"""Runtime config is always the last confirmed snapshot, even after a restart."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
from copy import deepcopy

import yaml
from fastapi import HTTPException

from . import engine, hosts, logs, monitor, policy, public_url
from .schema import V2, Application, local, lookup, normalize, requires_v2, systemd
from .storage import atomic, now, platform, read_json, uid, write_json


def dump(data):
    # Keep files without standalone checks readable by earlier releases.
    if data.get("monitors") == []:
        data = {key: value for key, value in data.items() if key != "monitors"}
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode()


def load(data):
    if len(data) > 2**20:
        raise ValueError("配置文件超过 1 MiB")
    try:
        if any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(data)):
            raise ValueError("配置文件不支持 YAML 引用")
        result = yaml.safe_load(data)
    except (yaml.YAMLError, RecursionError, UnicodeError):
        raise ValueError("无法解析 YAML，请检查编码与缩进") from None
    if (
        not isinstance(result, dict)
        or type(result.get("schema_version")) is not int
        or result.get("schema_version") not in (1, 2, 3)
    ):
        raise ValueError("只接受 schema_version 为 1、2 或 3 的配置")
    return result


def redact(diff):
    return re.sub(
        r"(?m)((?:key_file|password_env|known_hosts): ).+$", r"\1[引用已隐藏]", diff
    )


def changes(old, new):
    return redact(
        "\n".join(
            difflib.unified_diff(
                dump(old).decode().splitlines(),
                dump(new).decode().splitlines(),
                "当前",
                "待生效",
                n=1,
                lineterm="",
            )
        )[:32000]
    )


def modified(old, new, k):
    before = {x["id"]: x for x in old[k]}
    after = {x["id"]: x for x in new[k]}
    return {i for i in before.keys() | after.keys() if before.get(i) != after.get(i)}


def only_disabling(old, new):
    keys = {key for key in new if new[key] != old.get(key)}
    return (
        bool(keys)
        and keys <= {"publish", "control", "monitor"}
        and not any(new[k] for k in keys)
    )


def listener(d):
    return d["settings"]["listen"], d["settings"]["port"]


class Config:
    def __init__(self, store, sample=False):
        self.store = store
        self.lock = threading.RLock()
        self.draft = store.home / "config" / ".draft.json"
        self.history = store.home / "config" / "history"
        self.busy = ""
        self.access_revision = b""
        self.restore_revision = b""
        self.policy_file = store.config.parent / "health-policy.json"
        self.policy = policy.read(self.policy_file)
        self.refresh = lambda: None
        self.guard = lambda new: None
        self.cleanup = lambda *args: {"count": 0, "bytes": 0}
        if not store.active.exists():
            if store.config.exists():
                raise ValueError("缺少运行快照，请先恢复匹配的配置备份")
            doc = {"schema_version": 1}
            if platform() == "docker":
                doc["settings"] = {"listen": "0.0.0.0"}
            if sample:
                folder = store.home / "sample-logs"
                if folder.is_symlink():
                    raise ValueError("示例目录无效")
                folder.mkdir(exist_ok=True)
                atomic(
                    folder / "application.log",
                    (
                        "\n".join(
                            f"{now()} {'WARN' if i % 7 == 0 else 'INFO'} demo · 示例订单 {i:03d} · 本机日志采集"
                            for i in range(1, 51)
                        )
                        + "\n"
                    ).encode(),
                )
                doc["sources"] = [
                    dict(
                        id="sample",
                        name="示例日志",
                        host=local()["id"],
                        path=str(folder),
                    )
                ]
            body = dump(normalize(doc, store))
            atomic(store.active, body)
            atomic(store.config, body)
        self.accepted = self.read(store.active)
        self.install(normalize(load(self.accepted), store))
        self.bound = listener(self.doc)

    @staticmethod
    def read(path):
        if path.is_symlink():
            raise ValueError("配置不能使用符号链接")
        with path.open("rb") as f:
            return f.read(2**20 + 1)

    def install(self, doc):
        self.doc = doc
        self.runtime = {**doc, "hosts": [local(), *doc["hosts"]], "runtime": platform()}

    def current(self):
        return self.runtime

    def disk(self):
        return self.read(self.store.config) if self.store.config.exists() else b""

    def pending(self):
        return self.disk() != self.accepted

    def rev(self):
        h = hashlib.sha256(self.accepted)
        h.update(self.access_revision)
        h.update(self.restore_revision)
        h.update(repr(sorted(self.policy.items())).encode())
        for content in (
            self.disk(),
            self.read(self.draft) if self.draft.exists() else b"",
        ):
            h.update(hashlib.sha256(content).digest())
        return h.hexdigest()

    def state(self, role):
        with self.lock:
            data = deepcopy(self.runtime)
            if role != "admin":
                return dict(
                    sources=[
                        {k: s[k] for k in ("id", "name", "encoding")}
                        for s in data["sources"]
                    ],
                    monitor=data["monitor"],
                    viewer_download=data["viewer_download"],
                )
            audit = [
                read_json(p)
                for p in sorted(self.history.glob("*.json"), reverse=True)[:100]
            ]
            return dict(
                **data,
                rev=self.rev(),
                pending=self.pending(),
                restart=listener(self.doc) != self.bound,
                systemd=systemd(),
                audit=audit,
                draft=read_json(self.draft) if self.draft.exists() else None,
                activeTask=self.busy,
                policy=self.policy.copy(),
                paths={"config": str(self.store.config), "data": str(self.store.data)},
            )

    def ensure(self, rev, external=False):
        if policy.read(self.policy_file) != self.policy:
            raise HTTPException(409, "检查策略文件已变更，请重启并核对")
        if rev != self.rev():
            raise HTTPException(409, "配置已更改，请刷新后重新核对")
        if self.pending() and not external:
            raise HTTPException(409, "检测到外部修改，请先核对 YAML")
        if self.busy:
            raise HTTPException(409, "当前有任务执行中，请稍后再操作")

    def candidate(self, p):
        if p["action"].startswith("external_"):
            return normalize(load(self.disk()), self.store)
        d = deepcopy(self.doc)
        k = p.get("kind")
        item = deepcopy(p.get("item"))
        if not isinstance(item, dict):
            raise ValueError("请填写配置内容")
        if k == "settings":
            if set(item) - {
                "feature",
                "manual",
                "monitor",
                "viewer_download",
                "settings",
            }:
                raise ValueError("未知系统设置")
            settings = item.pop("settings", {})
            if not isinstance(settings, dict):
                raise ValueError("无效系统设置")
            d["settings"].update(settings)
            d.update(item)
        elif k == "app_logs":
            if (
                set(item) != {"id", "logs", "defaultSource"}
                or p.get("creating")
                or p.get("delete")
            ):
                raise ValueError("此处只能修改已有应用的日志关联")
            app = lookup(d["apps"], item["id"])
            if self.draft.exists() and read_json(self.draft).get("id") == app["id"]:
                raise ValueError("此应用有未完成的草稿，请先保存或放弃草稿再关联日志")
            app.update(logs=item["logs"], defaultSource=item["defaultSource"])
        elif k in ("apps", "hosts", "sources", "monitors"):
            old = next((x for x in d[k] if x["id"] == item.get("id")), None)
            if p["action"] != "test" and bool(old) == bool(p.get("creating")):
                raise ValueError("ID 已存在" if old else "资源不存在，请刷新配置")
            if old:
                if p.get("delete"):
                    d[k].remove(old)
                else:
                    d[k][d[k].index(old)] = item
            elif not p.get("delete"):
                d[k].append(item)
        else:
            raise ValueError("未知配置项")
        try:
            if d["schema_version"] < 2 and requires_v2(d):
                d["schema_version"] = 2
        except (TypeError, AttributeError):
            raise ValueError("请检查应用或主机配置") from None
        return normalize(d, self.store)

    def inspect(self, new, p):
        checks = ["格式与关联检查通过"]
        for app in new["apps"]:
            if app["mode"] in {"python", "compose"} and app["publish"]:
                policy.ensure(app, self.policy)
        warnings = []
        result = dict(checks=checks, warnings=warnings, diff=changes(self.doc, new))
        if new["schema_version"] != self.doc["schema_version"]:
            if new["schema_version"] != 2:
                raise ValueError("管理端降级请恢复相应版本的实例快照")
            result["upgrade"] = True
            warnings.append(
                "首次启用 v2，确认后保留旧配置、草稿和任务快照。旧程序不能直接读取 v2"
            )
        servers = [local(), *new["hosts"]]
        changed = {
            k: modified(self.doc, new, k)
            for k in ("hosts", "sources", "apps", "monitors")
        }
        test = p["action"] == "test"
        if test:
            k = p["kind"]
            if k not in ("hosts", "sources"):
                raise ValueError("请选择主机或来源")
            changed[k].add(p["item"]["id"])
        for h in servers:
            if h["id"] in changed["hosts"]:
                checks.extend(hosts.test(h))
        for s in new["sources"]:
            if s["id"] in changed["sources"] or (
                not test and s["host"] in changed["hosts"]
            ):
                r = logs.preview(s, lookup(servers, s["host"]))
                checks.extend(r["checks"])
                result.update({k: v for k, v in r.items() if k != "checks"})
        direct_action = p["action"] in ("check", "apply")
        for item in new["monitors"]:
            preview = (
                p["action"] == "check"
                and p.get("kind") == "monitors"
                and not p.get("delete")
                and p["item"].get("id") == item["id"]
            )
            if not preview and item["id"] not in changed["monitors"]:
                continue
            old = next((m for m in self.doc["monitors"] if m["id"] == item["id"]), None)
            if old and old["enabled"] and item == {**old, "enabled": False}:
                checks.append("仅暂停监控，无需连接目标")
                continue
            if preview:
                outcome = monitor.preview(
                    *monitor.standalone(item, {h["id"]: h for h in servers})
                )
                result["url_result"] = outcome
                (checks if outcome["ok"] else warnings).append(outcome["health"])
            elif item["probe"] == "url":
                # Revalidate even if the browser skipped the preview or DNS changed.
                host, port, _ = public_url.parse(item["url"])
                public_url.resolve(host, port)
            if item["enabled"] and not new["monitor"]:
                warnings.append("全局监控已关闭，保存后需开启全局监控才会定期检查")
        for a in new["apps"]:
            direct = a["id"] in changed["apps"] or a["host"] in changed["hosts"]
            if direct or set(a["logs"]) & changed["sources"]:
                checks.append("影响应用 · " + a["name"])
            if direct_action and p.get("kind") == "app_logs":
                continue
            if direct and not test:
                old = next(
                    (row for row in self.doc["apps"] if row["id"] == a["id"]), None
                )
                if old and a["host"] not in changed["hosts"] and only_disabling(old, a):
                    checks.append("仅停用应用权限或采样，无需连接目标")
                    continue
            preview = (
                p["action"] == "check"
                and p.get("kind") == "apps"
                and p["item"].get("id") == a["id"]
                and a["mode"] == "none"
                and (
                    a["probe"] == "url"
                    or a["probe"] in ("http", "tcp")
                    and p.get("check_address") is True
                )
            )
            if preview:
                outcome = monitor.preview(a, lookup(servers, a["host"]))
                result["url_result"] = outcome
                (checks if outcome["ok"] else warnings).append(outcome["health"])
            if direct and not test:
                h = lookup(servers, a["host"])
                if a["probe"] == "url" and not preview:
                    # Revalidate on direct apply or external imports, even without a preview.
                    host, port, _ = public_url.parse(a["url"])
                    public_url.resolve(host, port)
                if a["mode"] in V2:
                    from .delivery import check

                    r = check(a, h, new)
                else:
                    r = engine.check(a, h)
                checks.extend(r["checks"])
                warnings.extend(r["warnings"])
                if a["publish"] and not new["feature"]:
                    warnings.append("全局发布关闭，本次仅保存规则")
        if listener(new) != listener(self.doc):
            warnings.append("监听地址或端口重启后生效")
        if new["settings"] != self.doc["settings"]:
            with self.lock:
                size = self.cleanup(False, new["settings"])
            warnings.append(
                f"按新策略有 {size['count']} 个过期文件，共 {size['bytes']} 字节。保存设置不会删除文件"
            )
        return result

    def commit(self, new, actor, result, rev, external, *, restore_from=""):
        self.ensure(rev, external)
        self.guard(new)
        old = self.doc
        rows = []
        for key, title in [
            ("hosts", "主机"),
            ("sources", "日志"),
            ("apps", "应用"),
            ("monitors", "监控"),
        ]:
            for ident in sorted(modified(old, new, key)):
                rows.append(f"{title} {ident}")
        previous = [a for a in old["apps"] if a["id"] in modified(old, new, "apps")]
        record = dict(
            time=now(),
            actor=actor,
            text=("外部变更 · " if external else "")
            + ("、".join(rows) or "系统与访问"),
            diff=result["diff"],
            affected=[x for x in result["checks"] if x.startswith("影响应用")],
        )
        if restore_from:
            record["text"] = "恢复控制台配置 · " + record["text"]
            record["restoredFrom"] = restore_from
        if len(previous) == 1:
            record["snap"] = previous[0]
        before = self.disk()
        body = dump(new)
        if len(body) > 2**20:
            raise ValueError("配置超过 1 MiB")
        if result.get("upgrade"):
            self.snapshot_v1()
        log = self.history / (uid() + ".json")
        write_json(log, record)
        try:
            self.ensure(rev, external)
            atomic(self.store.config, body)
            try:
                atomic(self.store.active, body)
            except Exception:
                atomic(self.store.config, before)
                raise
        except Exception:
            log.unlink(missing_ok=True)
            raise
        self.accepted = body
        if restore_from:
            # A restored document can be byte-for-byte identical to an old
            # revision. Never revive outstanding confirmations from that time.
            self.restore_revision = uid().encode()
        self.install(new)
        if self.draft.exists() and read_json(self.draft).get("id") in modified(
            old, new, "apps"
        ):
            self.draft.unlink()
        self.refresh()

    def snapshot_v1(self, target=2):
        # Artifacts are immutable. Copy the old instance metadata, link large
        # package payloads so future retention never removes a downgrade copy.
        import shutil

        backup = self.store.home / (f"pre-v{target}-" + uid())
        backup.mkdir(mode=0o700)

        def copy_file(source, dest):
            if source.is_symlink() or not source.is_file():
                raise ValueError("旧版备份含不支持的链接或特殊文件")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if (
                source.parent.parent == self.store.packages
                and source.name != "meta.json"
            ):
                try:
                    dest.hardlink_to(source)
                    return
                except OSError:
                    pass
            shutil.copy2(source, dest)

        for directory in (
            self.store.home / "config",
            self.store.tasks,
            self.store.packages,
        ):
            for path in directory.rglob("*"):
                if path.is_symlink():
                    raise ValueError("旧版备份中不允许符号链接")
                if not path.is_dir():
                    copy_file(path, backup / path.relative_to(self.store.home))
        atomic(backup / "config" / "config.yaml", self.accepted)
        atomic(
            backup / "COMPLETE", f"FastLog OSS v{self.doc['schema_version']}\n".encode()
        )
        return backup

    def handle(self, p, actor):
        action = p.get("action")
        if action not in (
            "draft",
            "discard",
            "check",
            "test",
            "discover",
            "apply",
            "external_check",
            "external_apply",
            "cleanup_preview",
            "cleanup",
        ):
            raise ValueError("未知配置操作")
        if not all(
            isinstance(p.get(key, False), bool) for key in ("creating", "delete")
        ):
            raise ValueError("请使用明确的创建或删除标记")
        external = action.startswith("external_")
        with self.lock:
            self.ensure(p.get("rev"), external)
            if action == "draft":
                item = p.get("item")
                if (
                    not isinstance(item, dict)
                    or set(item)
                    - set(Application.model_fields)
                    - {"_stage", "editing", "needs", "current", "running"}
                    or len(json.dumps(item)) > 65536
                ):
                    raise ValueError("应用草稿无效或过大")
                write_json(self.draft, item)
                return {"ok": True}
            if action == "discard":
                self.draft.unlink(missing_ok=True)
                return {"ok": True}
            if action in ("cleanup", "cleanup_preview"):
                return self.cleanup(action == "cleanup", self.doc["settings"])
            if action == "discover":
                from . import compose
                from .delivery import require_docker

                if p.get("kind") != "apps" or not isinstance(p.get("item"), dict):
                    raise ValueError("请指定 Compose 应用")
                item = deepcopy(p["item"])
                if item.get("mode") != "compose" or not isinstance(
                    item.get("runtime"), dict
                ):
                    raise ValueError("请指定 Compose 项目")
                item.update(publish=False, control=False)
                item["runtime"]["service"] = "discovery"
                item["delivery"] = dict(kind="image", repository="placeholder")
                d = deepcopy(self.doc)
                d["schema_version"] = 2
                d["apps"] = [item]
                d["monitors"] = []  # Discovery validates this candidate in isolation.
                a = normalize(d, self.store)["apps"][0]
                h = lookup(self.current()["hosts"], a["host"])
                require_docker(self.doc, h)
                return {"services": compose.discover(a, h)}
            new = self.candidate(p)
            self.guard(new)
        result = self.inspect(new, p)
        if action in ("apply", "external_apply"):
            with self.lock:
                if result.get("upgrade") and p.get("upgrade") is not True:
                    raise ValueError("请先核对并确认升级到 schema_version 2")
                self.commit(new, actor, result, p["rev"], external)
            return {"ok": True}
        return result
