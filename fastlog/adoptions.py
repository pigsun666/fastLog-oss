"""Onboarding is a separate persisted state machine, sharing the single release writer."""

from __future__ import annotations

import tempfile
import threading
import time
from copy import copy, deepcopy

from fastapi import APIRouter, Depends, Request

from . import adoption_schema as inputs
from . import delivery, engine, policy, trial
from .config import changes
from .engine_io import Endpoint
from .releases import confirmation, safe
from .schema import lookup, normalize
from .storage import now, read_json, uid, write_json

OPS = {
    "trial": "隔离试运行",
    "prepare": "准备正式基线",
    "adopt": "正式接管",
    "undo": "撤销接管",
    "detach": "解除管理",
    "abandon": "放弃准备",
    "reconcile": "核实现场",
}
STAGES = {
    "trial": {"review", "passed"},
    "prepare": {"passed"},
    "adopt": {"ready"},
    "undo": {"managed"},
    "detach": {"managed"},
    "abandon": {"ready"},
    "reconcile": {"manual"},
}
LOCKED = {"ready", "managed", "manual"}
WRITES = {"adopt", "undo", "detach"}
BASE_FIELDS = (
    "host",
    "account",
    "env",
    "logs",
    "port",
    "health",
    "timeout",
    "version",
    "id",
    "name",
)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def find(doc, key):
    return next((a for a in doc["apps"] if a["id"] == key), None)


def record_for(spec, previous):
    return dict(
        id=spec["id"],
        spec=spec,
        stage="draft",
        busy="",
        outcome="",
        error="",
        report=None,
        binding=uid(),
        trial=None,
        trialAt=0,
        undoUntil=0,
        events=previous.get("events", []),
        revision=uid(),
        resources={},
        previousStage="",
        lastOp="",
        baseline=None,
    )


def evidence(rec, op, text):
    rec["events"] = (rec["events"] + [dict(at=now(), op=op, text=safe(text))])[-120:]


def public(rec):
    data = deepcopy(
        {
            k: v
            for k, v in rec.items()
            if k
            not in {
                "resources",
                "baseline",
                "hostFingerprint",
                "proof",
                "binding",
                "startRev",
            }
        }
    )
    if data.get("report"):
        data["report"] = {
            k: v
            for k, v in data["report"].items()
            if k
            in (
                "identity",
                "fingerprint",
                "version",
                "canTrial",
                "canAdopt",
                "blockers",
                "evidence",
                "bindingOnly",
            )
        }
    return data


class Context:
    def __init__(self, manager, record, work, key):
        self.manager = manager
        self.record = record
        self.spec = record["spec"]
        self.work = work
        self.policy = manager.cfg.policy.copy()
        self.key = key
        self.h = inputs.host_for(manager.cfg, self.spec)

    def cancelled(self):
        return self.manager.stop.is_set()

    def note(self, text):
        with self.manager.cfg.lock:
            evidence(self.record, self.record["busy"], text)
            self.manager.write(self.record)

    def checkpoint(self, **data):
        with self.manager.cfg.lock:
            self.record["resources"].update(data)
            self.manager.write(self.record)

    def verify(self, version):
        return delivery.verify(
            dict(**self.spec, probe="http", _policy=self.policy),
            self.h,
            version,
            self.note,
        )

    def sandbox(self, fs, image, port, argv, archive=None, python=False):
        delivery.require_docker(self.manager.cfg.doc, self.h)
        return trial.sandbox(self, fs, image, port, argv, archive, python)


