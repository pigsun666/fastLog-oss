"""Read-only readiness for the running console. Offline operations stay in the CLI."""

import os
import shutil
from pathlib import Path

from . import maintenance
from .storage import ROOT, is_link


def overview(cfg, queue, adoption, alerts):
    with cfg.lock:
        store = cfg.store
        home = store.home
        active = store.active
        checks = []

        def check(title, passed, good, bad):
            checks.append(
                dict(title=title, ok=bool(passed), detail=good if passed else bad)
            )

        info = maintenance.environment()
        parent = home.parent
        if info["platform"] == "docker" and parent == Path("/var/lib/fastlog-oss"):
            parent = Path("/var/lib/fastlog-copies/instances")
            check(
                "副本数据卷",
                parent.is_dir(),
                "已挂载用于存放新副本的目录",
                "请使用新版 Compose 配置挂载副本数据卷",
            )
        check(
            "运行环境",
            info["testedPython"],
            "当前版本已纳入兼容测试",
            "建议先用 Python 3.11 或 3.12 验证新程序",
        )
        check(
            "数据位置",
            not home.is_relative_to(ROOT),
            "程序与实例数据分开存放",
            "数据在程序目录内，升级时请选程序目录以外的备份和新位置",
        )
        check(
            "副本位置",
            os.access(parent, os.W_OK) and not parent.is_relative_to(ROOT),
            "当前账号可以写入建议的上级目录",
            "请把指引里的副本路径改到程序目录外、运行账号能写入的位置",
        )
        try:
            clean = (
                active.is_file()
                and not is_link(active)
                and not is_link(store.config)
                and cfg.read(active) == cfg.accepted
                and not cfg.pending()
            )
        except (OSError, ValueError):
            clean = False
        check(
            "控制台设置",
            clean,
            "没有待确认的配置修改",
            "请核对运行配置和磁盘文件，先处理待生效的修改",
        )
        idle = not (
            cfg.busy
            or any(
                t.get("status") == "running"
                or (t.get("recovery") == "manual" and not t.get("resolved"))
                for t in queue.tasks.values()
            )
            or any(
                r["status"] in ("running", "waiting")
                for r in queue.batches.records.values()
            )
            or any(
                r["busy"] or r.get("stage") == "manual"
                for r in adoption.records.values()
            )
        )
        check(
            "发布和接入",
            idle,
            "没有进行中或待核实的操作",
            "先处理未完成的任务，分批更新需要完成或结束",
        )
        with alerts.lock:
            settled = not alerts.problem and not any(
                d.status in ("queued", "sending") for d in alerts.state.deliveries
            )
        check(
            "告警和通知",
            settled,
            "没有等待发送的通知",
            "请先到「告警与通知」查看记录或等待通知发送完成",
        )
        return {
            **info,
            "home": str(home),
            "schema": cfg.doc["schema_version"],
            "apps": len(cfg.doc["apps"]),
            "sources": len(cfg.doc["sources"]),
            "monitors": len(cfg.doc["monitors"]),
            "tasks": len(queue.tasks),
            "free": shutil.disk_usage(parent if parent.is_dir() else home).free,
            "checks": checks,
            "paths": {
                key: str(parent / (home.name + suffix))
                for key, suffix in (
                    ("backup", "-backup"),
                    ("upgrade", "-new"),
                    ("restore", "-restored"),
                )
            },
        }
