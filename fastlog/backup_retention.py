"""Per-target cleanup of verified file backups, separate from package cleanup."""

import os
import stat
import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from . import engine, engine_backups, file_backups, schema
from .engine_io import Endpoint
from .hosts import SSH_ERRORS
from .storage import now, uid


class Selection(schema.Model):
    action: Literal["cleanup_preview", "cleanup"]
    rev: str
    app: schema.ID
    plan: str = ""
    confirm: str = ""


def _references(queue):
    held = {p["backup"] for p in queue.plans.values() if not p["task"]}
    if hasattr(queue, "batches"):
        held.update(queue.batches.backups())
    for task in queue.tasks.values():
        if task["status"] == "running" or (
            task["recovery"] == "manual" and not task.get("resolved")
        ):
            held.update((task["id"], task.get("sourceTask")))
    return held


def _overlap(doc, h, path):
    """An old backup directory might subsequently have become an active target."""
    hosts = {r["id"] for r in doc["hosts"] if r["ip"].lower() == h["ip"].lower()}
    for item in [*doc["apps"], *doc["sources"]]:
        if item["host"] not in hosts:
            continue
        runtime = item.get("runtime") or {}
        paths = [
            item.get("path"),
            item.get("handoff"),
            item.get("script"),
            runtime.get("directory"),
            runtime.get("scripts"),
            (item.get("delivery") or {}).get("root"),
        ]
        if item.get("mode") == "site":
            paths.append(engine.target(item))
        for name in filter(None, paths):
            other = type(path)(name)
            if path.is_relative_to(other) or other.is_relative_to(path):
                return True
    return False


def _mount_check(fs, path):
    if fs.remote:
        # util-linux distinguishes 'not a mountpoint' (32) from errors.
        if fs.command(["mountpoint", "-q", "--", path])[0] != 32:
            raise ValueError("无法确认备份与挂载目录相互独立")
    elif os.path.ismount(path):
        raise ValueError("备份含有挂载目录")


def _verify(fs, a, task, path):
    engine._host_key(fs, task.get("backupHostKey", ""))
    image = engine_backups.inspect(fs, path, site=a["mode"] == "site")
    if image.sha != task["backupSha"]:
        raise ValueError("备份内容已改变")
    _mount_check(fs, path)
    for name, item in image.entries.items():
        if stat.S_ISDIR(item.st_mode):
            _mount_check(fs, path / name)
    return image


def _inventory(queue, fs, a, h):
    doc = queue.cfg.current()
    keep = max(2, doc["settings"]["keep"])
    days = doc["settings"]["backup_days"]
    cutoff = time.time() - days * 86400
    held = _references(queue)
    valid = 0
    items, retained = [], []
    for t in reversed(queue.tasks.values()):
        if t["app"] != a["id"] or not t.get("backup") or t.get("backupRemoved"):
            continue
        path = file_backups.source(t, a, h)
        row = dict(
            id=t["id"],
            stamp=t["stamp"],
            version=t.get("priorVersion", ""),
            path=t["backup"],
            bytes=t.get("backupBytes"),
            sha=t.get("backupSha"),
        )
        why = ""
        try:
            if path is None or _overlap(doc, h, path):
                raise ValueError
            image = _verify(fs, a, t, path)
            row["bytes"] = image.size
        except (ValueError, OSError, RuntimeError):
            why = "文件、挂载点或归属无法核对，跳过"
        else:
            valid += 1
            if t["id"] in held:
                why = "预览或未完成任务正在使用"
            elif valid <= keep:
                why = f"保留最近 {keep} 份有效备份"
            elif (
                datetime.fromisoformat(t.get("end") or t["stamp"]).timestamp() >= cutoff
            ):
                why = f"在 {days} 天保留期内"
        if why:
            retained.append(dict(**row, why=why))
        else:
            items.append(row)
    return dict(items=items, retained=retained)


def _remove(fs, path, image):
    # Never recurse through an unreviewed child. Newly added files make
    # the final rmdir fail instead of being silently included in the cleanup.
    def delete(item, directory):
        info = fs.canonical(item)
        if not info or stat.S_ISDIR(info.st_mode) != directory:
            raise ValueError("备份结构已变化")
        if fs.remote:
            (fs.ftp.rmdir if directory else fs.ftp.remove)(str(item))
        elif directory:
            item.rmdir()
        else:
            item.unlink()

    for name, attr in sorted(image.entries.items(), reverse=True):
        delete(path / name, stat.S_ISDIR(attr.st_mode))
    delete(path, stat.S_ISDIR(image.root.st_mode))


def router(queue, sessions):
    api = APIRouter(prefix="/api", dependencies=[Depends(sessions.admin_only)])

    @api.post("/file-backups")
    def clean(data: Selection, request: Request):
        actor = sessions.actor(request)
        with queue.lock:
            sessions.admin_only(request)
            queue.cfg.ensure(data.rev)
            queue.prune()
            a, h = queue.load(data.app)
            if a["mode"] not in file_backups.MODES:
                raise ValueError("此应用不支持文件备份")
            apply = data.action == "cleanup"
            plans = queue.file_plans
            if apply:
                plan = plans.get(data.plan)
                if not plan or (plan["session"], plan["rev"], plan["app"]) != (
                    actor["session"],
                    data.rev,
                    data.app,
                ):
                    raise HTTPException(409, "确认已失效，请重新预览")
                if data.confirm != (a["id"] if a["env"] == "生产" else "清理备份"):
                    raise ValueError("请按提示输入确认内容")
                plans.pop(data.plan)
            elif len(plans) >= 32:
                raise HTTPException(429, "清理预览过多，请稍后重试")
            try:
                with Endpoint(a, h) as fs:
                    report = _inventory(queue, fs, a, h)
                    sessions.admin_only(request)
                    queue.cfg.ensure(data.rev)
                    if not apply:
                        key, expires = uid(), int(time.time()) + 600
                        if report["items"]:
                            plans[key] = dict(
                                session=actor["session"],
                                app=a["id"],
                                rev=data.rev,
                                report=report,
                                expires=expires,
                            )
                        return dict(**report, plan=key, expires=expires)
                    if plan["report"] != report:
                        raise HTTPException(409, "备份或保留范围已变化，请重新预览")
                    for row in report["items"]:
                        task = queue.tasks[row["id"]]
                        path = file_backups.source(task, a, h)
                        if not path:
                            raise HTTPException(409, "备份归属已变化，请重新预览")
                        image = _verify(fs, a, task, path)
                        sessions.admin_only(request)
                        queue.cfg.ensure(data.rev)
                        if time.time() >= plan["expires"]:
                            raise HTTPException(409, "清理确认已过期，请重新核对")
                        _remove(fs, path, image)
                        queue.persist(
                            dict(task, backupRemoved=now(), backupRemovedBy=actor)
                        )
                    return {"count": len(report["items"])}
            except (*SSH_ERRORS, RuntimeError) as exc:
                raise ValueError(
                    "无法完成备份核对或清理，请刷新后核实文件与连接"
                ) from exc

    return api
