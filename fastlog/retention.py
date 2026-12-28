"""Only own artifacts, work, task output, and unchanged Windows backups qualify."""

import os
import shutil
import stat
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from .packages import fingerprint


def _measure(path):
    """Do not walk into an unrelated mount, link or special file."""
    stack = [path]
    count = size = entries = 0
    while stack:
        item = stack.pop()
        entries += 1
        attr = item.lstat()
        if (
            entries > 100000
            or getattr(attr, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError
        if stat.S_ISREG(attr.st_mode) and attr.st_nlink == 1:
            count += 1
            size += attr.st_size
        elif stat.S_ISDIR(attr.st_mode) and not os.path.ismount(item):
            for child in item.iterdir():
                if len(stack) + entries >= 100000:
                    raise ValueError
                stack.append(child)
        else:
            raise ValueError
    return size, count


def cleanup(queue, apply, settings, *, inventory=None):
    """Use one retention decision for the read-only inventory, preview and cleanup."""
    if inventory is not None and apply:
        raise ValueError("资源报告不能执行清理")
    if apply and not queue.cfg.doc["feature"]:
        raise ValueError("发布已关闭，跳过发布数据清理")
    queue.prune()
    cutoff = time.time()
    protected = {p["pkg"]["id"] for p in queue.plans.values() if not p["task"]}
    backups = {p["backup"] for p in queue.plans.values() if not p["task"]}
    tasks = list(reversed(queue.tasks.values()))
    for task in tasks:
        if (
            task["status"] == "running"
            or task["recovery"] == "manual"
            and not task.get("resolved")
        ):
            protected.add(task["package"])
            backups.add(task["id"])
            backups.add(task.get("sourceTask"))
    for t in tasks:
        if t.get("candidateUntil", 0) > cutoff and not t.get("discarded"):
            protected.add(t["package"])
            backups.add(t["id"])
    limits = Counter()
    result = dict(count=0, bytes=0)

    def record(kind, app, name, reason, size, count=1):
        if size is None:
            status = "unknown"
            reason = "路径、归属或占用无法核对，跳过清理"
        elif reason:
            status = "protected"
        else:
            status = "eligible"
            reason = "已超过保留期，且无受保护引用"
            result["count"] += count
            result["bytes"] += size
        if inventory is not None:
            inventory.append(
                dict(
                    kind=kind,
                    app=app,
                    name=name,
                    status=status,
                    reason=reason,
                    bytes=size,
                )
            )

    def remove(path, kind, app, name, reason):
        if reason and inventory is None:
            return
        try:
            if path.is_symlink() or path.resolve() != path:
                record(kind, app, name, reason, None)
                return
            if not path.exists():
                return
            size, count = _measure(path)
        except (OSError, RuntimeError, ValueError):
            record(kind, app, name, reason, None)
            return
        record(kind, app, name, reason, size, count)
        if apply and not reason:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()

    records = sorted(
        queue.packages.all(),
        key=lambda r: r.get("published_at", r["stamp"]),
        reverse=True,
    )
    for row in records:
        stamp = row.get("published_at", row["stamp"])
        published = row["published"]
        days = settings["published_days" if published else "staged_days"]
        if published:
            limits[row["app"]] += 1
        reason = ""
        if row["id"] in protected:
            reason = "发布预览、候选或未完成任务正在引用"
        elif published and limits[row["app"]] <= max(2, settings["keep"]):
            reason = "保留最近的发布制品，至少保留当前和上一版"
        elif cutoff - datetime.fromisoformat(stamp).timestamp() <= days * 86400:
            reason = "制品在保留期内"
        if reason and inventory is None:
            continue
        try:
            path = queue.packages.path(row).parent
        except ValueError:
            record("package", row["app"], row["name"], reason, None)
            continue
        remove(path, "package", row["app"], row["name"], reason)

    limits.clear()
    for task in tasks:
        key, app = task["id"], task["app"]
        running = task["status"] == "running"
        age = (
            cutoff
            - datetime.fromisoformat(task.get("end") or task["stamp"]).timestamp()
        )
        held = (
            running
            or key in backups
            or task["package"]
            and task["package"] in protected
        )
        reason = "预览、候选或未完成任务正在引用" if held else ""
        if task.get("backupSha") and not running:
            limits[app] += 1
            path = Path(task["backup"])
            if task["address"].startswith("local:"):
                try:
                    valid = (
                        task["backup"] == task["target"] + ".backup-" + key
                        and path.is_file()
                        and path.resolve() == path
                        and fingerprint(path) == task["backupSha"]
                    )
                except (OSError, RuntimeError):
                    valid = False
                if valid:
                    keep = (
                        limits[app] <= settings["keep"]
                        or age <= settings["backup_days"] * 86400
                    )
                    remove(
                        path,
                        "backup",
                        app,
                        "备份 " + key,
                        reason or ("备份在保留范围内" if keep else ""),
                    )
                elif path.exists() or path.is_symlink():
                    record("backup", app, "备份 " + key, "", None)
        keep = age <= settings["work_hours"] * 3600
        label = (
            "失败残留 "
            if task["status"] in ("failed", "interrupted")
            else "临时工作目录 "
        )
        remove(
            queue.store.work / key,
            "work",
            app,
            label + key,
            reason or ("临时文件在保留期内" if keep else ""),
        )
        if task["steps"]:
            keep = age <= settings["output_days"] * 86400
            if inventory is not None or not (reason or keep):
                size = sum(len(row["message"].encode()) for row in task["steps"])
                record(
                    "output",
                    app,
                    "任务输出 " + key,
                    reason or ("输出在保留期内" if keep else ""),
                    size,
                )
                if apply and not reason and not keep:
                    queue.persist({**task, "steps": [], "outputExpired": True})
    return result
