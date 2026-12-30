"""A single writer, expiring session-bound plans and a durable task ledger."""

from __future__ import annotations

import os
import re
import threading
import time
from copy import deepcopy
from datetime import datetime

from fastapi import HTTPException

from . import delivery, engine, file_backups, monitor
from .batches import Batches
from .packages import Packages, fingerprint, supplementary
from .retention import cleanup
from .schema import V2, local, lookup
from .stages import Stages, binding, same_version
from .storage import now, read_json, uid, write_json


def safe(message):
    value = str(message)[:4800]
    for key, s in os.environ.items():
        if (
            key.startswith(
                (
                    "FASTLOG_OSS_SSH_",
                    "FASTLOG_OSS_ALERT_",
                    "FASTLOG_OSS_ADMIN_TOKEN",
                    "FASTLOG_OSS_VIEWER_TOKEN",
                )
            )
            and s
        ):
            value = value.replace(s, "***")
    return re.sub(
        r"(?i)(password|passwd|token|secret|authorization|api[_-]?key|cookie|pwd)\s*[=:].*",
        r"\1=***",
        value,
    )


def needs(t):
    return t.get("recovery") == "manual" and not t.get("resolved")


def address(h):
    return f"{h['transport']}:{h['ip'].lower()}:{h['port']}"


def matches(t, a, h):
    return t["address"] == address(h) and (
        t["target"] == engine.target(a)
        or (
            a["mode"] == "compose"
            and t.get("mode") == "compose"
            and t["target"].split("/")[0] == engine.target(a).split("/")[0]
        )
        or (a.get("unit") and a["unit"].casefold() == t["unit"].casefold())
    )


def confirmation(a, p):
    if a["env"] == "生产" and p.get("confirm") != a["id"]:
        raise ValueError("请输入生产应用 ID 确认")


def read_check(a, h, *, restoring=False):
    result = engine.check(a, h, restoring=True) if restoring else engine.check(a, h)
    if a["mode"] in ("win", "systemd") and result["state"] != "running":
        raise ValueError("服务当前未运行，禁止直接发布")
    return result


