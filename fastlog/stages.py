"""A prepared target is durable; authorization to switch it never is."""

import hashlib
import json
import re
import time
from copy import deepcopy

from fastapi import HTTPException

from . import delivery, engine, policy, pydeps
from .packages import fingerprint
from .schema import lookup
from .storage import now, uid


def binding(a, h):
    # Bind ownership to the deployment target, not a label, cache policy or
    # monitoring preference. Plans still require an exact configuration rev.
    target = {k: a.get(k) for k in ("id", "mode", "host", "account", "env", "runtime")}
    if a.get("adoption"):
        target["adoption"] = a["adoption"]
    target["delivery"] = {
        k: v
        for k, v in (a.get("delivery") or {}).items()
        if k in {"kind", "root", "python", "platform", "repository"}
    }
    address = {k: h.get(k) for k in ("id", "transport", "ip", "port")}
    body = json.dumps([target, address], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(body).hexdigest()


def same_version(a, b):
    return all(
        a.get(k) == b.get(k)
        for k in (
            "sha",
            "release",
            "identity",
            "imageId",
            "service",
            "model",
            "content",
        )
    )


def delta(a, old, new):
    if a["mode"] == "python":
        return pydeps.diff(old["packages"], new["packages"])
    return [
        dict(
            name=a["runtime"]["service"] + ".image",
            before=old["image"],
            after=new["image"],
        )
    ]


class Stages:
    def __init__(self, queue):
        self.q = queue

    def lineage(self, a, h):
        """A rollback consumes one switch, never creating a forward rollback loop."""
        sig = binding(a, h)
        stack = []
        for t in self.q.tasks.values():
            if (
                t.get("app") != a["id"]
                or t.get("binding") != sig
                or t["status"] != "success"
            ):
                continue
            if t["action"] == "switch":
                if stack and not same_version(
                    stack[-1]["_destination"], t["_baseline"]
                ):
                    stack.clear()
                stack.append(t)
            elif t["action"] == "rollback":
                if not stack or stack[-1]["id"] != t["sourceTask"]:
                    stack.clear()
                else:
                    stack.pop()
        return stack

    def records(self, a, h):
        """Latest usable candidate and most recent completed switch for this binding."""
        sig = binding(a, h)
        pending = None
        consumed = set()
        for t in reversed(self.q.tasks.values()):
            if t.get("app") != a["id"] or t.get("binding") != sig:
                continue
            if t["action"] == "switch":
                consumed.add(t.get("sourceTask"))
            if (
                t["action"] == "prepare"
                and t["id"] not in consumed
                and t.get("candidateUntil", 0) > time.time()
                and not t.get("discarded")
                and t["status"] == "success"
            ):
                pending = pending or t
            elif t["action"] in ("switch", "rollback") and t["status"] == "success":
                if a.get("adoption"):
                    active = self.lineage(a, h)
                    return pending, active[-1] if active else None
                return pending, t
        return pending, None

    def summary(self, a, h):
        candidate, last = self.records(a, h)
        a["candidate"] = a["previous"] = None
        if candidate:
            new = candidate["_destination"]
            a["candidate"] = dict(
                id=candidate["id"],
                version=new["version"],
                sha=new["sha"],
                github=candidate.get("github"),
                expires=candidate["candidateUntil"],
                changes=new.get("changes", []),
                dependencyReport=new.get("dependencyReport"),
            )
        if last:
            before = last["_baseline"]
            a["previous"] = dict(version=before["version"], sha=before["sha"])
        if not a["current"] and candidate:
            a["current"] = candidate["priorVersion"]

    def discard(self, p, actor):
        q = self.q
        with q.lock:
            q.cfg.ensure(q.cfg.rev())
            # Discard only revokes a staged record. It must remain available
            # after an operator turns off the global release switch.
            cfg = q.cfg.current()
            a = lookup(cfg["apps"], p.get("app"))
            h = lookup(cfg["hosts"], a["host"])
            if q.summary(a, h)[1]:
                raise ValueError("请先核实中断的目标")
            t, _ = self.records(a, h)
            if not t or t["id"] != p.get("candidate"):
                raise ValueError("该候选已失效")
            q.persist({**t, "discarded": now(), "discardedBy": actor})
            return {"ok": True}

    def live(self, a, h):
        result = delivery.check_live(a, h, delivery.adapter(a).inspect(a, h))
        if a.get("adoption"):
            with self.q.lock:
                baseline = self.q.adoption.records[a["id"]]["baseline"]
                live = result["current"]
                chain = self.lineage(a, h)
                if chain:
                    expected = chain[-1]["_destination"]
                    matches = same_version(live, expected)
                elif a["mode"] == "compose":
                    expected = baseline
                    matches = all(
                        live.get(k) == expected.get(k)
                        for k in ("identity", "imageId", "image")
                    )
                else:
                    expected = baseline["target"]
                    matches = same_version(live, expected)
                if not matches or (
                    a.get("version") and live["version"] != expected["version"]
                ):
                    raise ValueError("运行对象与已登记版本不符，停止发布并核实现场")
                live["version"] = expected["version"]
        if result.get("identity"):
            with self.q.lock:
                if any(
                    t.get("identity") == result["identity"]
                    and t.get("recovery") == "manual"
                    and not t.get("resolved")
                    for t in self.q.tasks.values()
                ):
                    raise ValueError("相同项目有待核实的历史操作")
        return result

    def preview(self, a, h, p, actor, rev, *, plans=None):
        q = self.q
        action = p.get("action")
        if action not in ("prepare", "switch", "rollback"):
            raise ValueError("请选择准备、切换或退回")
        engine2 = delivery.adapter(a)
        path = None
        with q.lock:
            q.cfg.ensure(rev)
            rules = q.cfg.policy.copy()
            policy.ensure(a, rules)
            candidate, last = self.records(a, h)
            if candidate and action != "switch":
                raise ValueError("已有准备完成的候选，请先切换或放弃")
            if action == "switch" and (
                not candidate or p.get("candidate") != candidate["id"]
            ):
                raise ValueError("请先准备有效的候选版本")
            if action == "rollback" and not last:
                raise ValueError("没有可用的上一版")
            if action == "rollback" and "fromTask" in p and p["fromTask"] != last["id"]:
                raise ValueError("最近一次发布已经改变，请重新核对回退目标")
            if action == "prepare" and a["mode"] == "python":
                pkg, path = q.packages.select(a, p.get("package"), q.limit())
                if pkg.get("github") and a.get("version") and not p.get("version"):
                    raise ValueError(
                        "请填写版本接口会返回的业务版本，提交编号不能代替业务版本"
                    )
                expected = p.get("version") or pkg["version"]
                if not isinstance(expected, str) or not re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,127}", expected
                ):
                    raise ValueError("请填写有效的发布版本")
                pkg = {**pkg, "version": expected}
        live = self.live(a, h)
        live["checks"].append(
            f"就绪与恢复均需连续 {rules['checks']} 次，间隔 {rules['interval']} 秒，总超时 {a['timeout']} 秒"
        )
        old = live["current"]
        src = None
        if action == "prepare":
            if a["mode"] == "compose":
                pkg = {"image": p.get("image"), "version": p.get("version")}
                if (
                    not isinstance(pkg["image"], str)
                    or not pkg["image"]
                    or len(pkg["image"]) > 512
                ):
                    raise ValueError("请选择指定仓库的镜像标签或摘要")
            target = engine2.preview(a, h, pkg, path)
            if path is None:
                pkg = dict(
                    id="",
                    name=target["image"],
                    sha=target["sha"],
                    version=target["version"],
                )
            live["checks"].extend(target["checks"])
            live["warnings"].extend(target["warnings"])
            changes = target["changes"]
        else:
            src = candidate if action == "switch" else last
            if action == "switch":
                target = src["_destination"]
                if live["fingerprint"] != src["baselineSignature"] or not same_version(
                    old, src["_baseline"]
                ):
                    raise ValueError("准备后在线目标发生变化，请放弃候选并重新准备")
            else:
                if not same_version(old, src["_destination"]):
                    raise ValueError(
                        "当前运行版本与最近一次成功记录不一致，禁止直接回退"
                    )
                target = src["_baseline"]
            engine2.validate(a, h, target)
            pkg = dict(
                id=src["package"] if action == "switch" else "",
                name=target.get("image") or target["release"],
                sha=target["sha"],
                version=target["version"],
            )
            if action == "switch" and src.get("github"):
                pkg["github"] = src["github"]
            changes = (
                target.get("changes") if action == "switch" else delta(a, old, target)
            )
            live["checks"].append("已验证候选身份和旧版本恢复材料")
            live["warnings"].append(
                "切换可能短暂停服，数据库和共享数据不会随交付物回退"
            )
        key = uid()
        expires = int(time.time()) + 600
        with q.lock:
            q.cfg.ensure(rev)
            # A rollback may return to an earlier GitHub snapshot or to an
            # unrelated local baseline. Match the actual target, never the
            # source of the switch being undone.
            if action == "rollback" and a["mode"] == "python":
                sig = binding(a, h)
                for record in reversed(q.tasks.values()):
                    if (
                        record.get("binding") == sig
                        and record["action"] == "switch"
                        and record["status"] == "success"
                        and same_version(record["_destination"], target)
                    ):
                        if record.get("github"):
                            pkg["github"] = record["github"]
                        break
            q.prune()
            if plans is None:
                plans = q.plans
            if len(plans) >= 64:
                raise HTTPException(429, "已有过多待确认计划")
            plans[key] = dict(
                app=a["id"],
                action=action,
                rev=rev,
                session=actor["session"],
                expires=expires,
                task="",
                pkg=pkg,
                path=path,
                backup=None,
                signature=live["fingerprint"],
                policy=rules,
                old=old,
                new=target,
                identity=live.get("identity", ""),
                source=src["id"] if src else "",
            )
        return dict(
            id=key,
            action=action,
            expires=expires,
            target=engine.target(a),
            version=target["version"],
            priorVersion=old["version"],
            sha=target["sha"],
            github=pkg.get("github"),
            checks=live["checks"],
            warnings=live["warnings"],
            changes=changes or [],
            dependencyReport=target.get("dependencyReport"),
            policy=rules,
            missing=[],
            first=False,
        )

    def ensure_source(self, a, h, plan):
        pending, last = self.records(a, h)
        action = plan["action"]
        if action == "switch":
            if not pending or pending["id"] != plan["source"]:
                raise ValueError("候选已过期或已放弃")
        elif (
            pending
            or action == "rollback"
            and (not last or last["id"] != plan["source"])
        ):
            raise ValueError("候选或当前版本已变化，请重新预览")

    def run(self, a, h, t, plan, note):
        q = self.q
        engine2 = delivery.adapter(a)
        old, new = plan["old"], plan["new"]
        live = self.live(a, h)
        if (
            live["fingerprint"] != plan["signature"]
            or not same_version(old, live["current"])
            or old["version"] != live["current"]["version"]
        ):
            raise ValueError("在线版本、进程或项目配置已变化")
        if t["action"] == "prepare":
            path = plan["path"]
            if path and fingerprint(path) != t["sha"]:
                raise ValueError("制品已变化")
            work = q.store.work / t["id"]
            work.mkdir(mode=0o700)
            note("开始准备，旧服务继续运行")
            try:
                destination = engine2.prepare(a, h, new, path, work, t["id"], note)
            except Exception as exc:
                if getattr(exc, "dependency_report", None):
                    t["dependencyReport"] = exc.dependency_report
                raise
            if destination.get("dependencyReport"):
                t["dependencyReport"] = destination["dependencyReport"]
            if destination["sha"] != t["sha"] or destination["version"] != t["version"]:
                raise ValueError("准备结果与已确认的制品不一致")
            post = self.live(a, h)
            if post["fingerprint"] != live["fingerprint"]:
                raise ValueError("准备期间旧版本发生变化，候选未激活")
            t.update(
                _destination=destination,
                candidateUntil=int(time.time()) + 86400,
                baselineSignature=live["fingerprint"],
            )
            return "候选已就绪，等待单独确认切换"

        def verify(expected):
            try:
                proof = delivery.verify(
                    {**a, "_policy": plan["policy"]}, h, expected, note
                )
            except RuntimeError as e:
                note(str(e))
                raise
            t.update(health=proof, observedVersion=expected if a.get("version") else "")

        engine2.validate(a, h, new)
        if q.cfg.pending():
            raise ValueError("配置已被外部修改，放弃切换")
        note("已记录切换意图 · " + old["version"] + " → " + new["version"])
        try:
            engine2.switch(a, h, old, new, t["id"], note, verify)
        except engine.DeployError:
            raise
        except Exception as exc:
            raise engine.DeployError("切换结果未知，请核实目标", "manual") from exc
        t["_destination"] = deepcopy(new)
        if t["package"]:
            try:
                record = next(
                    row for row in q.packages.all(a["id"]) if row["id"] == t["package"]
                )
                q.packages.promote(record)
            except (StopIteration, OSError, ValueError):
                note("切换已验证，制品归档标记未能写入")
        return (
            ("已退回上一版" if t["action"] == "rollback" else "发布成功")
            + " · "
            + t["version"]
        )
