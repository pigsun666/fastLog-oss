"""Release engine shared by local and SSH targets.

The queue owns authorization, short-lived plans and the mutation lock. This
module checks the filesystem before every switch and reports what was recovered.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
from pathlib import Path, PureWindowsPath

from . import engine_backups as backups
from .engine_archive import (
    MAX_SUPPLIED,
    inspect_archive,
    keep_rules,
    relative,
    site_files,
)
from .engine_io import BLOCK, Endpoint, digest
from .engine_services import (
    control,
    native_action,
    script_path,
    service_state,
    state,
    update_script,
)
from .hosts import SSH_ERRORS

__all__ = [
    "DeployError",
    "backup_info",
    "check",
    "control",
    "deploy",
    "inspect_archive",
    "restore",
    "service_state",
    "site_changes",
    "snapshot",
    "target",
]


class DeployError(RuntimeError):
    def __init__(self, message, recovery="unchanged", backup=""):
        super().__init__(str(message))
        self.recovery = recovery
        self.backup = str(backup)


def target(a):
    if a["mode"] == "compose":
        r = a["runtime"]
        return "compose:" + r["project"] + "/" + r["service"]
    if a["mode"] == "docker":
        return "docker:" + a["runtime"]["container"]
    if a["mode"] != "site" or not a.get("first"):
        return a.get("path", "")
    parent, leaf = a.get("parent", ""), a.get("leaf", "")
    if not parent or relative(leaf) != leaf or "/" in leaf:
        raise ValueError("请指定已存在的父目录和合法的单级目录名称")
    return (
        parent.rstrip("/\\") + ("\\" if PureWindowsPath(parent).drive else "/") + leaf
    )


def _path(a, fs):
    value = target(a)
    path = fs.Path(value)
    if not value or not path.is_absolute() or path.parent == path.parent.parent:
        raise ValueError("目标须为独立的应用子目录或文件")
    if not fs.remote:
        install = Path(__file__).resolve().parents[1]
        if path.is_relative_to(install) or install.is_relative_to(path):
            raise ValueError("不能部署到 FastLog 程序目录及其上级目录")
    if a["mode"] != "site" and path.suffix.lower() != ".jar":
        raise ValueError("在线文件必须为 JAR")
    if relative(path.name) != path.name:
        raise ValueError("无效的目标名称")
    return path


def _identity(attr):
    if attr is None:
        return None
    return (
        attr.st_mode,
        attr.st_size,
        getattr(attr, "st_mtime_ns", attr.st_mtime),
        getattr(attr, "st_dev", None),
        getattr(attr, "st_ino", None),
        getattr(attr, "st_uid", None),
        getattr(attr, "st_gid", None),
    )


def _manifest(data):
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _existing_site(fs, path):
    current = fs.info(path)
    if current is None or not stat.S_ISDIR(current.st_mode):
        raise ValueError("已有站点目录不存在")
    index = fs.info(path / "index.html")
    if not index or not stat.S_ISREG(index.st_mode):
        raise ValueError("原站点缺少 index.html，请核对目标或选择首次建站")
    return dict(fs.files(path))


def _site_info(a, fs, path, *, restoring=False):
    fs.writable_parent(path)
    first = fs.info(path) is None
    if first and not a.get("first") and not restoring:
        raise ValueError("站点目录不存在，请选择首次建站")
    existing = {} if first else _existing_site(fs, path)
    missing, preserved = [], []
    if restoring:
        return first, existing, missing, preserved
    for rel, directory, required in keep_rules(a):
        attr = existing.get(rel)
        if attr:
            if stat.S_ISDIR(attr.st_mode) != directory:
                raise ValueError("保留项类型与目标不符 " + rel)
            preserved.append(rel)
        elif required:
            if not first or directory:
                raise ValueError("缺少必需保留项 " + rel)
            missing.append(rel)
    return first, existing, missing, preserved


def site_changes(a, h, package, entry):
    """Return bounded evidence for the user's chosen site entry."""
    new = site_files(a, package, entry)
    with Endpoint(a, h) as fs:
        _, existing, missing, keep = _site_info(a, fs, _path(a, fs))
    old = {name for name, attr in existing.items() if stat.S_ISREG(attr.st_mode)}
    kept_files = {
        key for key in old if any(key == p or key.startswith(p + "/") for p in keep)
    }
    new = {
        key for key in new if not any(key == p or key.startswith(p + "/") for p in keep)
    }
    new.update(missing)
    return _changes(old, new, kept_files)


