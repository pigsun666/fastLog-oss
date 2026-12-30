"""A public website check is independent of hosts, accounts and service management."""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
from contextlib import closing

import psutil

# Keep special-purpose ranges out even on older Python 3.11 ipaddress tables.
_EXCLUDED = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "192.0.0.0/24",
        "192.88.99.0/24",
        "168.63.129.16/32",
        "2001::/23",
        "2002::/16",
        "3fff::/20",
    )
)
_UNICAST_V6 = ipaddress.ip_network("2000::/3")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_WEBSITE = re.compile(
    rf"(https?)://((?:{_LABEL}\.)+[a-z]{{2,63}})(?::([0-9]+))?(/[!-~]*)?",
    re.I | re.ASCII,
)


def parse(value: str) -> tuple[str, int, str]:
    """Accept a public ASCII domain, default port and optional plain path."""
    match = _WEBSITE.fullmatch(value)
    if not match or any(c in value for c in ("?", "#", "\\")):
        raise ValueError(
            "请填写完整的公开网址，例如 https://www.example.com/ready。"
            "不要包含账号、查询参数或 # 后的内容"
        )
    scheme, host, explicit, path = match.groups()
    port = 443 if scheme.lower() == "https" else 80
    if explicit and explicit != str(port):
        raise ValueError(
            "公开网址仅使用 HTTP 80 或 HTTPS 443，其他端口请选已登记的服务器"
        )
    host = host.lower()
    if (
        len(host) > 253
        or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
        or (path or "").startswith("//")
    ):
        raise ValueError("请填写公开网站的域名和路径，本机或内网服务请选已登记的服务器")
    return host, port, path or "/"


def resolve(host, port):
    # The absolute DNS name prevents a local search suffix changing the target.
    try:
        rows = socket.getaddrinfo(host + ".", port, type=socket.SOCK_STREAM)
        local = {
            ipaddress.ip_address(item.address.split("%", 1)[0])
            for items in psutil.net_if_addrs().values()
            for item in items
            if item.family in (socket.AF_INET, socket.AF_INET6)
        }
    except (OSError, psutil.Error, ValueError):
        raise ValueError("暂时找不到这个网站，请核对域名和控制台的网络") from None
    if not rows:
        raise ValueError("没有找到这个网站，请核对域名")
    for family, _, _, _, address in rows:
        ip = ipaddress.ip_address(address[0])
        if (
            family not in (socket.AF_INET, socket.AF_INET6)
            or address[1] != port
            or not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or ip in local
            or any(ip in network for network in _EXCLUDED)
            or (ip.version == 6 and ip not in _UNICAST_V6)
        ):
            raise ValueError(
                "这个域名没有指向公开网站，本机或内网服务请选已登记的服务器"
            )
    return rows


def _deadline(timeout):
    # Same-tick clock reads on Windows must not round a timeout up by 1 ns.
    return time.monotonic_ns() + int(timeout * 1_000_000_000)


def _remaining(deadline):
    left = deadline - time.monotonic_ns()
    if left <= 0:
        raise TimeoutError
    return left / 1_000_000_000


def _connect(rows, deadline):
    # Pin the approved sockaddr. Never resolve the name again on connection.
    for family, kind, protocol, _, address in rows:
        try:
            sock = socket.socket(family, kind, protocol)
        except OSError:
            continue
        try:
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise OSError


def check(value, timeout):
    """Return status only. Do not follow redirects, read bodies or use proxy settings."""
    deadline = _deadline(timeout)
    host, port, path = parse(value)
    rows = resolve(host, port)
    try:
        with closing(http.client.HTTPConnection(host, port, timeout=timeout)) as conn:
            conn.sock = _connect(rows, deadline)
            # Only ever use this socket, including when HTTPConnection sees a disconnect.
            conn.auto_open = False
            if port == 443:
                context = ssl.create_default_context()
                conn.sock.settimeout(_remaining(deadline))
                conn.sock = context.wrap_socket(conn.sock, server_hostname=host)
            conn.sock.settimeout(_remaining(deadline))
            conn.request("GET", path, headers={"Host": host, "Connection": "close"})
            with conn.getresponse() as response:
                status = response.status
    except ssl.SSLCertVerificationError:
        return "failed", None, "无法核对网站证书，请检查证书和域名"
    except (OSError, http.client.HTTPException):
        return "failed", None, "暂时打不开这个网址，请检查网站或控制台的网络"
    if 200 <= status < 300:
        message = "网址可以打开"
    elif 300 <= status < 400:
        message = "网站要求跳转，请改填浏览器最后打开的网址"
    else:
        message = "网站有响应，但没有正常打开，请核对访问路径和权限"
    return "ok", status, f"{message}（HTTP {status}）"
