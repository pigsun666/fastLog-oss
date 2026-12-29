"""Exercise public GitHub imports offline, using disposable deployment targets."""

import io
import tarfile
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
import test_release_flow as site
import test_stages as stages
from fastapi.testclient import TestClient
from test_release_flow import client as client
from test_release_flow import tokens as tokens
from test_stages import example as example

from fastlog import github

REPO = "demo/orders"
SHA = "a1" * 20


class GitHub:
    """In-memory GitHub responses. Any unexpected outbound request fails the test."""

    def __init__(self):
        self.commit = SHA
        self.data = site.archive(
            {
                "orders-main/docs/index.html": "first",
                "orders-main/docs/a.css": "style",
                "orders-main/docs-private/other.txt": "not a child of docs",
                "orders-main/api/main.py": "raise SystemExit(1)",
                "orders-main/api/requirements.lock": "",
            }
        )
        self.calls = []
        self.length = None
        self.on_download = None

    @contextmanager
    def get(self, host, path, *, sha=False):
        self.calls.append((host, path, sha))
        if host == "api.github.com" and sha:
            yield io.BytesIO(self.commit.encode())
        elif host == "api.github.com":
            yield io.BytesIO(b'[{"name":"main"},{"name":"release/v1"}]')
        else:
            assert host == "codeload.github.com" and not sha
            if self.on_download:
                self.on_download()
            stream = io.BytesIO(self.data)
            stream.getheader = lambda name: self.length
            yield stream


@pytest.fixture(autouse=True)
def remote(monkeypatch):
    server = GitHub()
    monkeypatch.setattr(github, "_get", server.get)
    return server


def request(c, app="portal", **changes):
    return {
        "app": app,
        "rev": site.state(c)["rev"],
        "repo": "https://github.com/demo/orders.git",
        "kind": "branch",
        "ref": "main",
        "directory": "docs",
        **changes,
    }


def fetch(c, plan, code=200, app="portal"):
    return site.post(c, "github/import", code, app=app, ticket=plan["ticket"])


@pytest.mark.parametrize(
    "kind,ref,path",
    [
        ("branch", "release/v1", "heads/release/v1"),
        ("tag", "release/v1", "tags/release/v1"),
        ("branch", "fix/#123", "heads/fix/%23123"),
        ("commit", SHA.upper(), SHA),
    ],
)
def test_resolve_named_or_exact_version(client, tmp_path, remote, kind, ref, path):
    target = site.configure_site(client, tmp_path)
    data = request(client, kind=kind, ref=ref)
    if kind != "commit":
        names = site.post(client, "github/refs", **data)["names"]
        assert names == ["main", "release/v1"]
        route = "branches" if kind == "branch" else "tags"
        assert remote.calls[-1][1] == f"/repos/{REPO}/{route}?per_page=100"
    plan = site.post(client, "github/resolve", **data)
    assert remote.calls[-1] == ("api.github.com", f"/repos/{REPO}/commits/{path}", True)
    assert plan["github"]["sha"] == SHA
    assert not target.exists() and not site.tasks(client)


def test_site_pinned_import_preview_publish_and_offline_replay(
    client, tmp_path, remote
):
    target = site.configure_site(client, tmp_path)
    plan = site.post(client, "github/resolve", **request(client))
    remote.commit = "b" * 40  # branch moves after review
    pkg = fetch(client, plan)
    assert remote.calls[-1] == ("codeload.github.com", f"/{REPO}/zip/{SHA}", False)
    assert len(remote.calls) == 2
    assert not pkg["published"] and pkg["entries"] == ["."]
    assert pkg["name"] == f"portal-{SHA[:12]}.zip"
    assert (
        pkg["github"]
        == plan["github"]
        == dict(repo=REPO, kind="branch", ref="main", sha=SHA, directory="docs")
    )
    fetch(client, plan, 409)
    preview = site.preview(client, pkg)
    assert preview["github"] == pkg["github"]
    site.execute(client, preview, 400, confirm="wrong")
    assert not site.tasks(client) and not target.exists()
    first = site.finish(client, site.execute(client, preview))
    assert first["github"] == pkg["github"] and first["sha"] == pkg["sha"]
    assert sorted(p.name for p in target.iterdir()) == ["a.css", "index.html"]
    assert (target / "index.html").read_text() == "first"
    local = site.upload(client, entries={"index.html": "second"})
    site.finish(client, site.execute(client, site.preview(client, local)))
    assert (target / "index.html").read_text() == "second"
    replay = site.finish(client, site.execute(client, site.preview(client, pkg)))
    assert replay["github"] == first["github"]
    assert (target / "index.html").read_text() == "first"
    assert len(remote.calls) == 2


def test_ticket_scope_expiration_and_permissions(
    client, tmp_path, tokens, remote, monkeypatch
):
    site.configure_site(client, tmp_path, feature=False)
    site.post(client, "github/resolve", 403, **request(client))
    assert not remote.calls
    site.settings(client, feature=True)
    data = request(client)
    plan = site.post(client, "github/resolve", **data)
    with closing(TestClient(client.app, headers=site.HEADERS)) as other:
        site.post(other, "login", token=tokens[1])
        site.post(other, "github/refs", 403, **data)
        site.post(other, "github/resolve", 403, **data)
        fetch(other, plan, 403)
        site.post(other, "login", token=tokens[0])
        fetch(other, plan, 409)
    fetch(client, plan, 409, app="other")
    monkeypatch.setattr(
        github, "time", SimpleNamespace(time=lambda: plan["expires"] + 1)
    )
    fetch(client, plan, 409)
    assert len(remote.calls) == 1