def _changes(old, new, kept_files):
    groups = {
        "added": new - old,
        "replaced": old & new,
        "removed": old - new - kept_files,
        "preserved": kept_files,
    }
    return {
        **{k: len(v) for k, v in groups.items()},
        "samples": {k: sorted(v)[:10] for k, v in groups.items()},
    }


def _handoff(a, fs, live):
    dest = _path({**a, "path": a.get("handoff", "")}, fs)
    if live == dest:
        raise ValueError("交接文件必须是独立的 JAR 文件")
    fs.writable_parent(dest)
    attr = fs.info(dest)
    if attr:
        if not stat.S_ISREG(attr.st_mode):
            raise ValueError("交接位置必须是普通 JAR 文件")
        same = (
            fs.command(["test", live, "-ef", dest])[0]
            if fs.remote
            else (0 if live.samefile(dest) else 1)
        )
        if same != 1:
            raise ValueError("无法确认交接位置与在线文件相互独立")
    return dest


def _host_key(fs, expected=None):
    key = ""
    if fs.remote:
        transport = fs.client.get_transport()
        if not transport or not transport.is_active():
            raise ConnectionError("SSH 连接已断开")
        key = hashlib.sha256(transport.get_remote_server_key().asbytes()).hexdigest()
    if expected is not None and key != expected:
        raise ValueError("SSH 服务器身份已变化，请重新核对主机")
    return key


def _check(a, fs, *, restoring=False):
    mode = a["mode"]
    if mode not in ("win", "systemd", "site", "shell"):
        raise ValueError("应用没有可用的发布策略")
    path = _path(a, fs)
    warnings = []
    checks = ["已连接目标主机" if fs.remote else "本机目标"]
    snapshot = {"path": str(path), "mode": mode, "host": fs.host.get("id")}
    if fs.remote:
        snapshot["host_key"] = _host_key(fs)
    missing = []
    first = False
    status = "unknown"
    if mode == "site":
        first, existing, missing, preserved = _site_info(
            a, fs, path, restoring=restoring
        )
        snapshot["tree"] = {k: _identity(v) for k, v in existing.items()}
        snapshot["dir"] = _identity(fs.info(path))
        if not first:
            snapshot["index"] = fs.sha(path / "index.html")
            snapshot["kept"] = {
                rel: fs.sha(path / rel)
                for rel in preserved
                if stat.S_ISREG(existing[rel].st_mode)
            }
        if restoring:
            checks.append("将从备份重建原站点目录" if first else "站点入口已确认")
            if first:
                warnings.append(
                    "当前站点目录不存在，无原文件可另存。将只重建原位置，失败时尝试隔离新目录。"
                )
        else:
            checks.append("首次建站，仅创建末级目录" if first else "站点入口已确认")
            checks.append(f"保留项检查完成，沿用 {len(preserved)} 项")
            if first:
                warnings.append("首次建站无旧版，失败时尝试隔离新目录")
        if missing:
            warnings.append("首次发布需要补齐必需文件")
    else:
        attr = fs.canonical(path)
        if not attr or not stat.S_ISREG(attr.st_mode):
            raise ValueError("在线 JAR 不存在或不是普通文件")
        snapshot["old"] = _identity(attr)
        snapshot["sha"] = fs.sha(path)
        checks.append("已读取现有 JAR 并核对摘要")
        if mode == "shell":
            dest = _handoff(a, fs, path)
            script = script_path(a, fs, "update")
            snapshot["handoff"] = [str(dest), _identity(fs.info(dest))]
            snapshot["script"] = [str(script), fs.sha(script)]
            if a.get("scripts"):
                for action in ("start", "stop", "restart", "status"):
                    if a.get(action + "Script"):
                        script_path(a, fs, action)
            checks.append("更新脚本路径可用，收包与在线文件已隔离")
            warnings.append("脚本负责备份、替换、启停和恢复，预检不会执行脚本")
        else:
            fs.writable_parent(path)
            status = state(a, fs)
            snapshot["unit"] = a["unit"]
            if status != "running":
                warnings.append("仅可对运行中的服务发版，请先核对状态")
            checks.append("已查询服务状态")
            warnings.append("预检不执行启停，实际服务控制权限仍需确认")
    # Staging changes the parent directory's size/mtime, never its identity.
    parent = _identity(fs.info(path.parent))
    snapshot["parent"] = (parent[0], *parent[3:])
    snapshot["state"] = status
    checks.append("目标父目录权限检查通过，实际写入将在暂存时验证")
    return {
        "state": status,
        "fingerprint": _manifest(snapshot),
        "hostKey": snapshot.get("host_key", ""),
        "checks": checks,
        "warnings": warnings,
        "missing": missing,
        "first_actual": first,
    }


