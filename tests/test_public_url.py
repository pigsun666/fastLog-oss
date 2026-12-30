"""No tests here contact DNS, a website or a deployment host."""

import socket
import ssl
from types import SimpleNamespace

import pytest

from fastlog import config, monitor, public_url, schema, storage


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTLOG_OSS_HOME", str(tmp_path / "instance"))
    monkeypatch.setattr(schema, "platform", lambda: "linux")
    monkeypatch.setattr(config, "platform", lambda: "linux")
    monkeypatch.setattr(public_url.psutil, "net_if_addrs", lambda: {})
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **k: pytest.fail("unexpected DNS")
    )
    monkeypatch.setattr(
        public_url, "_connect", lambda *a: pytest.fail("unexpected request")
    )
    return config.Config(storage.Storage())


def app(**kw):
    return dict(
        dict(
            id="public",
            name="Website",
            host="local",
            monitor=True,
            probe="url",
            url="https://site.example/health",
        ),
        **kw,
    )


def submit(cfg, item, action="check", **kwargs):
    return cfg.handle(
        dict(
            rev=cfg.rev(),
            action=action,
            kind="apps",
            item=item,
            creating=True,
            **kwargs,
        ),
        {"role": "admin"},
    )


def row(ip, port=443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return family, socket.SOCK_STREAM, 6, "", (ip, port)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "https://a.local",
        "ftp://www.example/",
        "http://127.0.0.1/",
        "http://localhost/",
        "https://[::1]/",
        "https://site.example:8443/",
        "https://user@site.example/",
        "https://site.example//other.example",
        "https://site.example/a?x=y",
        "https://site.example/abc#skip",
        "https://site.example/a\\b",
        "https://site.example/abc\n",
    ],
)
def test_url_requires_a_plain_public_name(cfg, url):
    with pytest.raises(ValueError, match="网址|公开"):
        submit(cfg, app(url=url))


@pytest.mark.parametrize(
    "fields",
    [
        {"mode": "site"},
        {"mode": "python"},
        {"publish": True},
        {"control": True},
        {"version": "/build"},
        {"probe": "tcp"},
    ],
)
def test_only_observation_is_allowed(cfg, fields):
    with pytest.raises(ValueError, match="网址"):
        submit(cfg, app(**fields))


@pytest.mark.parametrize(
    "special",
    [
        "127.0.0.1",
        "10.0.1.1",
        "169.254.169.254",
        "192.168.42.5",
        "100.64.0.1",
        "224.1.0.1",
        "168.63.129.16",
        "192.0.0.9",
        "::1",
        "::ffff:127.0.0.1",
        "64:ff9b::1",
        "fe80::5",
        "2002:7f00:1::",
    ],
)
def test_block_nonpublic_mixed_responses_on_preview_apply_and_monitor(
    cfg, monkeypatch, special
):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **k: [row("93.184.216.34"), row(special)]
    )
    for action in ("check", "apply"):
        with pytest.raises(ValueError, match="公开网站"):
            submit(cfg, app(), action)
    assert cfg.current()["apps"] == []
    assert monitor._probe(app(), {}, 1)[:2] == ("failed", None)


def test_block_local_interface_and_dns_failure(cfg, monkeypatch):
    interface = SimpleNamespace(family=socket.AF_INET, address="93.184.216.34")
    monkeypatch.setattr(
        public_url.psutil, "net_if_addrs", lambda: {"iface": [interface]}
    )
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [row(interface.address)])
    with pytest.raises(ValueError, match="公开网站"):
        submit(cfg, app())

    def dns_fail(*args, **kwargs):
        raise socket.gaierror()

    monkeypatch.setattr(socket, "getaddrinfo", dns_fail)
    with pytest.raises(ValueError, match="域名"):
        submit(cfg, app())


def test_pin_numeric_address_across_connection_fallback(monkeypatch):
    seen = []

    class FakeSocket:
        def __init__(self, *args):
            pass

        def settimeout(self, timeout):
            assert timeout > 0

        def connect(self, address):
            seen.append(address)
            if len(seen) == 1:
                raise OSError

        def close(self):
            seen.append("closed")

    monkeypatch.setattr(socket, "socket", FakeSocket)
    rows = [row("93.184.216.34"), row("93.184.216.35")]
    public_url._connect(rows, public_url._deadline(1))
    assert seen == [("93.184.216.34", 443), "closed", ("93.184.216.35", 443)]


