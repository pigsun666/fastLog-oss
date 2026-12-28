"""Fixed service actions. No free-form command is accepted from a release."""

from __future__ import annotations

import os
import re
import stat
import time

from .engine_io import Endpoint
from .hosts import SSH_ERRORS

ACTIONS = {"start", "stop", "restart"}
STATE_SECONDS = 60
SCRIPT_SECONDS = 600
SCRIPT_KEYS = {
    "update": "script",
    "start": "startScript",
    "restart": "restartScript",
    "stop": "stopScript",
    "status": "statusScript",
}


def script_path(a, fs, action):
    if action != "update" and not a.get("scripts"):
        raise ValueError("未启用独立脚本")
    path = a.get(SCRIPT_KEYS[action]) or ""
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+\.sh", path) or path.startswith("//"):
        raise ValueError("请配置已有的 .sh 脚本绝对路径")
    path = fs.Path(path)
    attr = fs.canonical(path)
    executable = (
        fs.command(["test", "-x", path])[0] == 0
        if fs.remote
        else os.access(path, os.X_OK)
    )
    if not attr or not stat.S_ISREG(attr.st_mode) or not executable:
        raise ValueError("请检查脚本路径及可执行权限")
    with fs.read(path) as source:
        if source.read(2) != b"#!":
            raise ValueError("脚本首行须指定解释器（如 #!/bin/sh）")
    return path


def _script(a, fs, action):
    path = script_path(a, fs, action)
    try:
        code, output = fs.command(
            [path], timeout=10 if action == "status" else SCRIPT_SECONDS
        )
    except TimeoutError as exc:
        raise TimeoutError("脚本超时，需人工核实目标状态") from exc
    safe = re.sub(
        r"(?i)(password|passwd|token|secret|authorization|api[_-]?key|cookie|pwd)\s*[=:].*",
        r"\1=***",
        output,
    )
    if "PRIVATE KEY" in safe:
        safe = "已隐藏包含私钥标记的输出"
    return code, safe.strip()


def update_script(a, fs, note):
    started = time.monotonic()
    try:
        code, output = _script(a, fs, "update")
    finally:
        note(f"脚本执行耗时 {time.monotonic() - started:.2f} 秒")
    if output:
        note("脚本输出（最多 4 KiB）\n" + output)
    if code:
        raise RuntimeError(f"更新脚本退出码 {code}")
    note("更新脚本执行结束，退出码 0")


def unit(a):
    name = a.get("unit") or ""
    if a["mode"] == "win":
        if not re.fullmatch(r"[\w. -]{1,128}", name) or not name.strip():
            raise ValueError("Windows 服务名称无效")
    elif not re.fullmatch(r"[a-zA-Z0-9_@][a-zA-Z0-9_@.-]*\.service", name):
        raise ValueError("请指定已有的 systemd .service 单元")
    return name


def user_scope(a):
    r = a.get("runtime") or {}
    return r.get("kind") == "systemd" and r.get("scope") == "user"


def systemctl(a, fs, *, write=False):
    """Never guess which service manager owns a unit, or fall back to root."""
    if not user_scope(a):
        return (["sudo", "-n"] if write and a.get("sudo") else []) + ["systemctl"]
    uid = a["runtime"].get("uid")
    if a.get("sudo") or type(uid) is not int or uid <= 0:
        raise ValueError("用户服务需要非 root UID，不允许 sudo")
    code, out = fs.command(["id", "-u"], timeout=5)
    if code or out.strip() != str(uid):
        raise ValueError("用户服务绑定的 UID 与当前账号不一致")
    run = f"/run/user/{uid}"
    if fs.command(["test", "-S", run + "/bus"], timeout=5)[0]:
        raise ValueError("用户总线不可用，请核实账号登录和常驻条件")
    return [
        "env",
        "XDG_RUNTIME_DIR=" + run,
        "DBUS_SESSION_BUS_ADDRESS=unix:path=" + run + "/bus",
        "systemctl",
        "--user",
    ]