def check(a, h, *, restoring=False):
    """Read-only check. A script-based application never runs code here."""
    try:
        if a.get("mode") == "none":
            return {
                "state": "unknown",
                "fingerprint": "",
                "hostKey": "",
                "checks": ["无发布策略"],
                "warnings": [],
                "missing": [],
                "first_actual": False,
            }
        with Endpoint(a, h) as fs:
            return _check(a, fs, restoring=restoring)
    except SSH_ERRORS as exc:
        raise ValueError(f"无法检查目标路径、服务或 SSH 连接：{exc}") from exc


def backup_info(a, h, backup, *, live=False, host_key=None):
    """Check one ledger-supplied sibling, without changing either tree."""
    try:
        with Endpoint(a, h) as fs:
            backups.supported(a, fs)
            key = _host_key(fs, host_key)
            target_path = _path(a, fs)
            source = backups.source_path(fs, target_path, backup)
            site = a["mode"] == "site"
            image = backups.inspect(fs, source, site=site)
            changes = None
            live_sha = ""
            if live:
                current = None
                if not site or fs.info(target_path) is not None:
                    current = backups.inspect(fs, target_path, site=site)
                    live_sha = current.sha
                if site:
                    existing = current.entries if current else {}
                    old = {k for k, v in existing.items() if stat.S_ISREG(v.st_mode)}
                    new = {
                        k for k, v in image.entries.items() if stat.S_ISREG(v.st_mode)
                    }
                    changes = _changes(old, new, set())
            return dict(
                sha=image.sha,
                bytes=image.size,
                files=image.count,
                changes=changes,
                liveSha=live_sha,
                hostKey=key,
            )
    except SSH_ERRORS as exc:
        raise ValueError("无法核对备份，请检查备份位置、连接与读取权限") from exc


def snapshot(a, h, rid, note, *, signature, host_key=None):
    """Make an independent, verified copy without stopping or moving the live app."""
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", rid):
            raise ValueError("无效任务编号")
        with Endpoint(a, h) as fs:
            backups.supported(a, fs)
            _host_key(fs, host_key)
            live = _path(a, fs)
            before = _check(a, fs)
            if before["first_actual"]:
                raise ValueError("尚未建站，没有可备份的内容")
            if before["fingerprint"] != signature:
                raise ValueError("在线内容或服务状态已变化，请重新预览")
            backup = live.with_name(live.name + ".backup-" + rid)
            staged = live.with_name(live.name + ".stage-" + rid)
            if fs.info(backup) or fs.info(staged):
                raise ValueError("备份或暂存路径已存在")
            site = a["mode"] == "site"
            image = backups.inspect(fs, live, site=site)
            fs.capacity(live, image.size)
            note(f"正在复制并核对 {image.count} 个文件，不会停止服务")
            backups.copy(fs, live, staged, image)
            if (
                _check(a, fs)["fingerprint"] != signature
                or backups.inspect(fs, live, site=site).sha != image.sha
            ):
                raise ValueError("备份期间在线内容已变化，请重新预览")
            fs.move(staged, backup)
            return str(backup)
    except Exception as exc:
        raise DeployError(f"备份未确认，请核对目标旁的文件：{exc}") from exc


