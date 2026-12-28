"""Instance-only deployment policy, independent of the v1/v2 application YAML."""

from .storage import now, read_json, write_json

DEFAULTS = {"checks": 3, "interval": 2}


def validate(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULTS):
        raise ValueError("请同时指定连续次数与间隔")
    for name, limit in (("checks", 10), ("interval", 30)):
        if type(data[name]) is not int or not 1 <= data[name] <= limit:
            raise ValueError("连续次数应为 1–10，间隔应为 1–30 秒")
    return data


def read(path):
    if path.is_symlink():
        raise ValueError("检查策略不支持符号链接")
    return validate(read_json(path)) if path.exists() else DEFAULTS.copy()


def minimum(value):
    return max(5, (value["checks"] - 1) * value["interval"] + 1)


def ensure(a, value):
    seconds = minimum(value)
    if a["timeout"] < seconds:
        raise ValueError(
            f"应用就绪超时不足，请设置至少 {seconds} 秒，或调整连续次数和间隔"
        )


def save(cfg, data, actor):
    with cfg.lock:
        cfg.ensure(data.get("rev"))
        value = validate({k: v for k, v in data.items() if k != "rev"})
        for app in cfg.doc["apps"]:
            if app["mode"] in {"compose", "python"} and app["publish"]:
                ensure(app, value)
        write_json(cfg.policy_file, value)
        cfg.policy = value
        write_json(
            cfg.store.data / "policy-audit.json",
            {"at": now(), "actor": actor, "policy": value},
        )
        return {"policy": value, "rev": cfg.rev()}
