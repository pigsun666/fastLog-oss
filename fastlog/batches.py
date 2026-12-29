"""One confirmed wave at a time, with ordinary recoverable tasks for each target."""

from __future__ import annotations

import re
import threading
import time
from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from . import engine, file_backups, monitor, packages, schema
from .hosts import SSH_ERRORS
from .storage import now, read_json, uid, write_json

STAGED = {"python", "compose"}
ACTIVE = {"running", "waiting"}
STALE = "分批计划已变化，请刷新后重新预览"
KEY = re.compile(r"[0-9]{16,20}-[0-9a-f]{10}")


class New(schema.Model):
    rev: str
    apps: list[schema.ID] = Field(min_length=2, max_length=12)
    size: int = Field(default=1, strict=True, ge=1, le=5)
    package: str = ""
    entry: str = ""
    candidates: dict[schema.ID, str] = {}


class Next(schema.Model):
    rev: str
    batch: str


class Execute(schema.Model):
    plan: str
    confirm: str = ""


class Stop(schema.Model):
    batch: str


def release_identity(a, plan):
    pkg = plan["pkg"]
    same = [pkg["version"], pkg["sha"]]
    if a["mode"] == "python":
        same.append(a["delivery"].get("project_dir", "."))
    if a["mode"] == "compose":
        same.extend(
            [
                plan["new"]["imageId"],
                a["delivery"]["repository"],
                a["delivery"]["platform"],
                a["runtime"]["service"],
            ]
        )
    return same


def location(a):
    if a["mode"] == "python":
        return a["delivery"]["root"]
    if a["mode"] == "compose":
        r = a["runtime"]
        return f"{r['directory']} · {r['project']}/{r['service']}"
    return engine.target(a)


