"""Read-only contracts using disposable files and in-process SFTP."""

import os
from copy import deepcopy

import pytest
from test_discovery import client as client
from test_logs_sftp import remote as remote

from fastlog import caddy, schema
from fastlog.caddy_routes import MAX_CONFIG

posix = pytest.mark.skipif(os.name == "nt", reason="Native POSIX file descriptors")


def inspect(c, code=200, **kwargs):
    result = c.post("/api/caddy", json={"rev": c.app.state.cfg.rev(), **kwargs})
    assert result.status_code == code, result.text
    assert "PRIVATE" not in result.text
    return result.json()


def server(path):
    return dict(source="server", path=str(path), host="local", account=schema.LOCAL)


def test_access_and_example_never_change_instance(client):
    before = client.get("/api/state").json()
    assert before["caddyView"]
    data = inspect(client, source="example")
    assert data["routes"] and all(not row["matches"] for row in data["routes"])
    inspect(client, 409, source="example", rev="old")
    inspect(client, 400, source="example", path="Caddyfile")
    inspect(client, 400, source="copy", host="absent", text=":80 { file_server }")
    inspect(client, 400, source="copy", text="PRIVATE")
    inspect(client, 400, source="copy", text="字" * (MAX_CONFIG // 3 + 1))
    assert client.get("/api/state").json() == before
    client.cookies.clear()
    inspect(client, 401, source="example")
    token = os.environ["FASTLOG_OSS_VIEWER_TOKEN"]
    client.post("/api/login", json={"token": token})
    assert "caddyView" not in client.get("/api/state").json()
    inspect(client, 403, source="copy", text=":80 { file_server }")
    inspect(client, 403, **server("/test/Caddyfile"))


def test_only_candidates_on_selected_host_and_no_implicit_port(client):
    cfg = client.app.state.cfg
    base = dict(
        mode="python", name="订单", host="local", env="测试", probe="http", port=8080
    )
    cfg.current()["apps"] = [
        dict(base, id="a"),
        dict(base, id="b", probe="tcp"),
        dict(base, id="default", probe="none"),
        dict(base, id="elsewhere", host="elsewhere"),
        dict(base, id="watch", mode="none"),
        dict(base, id="shop", mode="site", first=True, parent="/srv", leaf="shop"),
        dict(
            base,
            id="stack",
            mode="compose",
            port=8181,
            runtime={"service": "api", "project": "shop"},
        ),
    ]
    text = """api.example.test {
    reverse_proxy /v1/* localhost:8080
    reverse_proxy /v2/* api:8080
    reverse_proxy /other/* other.test:8080
    reverse_proxy /stack/* [::1]:8181
    root * /srv/shop
    file_server
}
"""
    before = deepcopy(cfg.current())
    data = inspect(client, source="copy", text=text)
    assert all(not r["matches"] for r in data["routes"])
    rows = inspect(client, source="copy", host="local", text=text)["routes"]
    assert [[m["id"] for m in row["matches"]] for row in rows] == [
        ["a", "b"],
        ["stack"],
        [],
        ["stack"],
        ["shop"],
    ]
    assert "服务名" in rows[1]["matches"][0]["reason"]
    assert "端口" in rows[3]["matches"][0]["reason"]
    assert cfg.current() == before


@posix
def test_reads_one_regular_file_without_following_imports(
    client, tmp_path, monkeypatch
):
    cfg = client.app.state.cfg
    root = tmp_path.resolve()
    f = root / "Caddyfile"
    f.write_text(
        "import PRIVATE.caddy\n"
        + "# notes\n" * 3000
        + "demo.example.org {\n reverse_proxy localhost:8101\n}\n"
    )
    (root / "PRIVATE.caddy").write_text("extra.test { reverse_proxy PRIVATE:8080 }")
    data = server(f)
    before = f.read_bytes()
    state = client.get("/api/state").json()
    report = inspect(client, **data)
    assert len(report["routes"]) == 1 and report["warnings"]
    assert report["routes"][0]["backend"] == "localhost:8101"
    assert client.get("/api/state").json() == state
    assert f.read_bytes() == before

    for changed in [
        dict(account="unknown"),
        dict(host="other"),
        dict(path="Caddyfile"),
        dict(path=str(root) + "/../Caddyfile"),
        dict(path=str(cfg.store.home / "Caddyfile")),
        dict(path=str(root / "secret.key")),
        dict(path=str(root / "absent.caddy")),
    ]:
        inspect(client, 400, **{**data, **changed})
    (root / "link.caddy").symlink_to(f)
    (root / "alias").symlink_to(root)
    os.mkfifo(root / "pipe.caddy")
    for name in ["link.caddy", "alias/Caddyfile", "pipe.caddy"]:
        inspect(client, 400, **server(root / name))
    f.write_bytes(b"#" * (MAX_CONFIG + 1))
    inspect(client, 400, **data)
    f.write_bytes(b"\xff\xfd")
    inspect(client, 400, **data)

    def changed_during_read(*_):
        cfg.access_revision = b"another revision"
        return "demo.test { reverse_proxy localhost:8000 }"

    monkeypatch.setattr(caddy, "_read", changed_during_read)
    inspect(client, 409, **data)


@posix
def test_sftp_no_commands_or_onboarding_changes(client, remote):
    _, host, _, root, state = remote
    host["os"] = "Linux"
    client.app.state.cfg.current()["hosts"].append(host)
    path = root / "shop"
    path.mkdir()
    (path / "Caddyfile").write_text("shop.example.org { reverse_proxy 127.0.0.1:8020 }")
    data = dict(
        source="server", path="/logs/shop/Caddyfile", host=host["id"], account="logs"
    )
    result = inspect(client, **data)
    assert result["routes"][0]["backend"] == "127.0.0.1:8020"
    state["offline"] = True
    inspect(client, 400, **data)
    assert inspect(
        client, source="copy", host=host["id"], text="a.test { file_server }"
    )["routes"]
    assert not client.app.state.adoption.access["sourceRoot"]