def _raw_state(a, fs):
    mode = a["mode"]
    if mode == "site":
        return "unknown"
    if mode == "shell":
        if not a.get("scripts") or not a.get("statusScript"):
            return "unknown"
        code, _ = _script(a, fs, "status")
        return {0: "running", 3: "stopped"}.get(code, "unknown")
    name = unit(a)
    if mode == "win":
        if fs.remote:
            raise ValueError("不支持 SSH 控制 Windows 服务")
        code, out = fs.command(["sc.exe", "query", name], timeout=10)
        if code:
            raise ValueError("无法查询 Windows 服务，请核对注册名和权限")
        # sc.exe localizes the label; the numeric state precedes RUNNING/STOPPED.
        match = re.search(
            r":\s*([1-7])\s+(?:STOPPED|RUNNING|[A-Z_]*PENDING|PAUSED)\b", out
        )
        if not match:
            return "unknown"
        return {"1": "stopped", "4": "running"}.get(match.group(1), "changing")
    if mode != "systemd":
        raise ValueError("不支持的服务类型")
    code, out = fs.command(
        ["systemctl", "show", "--property=LoadState,ActiveState", "--", name],
        timeout=10,
    )
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if code or fields.get("LoadState") != "loaded":
        raise ValueError("无法读取已安装的 systemd 单元，请核对名称和权限")
    return {
        "active": "running",
        "inactive": "stopped",
        "failed": "failed",
        "activating": "changing",
        "deactivating": "changing",
        "reloading": "changing",
    }.get(fields.get("ActiveState"), "unknown")


def state(a, fs):
    status = _raw_state(a, fs)
    return status if status in ("running", "stopped") else "unknown"


def service_state(a, h):
    if a.get("mode") in ("none", "site"):
        return "unknown"
    try:
        with Endpoint(a, h) as fs:
            return state(a, fs)
    except (*SSH_ERRORS, ValueError, RuntimeError):
        return "unknown"


def native_action(a, fs, action):
    if action not in {"start", "stop"}:
        raise ValueError("无效服务操作")
    name = unit(a)
    if a["mode"] == "win" and not fs.remote:
        args = ["sc.exe", action, name]
    elif a["mode"] == "systemd":
        args = (["sudo", "-n"] if a.get("sudo") else []) + [
            "systemctl",
            action,
            "--",
            name,
        ]
    else:
        raise ValueError("不支持的服务类型")
    code, _ = fs.command(args, timeout=STATE_SECONDS)
    if code:
        raise RuntimeError(f"{name} 操作 {action} 失败，退出码 {code}")
    expected = "running" if action == "start" else "stopped"
    deadline = time.monotonic() + STATE_SECONDS
    while time.monotonic() < deadline:
        status = _raw_state(a, fs)
        if status == expected:
            return expected
        if status in ("failed", "unknown"):
            break
        time.sleep(0.5)
    raise RuntimeError(f"{name} 未达到 {expected} 状态")


def control(a, h, action):
    if action not in ACTIONS or a["mode"] == "site" or not a.get("control"):
        raise ValueError("应用不允许此独立服务操作")
    with Endpoint(a, h) as fs:
        before = _raw_state(a, fs)
        if before == "changing" or (before == "unknown" and a["mode"] != "shell"):
            raise ValueError("服务正在切换或暂时无法确认原状态")
        if before == ("running" if action == "start" else "stopped"):
            raise ValueError("服务已处于指定状态，请重新核对操作")
        if a["mode"] == "shell":
            code, _ = _script(a, fs, action)
            if code:
                raise RuntimeError(f"服务脚本返回 {code}，请核实实际状态")
            after = state(a, fs)
            if a.get("statusScript") and after != (
                "stopped" if action == "stop" else "running"
            ):
                raise RuntimeError("操作结束后脚本报告的状态不符，请核实")
            return after
        if action == "restart":
            if before != "running":
                raise ValueError("仅支持重启正在运行的服务")
            native_action(a, fs, "stop")
            action = "start"
        return native_action(a, fs, action)