class Batches:
    def __init__(self, queue):
        self.q = queue
        self.folder = queue.store.data / "batches"
        self.records = {}
        self.plans = {}

    def save(self, record):
        if self.folder.is_symlink() or self.folder.resolve() != self.folder:
            raise ValueError("批次目录不允许使用链接")
        write_json(self.folder / (record["id"] + ".json"), record)
        self.records[record["id"]] = record

    def recover(self):
        # Durable records never authorize another target, even within a wave.
        for path in sorted(self.folder.glob("*.json")):
            if path.is_symlink() or not KEY.fullmatch(path.stem):
                raise ValueError("分批记录文件不合法")
            r = read_json(path)
            if path.stem != r["id"]:
                raise ValueError("分批记录与编号不一致")
            self.records[r["id"]] = r
            if r["status"] == "running":
                for t in self.q.tasks.values():
                    if t.get("batchId") == r["id"]:
                        target = next(x for x in r["targets"] if x["app"] == t["app"])
                        target["task"] = t["id"]
                self.finish(
                    r, "interrupted", "控制台执行中断。请核实各目标，不会自动继续。"
                )

    def prune(self):
        self.plans = {k: p for k, p in self.plans.items() if p["expires"] > time.time()}

    def packages(self):
        self.prune()
        return {
            r["package"] for r in self.records.values() if r["status"] in ACTIVE
        } | {p["record"]["package"] for p in self.plans.values() if not p["started"]}

    def backups(self):
        return {
            x["task"]
            for r in self.records.values()
            if r["status"] in ACTIVE
            for x in r["targets"]
            if x["task"]
        }

    def latest(self, key):
        return next(
            (
                t["id"]
                for t in reversed(self.q.tasks.values())
                if t["app"] == key and t["action"] != "snapshot"
            ),
            "",
        )

    def get(self, key):
        if key not in self.records:
            raise HTTPException(404, "没有找到该分批记录")
        return self.records[key]

    def view(self, r, reviews=None, *, summary=False):
        # Neither child confirmation keys nor private target signatures leave the server.
        rows = []
        for x in r["targets"]:
            row = {k: v for k, v in x.items() if not k.startswith("_")}
            task = self.q.tasks.get(x["task"])
            row["status"] = "pending"
            if task and task.get("batchId") == r["id"] and task["app"] == x["app"]:
                row.update(
                    status=task["status"],
                    detail=task["detail"],
                    recovery=task["recovery"],
                    health=task.get("health", ""),
                    canRestore=False,
                    canRollback=False,
                )
                if not summary:
                    row["laterTask"] = self.latest(x["app"]) != task["id"]
                if not summary and task["status"] == "success" and not row["laterTask"]:
                    row["canRestore"] = self.q.view(task)["canRestore"]
                    row["canRollback"] = (
                        task["action"] == "switch" and r["rev"] == self.q.cfg.rev()
                    )
            if reviews and x["app"] in reviews:
                row.update(reviews[x["app"]])
            rows.append(row)
        return {k: v for k, v in r.items() if not k.startswith("_") and k != "rev"} | {
            "targets": rows
        }

    def check(self, r):
        """A later approval cannot reuse another wave or silently absorb a single release."""
        q = self.q
        q.cfg.ensure(r["rev"])
        ids = {x["app"] for x in r["targets"]}
        if r["wave"] > 1:
            previous = self.get(r["id"])
            if previous["status"] != "waiting" or previous["wave"] + 1 != r["wave"]:
                raise HTTPException(409, STALE)
        for other in self.records.values():
            if (
                other["id"] != r["id"]
                and other["status"] in ACTIVE
                and any(x["app"] in ids for x in other["targets"])
            ):
                raise HTTPException(
                    409, "有目标正在另一组分批更新中，请先完成或结束原计划"
                )
        for x in r["targets"]:
            if self.latest(x["app"]) != (x["task"] or x["_prior"]):
                raise HTTPException(
                    409, x["name"] + " 的发布记录已变化，请结束原计划后重新选择"
                )
            if x["task"] and q.tasks[x["task"]]["status"] != "success":
                raise HTTPException(409, "上批未全部完成，不能继续")
            a, h = q.load(x["app"])
            if r["mode"] in STAGED and not x["task"]:
                candidate = q.stages.records(a, h)[0]
                if not candidate or candidate["id"] != x["_candidate"]:
                    raise HTTPException(
                        409, x["name"] + " 的待发布版本已变化，请重新准备"
                    )

    def new(self, p):
        if len(set(p.apps)) != len(p.apps):
            raise ValueError("不能重复选择同一个应用")
        pairs = [self.q.load(key) for key in p.apps]
        first = pairs[0][0]
        mode = first["mode"]
        if mode not in STAGED | file_backups.MODES:
            raise ValueError("该类型不支持分批更新")
        if mode in STAGED:
            if p.package or p.entry or set(p.candidates) != set(p.apps):
                raise ValueError("请为每一个目标先准备好相同版本")
        elif p.candidates or not p.package or (mode != "site" and p.entry):
            raise ValueError("请选择首个目标的一个发布包")
        targets = []
        for i, (a, h) in enumerate(pairs):
            if (
                a["mode"] != mode
                or a["env"] != first["env"]
                or (mode == "site" and a["ext"] != first["ext"])
            ):
                raise ValueError("请只选择同一环境、同一种发布方式和文件格式的应用")
            targets.append(
                dict(
                    app=a["id"],
                    name=a["name"],
                    host=h["name"],
                    hostId=h["id"],
                    address=h["ip"],
                    target=location(a),
                    unit=a.get("unit", ""),
                    wave=1 if not i else 2 + (i - 1) // p.size,
                    task="",
                    probe=a["probe"],
                    _prior=self.latest(a["id"]),
                    _candidate=p.candidates.get(a["id"], ""),
                )
            )
        return dict(
            id=uid(),
            rev=p.rev,
            status="preview",
            stamp=now(),
            wave=1,
            size=p.size,
            env=first["env"],
            mode=mode,
            targets=targets,
            package=p.package,
            entry=p.entry,
            detail="",
            stopRequested=False,
        )

    def inspect(self, r, x, a, h, shared, actor):
        """Use the single-target preview engine but keep its authority private to this wave."""
        q = self.q
        plans = {}
        if r["mode"] in STAGED:
            item = q.stages.preview(
                a,
                h,
                dict(action="switch", candidate=x["_candidate"]),
                actor,
                r["rev"],
                plans=plans,
            )
        else:
            pkg, path = shared
            packages.check_name(a, pkg["name"])
            if (
                a["mode"] == "site"
                and a["rootMode"] == "fixed"
                and a["entry"] != r["entry"]
            ):
                raise ValueError("网站入口不一致，请核对发布范围")
            item = q._legacy_preview(
                dict(app=a["id"], entry=r["entry"]),
                actor,
                shared=(pkg, path),
                plans=plans,
            )
            if item["missing"]:
                raise ValueError("需要补齐保留文件，请先单独发布")
        plan = plans[item["id"]]
        identity = release_identity(a, plan)
        if r.setdefault("_identity", identity) != identity:
            raise ValueError("目标版本或实际内容不一致，请准备相同的发布包或镜像")
        if x.setdefault("_signature", plan["signature"]) != plan["signature"]:
            raise HTTPException(
                409, "目标在首批预览后发生了变化，请结束原计划后重新选择"
            )
        x["priorVersion"] = item.get("priorVersion") or q.last(a, h)
        x["first"] = item["first"]
        review = {key: item[key] for key in ("warnings", "checks", "changes")}
        return plan, review

    def preview(self, p, actor):
        q = self.q
        with q.lock:
            q.cfg.ensure(p.rev)
            if isinstance(p, Next):
                r = deepcopy(self.get(p.batch))
                if r["status"] != "waiting" or r["rev"] != p.rev:
                    raise HTTPException(409, "批次已结束或配置有变化，请核对后重新选择")
                r["wave"] += 1
            else:
                r = self.new(p)
            self.check(r)
            pairs = [q.load(x["app"]) for x in r["targets"]]
            shared = None
            if r["mode"] not in STAGED:
                shared = q.packages.select(pairs[0][0], r["package"], q.limit())
                if (
                    r["mode"] == "site"
                    and not r["entry"]
                    and len(shared[0]["entries"]) == 1
                ):
                    r["entry"] = shared[0]["entries"][0]
        plans, reviews, projects = {}, {}, set()
        for x, (a, h) in zip(r["targets"], pairs):
            if x["task"] and a["probe"] in ("http", "tcp"):
                # A previous wave may have degraded during the operator's review.
                result = monitor.preview(a, h)
                observed = q.tasks[x["task"]].get("observedVersion")
                if not result["ok"] or (observed and result["version"] != observed):
                    raise HTTPException(
                        409, x["name"] + " 未通过复查，请核实已更新的服务后再继续"
                    )
            if r["wave"] > 1 and x["wave"] != r["wave"]:
                continue
            try:
                plan, review = self.inspect(r, x, a, h, shared, actor)
                if a["mode"] == "compose":
                    project = (plan["identity"], a["runtime"]["project"])
                    if project in projects:
                        raise ValueError("同一 Compose 项目一次只允许更新一个服务")
                    projects.add(project)
            except HTTPException as exc:
                raise HTTPException(
                    exc.status_code, x["name"] + " · " + str(exc.detail)
                ) from exc
            except ValueError as exc:
                raise ValueError(x["name"] + " · " + str(exc)) from exc
            except (*SSH_ERRORS, RuntimeError) as exc:
                raise ValueError(
                    x["name"] + " · 无法核对目标，请检查服务与连接"
                ) from exc
            if x["wave"] == r["wave"]:
                plans[x["app"]] = plan
            reviews[x["app"]] = review
            if x["wave"] == 1:
                pkg = plan["pkg"]
                r.update(version=pkg["version"], sha=pkg["sha"], name=pkg["name"])
        with q.lock:
            self.check(r)
            self.prune()
            if len(self.plans) >= 32:
                raise HTTPException(429, "待确认的分批计划过多，请稍后再试")
            key = uid()
            expires = min(p["expires"] for p in plans.values())
            if expires <= time.time():
                raise HTTPException(409, "预览已过期，请重新检查")
            self.plans[key] = dict(
                record=r,
                children=plans,
                expires=expires,
                session=actor["session"],
                started=False,
            )
            return dict(
                self.view(r, reviews),
                plan=key,
                expires=expires,
                confirm=",".join(plans) if r["env"] == "生产" else "",
            )

    def execute(self, p, actor):
        q = self.q
        with q.lock:
            self.prune()
            plan = self.plans.get(p.plan)
            if not plan or plan["session"] != actor["session"]:
                raise HTTPException(409, "确认已失效，请重新预览")
            r = plan["record"]
            if plan["started"]:
                return self.view(self.get(r["id"]))
            self.check(r)
            children = plan["children"]
            if r["env"] == "生产" and p.confirm != ",".join(children):
                raise ValueError("请按顺序输入本批全部生产应用 ID，用英文逗号分隔")
            first = next(iter(children))
            info = q.authorize(children[first], dict(confirm=first))
            if time.time() >= plan["expires"]:
                raise HTTPException(409, "确认已过期，请重新预览")
            r.update(status="running", detail="正在按顺序更新", confirmed=now())
            plan["started"] = True
            self.save(r)
            try:
                work = self.begin(r, actor, info, children[first])
                q.thread = threading.Thread(
                    target=self.run,
                    args=(r, actor, children, work),
                    name="batch-" + r["id"],
                    daemon=False,
                )
                q.thread.start()
            except Exception:
                self.interrupted(r)
                raise
            return self.view(r)

    def begin(self, r, actor, info, plan):
        a, h, action = info
        row = next(x for x in r["targets"] if x["app"] == a["id"])
        task = self.q.create_task(
            a, h, actor, action, plan, batchId=r["id"], batchWave=r["wave"]
        )
        row["task"] = task["id"]
        self.save(r)
        return a, h, task, plan

    def finish(self, r, status, detail):
        r.update(status=status, detail=detail, updated=now())
        self.save(r)

    def interrupted(self, r):
        q = self.q
        t = q.tasks.get(q.cfg.busy)
        q.cfg.busy = ""
        if t and t["status"] == "running" and t.get("batchId") == r["id"]:
            q.persist(
                dict(
                    t,
                    status="interrupted",
                    recovery="manual",
                    end=now(),
                    detail="执行中断，请核实现场",
                )
            )
        self.finish(r, "interrupted", "执行中断，请核实各目标，后续目标未更新。")

    def run(self, r, actor, children, work):
        q = self.q
        remaining = iter(list(children)[1:])
        try:
            while True:
                q.run(*work)
                with q.lock:
                    # Transfer the writer slot under the lock, never between workers.
                    q.cfg.busy = ""
                    if work[2]["status"] != "success":
                        return self.finish(
                            r,
                            "failed",
                            "有目标更新失败，后续目标已停止。请核对已完成的目标。",
                        )
                    upcoming = next(remaining, None)
                    if not upcoming and all(x["task"] for x in r["targets"]):
                        return self.finish(r, "success", "全部目标均已完成更新。")
                    if r["stopRequested"]:
                        return self.finish(r, "stopped", "已结束，保留已经更新的目标。")
                    if not upcoming:
                        return self.finish(
                            r, "waiting", "本批已完成。请检查实际效果，再决定是否继续。"
                        )
                    try:
                        info = q.authorize(children[upcoming], dict(confirm=upcoming))
                    except (HTTPException, ValueError, OSError, RuntimeError):
                        return self.finish(
                            r,
                            "failed",
                            f"目标 {upcoming} 未通过复核，已停止。请检查配置、版本、确认时限和连接。",
                        )
                    work = self.begin(r, actor, info, children[upcoming])
        except Exception:
            with q.lock:
                self.interrupted(r)

    def stop(self, key, actor):
        with self.q.lock:
            r = self.get(key)
            if r["status"] == "running":
                r.update(stopRequested=True, _stoppedBy=actor["session"])
                self.finish(r, "running", "当前目标完成后停止，不再更新下一个。")
            elif r["status"] == "waiting":
                r.update(_stoppedBy=actor["session"])
                self.finish(r, "stopped", "已结束，保留已经更新的目标。")
            return self.view(r)

    def router(self, sessions):
        api = APIRouter(
            prefix="/api/batches", dependencies=[Depends(sessions.admin_only)]
        )

        @api.get("")
        def history():
            with self.q.lock:
                return {
                    "batches": [
                        self.view(r, summary=True)
                        for r in reversed(self.records.values())
                    ]
                }

        @api.get("/{key}")
        def detail(key: str):
            with self.q.lock:
                return self.view(self.get(key))

        @api.post("/preview")
        def preview(request: Request, p: New | Next):
            return self.preview(p, sessions.actor(request))

        @api.post("/execute")
        def execute(request: Request, p: Execute):
            return self.execute(p, sessions.actor(request))

        @api.post("/stop")
        def stop(request: Request, p: Stop):
            return self.stop(p.batch, sessions.actor(request))

        return api
