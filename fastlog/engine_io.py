"""Local and SSH operations for the release engine.

A remote release owns its connection; a dropped connection is never recreated
mid-switch. The caller decides whether a failure requires human inspection.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import threading
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from .engine_archive import MAX_ENTRIES, relative
from .hosts import SSH_ERRORS, connect_for

CAPTURE = 4096
BLOCK = 256 * 1024


def digest(stream):
    sha = hashlib.sha256()
    for block in iter(lambda: stream.read(BLOCK), b""):
        sha.update(block)
    return sha.hexdigest()


def _local(args, timeout, limit=CAPTURE, stdin=None):
    """Drain even verbose scripts without buffering unbounded stdout/stderr."""
    out = bytearray()
    process = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        shell=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")},
    )

    def drain():
        with process.stdout as pipe:
            while block := pipe.read1(16384):
                out.extend(block[: limit - len(out)])

    pump = threading.Thread(target=drain, daemon=True)
    pump.start()
    try:
        if stdin is not None:
            with process.stdin:
                try:
                    process.stdin.write(stdin)
                except BrokenPipeError:
                    pass
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.wait()
        raise TimeoutError("本机操作超时，请核实实际状态") from exc
    finally:
        pump.join(timeout=1)
    return process.returncode, out.decode("utf-8", "replace")


def _remote(client, args, timeout, limit=CAPTURE, stdin=None):
    # Only prevalidated argv from fixed operations reach this function.
    transport = client.get_transport()
    if not transport or not transport.is_active():
        raise ConnectionError("SSH 连接已断开")
    with transport.open_session(timeout=10) as channel:
        channel.settimeout(timeout)
        channel.set_combine_stderr(True)
        channel.exec_command(shlex.join(args))
        if stdin is not None:
            channel.sendall(stdin)
        channel.shutdown_write()
        until = time.monotonic() + timeout
        out = bytearray()
        while time.monotonic() < until:
            if channel.recv_ready():
                block = channel.recv(16384)
                out.extend(block[: limit - len(out)])
            elif channel.exit_status_ready():
                code = channel.recv_exit_status()
                if code < 0:
                    raise ConnectionError("未收到远程进程的退出状态")
                return code, out.decode("utf-8", "replace")
            else:
                time.sleep(0.03)
        raise TimeoutError("远程操作超时，进程可能仍在运行")


class Endpoint(ExitStack):
    def __init__(self, a, host):
        super().__init__()
        if host["transport"] not in ("local", "ssh"):
            raise ValueError("不支持的主机连接方式")
        self.remote = host["transport"] == "ssh"
        self.Path = PurePosixPath if self.remote else Path
        self.host = host
        self.account = a.get("account")
        self.client = None
        self._sftp = None

    def __enter__(self):
        if self.remote:
            self.client = self.enter_context(connect_for(self.host, self.account))
        return self

    def __exit__(self, exc_type, exc, tb):
        # A dropped connection during cleanup must not hide recovery evidence.
        try:
            return super().__exit__(exc_type, exc, tb)
        except SSH_ERRORS:
            if exc_type is None:
                raise
            return False

    @property
    def ftp(self):
        if self._sftp is None:
            self._sftp = self.enter_context(self.client.open_sftp())
            self._sftp.get_channel().settimeout(60)
        return self._sftp

    def command(self, args, timeout=20, *, limit=CAPTURE, stdin=None):
        if not 1 <= limit <= 16 * 1024**2 or (
            stdin is not None and (not isinstance(stdin, bytes) or len(stdin) > 1024**2)
        ):
            raise ValueError("命令输入或输出超出限制")
        argv = [str(x) for x in args]
        if self.remote:
            return _remote(self.client, argv, timeout, limit, stdin)
        return _local(argv, timeout, limit, stdin)

    def info(self, path):
        try:
            attr = self.ftp.lstat(str(path)) if self.remote else path.lstat()
        except FileNotFoundError:
            return None
        return self._safe_type(path, attr)

    @staticmethod
    def _safe_type(path, attr):
        if (
            not (stat.S_ISREG(attr.st_mode) or stat.S_ISDIR(attr.st_mode))
            or getattr(attr, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("不允许链接或特殊文件 " + str(path))
        return attr

    def canonical(self, path):
        """Require a real, dedicated, absolute path with no redirected ancestors."""
        if (
            not path.is_absolute()
            or ".." in path.parts
            or any(ord(c) < 32 for c in str(path))
            or str(path).startswith(("//", "\\\\"))
            or path.parent == path
        ):
            raise ValueError("请指定不含上级跳转的绝对路径")
        normalized = (
            self.Path(self.ftp.normalize(str(path)))
            if self.remote
            else path.resolve(strict=True)
        )
        if normalized != path:
            raise ValueError("不允许目录或文件通过链接指向其他位置")
        return self.info(path)

    def writable_parent(self, path):
        parent = path.parent
        if not path.name or parent == parent.parent:
            raise ValueError("请使用独立应用子目录")
        attr = self.canonical(parent)
        if attr is None or not stat.S_ISDIR(attr.st_mode):
            raise ValueError("目标父目录不存在")
        can_write = (
            self.command(["test", "-w", parent])[0] == 0
            if self.remote
            else os.access(parent, os.W_OK | os.X_OK)
        )
        if not can_write:
            raise ValueError("目标父目录不可写")
        return attr

    def capacity(self, path, required):
        if self.remote:
            result, output = self.command(["df", "-Pk", "--", path.parent])
            fields = output.strip().splitlines()
            if result or len(fields) < 2 or len(fields[-1].split()) < 4:
                raise ValueError("无法确认远端剩余空间")
            available = int(fields[-1].split()[3]) * 1024
        else:
            available = shutil.disk_usage(path.parent).free
        if available < required:
            raise ValueError("目标文件系统空间不足")

    def files(self, base):
        """Yield a bounded list of normal files and directories, including empty ones."""
        pending = [base]
        count = 0
        while pending:
            folder = pending.pop()
            children = (
                ((r.filename, r) for r in self.ftp.listdir_iter(str(folder)))
                if self.remote
                else ((child.name, None) for child in folder.iterdir())
            )
            for name, metadata in children:
                count += 1
                if count > MAX_ENTRIES:
                    raise ValueError("当前站点的文件与目录数量超过检查上限")
                if not name or name in (".", "..") or "/" in name or "\\" in name:
                    raise ValueError("站点目录含异常文件名")
                child = folder / name
                rel = relative(child.relative_to(base).as_posix())
                attr = (
                    self._safe_type(child, metadata)
                    if self.remote
                    else self.info(child)
                )
                if attr is None:
                    raise ValueError("目录内容已变化，请重新检查")
                if stat.S_ISDIR(attr.st_mode):
                    pending.append(child)
                yield rel, attr

    def read(self, path):
        return (
            self.ftp.open(str(path), "rb", bufsize=65536)
            if self.remote
            else path.open("rb")
        )

    def create(self, path):
        if self.remote:
            out = self.ftp.open(str(path), "wx", bufsize=65536)
            out.set_pipelined(True)
            return out
        return path.open("xb")

    def mkdir(self, path, mode=0o755):
        if self.remote:
            self.ftp.mkdir(str(path), mode)
        else:
            path.mkdir(mode=mode)

    def move(self, origin, destination, *, replace=False):
        if not replace and self.info(destination) is not None:
            raise ValueError("目标已存在，取消切换 " + str(destination))
        if self.remote:
            rename = self.ftp.posix_rename if replace else self.ftp.rename
            rename(str(origin), str(destination))
        elif replace:
            os.replace(origin, destination)
        else:
            origin.rename(destination)

    def sha(self, path):
        if self.remote:
            code, text = self.command(["sha256sum", "--", path], timeout=180)
            fields = text.split()
            if code or not fields or not re.fullmatch(r"[0-9a-f]{64}", fields[0]):
                raise ValueError("远端 SHA-256 校验失败")
            return fields[0]
        with self.read(path) as stream:
            return digest(stream)

    def permissions(self, path, original):
        if os.name == "nt" and not self.remote:
            return  # Windows ACLs are inherited from the deployment directory.
        current = self.info(path)
        if (current.st_uid, current.st_gid) != (original.st_uid, original.st_gid):
            if self.remote:
                self.ftp.chown(str(path), original.st_uid, original.st_gid)
            else:
                os.chown(path, original.st_uid, original.st_gid)
        mode = stat.S_IMODE(original.st_mode) & 0o777
        if self.remote:
            self.ftp.chmod(str(path), mode)
        else:
            path.chmod(mode)
        checked = self.info(path)
        if (
            checked.st_uid != original.st_uid
            or checked.st_gid != original.st_gid
            or stat.S_IMODE(checked.st_mode) != mode
        ):
            raise ValueError("新文件无法保留原属主与权限")

    def upload(self, source, path, *, verify=True):
        with source.open("rb") as src, self.create(path) as out:
            shutil.copyfileobj(src, out, BLOCK)
        if self.info(path).st_size != source.stat().st_size:
            raise ValueError("暂存文件长度不一致")
        if verify:
            with source.open("rb") as src:
                expected = digest(src)
                if expected != self.sha(path):
                    raise ValueError("暂存文件摘要不一致")
                return expected
        return None
