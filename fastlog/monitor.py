"""Cached, opt-in monitoring and independent release-time probes."""

from __future__ import annotations

import copy
import http.client
import json
import logging
import os
import re
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime

import psutil

from . import engine, hosts, public_url

INTERVAL = 30
DISK_INTERVAL = 60
STALE_AFTER = 90
PROBE_TIMEOUT = 4
VERSION_BYTES = 65536
NATIVE = {"win", "linux", "mac"}
STATES = {"running": "运行中", "stopped": "已停止", "unknown": "未知"}


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _target(a, h):
    host = "127.0.0.1" if h["transport"] == "local" else h["ip"]
    port = int(a["port"])
    if not 1 <= port <= 65535:
        raise ValueError("无效的探测端口")
    return host, port


def _path(path):
    if not re.fullmatch(r"/(?!/)[!-~]*", path) or "\\" in path:
        raise ValueError("请填写当前主机的 HTTP 路径")
    return path


def version(a, h, timeout=PROBE_TIMEOUT):
    """Only publish a version identifier, never arbitrary response content."""
    if not a.get("version"):
        return ""
    try:
        host, port = _target(a, h)
        with closing(http.client.HTTPConnection(host, port, timeout=timeout)) as conn:
            conn.request("GET", _path(a["version"]))
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    return ""
                data = response.read(VERSION_BYTES + 1)
        if len(data) > VERSION_BYTES:
            return ""
        value = data.decode("utf-8-sig").strip()
        if value.startswith("{"):
            obj = json.loads(value)
            build = obj.get("build")
            value = obj.get("version") or (
                build.get("version") if isinstance(build, dict) else ""
            )
        if isinstance(value, str) and re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,127}", value
        ):
            return value
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        pass
    return ""


def _probe(a, h, timeout):
    """Use the configured target directly; never follow redirects or SSH tunnels."""
    probe = a.get("probe", "none")
    if probe == "none":
        return "none", None, "应用健康未验证"
    if probe == "url":
        try:
            return public_url.check(a["url"], timeout)
        except ValueError as exc:
            return "failed", None, str(exc)
    if probe not in ("http", "tcp"):
        raise ValueError("未知的探测方式")
    host, port = _target(a, h)
    tcp = "failed"
    try:
        if probe == "tcp":
            with socket.create_connection((host, port), timeout=timeout):
                return "ok", None, f"TCP {port} 可达，应用健康未验证"
        with closing(http.client.HTTPConnection(host, port, timeout=timeout)) as conn:
            conn.connect()
            tcp = "ok"
            conn.request("GET", _path(a["health"]))
            with conn.getresponse() as response:
                return tcp, response.status, f"TCP {port} 可达，HTTP {response.status}"
    except (OSError, http.client.HTTPException):
        return tcp, None, "HTTP 未响应" if tcp == "ok" else f"TCP {port} 不可达"


def preview(a, h):
    """Check a target once without registering it or probing service management."""
    start = time.monotonic()
    if a["probe"] == "url":
        # Surface blocked destinations as an input error, unlike background samples.
        tcp, status, detail = public_url.check(a["url"], PROBE_TIMEOUT)
    else:
        tcp, status, detail = _probe(a, h, PROBE_TIMEOUT)
    ok = (
        tcp == "ok"
        if a["probe"] == "tcp"
        else status is not None and 200 <= status < 300
    )
    return {
        "ok": ok,
        "tcp": tcp,
        "http": status,
        "health": detail,
        "latency_ms": round((time.monotonic() - start) * 1000) if tcp == "ok" else None,
        "version": version(a, h)
        if ok and a["probe"] == "http" and a.get("version")
        else "",
    }


def verify(a, h):
    """Perform a fresh check even when background monitoring is off."""
    probe = a.get("probe", "none")
    if probe == "none":
        return "应用健康未验证"
    deadline = time.monotonic() + int(a["timeout"])
    while True:
        timeout = max(0.05, min(PROBE_TIMEOUT, deadline - time.monotonic()))
        tcp, status, detail = _probe(a, h, timeout)
        remaining = deadline - time.monotonic()
        if (
            remaining >= 0
            and tcp == "ok"
            and (probe == "tcp" or status is not None and 200 <= status < 300)
        ):
            return detail
        if remaining <= 0:
            raise RuntimeError(f"应用验证超时，{detail}")
        time.sleep(min(remaining, 1))
        if time.monotonic() >= deadline:
            raise RuntimeError(f"应用验证超时，{detail}")


