"""SSH/SFTP adapters. Known hosts and one explicitly configured identity only."""

from __future__ import annotations

import hashlib
import os
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import paramiko

SSH_ERRORS = (paramiko.SSHException, paramiko.SFTPError, EOFError, OSError)


def _regular_file(path, description):
    file = Path(path or "")
    if not file.is_absolute() or not file.is_file():
        raise ValueError(f"{description}必须为本机可读文件的绝对路径")
    return os.fspath(file)


def connect_for(h, account_id):
    """Return a connected client owned by the caller. No implicit agent keys."""
    if h.get("transport") != "ssh":
        raise ValueError("仅 SSH 主机支持远程连接")
    account = h.get("credentials", {}).get(account_id)
    if not account or account_id not in h["accounts"] or not account.get("username"):
        raise ValueError("找不到指定的 SSH 账号")
    known = _regular_file(h.get("known_hosts"), "主机指纹文件")
    key, env = account.get("key_file"), account.get("password_env")
    if bool(key) == bool(env):
        raise ValueError("请为 SSH 账号选择一种认证方式")
    if key:
        auth = {"key_filename": _regular_file(key, "私钥")}
    else:
        if not re.fullmatch(r"FASTLOG_OSS_SSH_[A-Z0-9_]+", env):
            raise ValueError("请为 SSH 密码使用独立的 FASTLOG_OSS_SSH_ 环境变量")
        if not os.getenv(env):
            raise ValueError("SSH 密码环境变量尚未配置")
        auth = {"password": os.environ[env]}
    client = paramiko.SSHClient()
    try:
        client.load_host_keys(known)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            h["ip"],
            port=int(h.get("port", 22)),
            username=account["username"],
            timeout=8,
            auth_timeout=8,
            banner_timeout=8,
            channel_timeout=10,
            look_for_keys=False,
            allow_agent=False,
            **auth,
        )
        return client
    except Exception as exc:
        client.close()
        raise OSError("SSH 连接失败，请核对主机指纹、地址和账号凭据") from exc


@contextmanager
def sftp(h, account_id):
    """Requests own their connection, including the lifetime of a download."""
    with connect_for(h, account_id) as client, client.open_sftp() as ftp:
        ftp.get_channel().settimeout(10)
        yield ftp


def test(h):
    if h["transport"] == "local":
        return ["本机无需 SSH 连接"]
    result = []
    for account_id in h["accounts"]:
        try:
            with sftp(h, account_id) as ftp:
                ftp.normalize(".")
        except (*SSH_ERRORS, ValueError) as exc:
            raise ValueError(
                f"账号 {account_id} 未通过 SSH/SFTP 连接检查，请核对指纹和认证配置"
            ) from exc
        result.append(f"{account_id} · SSH 指纹与 SFTP 连接检查通过")
    if not result:
        raise ValueError("请至少配置一个 SSH 账号")
    return result


def handle_stat(handle):
    if not isinstance(handle, paramiko.SFTPFile):
        return os.fstat(handle.fileno())
    attr = handle.stat()
    # SFTP has no portable inode. Readers also compare the bytes near the cursor.
    return SimpleNamespace(
        st_dev=0,
        st_ino=int(hashlib.sha256(handle.name.encode()).hexdigest()[:16], 16),
        st_mtime=attr.st_mtime,
        st_mtime_ns=int(attr.st_mtime * 1e9),
        st_size=attr.st_size,
        st_mode=attr.st_mode,
    )
