"""Artifacts are immutable per upload. Only a completed release promotes one."""

import base64
import fnmatch
import hashlib
import re
import shutil
import zipfile
from pathlib import Path

from . import engine
from .engine_archive import MAX_ENTRIES, MAX_SUPPLIED, python_archive
from .engine_io import BLOCK, digest
from .schema import filename
from .storage import now, read_json, uid, write_json


def kind(a):
    return {"python": "python_source", "site": "site"}.get(a["mode"], "jar")


def check_name(a, name):
    if a["mode"] == "python":
        filename(name, "tar.gz" if name.lower().endswith(".tar.gz") else "zip")
        return
    if a["mode"] in ("compose", "docker"):
        raise ValueError("容器应用不支持上传文件")
    filename(name, a["ext"] if a["mode"] == "site" else "jar")
    if a["matched"] == "exact":
        match = name == a["filename"]
    else:
        match = fnmatch.fnmatchcase(name, a["pattern"])
    if not match:
        raise ValueError("制品文件名与应用规则不匹配")


def fingerprint(path: Path):
    if path.is_symlink() or not path.exists():
        raise ValueError("文件已移动或缺失")
    if path.is_file():
        with path.open("rb") as f:
            return digest(f)
    result = hashlib.sha256()
    for i, child in enumerate(sorted(path.rglob("*"))):
        if child.is_symlink() or i >= MAX_ENTRIES:
            raise ValueError("历史备份中有非法链接或条目过多")
        result.update(child.relative_to(path).as_posix().encode() + b"\0")
        if child.is_file():
            with child.open("rb") as f:
                result.update(digest(f).encode())
        elif not child.is_dir():
            raise ValueError("备份包含不支持的文件")
    return result.hexdigest()


def supplementary(data, missing):
    if not isinstance(data, dict) or set(data) - set(missing):
        raise ValueError("仅允许补传预检列出的站点文件")
    supplied = {}
    for name, encoded in data.items():
        if not isinstance(encoded, str) or len(encoded) > 3 * 1024**2:
            raise ValueError("文件超出限制")
        try:
            supplied[name] = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("补传内容无法解码") from None
    if sum(map(len, supplied.values())) > MAX_SUPPLIED:
        raise ValueError("补传文件总量超过 2 MiB")
    return supplied


def jar(path):
    try:
        with zipfile.ZipFile(path) as z:
            items = z.infolist()
            if (
                not items
                or len(items) > MAX_ENTRIES
                or not any(
                    t.filename.upper() == "META-INF/MANIFEST.MF"
                    or t.filename.endswith(".class")
                    for t in items
                )
            ):
                raise ValueError("缺少 JAR 清单或类文件")
            if (
                any(t.flag_bits & 1 for t in items)
                or sum(t.file_size for t in items) > 4 * 1024**3
                or z.testzip()
            ):
                raise ValueError("JAR 加密、损坏或解压后超过 4 GiB")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError):
        raise ValueError("无法读取 JAR，请检查文件格式") from None


class Packages:
    def __init__(self, store):
        self.root = store.packages

    def all(self, app=None):
        for meta in sorted(self.root.glob("*/meta.json"), reverse=True):
            if meta.is_symlink() or meta.parent.is_symlink():
                continue
            record = read_json(meta)
            if record["id"] == meta.parent.name and (
                app is None or record["app"] == app
            ):
                yield record

    def path(self, record):
        folder = self.root / record["id"]
        path = folder / record["stored"]
        if (
            folder.parent != self.root
            or folder.is_symlink()
            or path.parent != folder
            or path.is_symlink()
        ):
            raise ValueError("制品存储路径不合法")
        return path

    def upload(self, a, file, limit, actor, *, github=None):
        name = file.filename or ""
        check_name(a, name)
        if file.size and file.size > limit:
            raise ValueError("上传制品超过配置上限")
        ident = uid()
        folder = self.root / ident
        folder.mkdir(mode=0o700)
        try:
            path = folder / (name if a["mode"] == "python" else a["filename"])
            sha = hashlib.sha256()
            size = 0
            with path.open("xb") as out:
                while block := file.file.read(BLOCK):
                    size += len(block)
                    if size > limit:
                        raise ValueError("上传制品超过配置上限")
                    out.write(block)
                    sha.update(block)
            if not size:
                raise ValueError("不能上传空文件")
            entries = []
            if a["mode"] == "site":
                entries = engine.inspect_archive(path, a["ext"])
                if a["rootMode"] == "fixed" and a["entry"] not in entries:
                    raise ValueError("指定入口不存在")
            elif a["mode"] == "python":
                with python_archive(a, path):
                    pass
            else:
                jar(path)
            version = re.search(
                r"(?<![A-Za-z0-9])v?\d+(?:\.\d+){1,4}(?:-[A-Za-z0-9]+)?(?=\.(?:jar|zip|tar\.gz)$)",
                name,
                re.I,
            )
            record = dict(
                id=ident,
                app=a["id"],
                name=name,
                stored=path.name,
                kind=kind(a),
                sha=sha.hexdigest(),
                size=size,
                stamp=now(),
                version=version[0] if version else sha.hexdigest()[:12],
                entries=entries,
                published=False,
                actor=actor,
            )
            if github:
                record.update(github=github, version=github["sha"][:12])
            write_json(folder / "meta.json", record)
            return record
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def select(self, a, key, limit):
        record = next((r for r in self.all(a["id"]) if r["id"] == key), None)
        if not record:
            raise ValueError("未找到该应用的制品")
        check_name(a, record["name"])
        path = self.path(record)
        if (
            path.stat().st_size > limit
            or record["size"] != path.stat().st_size
            or fingerprint(path) != record["sha"]
        ):
            raise ValueError("制品已变化或超出上限，请重新上传")
        if kind(a) != record.get("kind", "site" if record["entries"] else "jar"):
            raise ValueError("制品不适用于当前应用模式")
        return record, path

    def promote(self, record):
        write_json(
            self.path(record).parent / "meta.json",
            {**record, "published": True, "published_at": now()},
        )
