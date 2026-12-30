"""Offline, same-platform upgrades. Only publish a newly verified directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from . import __version__, adoption_schema, config, config_backups, schema
from .alerts import Ledger
from .batches import KEY as BATCH_KEY
from .storage import (
    BACKUP_MARK,
    MARK,
    ROOT,
    Storage,
    atomic,
    home_dir,
    is_link,
    now,
    platform,
    read_json,
    write_json,
)

FORMAT = "fastlog-oss-backup/1"
BLOCK = 1024 * 1024
LABELS = {"win": "Windows", "linux": "Linux", "mac": "macOS", "docker": "Docker"}
SERVICE = {
    "win": "WinSW",
    "linux": "systemd 或前台",
    "mac": "前台",
    "docker": "Docker Compose",
}


def environment():
    runtime = platform()
    return dict(
        version=__version__,
        platform=runtime,
        system=LABELS[runtime],
        python=".".join(map(str, sys.version_info[:3])),
        testedPython=sys.version_info[:2] in ((3, 11), (3, 12)),
        service=SERVICE[runtime],
    )


def _absolute(path):
    path = Path(path).expanduser()
    if not path.is_absolute() or ".." in path.parts or is_link(path):
        raise ValueError("请使用不含链接或上级跳转的绝对路径")
    return path.resolve()


def _separate(*paths):
    for index, path in enumerate(paths):
        for other in paths[:index]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError("原实例、备份与新目录必须相互独立，不能重叠或嵌套")


def _destination(path):
    target = _absolute(path)
    _separate(target, ROOT)
    if target.exists():
        raise ValueError("目标已存在，请指定一个尚不存在的新目录，不会覆盖原文件")
    if not target.parent.is_dir():
        raise ValueError("目标的上级目录不存在，请先创建上级目录")
    if any(
        (parent / marker).exists()
        for parent in target.parents
        for marker in (MARK, BACKUP_MARK)
    ):
        raise ValueError("不能将目标放在其他实例或备份内部")
    return target


def _source(home):
    root = _absolute(home) if home is not None else home_dir()
    if any((parent / BACKUP_MARK).exists() for parent in root.parents):
        raise ValueError("这是备份，请使用 verify 或 restore")
    return Storage(root, create=False)


@contextmanager
def _staging(destination):
    # Rename on the destination volume, never stage under a live instance.
    working = Path(tempfile.mkdtemp(prefix=".fastlog-prepare-", dir=destination.parent))
    try:
        yield working
        _destination(destination)
        working.rename(destination)
    finally:
        if working.exists():
            shutil.rmtree(working)


def _entries(root, *, offline=False):
    """Walk real names only. Manifest strings are never used to open a path."""
    device = root.stat().st_dev
    todo = [root]
    while todo:
        for path in sorted(todo.pop().iterdir()):
            info = path.lstat()
            if is_link(path) or info.st_dev != device:
                raise ValueError("实例中有链接、重解析点或其他挂载卷，请先单独核对")
            relative = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                todo.append(path)
            elif not stat.S_ISREG(info.st_mode):
                raise ValueError("实例中存在特殊文件，请停止写入并核对目录")
            elif offline and relative == ".running":
                continue
            yield path, relative, info


def _stream(path, info, target=None):
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as src:
        if not os.path.samestat(info, os.fstat(src.fileno())):
            raise ValueError("文件已被替换，请停止写入后重试")
        while block := src.read(BLOCK):
            digest.update(block)
            if target:
                target.write(block)
        after = os.fstat(src.fileno())
        if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
            raise ValueError("复制期间文件发生变化，请停止写入后重试")
    return digest.hexdigest()


def _inventory(root, *, offline=False, copy_to=None):
    result = {}
    for path, name, info in _entries(root, offline=offline):
        dest = copy_to / name if copy_to else None
        if stat.S_ISDIR(info.st_mode):
            result[name] = {"kind": "directory"}
            if dest:
                dest.mkdir(mode=0o700)
            continue
        if dest:
            # Materialize even old pre-v2/pre-v3 hard links independently.
            with dest.open("xb") as out:
                digest = _stream(path, info, out)
                out.flush()
                os.fsync(out.fileno())
            if os.name != "nt":
                dest.chmod(0o600 | (info.st_mode & 0o100))
            os.utime(dest, ns=(info.st_atime_ns, info.st_mtime_ns))
        else:
            digest = _stream(path, info)
        result[name] = dict(kind="file", size=info.st_size, sha256=digest)
    return result


def _counts(entries):
    return dict(
        files=sum(e["kind"] == "file" for e in entries.values()),
        bytes=sum(e.get("size", 0) for e in entries.values()),
    )


def _space(target, size):
    if shutil.disk_usage(target.parent).free < size:
        raise ValueError("目标磁盘空间不足，请释放空间或换一个目录")


def _json(path):
    try:
        row = read_json(path)
        if isinstance(row, dict):
            return row
    except (ValueError, RecursionError):
        pass
    raise ValueError("实例记录无法读取，请核对完整性或使用其他备份")


def _validate_records(store, entries):
    data = store.data
    tasks = 0
    for path in (store.config.parent / "history").glob("*.json"):
        _json(path)
    for folder in ("tasks", "batches", "adoptions"):
        for path in (data / folder).glob("*.json"):
            row = _json(path)
            if path.stem != row.get("id"):
                raise ValueError("记录与文件名不一致，请核实任务或接入记录")
            if folder == "batches" and not BATCH_KEY.fullmatch(path.stem):
                raise ValueError("分批记录文件不合法，请先核实")
            if folder == "adoptions":
                if (
                    not isinstance(row.get("spec"), dict)
                    or row["spec"].get("id") != path.stem
                    or not row.get("revision")
                    or "busy" not in row
                ):
                    raise ValueError("已有项目接入记录不完整")
                if row["busy"] or row.get("stage") == "manual":
                    raise ValueError("有接入操作未结束或待核实，请先处理")
            elif (
                not row.get("status")
                or row["status"] in ("running", "queued", "waiting", "pending")
                or (row.get("recovery") == "manual" and not row.get("resolved"))
            ):
                raise ValueError(
                    "有未结束或待核实的任务，请先完成或停止分批更新并核实现场"
                )
            elif folder == "tasks":
                tasks += 1
    for meta in store.packages.glob("*/meta.json"):
        row = _json(meta)
        name = row.get("stored")
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or row.get("id") != meta.parent.name
        ):
            raise ValueError("发布包索引有误，请先核对制品")
        entry = entries.get((meta.parent / name).relative_to(store.home).as_posix(), {})
        if (
            not entry.get("sha256")
            or entry["sha256"] != row.get("sha")
            or entry["size"] != row.get("size")
        ):
            raise ValueError("发布包内容与原记录不一致，请先核实")
    if store.auth.exists():
        saved = _json(store.auth)
        for key, size in (("salt", 48), ("digest", 64)):
            if not isinstance(saved.get(key), str) or not re.fullmatch(
                "[0-9a-fA-F]{%d}" % size, saved[key]
            ):
                raise ValueError("本机登录记录不完整，请先核实")
    access = store.config.parent / "onboarding.json"
    if access.exists():
        adoption_schema.parse(adoption_schema.Access, _json(access))
    alert_path = data / "alerts.json"
    if alert_path.exists():
        try:
            book = Ledger.model_validate(_json(alert_path))
        except ValueError:
            raise ValueError("告警记录无法读取，请先核对") from None
        if any(d.status in ("queued", "sending") for d in book.deliveries):
            raise ValueError("仍有通知正在处理，请在原控制台核实后再继续")
    return tasks


def _inspect(store, entries):
    if not store.active.is_file() or not store.config.is_file():
        raise ValueError("实例配置不完整，需要 config.yaml 和 .active.yaml")
    cfg = config.Config(store)
    if cfg.pending():
        raise ValueError("配置文件有尚未生效的修改，请先在原控制台确认或撤销")
    if cfg.draft.exists() and not _json(cfg.draft).get("id"):
        raise ValueError("应用草稿缺少编号，请在原控制台确认或删除草稿")
    for _ in _historical_configs(store):
        pass
    tasks = _validate_records(store, entries)
    return dict(
        schema=cfg.doc["schema_version"],
        apps=len(cfg.doc["apps"]),
        monitors=len(cfg.doc["monitors"]),
        sources=len(cfg.doc["sources"]),
        tasks=tasks,
        **_counts(entries),
    )


def doctor(home=None):
    store = _source(home)
    with store.exclusive():
        info = _inspect(store, _inventory(store.home, offline=True))
        return dict(
            **environment(),
            **info,
            home=str(store.home),
            free=shutil.disk_usage(store.home).free,
            insideProgram=store.home.is_relative_to(ROOT),
        )


def _checksum(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _verify(folder):
    if not folder.is_dir() or {x.name for x in folder.iterdir()} != {
        BACKUP_MARK,
        "manifest.json",
        "instance",
    }:
        raise ValueError("备份目录不完整或有额外内容")
    marker, index, source = (
        folder / BACKUP_MARK,
        folder / "manifest.json",
        folder / "instance",
    )
    if (
        any(is_link(p) for p in (marker, index, source))
        or not source.is_dir()
        or not index.is_file()
        or not marker.is_file()
        or marker.read_bytes() != FORMAT.encode()
    ):
        raise ValueError("完整实例备份标识无效")
    manifest = _json(index)
    digest = manifest.pop("checksum", None)
    if manifest.get("format") != FORMAT or _checksum(manifest) != digest:
        raise ValueError("备份清单校验失败，不会恢复")
    if manifest.get("platform") != platform():
        raise ValueError("备份来自不同平台，请在原运行平台上恢复并核对业务路径")
    if (
        not isinstance(manifest.get("origin"), str)
        or not Path(manifest["origin"]).is_absolute()
    ):
        raise ValueError("备份缺少原实例位置")
    actual = _inventory(source)
    if actual != manifest.get("entries"):
        raise ValueError("备份内容校验失败，文件缺失、多出或内容已改变")
    info = _inspect(Storage(source, create=False), actual)
    if info != manifest.get("summary"):
        raise ValueError("备份统计与实际记录不一致")
    return manifest


def _report(manifest, folder):
    return dict(
        **environment(),
        **manifest["summary"],
        backup=str(folder),
        created=manifest["created"],
        createdBy=manifest["version"],
    )


def verify(folder):
    root = _absolute(folder)
    return _report(_verify(root), root)


def _snapshot(store, destination):
    entries = _inventory(store.home, offline=True)
    summary = _inspect(store, entries)
    _check_target(store, destination)
    _space(destination, summary["bytes"])
    with _staging(destination) as work:
        copy = work / "instance"
        copy.mkdir(mode=0o700)
        atomic(work / BACKUP_MARK, FORMAT.encode())
        if _inventory(store.home, offline=True, copy_to=copy) != entries:
            raise ValueError("备份期间原实例发生变化，请停止写入后重试")
        manifest = dict(
            format=FORMAT,
            created=now(),
            version=__version__,
            platform=platform(),
            origin=str(store.home),
            entries=entries,
            summary=summary,
        )
        write_json(
            work / "manifest.json", {**manifest, "checksum": _checksum(manifest)}
        )
        checked = _verify(work)
    return checked


def snapshot(home, destination):
    store, folder = _source(home), _destination(destination)
    _separate(store.home, folder)
    with store.exclusive():
        return _report(_snapshot(store, folder), folder)


def _historical_configs(store):
    # Older configuration backups may still use an earlier schema.
    for path in (store.data / "config-backups").glob("*.json"):
        if not config_backups.KEY.fullmatch(path.stem):
            continue
        row = _json(path)
        digest = row.pop("sha", None)
        if (
            row.get("id") != path.stem
            or not isinstance(row.get("configuration"), dict)
            or digest != hashlib.sha256(config_backups._encode(row)).hexdigest()
        ):
            raise ValueError("历史配置备份校验未通过，不会改写或恢复")
        yield path, row


def _rebase_samples(store, original, destination):
    """Only the built-in sample belongs to this instance. Keep business paths intact."""

    def move(doc):
        changed = False
        for source in doc.get("sources", []):
            if source.get("host") == schema.local()["id"] and source.get("path") == str(
                original / "sample-logs"
            ):
                source["path"] = str(destination / "sample-logs")
                changed = True
        return changed

    if original == destination:
        return
    doc = config.load(store.active.read_bytes())
    if move(doc):
        body = config.dump(doc)
        atomic(store.active, body)
        atomic(store.config, body)
    for path, row in _historical_configs(store):
        if move(row["configuration"]):
            row["sha"] = hashlib.sha256(config_backups._encode(row)).hexdigest()
            atomic(path, config_backups._encode(row))


def _check_target(store, destination):
    # Validate separation from local logs and application directories before copying.
    schema.normalize(
        config.load(config.Config.read(store.active)), SimpleNamespace(home=destination)
    )


def _restore(folder, destination, manifest):
    original = Path(manifest["origin"])
    if destination != original:
        _separate(original, destination)
    _check_target(Storage(folder / "instance", create=False), destination)
    _space(destination, manifest["summary"]["bytes"])
    with _staging(destination) as work:
        entries = _inventory(folder / "instance", copy_to=work)
        if entries != manifest["entries"] or _inventory(work) != entries:
            raise ValueError("恢复时备份有变化或复制校验失败")
        store = Storage(work, create=False)
        _rebase_samples(store, original, destination)
        _check_target(store, destination)
        _inspect(store, entries)
    return dict(**_report(manifest, folder), home=str(destination))


def restore(folder, destination):
    root, target = _absolute(folder), _destination(destination)
    _separate(root, target)
    return _restore(root, target, _verify(root))


def upgrade(home, backup, destination):
    store, folder, target = (
        _source(home),
        _destination(backup),
        _destination(destination),
    )
    _separate(store.home, folder, target)
    with store.exclusive():
        manifest = _snapshot(store, folder)
        try:
            return _restore(folder, target, manifest)
        except (ValueError, OSError, RuntimeError) as exc:
            raise ValueError(
                "已保留完整备份。新目录准备失败，请检查目标位置、权限和空间，再使用 restore 恢复。"
            ) from exc
