"""Exact copies of ordinary files, using only the selected deployment endpoint."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass

from .engine_io import BLOCK


def supported(a, fs):
    os_name = fs.host["os"]
    modes = {
        "Windows": {"site", "win"},
        "Linux": {"site", "systemd"},
        "macOS": {"site"},
    }
    if a["mode"] not in modes.get(os_name, ()) or (fs.remote and os_name != "Linux"):
        raise ValueError("仅支持静态网页和由系统服务管理的 JAR 备份")


def source_path(fs, live, value):
    """Only a previously recorded backup for this exact target can be a source."""
    path = fs.Path(value)
    if (
        str(path) != str(value)
        or path.parent != live.parent
        or not re.fullmatch(
            re.escape(live.name) + r"\.backup-[a-zA-Z0-9_-]{1,128}", path.name
        )
    ):
        raise ValueError("只能恢复同一目标的历史备份")
    return path


@dataclass
class Image:
    root: object
    entries: dict
    sha: str
    size: int
    count: int


def _permissions(attr):
    # Endpoint.permissions intentionally copies only ordinary rwx bits.
    return (stat.S_IMODE(attr.st_mode), attr.st_uid, attr.st_gid)


def _ordinary(attr):
    if not attr or not stat.S_ISREG(attr.st_mode) or getattr(attr, "st_nlink", 1) != 1:
        raise ValueError("备份只支持独立的普通文件")


def inspect(fs, path, *, site):
    """Validate the entire tree and produce a stable, endpoint-local digest."""
    root = fs.canonical(path)
    if not site:
        _ordinary(root)
        return Image(root, {}, fs.sha(path), root.st_size, 1)
    if not root or not stat.S_ISDIR(root.st_mode):
        raise ValueError("站点备份目录不存在")
    entries = dict(fs.files(path))
    if "index.html" not in entries or not stat.S_ISREG(entries["index.html"].st_mode):
        raise ValueError("站点备份缺少 index.html")
    size = count = 0
    windows = fs.host["os"] == "Windows"
    sha = hashlib.sha256()
    if not windows:
        sha.update(json.dumps(_permissions(root)).encode())
    # Match the original Windows packages.fingerprint path order and framing.
    for name in sorted(entries, key=fs.Path):
        attr = entries[name]
        directory = stat.S_ISDIR(attr.st_mode)
        if windows:
            sha.update(name.encode() + b"\0")
        else:
            field = (name, directory, _permissions(attr))
            sha.update(json.dumps(field, ensure_ascii=False).encode() + b"\0")
        if not directory:
            _ordinary(attr)
            count += 1
            size += attr.st_size
            sha.update(fs.sha(path / name).encode())
    return Image(root, entries, sha.hexdigest(), size, count)


def file_copy(fs, source, dest, attr, *, size=None):
    """Never treat a remote file as a path on the controller."""
    current = fs.canonical(source)
    _ordinary(current)
    remaining = attr.st_size if size is None else size
    if current.st_size != remaining:
        raise ValueError("复制前文件大小已变化，请重新预览")
    with fs.read(source) as src, fs.create(dest) as out:
        # Do not chase a growing file past the size used in the capacity check.
        while remaining:
            data = src.read(min(remaining, BLOCK))
            if not data:
                raise ValueError("复制期间文件已缩短，请重新预览")
            out.write(data)
            remaining -= len(data)
        if src.read(1):
            raise ValueError("复制期间文件已增长，请重新预览")
    fs.permissions(dest, attr)


def copy(fs, source, staged, image):
    """Build a new sibling. A failed copy never replaces the original."""
    if image.entries:
        fs.mkdir(staged, 0o700)
        for name, attr in sorted(image.entries.items()):
            if stat.S_ISDIR(attr.st_mode):
                fs.mkdir(staged / name, 0o700)
            else:
                file_copy(fs, source / name, staged / name, attr)
        # Restrictive parent modes must only be applied after building children.
        for name, attr in sorted(image.entries.items(), reverse=True):
            if stat.S_ISDIR(attr.st_mode):
                fs.permissions(staged / name, attr)
        fs.permissions(staged, image.root)
    else:
        file_copy(fs, source, staged, image.root)
    if inspect(fs, staged, site=bool(image.entries)).sha != image.sha:
        raise ValueError("暂存内容与原备份不一致，已取消操作")