def test_configuration_change_during_download_cancels_import(client, tmp_path, remote):
    site.configure_site(client, tmp_path)
    plan = site.post(client, "github/resolve", **request(client))
    remote.on_download = lambda: site.settings(client, feature=False)
    fetch(client, plan, 409)
    assert not site.state(client)["feature"]
    assert not list(client.app.state.cfg.store.packages.iterdir())


def test_bad_inputs_and_unexpected_commit_never_download(client, tmp_path, remote):
    site.configure_site(client, tmp_path)
    for changes in [
        {"repo": "https://example.org/demo/orders"},
        {"repo": "https://user:password@github.com/demo/orders"},
        {"repo": "demo/orders?ref=branch"},
        {"directory": "../outside"},
        {"ref": "feature/../release"},
        {"kind": "commit", "ref": SHA[:12]},
    ]:
        site.post(client, "github/resolve", 400, **request(client, **changes))
    assert not remote.calls
    remote.commit = "c" * 40
    site.post(client, "github/resolve", 400, **request(client, kind="commit", ref=SHA))
    assert len(remote.calls) == 1


@pytest.mark.parametrize(
    "fault",
    [
        "length",
        "truncated",
        "stream_limit",
        "corrupt",
        "roots",
        "invalid_path",
        "no_index",
    ],
)
def test_invalid_archive_does_not_leave_a_package(
    client, tmp_path, remote, monkeypatch, fault
):
    target = site.configure_site(client, tmp_path)
    if fault == "length":
        remote.length = str(github.MAX_DOWNLOAD + 1)
    elif fault == "truncated":
        remote.length = str(len(remote.data) + 1)
    elif fault == "stream_limit":
        monkeypatch.setattr(github, "MAX_DOWNLOAD", len(remote.data) - 1)
    elif fault == "corrupt":
        remote.data = b"not a zip"
    elif fault == "roots":
        remote.data = site.archive({"one/docs/index.html": "x", "two/docs/a": "y"})
    elif fault == "invalid_path":
        remote.data = site.archive({"one/docs/../index.html": "x"})
    elif fault == "no_index":
        remote.data = site.archive({"one/docs/README": "no site"})
    plan = site.post(client, "github/resolve", **request(client))
    fetch(client, plan, 400)
    assert not list(client.app.state.cfg.store.packages.iterdir())
    assert not site.tasks(client) and not target.exists()


def test_repack_tar_keeps_only_chosen_directory_and_checks_size(remote, monkeypatch):
    source = {"directory": "docs"}
    out = io.BytesIO()
    github.repack(io.BytesIO(remote.data), out, source, "tar.gz", 1024**2)
    with tarfile.open(fileobj=out, mode="r:gz") as package:
        assert sorted(package.getnames()) == ["a.css", "index.html"]
        assert package.extractfile("index.html").read() == b"first"
    monkeypatch.setattr(github, "MAX_SOURCE", 2)
    with pytest.raises(ValueError):
        github.repack(io.BytesIO(remote.data), io.BytesIO(), source, "zip", 1024**2)


def test_python_version_is_not_commit_and_survives_restart(example, remote):
    home, app, live = example
    with stages.login(home) as c:
        stages.admin(c)
        stages.install(c, app)
        data = request(c, "orders", kind="tag", ref="v1.5.0", directory="api")
        plan = site.post(c, "github/resolve", **data)
        pkg = fetch(c, plan, app="orders")
        assert pkg["github"]["ref"] == "v1.5.0"
        site.post(c, "preview", 400, app="orders", action="prepare", package=pkg["id"])
        preview = stages.preview(c, "prepare", package=pkg["id"], version="1.5.0")
        assert preview["github"] == pkg["github"]
        prepared = stages.task(c, preview)
        assert prepared["github"] == pkg["github"]
        assert live["version"] == "1.4.2"
        site.post(c, "github/resolve", 400, **data)
    with stages.login(home) as c:
        stages.admin(c)
        candidate = site.state(c)["apps"][0]["candidate"]
        assert candidate["github"] == pkg["github"]
        switch = stages.preview(c, "switch", candidate=candidate["id"])
        assert switch["github"] == pkg["github"]
        switched = stages.task(c, switch, confirm="orders")
        assert switched["github"] == pkg["github"] and live["version"] == "1.5.0"
        back = stages.task(c, stages.preview(c, "rollback"), confirm="orders")
        assert not back.get("github") and live["version"] == "1.4.2"
        assert len(remote.calls) == 2


def test_rollback_identifies_previous_snapshot_not_outgoing_commit(example, remote):
    home, app, live = example
    with stages.login(home) as c:
        stages.admin(c)
        stages.install(c, app)
        for version, sha in (("1.5.0", SHA), ("1.6.0", "c" * 40)):
            remote.commit = sha
            data = request(c, "orders", directory="api")
            pkg = fetch(c, site.post(c, "github/resolve", **data), app="orders")
            prep = stages.preview(c, "prepare", package=pkg["id"], version=version)
            ready = stages.task(c, prep)
            switch = stages.preview(c, "switch", candidate=ready["id"])
            stages.task(c, switch, confirm="orders")
        rollback = stages.preview(c, "rollback")
        assert rollback["github"]["sha"] == SHA
        result = stages.task(c, rollback, confirm="orders")
        assert result["github"]["sha"] == SHA and live["version"] == "1.5.0"