def _stage_site(a, fs, live, work, package, entry, files):
    candidate = work / "candidate"
    _, existing, missing, preserved = _site_info(a, fs, live)
    metadata = {}
    if set(files) != set(missing) or sum(map(len, files.values())) > MAX_SUPPLIED:
        raise ValueError("请仅补传缺失的必需文件，合计不超过 2 MiB")
    site_files(a, package, entry, candidate)
    for name in [*preserved, *missing]:
        output = candidate / name
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.is_dir():
            shutil.rmtree(output)
        elif output.exists():
            output.unlink()
        if name in missing:
            output.write_bytes(files[name])
            continue
        for rel, attr in sorted(existing.items()):
            if rel == name or rel.startswith(name + "/"):
                metadata[rel] = attr
                dest = candidate / rel
                if stat.S_ISDIR(attr.st_mode):
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    with fs.read(live / rel) as source, dest.open("xb") as f:
                        shutil.copyfileobj(source, f, BLOCK)
                    if dest.stat().st_size != attr.st_size:
                        raise ValueError("保留文件发生变化，请重新预览")
    if not (candidate / "index.html").is_file():
        raise ValueError("准备好的站点缺少 index.html")
    return candidate, metadata


def _publish_site(
    a, fs, live, package, work, rid, entry, files, note, verify, restore, live_sha
):
    before = _check(a, fs, restoring=bool(restore))
    first = before["first_actual"]
    staging = live.with_name(live.name + ".stage-" + rid)
    backup = live.with_name(live.name + ".backup-" + rid)
    failed = live.with_name(live.name + ".failed-" + rid)
    note("正在组装候选站点目录")
    if restore:
        fs.capacity(live, restore.size)
        note(f"暂存候选目录 {staging}")
        backups.copy(fs, package, staging, restore)
    else:
        candidate, preserved = _stage_site(a, fs, live, work, package, entry, files)
        paths = sorted(candidate.rglob("*"))
        fs.capacity(live, sum(f.stat().st_size for f in paths if f.is_file()))
        original_dir = fs.info(live)
        fs.mkdir(staging, 0o755 if first else 0o700)
        note(f"暂存候选目录 {staging}")
        critical = {"index.html"}
        critical.update(rel for rel, directory, _ in keep_rules(a) if not directory)
        for item in paths:
            rel = item.relative_to(candidate).as_posix()
            dest = staging / rel
            if item.is_dir():
                fs.mkdir(dest)
            else:
                fs.upload(item, dest, verify=rel in critical)
        # Restore child permissions before making a restrictive parent visible.
        for rel in sorted(preserved, reverse=True):
            fs.permissions(staging / rel, preserved[rel])
        if original_dir is not None:
            fs.permissions(staging, original_dir)
    if _check(a, fs, restoring=bool(restore))["fingerprint"] != before["fingerprint"]:
        raise ValueError("站点内容已变化，请重新预览")
    if restore and live_sha is not None:
        current = "" if first else backups.inspect(fs, live, site=True).sha
        if current != live_sha:
            raise ValueError("在线站点内容已变化，请重新预览")
    if fs.info(backup) or fs.info(failed):
        raise ValueError("备份或隔离目录已存在")
    moved = switched = returned = False
    try:
        if not first:
            note(f"保留旧站点 {backup}")
            fs.move(live, backup)
            moved = True
        note(f"切换站点 {live}")
        fs.move(staging, live)
        switched = True
        if restore:
            if backups.inspect(fs, live, site=True).sha != restore.sha:
                raise RuntimeError("恢复后的站点与历史备份不一致")
        else:
            with (candidate / "index.html").open("rb") as handle:
                if digest(handle) != fs.sha(live / "index.html"):
                    raise RuntimeError("首页摘要不一致")
        verify()
        return "" if first else str(backup)
    except Exception as exc:
        try:
            if switched:
                note(f"隔离本次站点 {failed}")
                fs.move(live, failed)
            if moved:
                note("切回原站点，并再次验证")
                fs.move(backup, live)
                returned = True
                if (
                    _check(a, fs, restoring=bool(restore))["fingerprint"]
                    != before["fingerprint"]
                ):
                    raise RuntimeError("原目录核对不一致")
                verify()
        except Exception as err:  # noqa: BLE001 - verification callbacks may fail arbitrarily
            if first:
                raise DeployError(
                    f"{exc}；首次发布失败，隔离未确认，新站点仍可能在线：{err}",
                    "manual",
                ) from exc
            raise DeployError(
                f"{exc}；站点恢复未确认：{err}",
                "manual",
                backup if moved and not returned else "",
            ) from exc
        if first and switched:
            raise DeployError(f"{exc}；新目录已隔离，无旧版可恢复", "isolated") from exc
        if moved:
            raise DeployError(f"{exc}；已恢复旧站点并复查", "restored") from exc
        # A transport loss can hide a successful rename. Do not infer no change.
        raise DeployError(
            f"站点切换未确认：{exc}", "manual", backup if not first else ""
        ) from exc