def standalone(item, hosts_by_id):
    """Standalone checks never inherit service management or account settings."""
    host = {"id": ""} if item["probe"] == "url" else hosts_by_id[item["host"]]
    return {**item, "mode": "none", "independent": True}, host


def _sample_key(item):
    return (item.get("independent", False), item["id"])


def _service(a, h):
    state = "unknown"
    if a["mode"] in {"python", "compose", "docker"}:
        from . import delivery

        try:
            state = delivery.service_state(a, h)
        except (*hosts.SSH_ERRORS, ValueError, RuntimeError):
            state = "unknown"
    if a["mode"] in {"win", "systemd", "shell"}:
        try:
            state = engine.service_state(a, h)
        except (*hosts.SSH_ERRORS, ValueError, RuntimeError):
            state = "unknown"
    start = time.monotonic()
    tcp, status, detail = _probe(a, h, PROBE_TIMEOUT)
    latency = round((time.monotonic() - start) * 1000) if tcp == "ok" else None
    return {
        **({"independent": True} if a.get("independent") else {}),
        "id": a["id"],
        "name": a["name"],
        "host": h["id"],
        "state": state,
        "tcp": tcp,
        "http": status,
        "health": detail,
        "latency_ms": latency,
        "version": version(a, h),
        "sampled_at": _now(),
    }


def _disks(paths):
    if not paths:
        if os.name == "nt":
            paths = [
                p.mountpoint for p in psutil.disk_partitions() if "fixed" in p.opts
            ]
        else:
            paths = ["/"]
    rows = []
    for path in paths:
        try:
            disk = psutil.disk_usage(path)
            rows.append(
                {
                    "drive": path,
                    "total": disk.total,
                    "free": disk.free,
                    "percent": disk.percent,
                }
            )
        except (OSError, psutil.Error):
            rows.append({"drive": path, "total": None, "free": None, "percent": None})
    return rows


def _resources(disks, primed):
    cpu = None
    try:
        current = psutil.cpu_percent(interval=None)
        # The first non-blocking sample has no measurement interval.
        if primed:
            cpu = current
    except (OSError, psutil.Error):
        pass
    memory = {"total": None, "available": None, "percent": None}
    try:
        vm = psutil.virtual_memory()
        memory = {"total": vm.total, "available": vm.available, "percent": vm.percent}
    except (OSError, psutil.Error):
        pass
    return {"cpu_percent": cpu, "memory": memory, "disks": disks}


def _targets(cfg):
    hosts = {host["id"]: host for host in cfg.get("hosts", [])}
    for app in cfg.get("apps", []):
        host = hosts.get(app["host"])
        if app.get("monitor") and host:
            if (
                cfg["runtime"] == "docker"
                and host["transport"] == "local"
                and app.get("probe") != "url"
            ):
                continue
            if app.get("mode") in ("compose", "docker") and (
                not cfg["settings"].get("docker")
                or host["transport"] == "ssh"
                and not host.get("docker")
            ):
                continue
            yield app, host
    for item in cfg.get("monitors", []):
        if item["enabled"]:
            yield standalone(item, hosts)