@pytest.mark.parametrize("status", [200, 302, 404])
def test_check_and_save_revalidate_each_time_without_exposing_response(
    cfg, monkeypatch, status
):
    lookups, tls_names, peers = [], [], []

    def lookup(name, port, **kw):
        lookups.append((name, port))
        return [row("93.184.216.34")]

    def connect(rows, deadline):
        assert rows == [row("93.184.216.34")]
        client, server = socket.socketpair()
        peers.append(server)
        server.settimeout(1)
        server.sendall(
            (
                f"HTTP/1.1 {status} Result\r\nLocation: https://other.example/\r\n"
                "Content-Length: 7\r\nConnection: close\r\n\r\nprivate"
            ).encode()
        )
        return client

    def wrap(sock, server_hostname):
        tls_names.append(server_hostname)
        return sock

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(public_url, "_connect", connect)
    monkeypatch.setattr(
        ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=wrap)
    )
    try:
        result = submit(cfg, app())
        assert result["url_result"]["http"] == status
        assert result["url_result"]["ok"] == (status == 200)
        assert not cfg.doc["apps"]
        assert "private" not in str(result) and "other.example" not in str(result)
        if status == 302:
            assert "跳转" in result["url_result"]["health"]
        assert peers[0].recv(1024).startswith(b"GET /health HTTP/1.1\r\n")
        assert len(peers) == 1
        submit(cfg, app(), "apply")
        assert len(peers) == 1
        loaded = config.Config(cfg.store).current()
        item, host = next(monitor._targets({**loaded, "runtime": "docker"}))
        assert not item["publish"] and not item["control"]
        assert item["url"] == app()["url"]
        assert monitor._service(item, host)["http"] == status
        assert len(peers) == 2 and tls_names == ["site.example"] * 2
        assert lookups == [("site.example.", 443)] * 3
    finally:
        for peer in peers:
            peer.close()


def test_existing_local_http_only_checked_on_request(cfg, monkeypatch):
    item = app(probe="http", url=None, port=9000, health="/ready")

    def check(a, h, timeout):
        assert h["id"] == "local" and a["health"] == "/ready" and "url" not in a
        return "ok", 200, "HTTP 200"

    monkeypatch.setattr(monitor, "_probe", check)
    assert "url_result" not in submit(cfg, item)
    assert submit(cfg, item, check_address=True)["url_result"]["ok"]
    submit(cfg, item, "apply")
    assert "url" not in cfg.doc["apps"][0]


@pytest.mark.parametrize(
    "status, path, expected",
    [(200, "/version", "2.0"), (200, "", ""), (404, "/version", "")],
)
def test_preview_version_requires_explicit_path_and_working_http(
    cfg, monkeypatch, status, path, expected
):
    calls = []

    def version(a, h):
        calls.append(a["version"])
        return "2.0"

    monkeypatch.setattr(monitor, "version", version)
    monkeypatch.setattr(monitor, "_probe", lambda *args: ("ok", status, "HTTP"))
    item = app(probe="http", url=None, version=path)
    result = submit(cfg, item, check_address=True)["url_result"]
    assert result["version"] == expected
    assert calls == (["/version"] if expected else [])


def test_disable_does_not_require_network(cfg, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", lambda *a, **k: [row("93.184.216.34")])
        submit(cfg, app(), "apply")

    for action in ("check", "apply"):
        result = cfg.handle(
            dict(rev=cfg.rev(), action=action, kind="apps", item=app(monitor=False)),
            {"role": "admin"},
        )
        assert "url_result" not in result
    assert cfg.current()["apps"][0]["monitor"] is False


def test_certificate_failure_is_not_a_success(cfg, monkeypatch):
    def reject(*args, **kwargs):
        raise ssl.SSLCertVerificationError()

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [row("93.184.216.34")])
    monkeypatch.setattr(
        ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=reject)
    )
    client, peer = socket.socketpair()
    try:
        monkeypatch.setattr(public_url, "_connect", lambda *args: client)
        outcome = submit(cfg, app())["url_result"]
        assert not outcome["ok"] and "证书" in outcome["health"]
        assert outcome["http"] is None and not outcome["version"]
    finally:
        peer.close()
        client.close()


def test_timeout_never_grows_on_same_clock_tick(monkeypatch):
    now = 8_002_000_000  # (8.002 + 8) - 8.002 exceeds 8 with float timestamps
    monkeypatch.setattr(public_url, "time", SimpleNamespace(monotonic_ns=lambda: now))
    deadline = public_url._deadline(8)
    assert public_url._remaining(deadline) == 8
    now += 1
    assert public_url._remaining(deadline) == 7.999999999
    now += 7_999_999_999
    with pytest.raises(TimeoutError):
        public_url._remaining(deadline)
