"""Only a marked, dedicated state directory is ever managed by FastLog."""

from __future__ import annotations

import json
import os
import secrets
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARK = ".fastlog-oss-instance"
BACKUP_MARK = ".fastlog-oss-backup"


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def uid():
    return f"{time.time_ns()}-{secrets.token_hex(5)}"


def atomic(path: Path, body: bytes):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("拒绝通过符号链接改写数据")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        candidate = Path(tmp.name)
        try:
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            candidate.unlink(missing_ok=True)
            raise
    try:
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def write_json(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2).encode())


def read_json(path):
    return json.loads(path.read_bytes())


def platform():
    if os.getenv("FASTLOG_OSS_CONTAINER") == "1" or Path("/.dockerenv").exists():
        return "docker"
    if sys.platform.startswith("win"):
        return "win"
    return "mac" if sys.platform == "darwin" else "linux"


def is_link(path):
    """Include Windows directory junctions on Python 3.11 as well as symlinks."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def home_dir(home=None):
    base = Path(
        home or os.environ.get("FASTLOG_OSS_HOME") or Path.home() / ".fastlog-oss"
    ).expanduser()
    if not base.is_absolute() or is_link(base):
        raise ValueError("FASTLOG_OSS_HOME 必须是独立的绝对目录")
    base = base.resolve()
    if (
        base == base.parent
        or base == Path.home()
        or base == ROOT
        or base in ROOT.parents
    ):
        raise ValueError("请指定独立的数据目录")
    return base


class Storage:
    def __init__(self, home=None, *, create=True):
        self.home = home_dir(home)
        if create:
            if any((p / BACKUP_MARK).exists() for p in self.home.parents):
                raise ValueError("这是完整实例备份，请先恢复到新目录，不能直接启动")
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker = self.home / MARK
        if not marker.exists():
            if not create:
                raise ValueError("找不到 FastLog OSS 实例标识，请核对原实例目录")
            if any(self.home.iterdir()):
                raise ValueError("实例目录非空且不属于 FastLog OSS，请使用新的空目录")
            atomic(marker, b"fastlog-oss/1\n")
        if (
            is_link(marker)
            or not marker.is_file()
            or marker.read_bytes() != b"fastlog-oss/1\n"
        ):
            raise ValueError("实例目录标识不匹配")
        for folder in (
            "config",
            "data",
            "logs",
            "data/tasks",
            "data/batches",
            "data/packages",
            "data/work",
            "config/history",
        ):
            path = self.home / folder
            if is_link(path) or path.resolve() != path:
                raise ValueError("实例目录不能使用链接")
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
            elif path.exists() and not path.is_dir():
                raise ValueError("实例中的目录结构有误")
        self.config = self.home / "config" / "config.yaml"
        self.active = self.home / "config" / ".active.yaml"
        self.data = self.home / "data"
        self.tasks = self.data / "tasks"
        self.work = self.data / "work"
        self.packages = self.data / "packages"
        self.auth = self.home / "config" / ".admin.json"

    @contextmanager
    def exclusive(self):
        path = self.home / ".running"
        if is_link(path) or (path.exists() and not path.is_file()):
            raise ValueError("实例锁路径不可用")
        with path.open("a+b") as f:
            try:
                if os.name == "nt":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("已有 FastLog OSS 进程在使用该目录") from exc
            yield
