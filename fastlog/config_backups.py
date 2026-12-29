"""Instance-local snapshots of the confirmed configuration, never business data."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from . import config, schema
from .storage import atomic, now, uid

KEY = re.compile(r"[0-9]{16,20}-[0-9a-f]{10}")
LIMIT = 2 * 1024**2
MANUAL = "手动备份"
AUTO = "恢复前自动备份"
RESOURCES = {
    "apps": "应用",
    "hosts": "服务器",
    "sources": "日志来源",
    "monitors": "监控",
}
EXPIRED = "确认已失效，请重新预览"


class Operation(schema.Model):
    action: Literal["create", "preview", "restore", "cleanup_preview", "cleanup"]
    rev: str
    id: str = ""
    plan: str = ""
    confirm: str = ""


def _folder(cfg):
    path = cfg.store.data / "config-backups"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("配置备份目录不能使用链接")
    return path


def _encode(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()


def _save(cfg, reason):
    folder = _folder(cfg)
    folder.mkdir(mode=0o700, exist_ok=True)
    key = uid()
    row = dict(id=key, stamp=now(), reason=reason, configuration=cfg.doc)
    row["sha"] = hashlib.sha256(_encode(row)).hexdigest()
    data = _encode(row)
    if len(data) > LIMIT:
        raise ValueError("配置备份过大，已停止操作")
    path = folder / (key + ".json")
    if path.exists() or path.is_symlink():
        raise ValueError("备份名称冲突，请重试")
    atomic(path, data)
    saved, doc = _read(cfg, key)
    if saved["sha"] != row["sha"] or doc != cfg.doc:
        raise ValueError("备份写入后未能核实，已停止操作")


def _read(cfg, key):
    """Verify metadata and contents together. A file name is never supplied by a client."""
    if not KEY.fullmatch(key):
        raise ValueError("请从列表选择配置备份")
    path = _folder(cfg) / (key + ".json")
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > LIMIT
            or path.resolve() != path
        ):
            raise ValueError
        fd = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
        with os.fdopen(fd, "rb") as stream:
            if not os.path.samestat(info, os.fstat(fd)):
                raise ValueError
            raw = stream.read(LIMIT + 1)
        if len(raw) != info.st_size:
            raise ValueError
        row = json.loads(raw)
        if _encode(row) != raw:
            raise ValueError
        digest = row.pop("sha")
        if (
            set(row) != {"id", "stamp", "reason", "configuration"}
            or row["id"] != key
            or row["reason"] not in (AUTO, MANUAL)
            or datetime.fromisoformat(row["stamp"]).tzinfo is None
            or hashlib.sha256(_encode(row)).hexdigest() != digest
        ):
            raise ValueError
        doc = schema.normalize(row.pop("configuration"), cfg.store)
    except (
        OSError,
        RuntimeError,
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        OverflowError,
    ):
        raise ValueError("配置备份不可用，文件缺失、内容异常或校验未通过") from None
    if doc["schema_version"] != cfg.doc["schema_version"]:
        raise ValueError("配置格式版本不同，请使用匹配的实例备份")
    counts = {k: len(doc[k]) for k in RESOURCES}
    return dict(
        **row,
        counts=counts,
        sha=digest,
        bytes=len(raw),
        valid=True,
        same=doc == cfg.doc,
    ), doc


def _inventory(cfg, held):
    settings = cfg.doc["settings"]
    keep, days = max(2, settings["keep"]), settings["backup_days"]
    cutoff = time.time() - days * 86400
    items = []
    count = 0
    folder = _folder(cfg)
    for path in sorted(folder.glob("*.json"), reverse=True):
        if not KEY.fullmatch(path.stem):
            continue
        try:
            row, _ = _read(cfg, path.stem)
        except ValueError as exc:
            row = dict(
                id=path.stem,
                stamp="",
                reason="不可用",
                counts=dict.fromkeys(RESOURCES, 0),
                bytes=0,
                sha="",
                valid=False,
                same=False,
                protected=True,
                why=str(exc),
            )
        else:
            count += 1
            why = ""
            if row["id"] in held:
                why = "恢复预览正在使用"
            elif count <= keep:
                why = f"保留最近 {keep} 份有效备份"
            elif datetime.fromisoformat(row["stamp"]).timestamp() >= cutoff:
                why = f"在 {days} 天保留期内"
            row.update(protected=bool(why), why=why or "已超过保留期，可清理")
        items.append(row)
    return dict(items=items, keep=keep, days=days)


def _describe(old, new):
    changes = []
    warnings = ["确认时会核对变更涉及的主机和应用。恢复前会自动备份当前配置。"]
    for key, title in RESOURCES.items():
        before = {x["id"]: x for x in old[key]}
        after = {x["id"]: x for x in new[key]}
        for ident in sorted(config.modified(old, new, key)):
            verb = (
                "移除"
                if ident not in after
                else "添加"
                if ident not in before
                else "修改"
            )
            item = after.get(ident) or before[ident]
            changes.append(f"{verb}{title}「{item['name']}」({ident})")
            if key == "apps" and ident in after:
                for k, label in [
                    ("publish", "发布"),
                    ("control", "独立启停"),
                    ("sudo", "提权"),
                ]:
                    if item[k] and not before.get(ident, {}).get(k):
                        warnings.append(
                            f"应用「{item['name']}」将重新获得{label}权限。"
                        )
            if key == "hosts" and item.get("docker") and ident in after:
                warnings.append(f"服务器「{item['name']}」将允许管理 Docker。")
    for key, title in [
        ("feature", "业务发布"),
        ("manual", "独立启停"),
        ("monitor", "持续监控"),
        ("viewer_download", "只读用户下载"),
    ]:
        if old[key] != new[key]:
            changes.append(("开启" if new[key] else "关闭") + title)
    if old["settings"] != new["settings"]:
        changes.append("修改系统设置")
        if config.listener(old) != config.listener(new):
            warnings.append("监听地址或端口需要重启控制台后生效。")
        if new["settings"].get("docker") and not old["settings"].get("docker"):
            warnings.append("将开启本机 Docker 管理权限。")
    if not changes:
        changes.append("调整配置顺序")
    return dict(changes=changes, warnings=warnings, diff=config.changes(old, new))


def _ensure(cfg, rev):
    cfg.ensure(rev)
    if cfg.read(cfg.store.active) != cfg.accepted:
        raise HTTPException(409, "运行快照已变更，请核对后重新启动")


def _target(cfg, key):
    if cfg.draft.exists() or cfg.draft.is_symlink():
        raise ValueError("请先保存或放弃未完成的应用草稿")
    row, new = _read(cfg, key)
    if row["same"]:
        raise ValueError("这份备份与当前配置相同，无需恢复")
    cfg.guard(new)
    return row["sha"], new


def router(cfg, sessions):
    api = APIRouter(prefix="/api", dependencies=[Depends(sessions.admin_only)])
    plans = {}
    restoring = set()

    def prune():
        rev = cfg.rev()
        for key in list(plans):
            if plans[key]["expires"] <= time.time() or plans[key]["rev"] != rev:
                plans.pop(key)

    def inventory():
        held = {p["id"] for p in plans.values() if p["action"] == "restore"}
        return _inventory(cfg, held | restoring)

    @api.get("/config-backups")
    def listing():
        with cfg.lock:
            prune()
            return inventory()

    @api.post("/config-backups")
    def operate(data: Operation, request: Request):
        actor = sessions.actor(request)
        with cfg.lock:
            sessions.admin_only(request)
            _ensure(cfg, data.rev)
            prune()
            action = data.action
            if action == "create":
                _save(cfg, MANUAL)
                return {"ok": True}

            if action in ("preview", "cleanup_preview"):
                if len(plans) >= 64:
                    raise HTTPException(429, "待确认操作过多，请稍后重试")
                if action == "preview":
                    sha, new = _target(cfg, data.id)
                    result = _describe(cfg.doc, new)
                    payload = dict(action="restore", id=data.id, sha=sha)
                else:
                    rows = inventory()["items"]
                    result = dict(items=[row for row in rows if not row["protected"]])
                    payload = dict(
                        action="cleanup", digest=hashlib.sha256(_encode(rows)).digest()
                    )
                key, expires = uid(), int(time.time()) + 600
                plans[key] = dict(
                    **payload, session=actor["session"], rev=data.rev, expires=expires
                )
                return dict(**result, plan=key, expires=expires)

            plan = plans.get(data.plan)
            if not plan or (plan["session"], plan["action"], plan["rev"]) != (
                actor["session"],
                action,
                data.rev,
            ):
                raise HTTPException(409, EXPIRED)
            phrase = "恢复配置" if action == "restore" else "清理备份"
            if data.confirm != phrase:
                raise ValueError(f"请输入「{phrase}」确认")
            plans.pop(data.plan)
            if action == "cleanup":
                rows = inventory()["items"]
                if hashlib.sha256(_encode(rows)).digest() != plan["digest"]:
                    raise HTTPException(409, "备份列表已变更，请重新预览")
                count = 0
                for row in rows:
                    if row["protected"]:
                        continue
                    sessions.admin_only(request)
                    _ensure(cfg, data.rev)
                    current, _ = _read(cfg, row["id"])
                    if time.time() >= plan["expires"] or current["sha"] != row["sha"]:
                        raise HTTPException(409, EXPIRED)
                    (_folder(cfg) / (row["id"] + ".json")).unlink()
                    count += 1
                return {"count": count}

            key = plan["id"]
            sha, new = _target(cfg, key)
            if sha != plan["sha"] or key in restoring:
                raise HTTPException(409, EXPIRED)
            restoring.add(key)
        try:
            # Host, log source and application checks can take time. Never hold
            # the configuration lock during them or trust their original inputs.
            result = cfg.inspect(new, {"action": "external_check"})
            with cfg.lock:
                sessions.admin_only(request)
                _ensure(cfg, data.rev)
                if time.time() >= plan["expires"] or _target(cfg, key) != (sha, new):
                    raise HTTPException(409, EXPIRED)
                _save(cfg, AUTO)
                sessions.admin_only(request)
                _ensure(cfg, data.rev)
                if time.time() >= plan["expires"]:
                    raise HTTPException(409, EXPIRED)
                cfg.commit(new, actor, result, data.rev, False, restore_from=key)
                return {"ok": True}
        finally:
            with cfg.lock:
                restoring.discard(key)

    return api
