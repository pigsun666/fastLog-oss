"""Opt-in outbound transports. Destinations and credentials are server-only."""

from __future__ import annotations

import http.client
import json
import os
import re
import smtplib
import ssl
import time
from contextlib import closing, suppress
from email.message import EmailMessage
from email.utils import formatdate

from . import public_url

PREFIX = "FASTLOG_OSS_ALERT_"
TIMEOUT = 8
FIELDS = {"id", "event", "title", "message", "at"}


def _required(name):
    key = PREFIX + name
    value = os.environ.get(key)
    if not value:
        raise ValueError("请在服务器设置 " + key)
    return value


def _webhook():
    url = _required("WEBHOOK")
    base, mark, query = url.partition("?")
    try:
        host, port, path = public_url.parse(base)
        if (
            port != 443
            or len(url) > 4096
            or not re.fullmatch(r"[!-~]*", query)
            or "#" in query
            or "\\" in query
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            "请检查 Webhook 地址，使用公开 HTTPS 域名和 443 端口"
        ) from None
    return host, port, path + mark + query


def _mailbox(name):
    value = _required(name)
    local, _, domain = value.partition("@")
    if (
        len(value) > 254
        or len(local) > 64
        or not re.fullmatch(r"[A-Za-z0-9_+%-]+(?:\.[A-Za-z0-9_+%-]+)*", local)
        or not re.fullmatch(
            r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}",
            domain,
        )
    ):
        raise ValueError(f"请在 {PREFIX}{name} 只填写一个邮箱地址")
    return value


def _email():
    host = _required("SMTP_HOST")
    port = os.environ.get(PREFIX + "SMTP_PORT", "") or "465"
    try:
        domain, _, _ = public_url.parse("https://" + host)
        if domain != host.lower():
            raise ValueError
    except ValueError:
        raise ValueError("请在 FASTLOG_OSS_ALERT_SMTP_HOST 填写公开域名") from None
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("请检查 FASTLOG_OSS_ALERT_SMTP_PORT 端口")
    user, password = _required("SMTP_USER"), _required("SMTP_PASSWORD")
    if not all(
        re.fullmatch(r"[ -~]{1,1024}", s) and s.strip() for s in (user, password)
    ):
        raise ValueError("请检查 SMTP 账号和密码格式")
    return domain, int(port), user, password, _mailbox("FROM"), _mailbox("TO")


def channels():
    """Report syntax and presence only. No DNS or connection during page loads."""
    result = {}
    for key, read in (("webhook", _webhook), ("email", _email)):
        try:
            read()
        except ValueError as exc:
            result[key] = dict(configured=False, hint=str(exc))
        else:
            result[key] = dict(configured=True, hint="已配置，可发送测试通知")
    return result


def _tls(host, port, deadline):
    # Validate every resolved address, then keep the checked connection and TLS name.
    rows = public_url.resolve(host, port)
    context = ssl.create_default_context()
    sock = public_url._connect(rows, deadline)
    try:
        sock.settimeout(public_url._remaining(deadline))
        return context.wrap_socket(sock, server_hostname=host)
    except Exception:
        sock.close()
        raise


def _post(config, data):
    host, port, path = config
    deadline = time.monotonic() + TIMEOUT
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    with closing(http.client.HTTPConnection(host, port, timeout=TIMEOUT)) as conn:
        conn.auto_open = False
        conn.sock = _tls(host, port, deadline)
        conn.sock.settimeout(public_url._remaining(deadline))
        conn.request(
            "POST",
            path,
            body,
            {"Content-Type": "application/json; charset=utf-8", "Connection": "close"},
        )
        conn.sock.settimeout(public_url._remaining(deadline))
        with conn.getresponse() as response:
            # Do not follow redirects, read response bodies or return server text.
            return response.status


class _Mail(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        self.deadline = time.monotonic() + timeout
        return _tls(host, port, self.deadline)

    def getreply(self):
        self.sock.settimeout(public_url._remaining(self.deadline))
        return super().getreply()


def _deliver(config, data):
    host, port, user, password, sender, recipient = config
    mail = EmailMessage()
    mail["From"], mail["To"] = sender, recipient
    mail["Date"] = formatdate(localtime=True)
    mail["Subject"] = data["title"]
    mail.set_content(
        f"{data['message']}\n\n时间 {data['at']}\n消息编号 {data['id']}\n",
        cte="base64",
    )
    # Use an address literal instead of disclosing the machine's local hostname.
    with closing(_Mail(local_hostname="[127.0.0.1]", timeout=TIMEOUT)) as client:
        code, _ = client.connect(host, port)
        if code != 220:
            raise smtplib.SMTPConnectError(code, b"")
        client.login(user, password)
        client.send_message(mail, from_addr=sender, to_addrs=[recipient])
        # An error after the server accepted DATA must not trigger a duplicate.
        with suppress(OSError):
            client.quit()


def send(channel: str, payload: dict) -> None:
    """Send one approved message. Never surface credentials or remote responses."""
    if channel not in ("webhook", "email"):
        raise ValueError("请选择已支持的通知渠道")
    if (
        not isinstance(payload, dict)
        or set(payload) != FIELDS
        or payload["event"] not in ("firing", "resolved", "test")
        or any(
            not isinstance(s, str) or not s.strip() or len(s) > 4096
            for s in payload.values()
        )
        or any(
            "\r" in s or "\n" in s
            for s in (payload["title"], payload["id"], payload["at"])
        )
    ):
        raise ValueError("请检查通知内容")
    config = _webhook() if channel == "webhook" else _email()
    try:
        if channel == "email":
            return _deliver(config, payload)
        status = _post(config, payload)
    except smtplib.SMTPAuthenticationError:
        raise ValueError("邮件登录失败，请核对账号和授权码") from None
    except ssl.SSLCertVerificationError:
        raise ValueError("无法验证通知服务器的证书") from None
    except TimeoutError:
        raise ValueError("连接通知服务器超时") from None
    except (OSError, http.client.HTTPException, ValueError, RuntimeError):
        raise ValueError("通知发送失败，请检查服务地址、网络和渠道配置") from None
    if not 200 <= status < 300:
        raise ValueError(f"Webhook 未接受通知（HTTP {status}）")
