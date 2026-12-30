"""Exercise both notification protocols without looking up or contacting a server."""

import json
import socket
import ssl
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace

import pytest

from fastlog import notifications as notify
from fastlog import public_url

ENV = {
    "WEBHOOK": "https://hook.example/alerts?key=demo-private",
    "SMTP_HOST": "smtp.example",
    "SMTP_USER": "demo-user",
    "SMTP_PASSWORD": "demo-password",
    "FROM": "noreply@example.com",
    "TO": "operator+demo@example.com",
}
PAYLOAD = dict(
    id="demo-123",
    event="test",
    title="FastLog 测试",
    message="模拟订单接口已恢复",
    at="2026-12-29T09:00:00+00:00",
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in [*ENV, "SMTP_PORT"]:
        monkeypatch.delenv(notify.PREFIX + name, raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("External network access is forbidden in notification tests")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(public_url, "_connect", forbidden)


@pytest.fixture
def configured(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(notify.PREFIX + key, value)


@pytest.fixture
def transport(monkeypatch, configured):
    lookups, tls, peers = [], [], []
    replies = []

    def resolve(host, port):
        lookups.append((host, port))
        return [("approved", host, port)]

    def connect(rows, deadline):
        assert rows == [("approved", *lookups[-1])]
        client, peer = socket.socketpair()
        peer.settimeout(1)
        peers.append(peer)
        peer.sendall(replies.pop(0))
        return client

    def wrap(client, server_hostname):
        assert 0 < client.gettimeout() <= notify.TIMEOUT
        tls.append(server_hostname)
        return client

    def request():
        out = bytearray()
        while block := peers[-1].recv(4096):
            out.extend(block)
        return bytes(out)

    monkeypatch.setattr(public_url, "resolve", resolve)
    monkeypatch.setattr(public_url, "_connect", connect)
    monkeypatch.setattr(
        ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=wrap)
    )
    try:
        yield SimpleNamespace(
            lookups=lookups, tls=tls, replies=replies, request=request
        )
    finally:
        for peer in peers:
            peer.close()


def test_empty_channels_do_not_connect():
    status = notify.channels()
    assert set(status) == {"email", "webhook"}
    for channel, item in status.items():
        assert not item["configured"] and notify.PREFIX in item["hint"]
        with pytest.raises(ValueError, match=notify.PREFIX):
            notify.send(channel, PAYLOAD)


def test_status_is_local_and_never_discloses_addresses(configured):
    status = notify.channels()
    assert all(row["configured"] for row in status.values())
    assert all(value not in str(status) for value in ENV.values())


@pytest.mark.parametrize(
    "key,bad",
    [
        ("WEBHOOK", "http://hooks.example/post"),
        ("WEBHOOK", "https://127.0.0.1/post"),
        ("WEBHOOK", "https://user:secret@hooks.example/foo"),
        ("WEBHOOK", "https://hooks.example:8080/post"),
        ("WEBHOOK", "https://hooks.example/post?key=demo-private#fragment"),
        ("WEBHOOK", "https://hooks.example/post?key=demo-private\r\nX-More:secret"),
        ("SMTP_HOST", "smtp.example:465"),
        ("SMTP_HOST", "localhost"),
        ("SMTP_PORT", "0"),
        ("SMTP_PORT", "65536"),
        ("SMTP_USER", "bad\nname"),
        ("SMTP_PASSWORD", "bad\r\nvalue"),
        ("TO", "a@example.org,b@example.org"),
        ("TO", "User <a@example.org>"),
        ("FROM", "b@example.com\nBcc:a@example.com"),
    ],
)
def test_invalid_channel_has_safe_hint_and_cannot_send(
    configured, monkeypatch, key, bad
):
    monkeypatch.setenv(notify.PREFIX + key, bad)
    channel = "webhook" if key == "WEBHOOK" else "email"
    status = notify.channels()[channel]
    assert not status["configured"] and status["hint"]
    with pytest.raises(ValueError) as exc:
        notify.send(channel, PAYLOAD)
    assert str(exc.value) == status["hint"] and "demo-private" not in status["hint"]
    assert "example" not in status["hint"]


@pytest.mark.parametrize("channel", ["webhook", "email"])
def test_never_contact_a_non_public_target(configured, monkeypatch, channel):
    def private(host, port, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", private)
    monkeypatch.setattr(public_url.psutil, "net_if_addrs", lambda: {})
    with pytest.raises(ValueError, match="通知发送失败"):
        notify.send(channel, PAYLOAD)


def test_json_posts_pin_tls_address_every_time_and_send_only_approved_values(transport):
    for event in ("test", "firing", "resolved"):
        item = dict(PAYLOAD, event=event)
        transport.replies.append(b"HTTP/1.1 204 Accepted\r\nConnection: close\r\n\r\n")
        assert notify.send("webhook", item) is None
        head, body = transport.request().split(b"\r\n\r\n", 1)
        assert head.startswith(b"POST /alerts?key=demo-private HTTP/1.1\r\n")
        assert b"Host: hook.example" in head and b"application/json" in head
        assert json.loads(body) == item
    assert transport.tls == ["hook.example"] * 3
    assert transport.lookups == [("hook.example", 443)] * 3


@pytest.mark.parametrize("status", [301, 307, 400, 503])
def test_no_redirect_or_response_content(transport, status):
    transport.replies.append(
        f"HTTP/1.1 {status} private\r\nLocation: https://private.example\r\nContent-Length: 7\r\n\r\nprivate".encode()
    )
    with pytest.raises(ValueError) as exc:
        notify.send("webhook", PAYLOAD)
    assert str(status) in str(exc.value)
    assert "private" not in str(exc.value) and len(transport.lookups) == 1


@pytest.mark.parametrize("port", [465, 2465])
def test_real_smtp_protocol_over_fake_tls_single_recipient(
    transport, monkeypatch, port
):
    if port != 465:
        monkeypatch.setenv(notify.PREFIX + "SMTP_PORT", str(port))
    transport.replies.append(
        b"220 hello\r\n250-host\r\n250 AUTH PLAIN\r\n235 accepted\r\n"
        b"250 sender\r\n250 recipient\r\n354 data\r\n250 delivered\r\n221 bye\r\n"
    )
    assert notify.send("email", PAYLOAD) is None
    assert transport.lookups == [("smtp.example", port)] and transport.tls == [
        "smtp.example"
    ]
    envelope, body = transport.request().split(b"data\r\n", 1)
    assert b"AUTH PLAIN" in envelope
    assert b"mail FROM:<noreply@example.com>" in envelope
    assert (
        envelope.count(b"rcpt TO:") == 1
        and b"rcpt TO:<operator+demo@example.com>" in envelope
    )
    message = BytesParser(policy=policy.default).parsebytes(body.split(b"\r\n.\r\n")[0])
    assert message["Subject"] == PAYLOAD["title"]
    assert message["From"] == ENV["FROM"] and message["To"] == ENV["TO"]
    for field in ("message", "id", "at"):
        assert PAYLOAD[field] in message.get_content()
    assert "demo-password" not in str(message)


def test_login_rejection_redacts_remote_diagnostic(transport):
    transport.replies.append(
        b"220 hi\r\n250-hello\r\n250 AUTH PLAIN\r\n535 demo-password\r\n"
    )
    with pytest.raises(ValueError, match="邮件登录失败") as exc:
        notify.send("email", PAYLOAD)
    assert "demo-password" not in str(exc.value)
    assert b"mail FROM" not in transport.request()


@pytest.mark.parametrize("channel", ["webhook", "email"])
@pytest.mark.parametrize(
    "problem", [TimeoutError, ssl.SSLCertVerificationError, OSError]
)
def test_network_failure_hides_server_detail(transport, monkeypatch, problem, channel):
    def fail(*args):
        raise problem("demo-private")

    monkeypatch.setattr(public_url, "_connect", fail)
    with pytest.raises(ValueError) as exc:
        notify.send(channel, PAYLOAD)
    assert "demo-private" not in str(exc.value)


@pytest.mark.parametrize(
    "extra",
    [
        {"title": "bad\nBcc: author@example.com"},
        {"token": "not allowed"},
        {"event": "other"},
        {"id": None},
    ],
)
def test_payload_is_bounded_and_header_safe(configured, extra):
    with pytest.raises(ValueError, match="通知内容"):
        notify.send("email", {**PAYLOAD, **extra})
