"""Read-only checks, service operations and bounded output for v2 targets."""

import json
import re
import time

from . import compose, monitor, native, policy
from .engine_io import Endpoint
from .engine_services import systemctl, unit, user_scope


def adapter(a):
    if a["mode"] == "python":
        return native
    if a["mode"] == "compose":
        return compose
    raise ValueError("该应用不支持分阶段发布")


def require_docker(cfg, h):
    if not cfg["settings"].get("docker") or (
        h["transport"] == "ssh" and not h.get("docker")
    ):
        raise ValueError("请在系统设置及目标主机中显式授权 Docker")


def container(a, fs):
    """Only allow a precisely registered, standalone container, by exact name."""
    name = a["runtime"]["container"]
    fmt = '{{json .Name}} {{.Id}} {{.State.Status}} {{if index .Config.Labels "com.docker.compose.project"}}managed{{else}}single{{end}}'
    code, body = fs.command(
        compose.docker(fs) + ["container", "inspect", "--format", fmt, name]
    )
    parts = body.strip().split()
    if (
        code
        or len(parts) != 4
        or parts[0] != json.dumps("/" + name)
        or not re.fullmatch("[a-f0-9]{64}", parts[1])
        or parts[3] != "single"
    ):
        raise ValueError("未找到指定的独立容器，Compose 容器请使用项目接入")
    return parts[1], {
        "running": "running",
        "exited": "stopped",
        "created": "stopped",
    }.get(parts[2], "unknown")


def service_state(a, h):
    if a["mode"] == "docker":
        with Endpoint(a, h) as fs:
            return container(a, fs)[1]
    if a["mode"] == "compose":
        return compose.status(a, h)
    return native.state(a, h)


def control(a, h, action):
    if not a["control"] or action not in {"start", "stop", "restart"}:
        raise ValueError("未授权该服务操作")
    if a["mode"] != "docker":
        return adapter(a).control(a, h, action)
    with Endpoint(a, h) as fs:
        cid, _ = container(a, fs)
        code, _ = fs.command(
            compose.docker(fs) + ["container", action, cid], timeout=90
        )
        current, state = container(a, fs)
        if (
            code
            or current != cid
            or state != ("stopped" if action == "stop" else "running")
        ):
            raise ValueError("容器操作状态不符，请核实现场")
        return state


def output(a, h, tail, since):
    if not (1 <= tail <= 2000 and 0 <= since <= 604800):
        raise ValueError("最多 2000 行，时间范围不超过 7 天")
    if a["mode"] == "compose":
        return compose.logs(a, h, tail, since)
    with Endpoint(a, h) as fs:
        if a["mode"] == "docker":
            cid, _ = container(a, fs)
            args = compose.docker(fs) + ["logs", "--timestamps", "--tail", str(tail)]
            if since:
                args.extend(["--since", str(since) + "s"])
            args.append(cid)
        elif a["mode"] == "systemd" or (
            a["mode"] == "python" and a["runtime"]["kind"] == "systemd"
        ):
            if user_scope(a):
                systemctl(a, fs)
            args = [
                "env",
                "LC_ALL=C.UTF-8",
                "journalctl",
                *(["--user"] if user_scope(a) else []),
                "--no-pager",
                "--utc",
                "-o",
                "short-iso",
                "-u",
                unit(a),
                "-n",
                str(tail),
            ]
            if since:
                args.extend(["--since", "@" + str(int(time.time()) - since)])
        else:
            raise ValueError("请选择 Compose、Docker 或 systemd 应用")
        code, data = fs.command(args, limit=512 * 1024)
        if code:
            raise ValueError("日志不可读，请检查日志驱动、单元和目标账号权限")
        if a["mode"] != "docker":
            # journalctl may exit successfully with only a diagnostic on stderr.
            # short-iso data always has a timestamp; never treat application text
            # mentioning these messages as a permission error.
            lines = data.splitlines()
            if any(
                line.startswith(
                    (
                        "No journal files were opened due to insufficient permissions",
                        "Failed to open journal: Permission denied",
                    )
                )
                for line in lines
            ):
                raise ValueError("当前账号没有读取服务日志的权限，请联系服务器管理员")
            if any(line.startswith("No journal files were found") for line in lines):
                raise ValueError("没有找到可读的系统日志，请检查日志保存方式与账号权限")
        return data


def check(a, h, cfg):
    if a["mode"] in {"compose", "docker"}:
        require_docker(cfg, h)
    if a["mode"] == "docker":
        return {"checks": ["已识别独立容器 · " + service_state(a, h)], "warnings": []}
    if a["mode"] == "python" and not (a["publish"] or a["control"]):
        return {"checks": ["仅保存观察设置，未接管旧环境"], "warnings": []}
    info = adapter(a).inspect(a, h)
    if a["publish"]:
        check_live(a, h, info)
        info["checks"].append("当前服务与就绪检查通过")
    return info


def check_live(a, h, info):
    if info["state"] != "running" or a["probe"] != "http":
        raise ValueError("切换需要正在运行的旧版与 HTTP 就绪检查")
    _, status, _ = monitor._probe(a, h, monitor.PROBE_TIMEOUT)
    if status is None or not 200 <= status < 300:
        raise ValueError("旧版本就绪检查不通过，请确认服务及控制台到目标的访问路径")
    if a.get("version"):
        observed = monitor.version(a, h)
        if not observed or (
            a["mode"] == "python" and observed != info["current"]["version"]
        ):
            raise ValueError("运行版本不可读或与当前清单不一致")
        info["current"]["version"] = observed
    return info


def verify(a, h, expected, note):
    """A running process and an open TCP socket do not prove readiness."""
    rules = a.get("_policy", policy.DEFAULTS)
    policy.ensure(a, rules)
    end = time.monotonic() + a["timeout"]
    count = 0
    detail = "HTTP 未就绪"
    last_failure = None
    while time.monotonic() < end:
        _, status, detail = monitor._probe(
            a, h, max(0.05, min(monitor.PROBE_TIMEOUT, end - time.monotonic()))
        )
        ok = status is not None and 200 <= status < 300
        if (
            ok
            and a.get("version")
            and (
                time.monotonic() >= end
                or monitor.version(
                    a, h, max(0.01, min(monitor.PROBE_TIMEOUT, end - time.monotonic()))
                )
                != expected
            )
        ):
            ok = False
            detail = "版本接口与交付版本不符"
        count = count + 1 if ok else 0
        if count == rules["checks"] and time.monotonic() <= end:
            evidence = detail + f" · 连续 {count} 次通过"
            note(
                evidence
                + (
                    " · 版本 " + expected
                    if a.get("version")
                    else " · 未配置业务版本接口"
                )
            )
            return evidence
        if not ok and detail != last_failure:
            note(detail + " · 连续通过次数归零")
            last_failure = detail
        time.sleep(max(0, min(rules["interval"], end - time.monotonic())))
    raise RuntimeError("就绪验证超时 · " + detail)
