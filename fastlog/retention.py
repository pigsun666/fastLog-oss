"""Only own artifacts, work, task output, and unchanged Windows backups qualify."""

import shutil
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from .packages import fingerprint


def cleanup(queue, apply, settings):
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

    def remove(path):
        if not path.exists() or path.is_symlink() or path.resolve() != path:
            return
        paths = list(path.rglob("*")) if path.is_dir() else [path]
        if any(p.is_symlink() for p in paths):
            return
        result["count"] += sum(p.is_file() for p in paths)
        result["bytes"] += sum(p.stat().st_size for p in paths if p.is_file())
        if apply:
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
        if published:
            limits[row["app"]] += 1
            if limits[row["app"]] <= settings["keep"]:
                continue
        days = settings["published_days" if published else "staged_days"]
        if (
            row["id"] not in protected
            and cutoff - datetime.fromisoformat(stamp).timestamp() > days * 86400
        ):
            remove(queue.packages.path(row).parent)

    limits.clear()
    for task in tasks:
        key = task["id"]
        if task["status"] == "running":
            continue
        age = (
            cutoff - datetime.fromisoformat(task.get("end", task["stamp"])).timestamp()
        )
        if task.get("backupSha"):
            limits[task["app"]] += 1
            path = Path(task["backup"])
            if (
                limits[task["app"]] > settings["keep"]
                and key not in backups
                and task["backup"] == task["target"] + ".backup-" + key
                and task["address"].startswith("local:")
                and age > settings["backup_days"] * 86400
                and path.exists()
                and path.resolve() == path
                and fingerprint(path) == task["backupSha"]
            ):
                remove(path)
        if key in backups or task["package"] and task["package"] in protected:
            continue
        if age > settings["work_hours"] * 3600:
            remove(queue.store.work / key)
        if age > settings["output_days"] * 86400 and task["steps"]:
            result["count"] += 1
            result["bytes"] += sum(
                len(row["message"].encode()) for row in task["steps"]
            )
            if apply:
                queue.persist({**task, "steps": [], "outputExpired": True})
    return result