class Adoptions:
    def __init__(self, queue):
        self.q = queue
        self.cfg = cfg = queue.cfg
        self.path = cfg.store.data / "adoptions"
        if self.path.is_symlink():
            raise ValueError("接入目录不能是链接")
        self.path.mkdir(exist_ok=True, mode=0o700)
        self.settings = cfg.store.config.parent / "onboarding.json"
        if self.settings.is_symlink():
            raise ValueError("授权文件不能是链接")
        self.access = inputs.parse(
            inputs.Access, read_json(self.settings) if self.settings.exists() else {}
        )
        self.records = {}
        self.plans = {}
        self.stop = threading.Event()
        self.committing = False
        self.thread = None
        for file in self.path.glob("*.json"):
            check(file.is_file() and not file.is_symlink(), "接入记录含有链接")
            rec = read_json(file)
            check(file.stem == rec["id"] == rec["spec"]["id"], "接入记录与文件名不一致")
            self.records[file.stem] = rec
        self.sync_revision()

    def sync_revision(self):
        self.cfg.access_revision = inputs.signature(
            [self.access, {i: r["revision"] for i, r in self.records.items()}]
        ).encode()

    def write(self, rec, advance=False):
        if advance:
            rec["revision"] = uid()
        write_json(self.path / (rec["id"] + ".json"), rec)
        self.records[rec["id"]] = rec
        if advance:
            self.sync_revision()

    def recover(self):
        for r in self.records.values():
            if r["busy"]:
                r.update(
                    stage="manual", error="控制台中断，需核实现场，不自动重放", busy=""
                )
                evidence(r, "recover", r["error"])
                self.write(r, True)

    def state(self, data):
        data.update(
            onboarding=self.access.copy(),
            adoptions=[public(r) for r in self.records.values()],
        )
        # Report the same prerequisites as eligible() without starting a
        # connection. A change to SSH Docker access also changes the host.
        for item in data["adoptions"]:
            r = self.records[item["id"]]
            if r["stage"] not in {"review", "passed", "ready"} or not r["report"]:
                continue
            try:
                host = inputs.host_for(self.cfg, r["spec"])
            except ValueError:
                host = None
            if not host or r.get("hostFingerprint") != inputs.signature(host):
                item["reviewNeeded"] = "host"
            elif r["stage"] in {"passed", "ready"} and (
                r.get("proof") != self.proof(r)
                or time.time() - r["trialAt"] >= 86400
            ):
                item["reviewNeeded"] = "trial"
        for a in data["apps"]:
            r = self.records.get(a["id"])
            if self.blocked(a):
                a["needs"] = True
            if r:
                a["management"] = r["stage"]
                if a.get("adoption") and not a["current"]:
                    a["current"] = r["spec"]["release"]

    def blocked(self, a):
        r = self.records.get(a["id"])
        return bool(
            (
                a.get("adoption")
                and (
                    not r
                    or a["adoption"] != r.get("binding")
                    or r["stage"] != "managed"
                )
            )
            or (r and r["stage"] == "manual")
        )

    def guard(self, new):
        if self.committing:
            return
        for a in new["apps"]:
            old = find(self.cfg.doc, a["id"])
            if a.get("adoption") and (not old or old.get("adoption") != a["adoption"]):
                raise ValueError("请从接入向导确认管理关系")
        for old in self.cfg.doc["apps"]:
            if old.get("adoption") and old["id"] not in self.records:
                check(find(new, old["id"]) == old, "缺少接入档案，请先恢复匹配的备份")
        for r in self.records.values():
            key = r["id"]
            s = r["spec"]
            old = find(self.cfg.doc, key)
            a = find(new, key)
            if r["stage"] in LOCKED or r["busy"]:
                if s["host"] != "local":
                    check(
                        lookup(self.cfg.doc["hosts"], s["host"])
                        == lookup(new["hosts"], s["host"]),
                        "请先交还管理权再修改受管主机",
                    )
                if r["stage"] == "managed" and old and a:
                    allowed = {
                        "publish",
                        "control",
                        "monitor",
                        "name",
                        "logs",
                        "defaultSource",
                    }
                    check(
                        all(
                            a.get(k) == old.get(k)
                            for k in set(a) | set(old)
                            if k not in allowed
                        ),
                        "当前绑定受接管记录保护，只能修改权限、日志与名称",
                    )
                else:
                    check(a == old, "当前现场受保护，请先核实、放弃准备或解除管理")
            elif (
                a
                and a["mode"] != "none"
                and old != a
                and r["stage"] not in {"returned", "detached"}
            ):
                raise ValueError("保留中的接入草稿只能登记为仅观察，请先完成或移除草稿")
            if r["stage"] in LOCKED:
                self.exclusive(r, new)

    def exclusive(self, r, doc):
        s = r["spec"]
        identity = (r.get("report") or {}).get("identity")
        for other in self.records.values():
            if other["id"] == r["id"] or other["stage"] in {
                "detached",
                "returned",
                "draft",
            }:
                continue
            original = (r.get("report") or {}).get("sourceIdentity")
            existing = other.get("report") or {}
            if (identity and identity == existing.get("identity")) or (
                original and original == existing.get("sourceIdentity")
            ):
                raise ValueError("同一运行身份已存在接入记录，请继续原记录")
        for a in doc["apps"]:
            if a["id"] == r["id"] or a["mode"] == "none":
                continue
            if s["host"] != a["host"]:
                if "local" in (s["host"], a["host"]):
                    continue
                if (
                    lookup(doc["hosts"], s["host"])["ip"]
                    != lookup(doc["hosts"], a["host"])["ip"]
                ):
                    continue
            if (
                s["port"]
                and a["port"] == s["port"]
                and (a["probe"] != "none" or a["mode"] in {"python", "compose"})
            ):
                raise ValueError("该地址和端口已被其他应用管理")
            if s["kind"] == "compose" and a["mode"] == "compose":
                rt = a["runtime"]
                if (s["project"], s["service"]) == (rt["project"], rt["service"]):
                    raise ValueError("该 Compose 服务已被管理")
            if s["kind"] == "python":
                rt = a.get("runtime") or {}
                for field in ("unit", "managedUnit"):
                    if s[field] and s[field] in (a.get("unit"), rt.get("unit")):
                        if s["scope"] == rt.get("scope", "system") and (
                            s["scope"] == "system" or s["account"] == a["account"]
                        ):
                            raise ValueError("此服务单元已被其他应用管理")
                paths = {
                    s["directory"],
                    s["root"],
                    s["scripts"],
                    s["managedScripts"],
                } - {""}
                if paths.intersection(
                    {
                        a.get("path"),
                        rt.get("scripts"),
                        (a.get("delivery") or {}).get("root"),
                    }
                ):
                    raise ValueError("原服务或受管入口已被其他应用管理")

    def configure(self, p):
        with self.cfg.lock:
            self.cfg.ensure(p.get("rev"))
            access = inputs.parse(
                inputs.Access, {k: v for k, v in p.items() if k != "rev"}
            )
            inputs.access_check(self.cfg, access)
            # A different workspace may be selected for another application.
            # Previously reviewed grants never migrate to that workspace.
            write_json(self.settings, access)
            self.access = access
            self.sync_revision()
            self.plans.clear()
            return dict(rev=self.cfg.rev(), onboarding=self.access)

    def locate(self, p):
        with self.cfg.lock:
            self.cfg.ensure(p.get("rev"))
            snapshot = copy(self.cfg)
            snapshot.doc = deepcopy(self.cfg.doc)
            snapshot.runtime = deepcopy(self.cfg.current())
            access = self.access.copy()
        result = inputs.locate(snapshot, access, p.get("location"))
        with self.cfg.lock:
            self.cfg.ensure(p["rev"])
            return result

    def draft(self, p):
        # Read-only probes can take multiple SSH round trips. Capture one
        # authorized target before leaving the queue lock, then compare-and-set.
        with self.cfg.lock:
            self.cfg.ensure(p.get("rev"))
            check(isinstance(p.get("id"), str), "请指定应用 ID")
            old = self.records.get(p["id"], {})
            if p.get("creating"):
                check(
                    not old and not find(self.cfg.doc, p["id"]),
                    "已存在同名项目，请重新核对",
                )
            rec = self.new_record(p, old)
            if p["action"] == "draft":
                evidence(rec, "draft", "已保存接入草稿")
                self.write(rec, True)
                return public(rec)
            snapshot = copy(self.cfg)
            snapshot.doc = deepcopy(self.cfg.doc)
            snapshot.runtime = deepcopy(self.cfg.current())
            access = self.access.copy()
        s = rec["spec"]
        report = inputs.scan(snapshot, access, s)
        with self.cfg.lock:
            self.cfg.ensure(p["rev"])
            check(s["id"] == p["id"], "识别结果与目标应用不一致")
            rec.update(
                report=report,
                stage="review",
                hostFingerprint=inputs.signature(inputs.host_for(snapshot, s)),
            )
            self.exclusive(rec, self.cfg.doc)
            evidence(rec, "scan", "只读识别完成，未修改服务")
            self.write(rec, True)
            return public(rec)

    def new_record(self, p, old):
        s = inputs.parse(inputs.Spec, p.get("spec"))
        inputs.validate_spec(s)
        inputs.host_for(self.cfg, s)
        check(
            s["id"] == p.get("id") and old.get("stage") not in LOCKED,
            "请先核实或结束当前接管流程",
        )
        a = find(self.cfg.doc, s["id"])
        if a:
            check(
                a["mode"] == "none"
                and a["probe"] != "url"
                and not a["publish"]
                and not a["control"],
                "此 ID 已绑定运行方式，仅观察应用才能继续接入",
            )
            check(
                (s["host"], s["account"], s["env"])
                == (a["host"], a["account"], a["env"]),
                "目标账号或环境与原观察记录不一致",
            )
            s["logs"] = list(dict.fromkeys(a["logs"] + s["logs"]))
        return record_for(s, old)

    def proposed(self, r, managed):
        s = r["spec"]
        doc = deepcopy(self.cfg.doc)
        old = find(doc, s["id"])
        if old:
            doc["apps"].remove(old)
        app = {k: s[k] for k in BASE_FIELDS}
        if managed:
            doc["schema_version"] = 3
            app = {**r["report"]["app"], **app, "adoption": r["binding"]}
        else:
            app["mode"] = "none"
        if old:
            app.update(
                name=old["name"], logs=old["logs"], defaultSource=old["defaultSource"]
            )
        app.update(
            probe="http" if s["port"] else "none",
            monitor=old["monitor"] if old else (not managed and bool(s["port"])),
            port=s["port"] or 8080,
            publish=False,
            control=False,
        )
        doc["apps"].append(app)
        return normalize(doc, self.cfg.store)

    def commit(self, r, managed, actor, rev):
        with self.cfg.lock:
            old_busy = self.cfg.busy
            self.cfg.busy = ""
            self.committing = True
            try:
                doc = self.proposed(r, managed)
                self.cfg.commit(
                    doc,
                    actor,
                    dict(checks=["接入已有项目"], diff=changes(self.cfg.doc, doc)),
                    rev,
                    False,
                )
            finally:
                self.cfg.busy = old_busy
                self.committing = False

    def proof(self, r):
        return inputs.signature(
            [
                r["spec"],
                r["report"]["fingerprint"],
                self.cfg.policy,
                self.access["sourceRoot"],
                self.access["managedRoot"],
                r["hostFingerprint"],
            ]
        )

    def eligible(self, r, op):
        check(
            r["stage"] in STAGES.get(op, set()), "当前状态不允许此操作，请刷新接入记录"
        )
        s = r["spec"]
        h = inputs.host_for(self.cfg, s)
        if op != "abandon":
            check(
                r["hostFingerprint"] == inputs.signature(h),
                "主机或账号配置已变更，请重新识别",
            )
        if op in {"trial", "prepare", "adopt", "undo", "reconcile"}:
            if s["kind"] == "compose" or op == "trial":
                delivery.require_docker(self.cfg.doc, h)
        if op == "reconcile" and r["lastOp"] in {"adopt", "undo"}:
            check(self.access["adopt"], "请先重新授权此项目的接管核实")
            inputs.scope(self.cfg, self.access, s)
        if op == "trial":
            check(self.access["trial"], "请先单独开启隔离试运行权限")
            check(r["report"]["canTrial"], "识别结果不允许试运行")
        if op in {"prepare", "adopt", "undo"}:
            check(self.access["adopt"], "请先单独开启接管权限")
        if op in {"trial", "prepare", "adopt", "undo"}:
            check(
                all(s[k] == self.access[k] for k in ("host", "account")),
                "请先选择此项目对应的接入授权",
            )
            policy.ensure(s, self.cfg.policy)
        if op in {"prepare", "adopt"}:
            check(
                r["report"]["canAdopt"] and s["stateless"],
                "恢复条件或隔离证据不足，不能接管",
            )
            check(
                r["proof"] == self.proof(r) and time.time() - r["trialAt"] < 86400,
                "试验报告已过期或策略发生变化，请重新试跑",
            )
            self.exclusive(r, self.cfg.doc)
            self.proposed(r, True)
        if op in {"undo", "detach"}:
            current = lookup(self.cfg.doc["apps"], s["id"])
            check(not self.q.summary(current, h)[1], "发布结果尚待核实")
            check(not self.q.stages.records(current, h)[0], "请先切换或放弃有效候选")
            if op == "undo":
                check(
                    time.time() < r["undoUntil"],
                    "已超过七天快速撤销窗口，请先评估维护交还",
                )
                version = self.q.summary(current, h)[0] or s["release"]
                check(
                    version == s["release"] and not self.q.stages.lineage(current, h),
                    "请先退回接管初始基线，或选择解除管理并保留当前版本",
                )
        return h

    def preview(self, r, p, actor):
        op = p.get("op")
        if not isinstance(op, str) or op not in OPS:
            raise ValueError("请选择接入操作")
        self.eligible(r, op)
        s = r["spec"]
        checks = [
            s["name"] + " · " + s["env"] + " · " + s["host"] + " / " + s["account"],
            "原业务版本 "
            + s["release"]
            + " · "
            + s["health"]
            + " · 端口 "
            + str(s["port"]),
        ]
        warnings = []
        diff = ""
        if op == "trial":
            checks += [
                "使用本机已有镜像、非特权账号、空数据和容器内部回环网络",
                "限额 1 核、512 MiB、15 分钟，验证完成立即回收",
            ]
            warnings += ["不继承业务挂载、网络与凭据，不验证真实数据迁移。"]
        if op == "prepare":
            checks += ["准备相同业务版本的基线，原服务继续运行。"]
        if op == "adopt":
            checks += ["原版本接管，不同时升级。发布、独立启停均保持关闭。"]
            if self.cfg.doc["schema_version"] < 3:
                warnings += [
                    "确认后先备份当前实例再启用 v3 管理关系，旧程序无法直接读取。"
                ]
        if op in {"adopt", "undo"}:
            if r["report"].get("bindingOnly"):
                checks += ["仅核对并变更登记，不重建容器"]
            else:
                warnings += [
                    "目标可能短暂停服。确认维护窗口、停写、备份、恢复演练和新旧数据兼容性。不会改代理或还原数据库。"
                ]
            checks += ["已核对唯一启动入口，原维护方已停止自动发布。"]
        if op == "undo":
            checks += ["交还原入口，只保留观察，当前版本必须等于接入基线。"]
        if op == "detach":
            warnings += [
                "保留当前启动方式和实际运行版本，将维护责任交还原维护者。受管目录及覆盖文件需保留。"
            ]
        if op == "reconcile":
            warnings += [
                "核对运行身份并补记已确认结果。只清理归属明确的试验容器或残留入口，不重复停启业务。"
            ]
        if op == "abandon":
            warnings += ["撤销切换资格。已暂存的版本不再激活，不自动删除文件。"]
        if op in WRITES:
            diff = changes(self.cfg.doc, self.proposed(r, op == "adopt"))
        key = uid()
        expires = int(time.time()) + 600
        self.plans = {k: v for k, v in self.plans.items() if v["expires"] > time.time()}
        check(len(self.plans) < 128, "待确认计划过多，请等待过期")
        self.plans[key] = dict(
            expires=expires, id=r["id"], op=op, rev=p["rev"], session=actor["session"]
        )
        return dict(
            plan=key,
            expires=expires,
            op=op,
            checks=checks,
            warnings=warnings,
            diff=diff,
        )

    def execute(self, r, p, actor):
        check(isinstance(p.get("plan"), str), "请先预检")
        plan = self.plans.get(p.get("plan"))
        check(
            plan
            and not plan.get("job")
            and plan["id"] == r["id"]
            and plan["session"] == actor["session"]
            and plan["rev"] == self.cfg.rev()
            and plan["expires"] > time.time(),
            "操作计划失效，请重新预检",
        )
        op = plan["op"]
        check(p.get("ack") is True, "请确认影响范围和恢复条件")
        if op in WRITES | {"reconcile"}:
            confirmation(r["spec"], p)
        if op == "reconcile":
            check(
                isinstance(p.get("reason"), str)
                and 2 <= len(p["reason"].strip()) <= 500,
                "请填写核实说明",
            )
        self.eligible(r, op)
        key = uid()
        if op != "reconcile":
            r.update(previousStage=r["stage"], lastOp=op)
        r.update(busy=op, error="", outcome="", actor=actor, job=key)
        evidence(r, op, "已确认 · " + OPS[op])
        if op == "reconcile":
            evidence(r, op, "核实说明 · " + safe(p["reason"]))
        self.write(r, True)
        self.cfg.busy = key
        plan.update(job=key, request=inputs.signature(p))
        self.stop.clear()
        self.thread = threading.Thread(
            target=self.run,
            args=(r, self.cfg.rev(), key),
            name="onboard-" + key,
            daemon=False,
        )
        self.thread.start()
        return public(r)

    def handle(self, p, actor):
        if p.get("action") == "locate":
            return self.locate(p)
        if p.get("action") in ("draft", "scan"):
            return self.draft(p)
        with self.cfg.lock:
            action = p.get("action")
            ident = p.get("id")
            check(isinstance(ident, str), "请指定应用 ID")
            r = self.records.get(ident)
            # The browser can lose the first response while the job continues.
            # Only an identical, unexpired retry by the same session is a receipt.
            if action == "execute" and isinstance(p.get("plan"), str):
                plan = self.plans.get(p["plan"])
                if (
                    plan
                    and plan.get("job")
                    and plan["expires"] > time.time()
                    and plan["session"] == actor["session"]
                    and plan["request"] == inputs.signature(p)
                    and r
                    and r.get("job") == plan["job"]
                ):
                    return public(r)
            if action == "stop":
                check(r and r["busy"] == "trial", "没有运行中的试验")
                self.stop.set()
                evidence(r, "stop", "管理员请求停止试验")
                self.write(r)
                return public(r)
            self.cfg.ensure(p.get("rev"))
            check(r, "未找到接入记录")
            if action == "observe":
                check(r["stage"] in {"review", "passed"}, "请先识别已有项目")
                self.commit(r, False, actor, p["rev"])
                evidence(r, action, "已保存仅观察，发布和启停关闭")
                self.write(r, True)
                return public(r)
            if action == "preview":
                return self.preview(r, p, actor)
            if action == "execute":
                return self.execute(r, p, actor)
            if action == "delete":
                check(r["stage"] not in LOCKED, "请先处理受保护的接入记录")
                (self.path / (ident + ".json")).unlink()
                del self.records[ident]
                self.sync_revision()
                return {"ok": True}
            raise ValueError("未知接入操作")

    def reconcile(self, r, ctx, rev):
        s = r["spec"]
        h = ctx.h
        op = r["lastOp"]
        if op == "trial":
            resource = r["resources"]
            with Endpoint(s, h) as fs:
                if resource.get("trialName"):
                    delivery.require_docker(self.cfg.doc, h)
                    code, listing = fs.command(
                        trial.docker(fs)
                        + [
                            "container",
                            "ls",
                            "-aq",
                            "--no-trunc",
                            "--filter",
                            "label=" + trial.LABEL + "=" + resource["trialOwner"],
                        ]
                    )
                    check(not code and len(listing.split()) <= 1, "试验对象归属不明")
                    if listing.strip():
                        check(
                            not resource.get("trialId")
                            or listing.strip() == resource["trialId"],
                            "标签匹配但试验实例身份发生变化，停止回收",
                        )
                        trial.remove(fs, listing.strip(), resource["trialOwner"])
            r.update(stage="review", resources={}, trial=None, trialAt=0)
            return "已核实试验回收，请重新试运行"
        if op in {"prepare", "abandon"}:
            r.update(stage="review", baseline=None)
            return "已终止未完成的准备，未停启业务。暂存文件需人工核对。"
        if op == "detach":
            actual = find(self.cfg.doc, s["id"])
            check(actual, "请检查配置备份")
            r.update(stage="managed" if actual.get("adoption") else "detached")
            return "已复核管理关系，未触发服务变更"
        state = inputs.adapter(s).reconcile(s, h, r["report"], r["baseline"], ctx)
        check(
            state in {"managed", "original"},
            "尚不能证明当前运行入口，请先人工核查运行状态和恢复材料",
        )
        current = find(self.cfg.doc, r["id"])
        is_bound = bool(current and current.get("adoption") == r["binding"])
        if state == "managed":
            if not is_bound:
                self.commit(r, True, r["actor"], rev)
            r.update(
                stage="managed", undoUntil=r["undoUntil"] or int(time.time()) + 604800
            )
        elif op == "undo":
            if is_bound:
                self.commit(r, False, r["actor"], rev)
            r.update(stage="returned")
        else:
            check(not is_bound, "管理记录与原入口不一致，请核实后再处理")
            r.update(stage="review", baseline=None, trialAt=0, trial=None)
        return "运行身份与管理记录已核对，未重复切换"

    def run(self, r, rev, key):
        from pathlib import Path

        op = r["busy"]
        s = r["spec"]
        report = r["report"]
        started = False
        result = ""
        try:
            with tempfile.TemporaryDirectory(
                prefix="onboard-", dir=self.cfg.store.work
            ) as work:
                ctx = Context(self, r, Path(work), key)
                h = ctx.h
                module = inputs.adapter(s)
                check(
                    not self.cfg.pending() and self.cfg.rev() == rev, "任务前配置已变化"
                )
                if op not in {"detach", "abandon", "reconcile"}:
                    inputs.scope(self.cfg, self.access, s)
                if op in {"trial", "prepare", "adopt"}:
                    latest = module.inspect(s, h)
                    check(
                        latest["fingerprint"] == report["fingerprint"]
                        and latest["identity"] == report["identity"],
                        "运行现场或输入发生变化，请重新识别",
                    )
                    if op != "trial":
                        check(
                            latest["canAdopt"],
                            "恢复入口或当前版本已发生变化，请重新识别",
                        )
                if op == "trial":
                    evidence_body = module.trial(s, h, report, ctx)
                    check(not ctx.cancelled(), "试运行已停止")
                    r.update(
                        stage="passed",
                        trial=evidence_body,
                        trialAt=int(time.time()),
                        proof=self.proof(r),
                    )
                    result = "试跑通过，原服务保持在线，报告有效期 24 小时"
                elif op == "prepare":
                    baseline = module.prepare(s, h, report, ctx)
                    check(baseline, "未取得可验证的初始基线")
                    r.update(stage="ready", baseline=baseline)
                    result = "正式基线已准备，未停止原入口"
                elif op == "abandon":
                    r.update(stage="passed", baseline=None)
                    result = "已撤回接管资格，未修改原服务"
                elif op == "reconcile":
                    result = self.reconcile(r, ctx, rev)
                elif op in WRITES:
                    if op == "adopt" and self.cfg.doc["schema_version"] < 3:
                        backup = self.cfg.snapshot_v1(3)
                        check(
                            (backup / "COMPLETE").is_file(), "配置备份未完成，取消接管"
                        )
                        ctx.checkpoint(backup=backup.name)
                        ctx.note("已保存并核实升级前备份 " + backup.name)
                    check(
                        not self.cfg.pending() and self.cfg.rev() == rev,
                        "操作前配置已变化",
                    )
                    if op != "detach":
                        ctx.note("记录运行切换意图 · " + OPS[op])
                        started = True
                        getattr(module, op)(s, h, report, r["baseline"], ctx)
                        ctx.note("现场验证通过，提交管理关系")
                    self.commit(r, op == "adopt", r["actor"], rev)
                    if op == "adopt":
                        r.update(stage="managed", undoUntil=int(time.time()) + 604800)
                        result = (
                            "已接管原版本 " + s["release"] + "，发布与独立启停均关闭"
                        )
                    elif op == "undo":
                        r.update(stage="returned")
                        result = "已按原启动方式运行，仅保留观察"
                    else:
                        r.update(stage="detached")
                        result = "已解除管理，保留当前运行版本与启动入口"
            r["outcome"] = result
        except Exception as exc:
            recovery = (
                exc.recovery
                if isinstance(exc, engine.DeployError)
                else "manual"
                if started
                else "unchanged"
            )
            message = (
                safe(exc)
                if isinstance(exc, (ValueError, RuntimeError))
                else "目标响应不完整，请检查路径、连接和服务权限"
            )
            if (
                op == "reconcile"
                or recovery == "manual"
                or isinstance(exc, trial.CleanupError)
                or (op == "trial" and r["resources"].get("trialName"))
            ):
                r.update(stage="manual", outcome="待核实，写入已冻结。不会自动重复切换")
            elif op == "trial":
                r.update(
                    stage="review",
                    trial=None,
                    trialAt=0,
                    outcome="试验未通过，未切换线上服务",
                )
            elif recovery == "restored":
                if op == "adopt":
                    r.update(stage="review", baseline=None, trial=None, trialAt=0)
                    report["canTrial"] = False
                    report["canAdopt"] = False
                    report["blockers"].append("恢复后运行身份已变化，请重新识别")
                r.update(outcome="已恢复切换前入口并通过复验")
            else:
                r["outcome"] = "未执行线上切换，请核查后重试"
            r["error"] = message
        finally:
            with self.cfg.lock:
                evidence(
                    r, op, r["outcome"] + (" · " + r["error"] if r.get("error") else "")
                )
                r.update(busy="")
                try:
                    self.write(r, True)
                finally:
                    self.cfg.busy = ""

    def router(self, sessions):
        api = APIRouter(prefix="/api", dependencies=[Depends(sessions.admin_only)])

        @api.post("/onboarding")
        def access(data: dict):
            return self.configure(data)

        @api.post("/adopt")
        def handle(request: Request, data: dict):
            return self.handle(data, sessions.actor(request))

        return api
