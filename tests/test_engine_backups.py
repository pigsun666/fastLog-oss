"""File recovery rehearsals with local temporary trees and simulated services."""

import os
import stat
from pathlib import Path

import pytest
from test_engine import LOCAL, POSIX, WINDOWS, NativeService, jar_app, site, work

from fastlog import engine
from fastlog.packages import fingerprint

MAC = {**LOCAL, "os": "macOS"}


def save(app, host, key="snapshot", note=print):
    check = engine.check(app, host)
    assert check["hostKey"] == ""
    return Path(engine.snapshot(app, host, key, note, signature=check["fingerprint"]))


@pytest.mark.parametrize("host", [LOCAL, MAC, WINDOWS])
def test_snapshot_and_restore_are_exact_and_keep_both_generations(tmp_path, host):
    root = tmp_path.resolve()
    app = site(root)
    live = root / "web"
    (live / "assets" / "empty").mkdir(parents=True)
    (live / "index.html").write_bytes(b"v1")
    (live / "assets" / "one").write_bytes(b"3")
    (live / "env.js").write_bytes(b"old")
    app["keep"] = [{"path": "env.js", "kind": "文件", "must": True}]
    (live / "assets").chmod(0o750)
    (live / "env.js").chmod(0o640)
    before = engine.check(app, host)["fingerprint"]
    backup = save(app, host)
    assert backup == root / "web.backup-snapshot"
    assert engine.check(app, host)["fingerprint"] == before
    assert not (live / "env.js").samefile(backup / "env.js")
    info = engine.backup_info(app, host, backup, live=True)
    assert info["files"] == 3 and info["bytes"] == 6
    assert info["liveSha"] == info["sha"] and info["hostKey"] == ""
    if host == WINDOWS:
        assert info["sha"] == fingerprint(backup)
    with pytest.raises(engine.DeployError, match="已存在"):
        save(app, host)
    (live / "index.html").write_bytes(b"v2")
    (live / "assets" / "one").unlink()
    (live / "env.js").write_bytes(b"current")
    (live / "new").write_bytes(b"new")
    info = engine.backup_info(app, host, backup, live=True)
    assert info["liveSha"] != info["sha"]
    assert info["changes"]["samples"] == {
        "added": ["assets/one"],
        "removed": ["new"],
        "replaced": ["env.js", "index.html"],
        "preserved": [],
    }
    latest = Path(
        engine.restore(
            app,
            host,
            backup,
            work(root, "go"),
            "go",
            print,
            lambda: None,
            expected=info["sha"],
            live_sha=info["liveSha"],
        )
    )
    assert (latest / "env.js").read_bytes() == b"current"
    assert (live / "env.js").read_bytes() == (backup / "env.js").read_bytes() == b"old"
    assert (live / "assets" / "empty").is_dir()
    assert (live / "assets" / "one").read_bytes() == b"3"
    assert not (live / "new").exists()
    assert engine.backup_info(app, host, latest)["sha"] == info["liveSha"]
    if os.name != "nt":
        assert stat.S_IMODE((live / "assets").stat().st_mode) == 0o750
        assert stat.S_IMODE((live / "env.js").stat().st_mode) == 0o640


def test_snapshot_rejects_unbuilt_site_stale_signature_and_mid_copy_change(tmp_path):
    root = tmp_path.resolve()
    app = site(root)
    with pytest.raises(engine.DeployError, match="尚未建站"):
        save(app, LOCAL)
    live = root / "web"
    live.mkdir()
    index = live / "index.html"
    index.write_bytes(b"v1")
    before = engine.check(app, LOCAL)["fingerprint"]
    index.write_bytes(b"v2")
    with pytest.raises(engine.DeployError, match="已变化"):
        engine.snapshot(app, LOCAL, "test", print, signature=before)
    with pytest.raises(engine.DeployError, match="不一致"):
        save(app, LOCAL, note=lambda msg: index.write_bytes(b"v3"))
    assert not list(root.glob("web.backup-*"))
    assert index.read_bytes() == b"v3"
    with pytest.raises(engine.DeployError, match="任务编号"):
        save(app, LOCAL, "../unsafe")
    with pytest.raises(engine.DeployError, match="仅支持"):
        engine.snapshot({**app, "mode": "shell"}, LOCAL, "bad", print, signature="")


