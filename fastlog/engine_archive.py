"""Portable static-site archive policy. No archive metadata is applied on disk."""

from __future__ import annotations

import re
import shutil
import stat
import tarfile
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

MAX_ENTRIES = 50000
MAX_EXPANDED = 4 * 1024**3
MAX_SUPPLIED = 2 * 1024**2
RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.IGNORECASE)


def relative(value: str, *, root=False) -> str:
    """Accept ./ prefixes from common tar writers. Reject ambiguous portable names."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ValueError("站点路径为空或过长")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or any(c in value for c in '\\:<>"|?*')
        or any(ord(c) < 32 for c in value)
        or len(path.parts) > 64
        or (not root and not path.parts)
        or any(
            p in (".", "..") or p.endswith((" ", ".")) or RESERVED.fullmatch(p)
            for p in path.parts
        )
    ):
        raise ValueError("站点文件名必须是安全的相对路径")
    return str(path)


def _fold(name):
    return unicodedata.normalize("NFC", name).casefold()


def keep_rules(a):
    result = []
    seen = set()
    for item in a.get("keep", []):
        path = relative(item["path"])
        kind = item.get("kind", "文件")
        must = item.get("must", False)
        if kind not in ("文件", "目录") or type(must) is not bool:
            raise ValueError("站点保留项的类型无效")
        key = _fold(path)
        if any(
            key == prev or key.startswith(prev + "/") or prev.startswith(key + "/")
            for prev in seen
        ):
            raise ValueError("站点保留项重复或重叠")
        seen.add(key)
        result.append((path, kind == "目录", must))
    return result


@contextmanager
def _archive(package, ext, *, site=True):
    ext = ext.lower().lstrip(".")
    if ext not in ("zip", "tar.gz"):
        raise ValueError("站点仅支持 ZIP 或 TAR.GZ")
    is_zip = ext == "zip"
    try:
        with (
            zipfile.ZipFile(package) if is_zip else tarfile.open(package, "r:gz")
        ) as archive:
            files = {}
            members = set()
            # Directory entries may follow their files. Implicit parents count as
            # directories for conflict detection but not as duplicate entries.
            occupied = {}
            total = 0
            for i, item in enumerate(archive.infolist() if is_zip else archive):
                if i >= MAX_ENTRIES:
                    raise ValueError("站点归档条目过多")
                if is_zip:
                    directory = item.is_dir()
                    typ = stat.S_IFMT(item.external_attr >> 16)
                    if typ not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
                        raise ValueError("站点归档不能含链接或特殊文件")
                    if item.flag_bits & 1:
                        raise ValueError("不支持加密归档")
                    name, size = item.orig_filename, item.file_size
                else:
                    if not (item.isdir() or item.isreg()) or item.issparse():
                        raise ValueError("站点归档不能含链接、稀疏文件或特殊文件")
                    directory = item.isdir()
                    name, size = item.name, item.size
                path = relative(name, root=directory)
                if path == ".":
                    continue
                if size < 0 or (directory and size):
                    raise ValueError("归档条目大小无效")
                total += size
                if total > MAX_EXPANDED:
                    raise ValueError("站点解压总量超过 4 GiB")
                if path in members:
                    raise ValueError("归档路径重复")
                members.add(path)
                segments = path.split("/")
                for j in range(1, len(segments) + 1):
                    part = "/".join(segments[:j])
                    identity = (part, j < len(segments) or directory)
                    if occupied.setdefault(_fold(part), identity) != identity:
                        raise ValueError("归档路径大小写或文件类型冲突")
                    if len(occupied) > MAX_ENTRIES:
                        raise ValueError("站点归档目录过多")
                if not directory:
                    files[path] = item
            roots = sorted(
                str(PurePosixPath(p).parent)
                for p in files
                if PurePosixPath(p).name == "index.html"
            )
            if site and not roots:
                raise ValueError("未找到站点入口 index.html")
            yield roots, files, archive.open if is_zip else archive.extractfile
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, NotImplementedError) as exc:
        raise ValueError("站点归档格式不正确或已损坏") from exc


def inspect_archive(path: Path, ext: str) -> list[str]:
    with _archive(path, ext) as (roots, _, __):
        return roots


def site_files(a, package, entry, dest=None):
    """List, and optionally extract, only regular files under the chosen entry."""
    with _archive(package, a["ext"]) as (roots, files, reader):
        configured = a.get("entry") if a.get("rootMode") == "fixed" else ""
        selected = relative(
            entry or configured or (roots[0] if len(roots) == 1 else ""), root=True
        )
        if selected not in roots or (
            a.get("rootMode") == "fixed" and selected != relative(a["entry"], root=True)
        ):
            raise ValueError("请选择有效的站点入口")
        prefix = "" if selected == "." else selected + "/"
        selected_files = set()
        if dest is not None:
            dest.mkdir(mode=0o700)
        for name, item in files.items():
            if not name.startswith(prefix):
                continue
            rel = name[len(prefix) :]
            selected_files.add(rel)
            if dest is None:
                continue
            output = dest / rel
            output.parent.mkdir(parents=True, exist_ok=True)
            with reader(item) as source, output.open("xb") as target:
                shutil.copyfileobj(source, target, 256 * 1024)
            size = item.file_size if isinstance(item, zipfile.ZipInfo) else item.size
            if output.stat().st_size != size:
                raise ValueError("解压后文件长度不匹配")
        return selected_files


@contextmanager
def python_archive(a, package):
    """Select a Python source root without weakening the shared archive policy."""
    ext = "tar.gz" if str(package).lower().endswith(".tar.gz") else "zip"
    delivery = a["delivery"]
    with _archive(package, ext, site=False) as (_, files, reader):
        for name in files:
            parts = name.casefold().split("/")
            if (
                set(parts)
                & {
                    ".venv",
                    "venv",
                    ".git",
                    ".hg",
                    ".svn",
                    "__pycache__",
                    ".pytest_cache",
                    ".ssh",
                    ".aws",
                    ".pypirc",
                    ".netrc",
                    "id_rsa",
                    "id_ed25519",
                }
                or any(
                    x == ".env"
                    or x.startswith(".env.")
                    and x not in {".env.example", ".env.sample"}
                    for x in parts
                )
                or name.lower().endswith((".key", ".pem", ".p12", ".pyc"))
            ):
                raise ValueError("源码包包含环境、凭据或缓存文件，请移除后重新打包")
        directory = relative(delivery.get("project_dir", "."), root=True)
        prefix = "" if directory == "." else directory + "/"
        lock = delivery["dependencies"]["lock"]
        if not prefix and lock not in files:
            roots = {n.split("/")[0] for n in files if "/" in n}
            if len(roots) == 1 and all("/" in n for n in files):
                prefix = roots.pop() + "/"
        selected = {
            name[len(prefix) :]: item
            for name, item in files.items()
            if name.startswith(prefix)
        }
        if not selected or not any(n.endswith(".py") for n in selected):
            raise ValueError("源码包没有 Python 源文件，请检查项目子目录")
        if lock not in selected:
            raise ValueError("缺少依赖锁清单 " + lock + "，请核对项目子目录")
        yield selected, reader