class Monitor:
    """A slow or unavailable SSH target cannot stall local sampling or requests."""

    def __init__(self, get_cfg, alerts=None):
        self.alerts = alerts
        self.get_cfg = get_cfg
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._thread = None
        self._samples = {}
        self._pending = {}
        self._history = deque(maxlen=120)
        self._events = deque(maxlen=50)
        self._last = None
        self._resources = {}
        self._runtime = None
        self._disk_key = None
        self._disk_time = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopped.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="monitor")
        self._thread.start()

    def stop(self):
        self._stopped.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=3)

    def refresh(self):
        if self.alerts:
            self._record(self.alerts.refresh)
        self._wake.set()

    @staticmethod
    def _record(method, *args):
        try:
            method(*args)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("告警记录更新失败，请检查数据目录")

    def _run(self):
        pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="probe")
        due = 0.0
        try:
            while not self._stopped.is_set():
                self._wake.clear()
                try:
                    # A configuration refresh may update the display early. Only
                    # scheduled rounds count towards an alert or recovery.
                    scheduled = time.monotonic() >= due
                    if scheduled:
                        due = time.monotonic() + INTERVAL
                    self._sample(self.get_cfg(), pool, scheduled=scheduled)
                except (OSError, ValueError, RuntimeError, psutil.Error):
                    logging.getLogger(__name__).warning("监控采样未完成，稍后重试")
                self._wake.wait(max(0, due - time.monotonic()))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _sample(self, cfg, pool, *, scheduled=True):
        context = self.alerts.begin(cfg) if self.alerts and scheduled else None
        runtime = cfg["runtime"] if cfg.get("monitor") else None
        with self._lock:
            if self._runtime != runtime:
                self._last = self._disk_time = None
                self._runtime = runtime
                self._history.clear()
                self._events.clear()
                self._resources = {}
                self._samples.clear()
                pending, self._pending = self._pending, {}
                for _, future in pending.values():
                    future.cancel()
        if not runtime:
            return

        resources = {}
        fresh_disk = False
        now = time.monotonic()
        if runtime in NATIVE:
            paths = cfg.get("settings", {}).get("disks", [])
            disks = self._resources.get("disks", [])
            if (
                self._disk_key != paths
                or self._disk_time is None
                or (scheduled and now - self._disk_time >= DISK_INTERVAL)
            ):
                try:
                    disks = _disks(paths)
                    fresh_disk = True
                except (OSError, psutil.Error):
                    disks = []
                self._disk_time, self._disk_key = now, paths
            resources = _resources(disks, self._last is not None)
            if context:
                self._record(self.alerts.resources, context, resources, fresh_disk)

        targets = {_sample_key(a): (a, h) for a, h in _targets(cfg)}
        stamp = _now()
        with self._lock:
            self._resources = resources
            self._last = (now, stamp)
            if resources:
                self._history.append(
                    {
                        "at": stamp,
                        "cpu": resources["cpu_percent"],
                        "memory": resources["memory"]["percent"],
                    }
                )
            for key, (target, _, _) in list(self._samples.items()):
                if targets.get(key) != target:
                    del self._samples[key]
            for key, (target, future) in list(self._pending.items()):
                if targets.get(key) != target:
                    del self._pending[key]
                    future.cancel()
            for key, target in targets.items():
                if key not in self._pending:
                    future = pool.submit(_service, *target)
                    self._pending[key] = (target, future)
                    future.add_done_callback(
                        lambda f, key=key: self._save(key, f, context, now)
                    )

    def _save(self, key, future, context=None, started=None):
        with self._lock:
            current = self._pending.get(key)
            if current is None or current[1] is not future:
                return
            del self._pending[key]
            failed = future.cancelled() or future.exception() is not None
            row = None if failed else future.result()
            if context and not self._stopped.is_set():
                fresh = not failed and time.monotonic() - started < STALE_AFTER
                self._record(
                    self.alerts.service, context, current[0], row if fresh else None
                )
            if failed:
                return
            previous = self._samples.get(key)
            if previous:
                before = previous[2]
                changes = []
                if before["state"] != row["state"]:
                    changes.append(
                        f"{STATES[before['state']]} → {STATES[row['state']]}"
                    )
                if before["health"] != row["health"]:
                    changes.append(f"{before['health']} → {row['health']}")
                if changes:
                    self._events.appendleft(
                        {
                            "at": row["sampled_at"],
                            "name": row["name"],
                            "kind": "service",
                            "message": " · ".join(changes),
                        }
                    )
            self._samples[key] = (current[0], time.monotonic(), row)

    def snapshot(self):
        cfg = self.get_cfg()
        runtime = cfg["runtime"]
        result = {
            "status": "disabled",
            "platform": runtime,
            "hostname": socket.gethostname(),
            "sampled_at": None,
            "age_seconds": None,
            "resources": {},
            "services": [],
            "history": [],
            "events": [],
        }
        if not cfg.get("monitor"):
            return result
        with self._lock:
            if self._last is None or self._runtime != runtime:
                result.update(status="pending")
                return result
            now = time.monotonic()
            age = int(now - self._last[0])
            result.update(
                sampled_at=self._last[1],
                age_seconds=age,
                status="stale" if age >= STALE_AFTER else "ready",
                resources=copy.deepcopy(self._resources),
                history=list(self._history),
                events=list(self._events),
            )
            if runtime not in NATIVE and runtime != "docker":
                result["status"] = "unsupported"
            for app, host in _targets(cfg):
                row = self._samples.get(_sample_key(app))
                if row and row[0] == (app, host) and now - row[1] < STALE_AFTER:
                    result["services"].append(dict(row[2]))
                else:
                    stale = row and row[0] == (app, host)
                    result["services"].append(
                        {
                            **({"independent": True} if app.get("independent") else {}),
                            "id": app["id"],
                            "name": app["name"],
                            "host": host["id"],
                            "state": "unknown",
                            "tcp": "none",
                            "http": None,
                            "version": "",
                            "latency_ms": None,
                            "health": "采样已过期" if stale else "等待采样",
                            "sampled_at": row[2]["sampled_at"] if stale else None,
                        }
                    )
        return result