@POSIX
def test_verify_rejects_links_and_catches_permission_or_nested_content_changes(
    tmp_path,
):
    root = tmp_path.resolve()
    app = site(root)
    live = root / "web"
    (live / "data").mkdir(parents=True)
    (live / "index.html").write_bytes(b"page")
    nested = live / "data" / "another.txt"
    nested.write_bytes(b"111")
    backup = save(app, LOCAL)
    info = engine.backup_info(app, LOCAL, backup, live=True)
    before = engine.check(app, LOCAL)["fingerprint"]
    stamp = nested.stat().st_mtime_ns
    nested.write_bytes(b"222")
    os.utime(nested, ns=(stamp, stamp))
    assert engine.check(app, LOCAL)["fingerprint"] == before
    with pytest.raises(engine.DeployError, match="在线站点内容已变化"):
        engine.restore(
            app,
            LOCAL,
            backup,
            work(root, "live"),
            "live",
            print,
            lambda: None,
            expected=info["sha"],
            live_sha=info["liveSha"],
        )
    (backup / "data").chmod(0o701)
    assert engine.backup_info(app, LOCAL, backup)["sha"] != info["sha"]
    with pytest.raises(engine.DeployError, match="备份内容已变化"):
        engine.restore(
            app,
            LOCAL,
            backup,
            work(root, "changed"),
            "changed",
            print,
            lambda: None,
            expected=info["sha"],
        )
    assert nested.read_bytes() == b"222"
    (backup / "link").symlink_to(nested)
    with pytest.raises(ValueError, match="链接"):
        engine.backup_info(app, LOCAL, backup)
    (backup / "link").unlink()
    os.link(nested, backup / "hard")
    with pytest.raises(ValueError, match="普通文件"):
        engine.backup_info(app, LOCAL, backup)


def test_restoring_site_rolls_back_on_probe_failure(tmp_path):
    root = tmp_path.resolve()
    app = site(root)
    live = root / "web"
    live.mkdir()
    index = live / "index.html"
    index.write_bytes(b"v1")
    backup = save(app, LOCAL)
    index.write_bytes(b"v2")
    info = engine.backup_info(app, LOCAL, backup, live=True)
    seen = []

    def verify():
        seen.append(index.read_bytes())
        if len(seen) == 1:
            raise RuntimeError("offline")

    with pytest.raises(engine.DeployError) as err:
        engine.restore(
            app,
            LOCAL,
            backup,
            work(root, "restore"),
            "restore",
            print,
            verify,
            expected=info["sha"],
            live_sha=info["liveSha"],
        )
    assert seen == [b"v1", b"v2"]
    assert err.value.recovery == "restored"
    assert index.read_bytes() == b"v2" and (backup / "index.html").read_bytes() == b"v1"


@pytest.mark.parametrize(("mode", "host"), [("systemd", LOCAL), ("win", WINDOWS)])
def test_jar_snapshot_keeps_service_up_and_only_switches_a_verified_source(
    tmp_path, monkeypatch, mode, host
):
    root = tmp_path.resolve()
    app, live, _ = jar_app(root, mode)
    service = NativeService(monkeypatch, mode, live)
    app.update(sudo=service.sudo)
    backup = save(app, host)
    live.write_bytes(b"later")
    info = engine.backup_info(app, host, backup, live=True)
    assert info["sha"] == fingerprint(backup)
    assert info["liveSha"] == fingerprint(live)
    assert info["files"] == 1 and info["changes"] is None and info["bytes"] == 8
    for key, expected, current in (
        ("old", "wrong", info["liveSha"]),
        ("other", info["sha"], "wrong"),
    ):
        with pytest.raises(engine.DeployError, match="变化"):
            engine.restore(
                app,
                host,
                backup,
                work(root, key),
                key,
                print,
                lambda: None,
                expected=expected,
                live_sha=current,
            )
    assert service.actions == [] and live.read_bytes() == b"later"
    latest = Path(
        engine.restore(
            app,
            host,
            backup,
            work(root, "go"),
            "go",
            print,
            lambda: None,
            expected=info["sha"],
            live_sha=info["liveSha"],
        )
    )
    assert latest.read_bytes() == b"later"
    assert backup.read_bytes() == live.read_bytes() == b"original"
    assert service.actions == [("stop", b"later"), ("start", b"original")]
