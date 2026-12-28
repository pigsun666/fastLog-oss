from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fastlog import delivery, policy
from fastlog.config import Config
from fastlog.engine_services import systemctl
from fastlog.storage import Storage


def test_instance_policy_does_not_rewrite_yaml(tmp_path):
    cfg = Config(Storage(tmp_path))
    before = cfg.store.config.read_bytes()
    rev = cfg.rev()
    for value in (0, True, 11, "2"):
        with pytest.raises(ValueError):
            policy.save(cfg, dict(rev=rev, checks=value, interval=1), {})
    policy.save(cfg, dict(rev=rev, checks=2, interval=1), {})
    with pytest.raises(HTTPException):
        cfg.ensure(rev)
    assert Config(cfg.store).policy == dict(checks=2, interval=1)
    assert cfg.store.config.read_bytes() == before


def test_reset_and_interval(monkeypatch):
    events = iter([200, 503, 200, 200])
    elapsed = [0]
    monkeypatch.setattr(
        delivery,
        "time",
        SimpleNamespace(
            monotonic=lambda: elapsed[0],
            sleep=lambda n: elapsed.__setitem__(0, elapsed[0] + n),
        ),
    )
    monkeypatch.setattr(
        delivery.monitor, "_probe", lambda *args: ("ok", next(events), "probe")
    )
    messages = []
    assert "连续 2" in delivery.verify(
        dict(timeout=12, _policy=dict(checks=2, interval=3)), {}, "v1", messages.append
    )
    assert elapsed == [9] and "归零" in messages[0]
    with pytest.raises(ValueError, match="至少 9 秒"):
        policy.ensure({"timeout": 8}, {"checks": 3, "interval": 4})


def test_user_systemd_pinned_uid():
    fs = SimpleNamespace(command=lambda args, timeout: (0, "1001"))
    a = {"runtime": {"kind": "systemd", "scope": "user", "uid": 1001}}
    assert systemctl(a, fs)[-2:] == ["systemctl", "--user"]
    assert systemctl({}, fs) == ["systemctl"]
    with pytest.raises(ValueError, match="sudo"):
        systemctl({**a, "sudo": True}, fs, write=True)
    a["runtime"]["uid"] = 1002
    with pytest.raises(ValueError, match="UID"):
        systemctl(a, fs)
