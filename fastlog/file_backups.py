"""Only task-owned snapshots of the same registered application are recoverable."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from . import engine
from .hosts import SSH_ERRORS
from .stages import binding

MODES = {"win", "systemd", "site"}


def owner(a, h):
    """Keep credential references private while binding a backup to its operator."""
    fields = [
        binding(a, h),
        h["os"],
        engine.target(a),
        a.get("unit", ""),
        h.get("known_hosts"),
        h.get("credentials", {}).get(a["account"]),
    ]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def source(t, a, h):
    """Resolve from the ledger only. Never connect to an SSH host for listing."""
    if not (
        t
        and a["mode"] in MODES
        and t["status"] == "success"
        and t["action"] in {"publish", "snapshot", "restore"}
        and t["app"] == a["id"]
        and t["env"] == a["env"]
        and t["mode"] == a["mode"]
        and t["hostId"] == h["id"]
        and t["address"] == f"{h['transport']}:{h['ip'].lower()}:{h['port']}"
        and t["unit"] == a["unit"]
        and t["target"] == engine.target(a)
        and not t.get("backupRemoved")
        and re.fullmatch(r"[0-9]+-[a-f0-9]{10}", t["id"])
        and re.fullmatch(r"[a-f0-9]{64}", t.get("backupSha", ""))
        and t["backup"] == t["target"] + ".backup-" + t["id"]
    ):
        return None
    if t.get("backupOwner"):
        if t["backupOwner"] != owner(a, h):
            return None
    elif not (h["os"] == "Windows" and h["transport"] == "local"):
        return None
    if h["transport"] == "ssh":
        return PurePosixPath(t["backup"]) if t.get("backupHostKey") else None
    path = Path(t["backup"])
    try:
        if path.exists() and not path.is_symlink() and path.resolve() == path:
            return path
    except (OSError, RuntimeError):
        pass
    return None


def inspect(a, h, t, *, live=False):
    path = source(t, a, h)
    if path is None:
        raise ValueError("此应用没有可用的历史备份，请核对主机、账号和位置")
    try:
        result = engine.backup_info(
            a, h, path, live=live, host_key=t.get("backupHostKey", "")
        )
    except (*SSH_ERRORS, RuntimeError) as exc:
        raise ValueError("无法读取备份，请核对文件与连接") from exc
    if result["sha"] != t["backupSha"] or result["hostKey"] != t.get(
        "backupHostKey", ""
    ):
        raise ValueError("备份内容或主机已变化，请重新核对")
    return result


def record(t, a, h, host_key):
    result = engine.backup_info(a, h, t["backup"], host_key=host_key)
    if result["hostKey"] != host_key:
        raise ValueError("备份所在主机发生变化，无法确认备份")
    t.update(
        backupOwner=owner(a, h),
        backupHostKey=host_key,
        backupSha=result["sha"],
        backupFiles=result["files"],
        backupBytes=result["bytes"],
    )


def validate(plan, a, h, tasks):
    if not plan["backup"]:
        return
    try:
        t = tasks.get(plan["backup"])
        info = inspect(a, h, t, live=True)
        if info["sha"] != plan["pkg"]["sha"] or info["liveSha"] != plan["liveSha"]:
            raise ValueError("当前文件或备份已变化，请重新预览")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