def _publish_shell(a, fs, live, package, rid, note, verify):
    before = _check(a, fs)
    dest = _handoff(a, fs, live)
    staged = dest.with_name(dest.name + ".stage-" + rid)
    fs.capacity(dest, package.stat().st_size)
    note(f"暂存并校验交接文件 {staged}")
    fs.upload(package, staged)
    if original := fs.info(dest):
        fs.permissions(staged, original)
    if _check(a, fs)["fingerprint"] != before["fingerprint"]:
        raise ValueError("脚本或交接目标已变化，请重新预览")
    note(f"仅交接 {dest}，在线文件由已登记的更新脚本处理")
    try:
        fs.move(staged, dest, replace=True)
        note("调用已有更新脚本")
        update_script(a, fs, note)
        verify()
    except Exception as exc:
        raise DeployError(f"{exc}；脚本结果需人工核实，请勿重复执行", "manual") from exc
    return ""


def _publish_jar(a, fs, live, package, rid, note, verify, restore, live_sha):
    before = _check(a, fs)
    if before["state"] != "running":
        raise ValueError("服务未运行，请核实原状态后重新预览")
    original = fs.info(live)
    backup = live.with_name(live.name + ".backup-" + rid)
    temp = live.with_name(live.name + ".stage-" + rid)
    old_hash = fs.sha(live)
    if restore and live_sha is not None and live_sha != old_hash:
        raise ValueError("在线 JAR 内容已变化，请重新预览")
    size = restore.size if restore else package.stat().st_size
    fs.capacity(live, size + original.st_size)
    note(f"暂存并校验新 JAR {temp}")
    if restore:
        # Service file ownership is taken from the currently installed JAR.
        backups.file_copy(fs, package, temp, original, size=restore.size)
        intended = restore.sha
        if fs.sha(temp) != intended:
            raise ValueError("暂存文件与备份摘要不一致")
    else:
        intended = fs.upload(package, temp)
        fs.permissions(temp, original)
    note(f"备份现有文件 {backup}")
    with fs.read(live) as src, fs.create(backup) as out:
        shutil.copyfileobj(src, out, BLOCK)
    fs.permissions(backup, original)
    if (
        fs.sha(backup) != old_hash
        or (restore and fs.sha(temp) != intended)
        or _check(a, fs)["fingerprint"] != before["fingerprint"]
    ):
        raise DeployError("旧包未通过复核，请重新预览", backup=backup)
    replaced = False
    try:
        note("停止已登记的服务 " + a["unit"])
        native_action(a, fs, "stop")
        if fs.sha(live) != old_hash:
            raise RuntimeError("停服后原文件已变更，取消切换")
        note("切换 JAR")
        fs.move(temp, live, replace=True)
        replaced = True
        if fs.sha(live) != intended:
            raise RuntimeError("切换后 JAR 摘要不符")
        note("启动并确认服务状态")
        native_action(a, fs, "start")
        verify()
        return str(backup)
    except Exception as exc:
        try:
            if replaced:
                note("恢复原文件及服务状态")
                if state(a, fs) != "stopped":
                    native_action(a, fs, "stop")
                # Preserve the audited, original backup when rolling back.
                with fs.read(backup) as src, fs.create(temp) as dest:
                    shutil.copyfileobj(src, dest, BLOCK)
                fs.permissions(temp, original)
                if fs.sha(temp) != old_hash:
                    raise RuntimeError("恢复文件校验失败")
                fs.move(temp, live, replace=True)
            if fs.sha(live) != old_hash:
                raise RuntimeError("原文件状态需核实")
            status = state(a, fs)
            if status == "stopped":
                native_action(a, fs, "start")
            elif status != "running":
                raise RuntimeError("当前服务状态不确定")
            note("复查原服务与应用")
            verify()
        except Exception as err:  # noqa: BLE001 - verification callbacks may fail arbitrarily
            raise DeployError(f"{exc}；恢复未确认：{err}", "manual", backup) from exc
        result = "restored" if replaced else "unchanged"
        raise DeployError(f"{exc}；已确认原文件及服务状态", result, backup) from exc