class Releases:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = cfg.lock
        self.store = cfg.store
        self.packages = Packages(self.store)
        self.tasks = {}
        self.plans = {}
        self.version_plans = {}
        self.file_plans = {}
        self.stages = Stages(self)
        self.batches = Batches(self)
        self.thread = None
        cfg.guard = self.guard
        cfg.cleanup = lambda apply, settings: cleanup(self, apply, settings)

    def recover(self):
        for file in sorted(self.store.tasks.glob("*.json")):
            t = read_json(file)
            if file.stem != t["id"] or file.is_symlink():
                raise ValueError("任务记录与文件名不一致")
            if t["status"] == "running":
                t.update(
                    status="interrupted",
                    recovery="manual",
                    detail="执行进程中断，请核实现场，系统不会自动重试",
                    end=now(),
                )
                t["steps"].append(dict(at=now(), message=t["detail"]))
                write_json(file, t)
            self.tasks[t["id"]] = t
        self.batches.recover()

    def guard(self, new):
        if hasattr(self, "adoption"):
            self.adoption.guard(new)
        for a in self.cfg.doc["apps"]:
            if a["mode"] in V2:
                h = lookup(self.cfg.current()["hosts"], a["host"])
                if self.stages.records(a, h)[0]:
                    updated = next((x for x in new["apps"] if x["id"] == a["id"]), None)
                    target = next(
                        (x for x in [local(), *new["hosts"]] if x["id"] == a["host"]),
                        None,
                    )
                    if (
                        not updated
                        or not target
                        or binding(updated, target) != binding(a, h)
                        or any(
                            a.get(k) != updated.get(k)
                            for k in ("version", "probe", "port", "health")
                        )
                        or any(
                            (a.get("delivery") or {}).get(k)
                            != (updated.get("delivery") or {}).get(k)
                            for k in ("dependencies", "project_dir")
                        )
                        or h != target
                    ):
                        raise ValueError("请先切换或放弃已准备好的候选版本")
        for t in self.tasks.values():
            if needs(t):
                for k, ident in (("apps", t["app"]), ("hosts", t["hostId"])):
                    before = next(
                        (x for x in self.cfg.doc[k] if x["id"] == ident), None
                    )
                    after = next((x for x in new[k] if x["id"] == ident), None)
                    if before != after:
                        raise ValueError(
                            t["name"] + " 有待核实任务，核实后才能改动此目标"
                        )

    def summary(self, a, h):
        version = ""
        for t in reversed(self.tasks.values()):
            same = matches(t, a, h)
            if needs(t) and (same or t["app"] == a["id"]):
                return version or self.last(a, h), True
            if (
                not version
                and same
                and t["app"] == a["id"]
                and t["target"] == engine.target(a)
            ):
                if t.get("binding") and t["binding"] != binding(a, h):
                    continue
                if t.get("resolved") and t.get("observedVersion"):
                    version = t["observedVersion"]
                elif t.get("recovery") == "restored":
                    version = t.get("priorVersion", "")
                elif self.success(t, a):
                    version = t["version"]
        return version, False

    @staticmethod
    def success(t, a):
        return (
            t["app"] == a["id"]
            and t["status"] == "success"
            and t["action"] in ("publish", "restore", "switch", "rollback")
            and t["target"] == engine.target(a)
        )

    def last(self, a, h):
        return next(
            (
                t["version"]
                for t in reversed(self.tasks.values())
                if self.success(t, a) and matches(t, a, h)
            ),
            "",
        )

    def load(self, key, control=False):
        cfg = self.cfg.current()
        a = lookup(cfg["apps"], key)
        h = lookup(cfg["hosts"], a["host"])
        if control:
            allowed = (
                cfg["manual"]
                and a["control"]
                and a["mode"]
                in ("win", "shell", "systemd", "python", "compose", "docker")
            )
        else:
            allowed = cfg["feature"] and a["publish"] and a["mode"] != "none"
        if not allowed or h["os"] == "Docker":
            raise HTTPException(403, "系统或应用未授权此操作")
        if (hasattr(self, "adoption") and self.adoption.blocked(a)) or self.summary(
            a, h
        )[1]:
            raise HTTPException(409, "目标尚有待核实的发布记录")
        if a["mode"] in {"compose", "docker"}:
            delivery.require_docker(cfg, h)
        if a["mode"] == "python":
            a = {
                **a,
                "_index": cfg["settings"].get("python_index")
                or "https://pypi.org/simple",
            }
        return a, h

    def limit(self):
        return self.cfg.doc["settings"]["max_mb"] * 1048576

    def upload(self, key, file, actor):
        with self.lock:
            self.cfg.ensure(self.cfg.rev())
            a, _ = self.load(key)
            return self.packages.upload(a, file, self.limit(), actor)

    def view(self, t):
        copy = deepcopy(t)
        copy.pop("_baseline", None)
        copy.pop("_intended", None)
        copy.pop("_destination", None)
        copy.pop("backupOwner", None)
        copy.pop("backupHostKey", None)
        copy["canRestore"] = False
        if t.get("backupSha"):
            try:
                a = lookup(self.cfg.doc["apps"], t["app"])
                h = lookup(self.cfg.current()["hosts"], a["host"])
                copy["canRestore"] = bool(file_backups.source(t, a, h))
            except ValueError:
                pass
        return copy

    def history(self, key=None):
        with self.lock:
            if key is not None:
                if key not in self.tasks:
                    raise HTTPException(404, "任务不存在")
                return self.view(self.tasks[key])
            return {"tasks": [self.view(t) for t in reversed(self.tasks.values())]}

    def prune(self):
        self.file_plans = {
            k: p for k, p in self.file_plans.items() if p["expires"] > time.time()
        }
        self.version_plans = {
            k: p for k, p in self.version_plans.items() if p["expires"] > time.time()
        }
        self.plans = {k: p for k, p in self.plans.items() if p["expires"] > time.time()}

    def preview(self, p, actor):
        with self.lock:
            rev = self.cfg.rev()
            self.cfg.ensure(rev)
            a, h = self.load(p.get("app"))
            if "backup" in p or p.get("action") == "snapshot":
                if a["mode"] not in file_backups.MODES:
                    raise ValueError(
                        "只有静态网页和系统服务管理的 JAR 可备份和恢复文件"
                    )
                allowed = {"app", "backup"} if "backup" in p else {"app", "action"}
                if (set(p) - {"rev"}) != allowed or (
                    "backup" in p and not isinstance(p["backup"], str)
                ):
                    raise ValueError("请只选择一条备份或一个应用")
        if a["mode"] in V2:
            return self.stages.preview(a, h, p, actor, rev)
        return self._legacy_preview(p, actor)

    def _legacy_preview(self, p, actor, *, shared=None, plans=None):
        with self.lock:
            rev = self.cfg.rev()
            self.cfg.ensure(rev)
            a, h = self.load(p.get("app"))
            restore = p.get("backup")
            snapshot = p.get("action") == "snapshot"
            if snapshot or "backup" in p:
                self.cfg.ensure(p.get("rev", rev))
                if a["mode"] not in file_backups.MODES:
                    raise ValueError("应用类型已变化，请重新预览")
            if snapshot:
                path = None
                pkg = dict(name="", sha="", version=self.last(a, h), id="")
            elif "backup" in p:
                previous = self.tasks.get(restore)
                path = file_backups.source(previous, a, h)
                if not path:
                    raise ValueError("此目标没有可用的历史备份")
                version = previous["priorVersion"] or "备份 " + restore[-8:]
                pkg = dict(
                    name=path.name, sha=previous["backupSha"], version=version, id=""
                )
            elif shared is not None:
                pkg, path = shared
            else:
                pkg, path = self.packages.select(a, p.get("package"), self.limit())
            self.prune()
        checks = read_check(a, h, restoring=bool(restore))
        if snapshot and checks["first_actual"]:
            raise ValueError("当前站点不存在，无法先保留原文件")
        warnings = checks["warnings"]
        detail = checks["checks"]
        changes = None
        missing = [] if restore or snapshot else checks["missing"]
        files = supplementary(p.get("files", {}), missing)
        missing = [name for name in missing if name not in files]
        entry = p.get("entry", "")
        info = {}
        if snapshot or restore:
            detail = [x for x in detail if not x.startswith("保留项检查完成")]
        if snapshot:
            detail.append("只创建同级副本，在线文件和服务保持原样")
        elif restore:
            info = file_backups.inspect(a, h, previous, live=True)
            if info["hostKey"] != checks["hostKey"]:
                raise ValueError("目标主机已变更，请重新核对")
            changes = info["changes"]
            if not checks["first_actual"]:
                warnings.append("先备份当前内容，再切换并验证。原备份仍会保留。")
            if a["mode"] == "site" and not checks["first_actual"]:
                warnings.append(
                    "整个网站目录将被替换，上传文件和环境配置也会恢复到备份时的状态。"
                )
        elif a["mode"] == "site":
            if not entry and len(pkg["entries"]) == 1:
                entry = pkg["entries"][0]
            if entry not in pkg["entries"]:
                raise ValueError("请先选择站点入口")
            changes = engine.site_changes(a, h, path, entry)
        if not snapshot:
            if a["probe"] != "http":
                warnings.append("未配置 HTTP 检查，不验证应用级健康")
            detail.append("SHA-256 已核对 · " + pkg["sha"])
        ident = uid()
        expires = int(time.time()) + 600
        with self.lock:
            self.cfg.ensure(rev)
            if restore and file_backups.source(self.tasks.get(restore), a, h) != path:
                raise ValueError("备份已变化，请重新预览")
            if not missing:
                if plans is None:
                    plans = self.plans
                if len(plans) >= 64:
                    raise HTTPException(429, "已有过多待确认计划，请稍后再试")
                plans[ident] = dict(
                    app=a["id"],
                    rev=rev,
                    session=actor["session"],
                    expires=expires,
                    path=path,
                    pkg=pkg,
                    entry=entry,
                    files=files,
                    backup=restore,
                    snapshot=snapshot,
                    liveSha=info.get("liveSha"),
                    hostKey=checks.get("hostKey", ""),
                    signature=checks["fingerprint"],
                    task="",
                )
        return dict(
            id=ident if not missing else "",
            expires=expires,
            target=engine.target(a),
            version=pkg["version"],
            github=pkg.get("github"),
            snapshot=snapshot,
            backupInfo=dict(
                stamp=previous["stamp"],
                bytes=info["bytes"],
                files=info["files"],
                version=previous["priorVersion"],
                reason=previous["action"],
            )
            if restore
            else None,
            checks=detail,
            warnings=warnings,
            first=checks["first_actual"],
            changes=changes,
            missing=missing,
        )

    def execute(self, p, actor):
        with self.lock:
            self.prune()
            plan = self.plans.get(p.get("plan"))
            if not plan or plan["session"] != actor["session"]:
                raise HTTPException(409, "预览已失效，请重新预检")
            if plan["task"]:
                return self.history(plan["task"])
            a, h, action = self.authorize(plan, p)
            return self.start(a, h, actor, action, plan)

    def authorize(self, plan, p):
        """Recheck a server-owned preview under the single-writer lock."""
        if plan["expires"] <= time.time():
            raise HTTPException(409, "预览已过期")
        self.cfg.ensure(plan["rev"])
        a, h = self.load(plan["app"])
        if plan.get("action"):
            if plan["action"] != "prepare":
                confirmation(a, p)
            self.stages.ensure_source(a, h, plan)
            return a, h, plan["action"]
        confirmation(a, p)
        if a["mode"] == "shell" and p.get("ack") is not True:
            raise ValueError("须确认由脚本负责恢复")
        file_backups.validate(plan, a, h, self.tasks)
        if (
            not plan["backup"]
            and not plan["snapshot"]
            and fingerprint(plan["path"]) != plan["pkg"]["sha"]
        ) or read_check(a, h, restoring=bool(plan["backup"]))[
            "fingerprint"
        ] != plan["signature"]:
            raise HTTPException(409, "制品或目标已变化，请重新生成预览")
        self.cfg.ensure(plan["rev"])
        if plan["expires"] <= time.time():
            raise HTTPException(409, "预览已过期")
        action = (
            "snapshot"
            if plan["snapshot"]
            else "restore"
            if plan["backup"]
            else "publish"
        )
        return a, h, action

    def control(self, p, actor):
        with self.lock:
            self.cfg.ensure(self.cfg.rev())
            a, h = self.load(p.get("app"), True)
            confirmation(a, p)
            if a["mode"] in V2 and self.stages.records(a, h)[0]:
                raise ValueError("请先处理当前候选")
            action = p.get("action")
            if (
                action not in ("start", "stop", "restart")
                or a["mode"] == "shell"
                and not (a["scripts"] and a.get(action + "Script"))
            ):
                raise ValueError("未配置该服务操作")
            return self.start(a, h, actor, action, {})

    def persist(self, t):
        write_json(self.store.tasks / (t["id"] + ".json"), t)
        self.tasks[t["id"]] = deepcopy(t)

    def create_task(self, a, h, actor, action, plan, **metadata):
        key = uid()
        pkg = plan.get("pkg", {})
        t = dict(
            id=key,
            app=a["id"],
            name=a["name"],
            env=a["env"],
            host=h["name"],
            hostId=h["id"],
            address=address(h),
            unit=a["unit"],
            target=engine.target(a),
            action=action,
            pkg=pkg.get("name", ""),
            package=pkg.get("id", ""),
            sha=pkg.get("sha", ""),
            stamp=now(),
            version=pkg.get("version", ""),
            priorVersion=self.last(a, h),
            status="running",
            detail="已确认，等待执行",
            backup="",
            recovery="",
            resolved="",
            steps=[],
            actor=actor,
            rev=self.cfg.rev(),
            mode=a["mode"],
            sourceTask=plan.get("backup") or "",
            entry=plan.get("entry", ""),
            **metadata,
        )
        if pkg.get("github"):
            t["github"] = pkg["github"]
        if plan.get("action"):
            t.update(
                binding=binding(a, h),
                _baseline=plan["old"],
                priorVersion=plan["old"]["version"],
                identity=plan["identity"],
                sourceTask=plan["source"],
            )
            if action in {"switch", "rollback"}:
                t["_intended"] = deepcopy(plan["new"])
        self.persist(t)
        self.cfg.busy = key
        if plan:
            plan["task"] = key
        return t

    def start(self, a, h, actor, action, plan):
        t = self.create_task(a, h, actor, action, plan)
        key = t["id"]
        self.thread = threading.Thread(
            target=self.run, args=(a, h, t, plan), name="release-" + key, daemon=False
        )
        self.thread.start()
        return self.view(self.tasks[key])

    def run(self, a, h, t, plan):
        last = datetime.now().astimezone()
        tick = time.monotonic()

        def evidence(message):
            nonlocal last, tick
            end = datetime.now().astimezone()
            mark = time.monotonic()
            impact = {
                "manual": "待核实",
                "unchanged": "未切换",
                "restored": "已恢复",
            }.get(t.get("recovery"))
            if not impact:
                if t["action"] == "prepare":
                    impact = "仅准备候选"
                elif t["status"] == "success":
                    impact = "已完成"
                else:
                    impact = "核对执行记录"
            t["steps"].append(
                dict(
                    at=end.isoformat(timespec="seconds"),
                    start=last.isoformat(timespec="milliseconds"),
                    end=end.isoformat(timespec="milliseconds"),
                    elapsedMs=round((mark - tick) * 1000),
                    message=message,
                    text=message,
                    impact=impact,
                )
            )
            last, tick = end, mark

        def note(message):
            with self.lock:
                t["detail"] = safe(message)
                evidence(t["detail"])
                self.persist(t)

        def verify():
            evidence = monitor.verify(a, h)
            version = monitor.version(a, h)
            note(evidence + " · 运行版本 " + (version or "未知"))
            t.update(health=evidence, observedVersion=version)

        touched = False
        try:
            note("开始复核配置与目标")
            if self.cfg.pending():
                raise ValueError("配置文件已变化")
            if plan.get("action"):
                detail = self.stages.run(a, h, t, plan, note)
            elif plan.get("snapshot"):
                t["backup"] = engine.snapshot(
                    a,
                    h,
                    t["id"],
                    note,
                    signature=plan["signature"],
                    host_key=plan["hostKey"],
                )
                file_backups.record(t, a, h, plan["hostKey"])
                detail = "已创建并核对备份，在线文件未改动"
            elif plan:
                work = self.store.work / t["id"]
                work.mkdir(mode=0o700)
                file_backups.validate(plan, a, h, self.tasks)
                if (
                    not plan["backup"] and fingerprint(plan["path"]) != t["sha"]
                ) or read_check(a, h, restoring=bool(plan["backup"]))[
                    "fingerprint"
                ] != plan["signature"]:
                    raise ValueError("目标状态或制品已变化")
                note("制品摘要及目标状态一致")
                touched = True
                if plan["backup"]:
                    backup = engine.restore(
                        a,
                        h,
                        plan["path"],
                        work,
                        t["id"],
                        note,
                        verify,
                        expected=t["sha"],
                        live_sha=plan["liveSha"],
                        host_key=plan["hostKey"],
                    )
                else:
                    backup = engine.deploy(
                        a,
                        h,
                        plan["path"],
                        work,
                        t["id"],
                        plan["entry"],
                        plan["files"],
                        note,
                        verify,
                        host_key=plan["hostKey"],
                    )
                t["backup"] = backup
                if backup:
                    file_backups.record(t, a, h, plan["hostKey"])
                if not plan["backup"]:
                    self.packages.promote(plan["pkg"])
                detail = (
                    ("已恢复历史备份" if plan["backup"] else "发布完成")
                    + " · "
                    + t.get("health", "应用健康未验证")
                )
            else:
                note("执行已登记的服务操作")
                touched = True
                state = (delivery if a["mode"] in V2 else engine).control(
                    a, h, t["action"]
                )
                detail = "服务操作结束 · " + {
                    "running": "运行中",
                    "stopped": "已停止",
                }.get(state, "未配置状态验证")
            t.update(status="success", detail=detail)
        except HTTPException as exc:
            t.update(
                status="failed",
                detail=safe(exc.detail),
                recovery="manual" if touched else "unchanged",
            )
        except engine.DeployError as exc:
            t.update(
                status="failed",
                detail=safe(exc),
                recovery=exc.recovery,
                backup=exc.backup,
            )
        except Exception as exc:
            t.update(
                status="failed",
                detail=safe(exc),
                recovery="manual" if touched else "unchanged",
            )
        finally:
            t["end"] = now()
            evidence(t["detail"])
            with self.lock:
                self.persist(t)
                if not t.get("batchId"):
                    self.cfg.busy = ""
                plan.pop("files", None)
                self.cfg.refresh()

    def resolve(self, p, actor):
        with self.lock:
            if self.cfg.busy:
                raise HTTPException(409, "任务执行中")
            t = deepcopy(self.tasks.get(p.get("task")))
            note = p.get("note", "")
            if (
                not t
                or not needs(t)
                or not isinstance(note, str)
                or not 2 <= len(note.strip()) <= 1000
            ):
                raise ValueError("请选择待核实任务并填写核实说明")
            if t.get("mode") in V2:
                a = lookup(self.cfg.doc["apps"], t["app"])
                h = lookup(self.cfg.current()["hosts"], a["host"])
                if a["mode"] in ("compose", "docker"):
                    delivery.require_docker(self.cfg.doc, h)
                if t["action"] in ("prepare", "switch", "rollback"):
                    current = delivery.check_live(
                        a, h, delivery.adapter(a).inspect(a, h)
                    )["current"]
                    if t["action"] in {"switch", "rollback"} and t.get("_intended"):
                        destination = t["_intended"]
                        baseline = t["_baseline"]
                        if t.get("binding") != binding(a, h):
                            raise ValueError("目标绑定已改变，不能直接解除写入保护")
                        if same_version(current, destination):
                            if (
                                a.get("version")
                                and current["version"] != destination["version"]
                            ):
                                raise ValueError("现场版本与切换目标不一致")
                            current["version"] = destination["version"]
                            t.update(
                                _destination=destination,
                                status="success",
                                recovery="verified",
                                originalStatus=t["status"],
                                detail="经人工核实，切换已生效，未重复执行",
                            )
                        elif same_version(current, baseline):
                            if (
                                a.get("version")
                                and current["version"] != baseline["version"]
                            ):
                                raise ValueError("原版本证据与当前服务不符")
                            current["version"] = baseline["version"]
                        else:
                            raise ValueError(
                                "当前对象既不匹配原版本也不匹配切换目标，写入保持冻结"
                            )
                    evidence = (
                        "已核实运行版本 "
                        + current["version"]
                        + " · "
                        + current["sha"][:12]
                    )
                    t["observedVersion"] = current["version"]
                else:
                    state = delivery.service_state(a, h)
                    if state not in ("running", "stopped"):
                        raise ValueError("服务状态仍不明确")
                    evidence = "已核实服务状态 " + state
                t["steps"].append(dict(at=now(), message=evidence))
            t.update(resolved=safe(note.strip()), resolvedAt=now(), resolver=actor)
            self.persist(t)
            return {"ok": True}
