"""Read one named service before/after a manually coordinated logout or reboot.

The operator runs these checks on a dedicated Linux test VM. The script never
starts services, asks for sudo, ends sessions, changes linger or reboots.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastlog import delivery  # noqa: E402
from fastlog.engine_io import Endpoint  # noqa: E402
from fastlog.engine_services import systemctl, unit  # noqa: E402

LOCAL = {"transport": "local"}


def target(name, scope, uid):
    unit({"mode": "systemd", "unit": name})
    if scope not in ("system", "user"):
        raise ValueError("请选择 system 或 user")
    return dict(
        mode="python",
        unit=name,
        runtime=dict(kind="systemd", unit=name, scope=scope, uid=uid),
    )


def snapshot(app, host, machine, boot):
    rt = app["runtime"]
    with Endpoint(app, host) as fs:
        prefix = systemctl(app, fs)
        code, text = fs.command(
            prefix
            + [
                "show",
                "--property=Id,LoadState,ActiveState,MainPID,InvocationID,UnitFileState",
                "--",
                rt["unit"],
            ],
            timeout=10,
        )
        props = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        invocation = props.get("InvocationID", "")
        pid = props.get("MainPID", "")
        if (
            code
            or props.get("Id") != rt["unit"]
            or props.get("LoadState") != "loaded"
            or props.get("ActiveState") != "active"
            or not re.fullmatch("[1-9][0-9]{0,9}", pid)
            or int(pid) <= 1
            or not re.fullmatch("[a-f0-9]{32}", invocation)
            or invocation == "0" * 32
            or not props.get("UnitFileState")
        ):
            raise ValueError("无法确认指定服务正在运行，请核对名称、作用域和读取权限")
        linger = None
        if rt["scope"] == "user":
            code, text = fs.command(
                [
                    "loginctl",
                    "show-user",
                    str(rt["uid"]),
                    "--property=Linger",
                    "--value",
                ],
                timeout=10,
            )
            if code or text.strip() not in ("yes", "no"):
                raise ValueError("无法读取用户退出后常驻设置")
            linger = text.strip() == "yes"
    if not machine or machine == "uninitialized" or not boot:
        raise ValueError("无法核对测试机和启动记录")
    identity = json.dumps([machine, rt["unit"], rt["scope"], rt["uid"]])
    return {
        "target": hashlib.sha256(identity.encode()).hexdigest(),
        "boot": hashlib.sha256(boot.encode()).hexdigest(),
        "invocation": invocation,
        "pid": int(pid),
        "enabled": props["UnitFileState"] == "enabled",
        "linger": linger,
    }


def compare(before, after, reboot):
    if (
        not isinstance(before, dict)
        or before.keys() != after.keys()
        or before["target"] != after["target"]
    ):
        raise ValueError("请使用同一台测试机、账号、服务和作用域的记录")
    if before["enabled"] != after["enabled"] or before["linger"] != after["linger"]:
        raise ValueError("服务自启或退出常驻设置已经改变，请重新记录")
    if reboot:
        if not before["enabled"] or before["linger"] is False:
            raise ValueError("原记录缺少永久开机自启或用户常驻条件")
        if (
            before["boot"] == after["boot"]
            or before["invocation"] == after["invocation"]
        ):
            raise ValueError("没有证据表明主机已重启且服务重新启动")
    elif any(before[k] != after[k] for k in ("boot", "invocation", "pid")):
        raise ValueError("重新连接后主机或进程已变，不能确认原服务持续运行")


def journal(app, host):
    # Do not print the service's log data or count journalctl notices as entries.
    lines = delivery.output(app, host, tail=50, since=3600).splitlines()
    if not any(re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:", line) for line in lines):
        raise ValueError("最近一小时未读到服务日志，请检查日志来源和权限")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--scope", choices=("system", "user"), required=True)
    parser.add_argument("--check-log", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--record", type=Path)
    action.add_argument("--after-disconnect", type=Path)
    action.add_argument("--after-reboot", type=Path)
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() == 0:
        parser.error("仅在专用 Linux 测试机上使用非 root 运行账号")
    try:
        app = target(args.unit, args.scope, os.geteuid())
        current = snapshot(
            app,
            LOCAL,
            Path("/etc/machine-id").read_text().strip(),
            Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        )
        if args.check_log:
            journal(app, LOCAL)
            print("已读到服务日志，未保存日志正文。")
        source = args.after_disconnect or args.after_reboot
        if source:
            with source.open("rb") as stream:
                previous = json.loads(stream.read(4097))
            compare(previous, current, bool(args.after_reboot))
            print(
                "已确认主机重启并出现新的服务进程。"
                if args.after_reboot
                else "重新连接后仍为同一服务进程。"
            )
        if args.record:
            # O_EXCL also rejects an existing symbolic link.
            fd = os.open(args.record, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as output:
                json.dump(current, output)
        print(
            "服务运行中。",
            "已设开机自启。" if current["enabled"] else "未确认永久开机自启。",
        )
        if current["linger"] is False:
            print("注意，退出登录后服务可能停止。")
    except (OSError, ValueError) as exc:
        raise SystemExit(f"未通过检查。{exc}") from None


if __name__ == "__main__":
    main()