def _run(
    a,
    h,
    package,
    work,
    rid,
    entry,
    files,
    note,
    verify,
    *,
    restore,
    expected="",
    live_sha=None,
    host_key=None,
):
    result = None
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", rid):
            raise ValueError("无效任务编号")
        with Endpoint(a, h) as fs:
            _host_key(fs, host_key)
            live = _path(a, fs)
            image = None
            if restore:
                backups.supported(a, fs)
                package = backups.source_path(fs, live, package)
                if not expected and h["os"] != "Windows":
                    raise ValueError("缺少已核实的备份摘要")
                image = backups.inspect(fs, package, site=a["mode"] == "site")
                if expected and image.sha != expected:
                    raise ValueError("备份内容已变化，请重新预览")
            if not fs.remote and (
                work.is_relative_to(live) or package.is_relative_to(live)
            ):
                raise ValueError("工作目录和制品不能位于发布目标内")
            if a["mode"] == "site":
                result = _publish_site(
                    a,
                    fs,
                    live,
                    package,
                    work,
                    rid,
                    entry,
                    files,
                    note,
                    verify,
                    image,
                    live_sha,
                )
            elif a["mode"] == "shell":
                result = _publish_shell(a, fs, live, package, rid, note, verify)
            else:
                result = _publish_jar(
                    a, fs, live, package, rid, note, verify, image, live_sha
                )
        return result
    except DeployError:
        raise
    except Exception as exc:
        if result is not None:
            raise DeployError(f"切换后关闭连接失败：{exc}", "manual", result) from exc
        raise DeployError(f"发布准备失败：{exc}", "unchanged") from exc


def deploy(a, h, package, work, rid, entry, files, note, verify, *, host_key=None):
    return _run(
        a,
        h,
        Path(package),
        Path(work),
        rid,
        entry,
        files,
        note,
        verify,
        restore=False,
        host_key=host_key,
    )


def restore(
    a, h, backup, work, rid, note, verify, *, expected="", live_sha=None, host_key=None
):
    return _run(
        a,
        h,
        backup,
        Path(work),
        rid,
        "",
        {},
        note,
        verify,
        restore=True,
        expected=expected,
        live_sha=live_sha,
        host_key=host_key,
    )
