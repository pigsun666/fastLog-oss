"""Exercise only temporary application siblings owned by the release queue."""

from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_engine_ssh import target as target
from test_file_backups import deploy, restore, snapshot
from test_release_flow import (
    HEADERS,
    OLD,
    execute,
    finish,
    post,
    run_cleanup,
    settings,
    state,
)
from test_release_flow import client as client
from test_release_flow import tokens as tokens


def copies(c, root, count=3):
    site = deploy(c, root)
    queue = c.app.state.releases
    items = []
    for n in range(count):
        (site / "index.html").write_text(str(n))
        row = finish(c, execute(c, snapshot(c)))
        queue.persist({**queue.tasks[row["id"]], "end": OLD})
        items.append(row)
    return site, items


def clean(c, plan=None, code=200, confirm="portal", **extra):
    action = "cleanup" if plan else "cleanup_preview"
    return post(
        c,
        "file-backups",
        code,
        action=action,
        rev=state(c)["rev"],
        app="portal",
        plan=plan or "",
        confirm=confirm,
        **extra,
    )


def test_only_confirmed_file_copies_are_removed(client, tmp_path, tokens):
    site, rows = copies(client, tmp_path)
    unrelated = site.with_name("portal.backup-unknown")
    unrelated.mkdir()
    (unrelated / "info").write_text("not owned")
    settings(client, settings={"keep": 1})
    run_cleanup(client)
    assert all(Path(r["backup"]).is_dir() for r in rows)
    preview = clean(client)
    assert [i["id"] for i in preview["items"]] == [rows[0]["id"]]
    assert len(preview["retained"]) == 2
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        post(other, "login", token=tokens[1])
        post(
            other,
            "file-backups",
            403,
            app="portal",
            rev=state(client)["rev"],
            action="cleanup_preview",
        )
        post(other, "login", token=tokens[0])
        clean(other, preview["plan"], 409)
    clean(client, preview["plan"], 400, confirm="")
    clean(client, preview["plan"], 400, path=str(site))
    assert clean(client, preview["plan"])["count"] == 1
    clean(client, preview["plan"], 409)
    assert not Path(rows[0]["backup"]).exists()
    assert not clean(client)["items"]
    removed = client.get("/api/tasks/" + rows[0]["id"]).json()
    assert removed["backupRemoved"] and not removed["canRestore"]
    assert (site / "index.html").read_text() == "2"
    assert (unrelated / "info").read_text() == "not owned"
    assert all(Path(r["backup"]).is_dir() for r in rows[1:])


@pytest.mark.parametrize(
    "change", ["held", "corrupt", "missing", "policy", "overlap", "expires"]
)
def test_changed_or_protected_file_backups_survive(client, tmp_path, change):
    site, rows = copies(client, tmp_path)
    preview = clean(client)
    assert len(preview["items"]) == 1
    queue = client.app.state.releases
    if change == "held":
        restore(client, rows[0])
    elif change == "corrupt":
        (Path(rows[-1]["backup"]) / "env.js").write_text("oops")
    elif change == "missing":
        Path(rows[-1]["backup"]).rename(site.with_name("moved"))
    elif change == "policy":
        settings(client, settings={"keep": 5})
    elif change == "overlap":
        other = dict(
            queue.cfg.doc["apps"][0],
            id="newsite",
            name="Another",
            first=False,
            path=rows[0]["backup"],
            parent="",
            leaf="",
        )
        post(
            client,
            "config",
            rev=state(client)["rev"],
            action="apply",
            kind="apps",
            creating=True,
            item=other,
        )
    else:
        queue.file_plans[preview["plan"]]["expires"] = 0
    clean(client, preview["plan"], 409)
    if change != "expires":
        assert not clean(client)["items"]
    assert (Path(rows[0]["backup"]) / "index.html").read_text() == "0"
    assert (site / "index.html").read_text() == "2"


def test_restore_does_not_revive_old_release_preview(client, tmp_path):
    deploy(client, tmp_path)
    stale = snapshot(client)
    rev = state(client)["rev"]
    post(client, "config-backups", rev=rev, action="create")
    settings(client, feature=False)
    ident = client.get("/api/config-backups").json()["items"][0]["id"]
    plan = post(
        client, "config-backups", rev=state(client)["rev"], action="preview", id=ident
    )
    post(
        client,
        "config-backups",
        rev=state(client)["rev"],
        action="restore",
        plan=plan["plan"],
        confirm="恢复配置",
    )
    assert state(client)["feature"] and state(client)["rev"] != rev
    execute(client, stale, 409)


def test_same_ssh_target_round_trip_then_scoped_cleanup(
    target, tmp_path, tokens, monkeypatch
):
    from test_release_flow import session

    from fastlog import schema

    monkeypatch.setattr(schema, "platform", lambda: "linux")
    root, remote = target
    site = root / "shop"
    site.mkdir()
    (site / "index.html").write_text("zero")
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        settings(c, feature=True)
        q = c.app.state.releases
        host = dict(
            id="fake",
            name="SFTP",
            os="Linux",
            transport="ssh",
            ip="test.invalid",
            port=22,
            credentials={
                "deploy": {
                    "username": "fixture",
                    "password_env": "FASTLOG_OSS_SSH_TEST",
                }
            },
            accounts=["deploy"],
            known_hosts=str(tmp_path / "hosts"),
        )
        q.cfg.doc["hosts"].append(host)
        q.cfg.current()["hosts"].append(host)
        app = dict(
            id="portal",
            name="演练",
            env="生产",
            host="fake",
            account="deploy",
            mode="site",
            path="/test/shop",
            publish=True,
            pattern="portal-*.zip",
            filename="portal.zip",
        )
        post(
            c,
            "config",
            rev=state(c)["rev"],
            action="apply",
            kind="apps",
            creating=True,
            item=app,
        )
        first = finish(c, execute(c, snapshot(c)))
        (site / "index.html").write_text("one")
        second = finish(c, execute(c, restore(c, first)))
        assert (site / "index.html").read_text() == "zero"
        third = finish(c, execute(c, snapshot(c)))
        for row in [first, second, third]:
            q.persist({**q.tasks[row["id"]], "end": OLD})
        plan = clean(c)
        assert len(plan["items"]) == 1 and plan["items"][0]["id"] == first["id"]
        remote["mount"] = first["backup"]
        clean(c, plan["plan"], 409)
        assert not clean(c)["items"]
        remote.pop("mount")
        assert clean(c, clean(c)["plan"]) == {"count": 1}
        assert not (root / Path(first["backup"]).name).exists()
        assert (site / "index.html").read_text() == "zero"
        assert not remote["actions"]
