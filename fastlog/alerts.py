"""Turn scheduled monitoring results into incidents and a bounded local outbox."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from copy import deepcopy
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, StrictBool, StrictInt

from . import monitor, notifications
from .schema import Model
from .storage import now, read_json, uid, write_json

Channel = Literal["webhook", "email"]
Count = Annotated[int, Field(strict=True, ge=1, le=10)]
Percent = Annotated[int, Field(strict=True, ge=0, le=100)]
CHANNELS = ("webhook", "email")
MAX_DELIVERIES = 200
STOPPED = "服务已停止"
LOG = logging.getLogger(__name__)


class Rules(Model):
    enabled: StrictBool = False
    failures: Count = 3
    recoveries: Count = 2
    cpu: Percent = 0
    memory: Percent = 0
    disk: Percent = 0
    webhook: StrictBool = False
    email: StrictBool = False
    excluded: list[
        Annotated[str, Field(pattern=r"^(app|monitor):[A-Za-z0-9_-]{1,48}$")]
    ] = []


class Save(Model):
    action: Literal["save"]
    rev: str
    settings: Rules


class Ack(Model):
    action: Literal["ack"]
    id: str


class Mute(Model):
    action: Literal["mute"]
    rev: str
    minutes: StrictInt


class TestChannel(Model):
    action: Literal["test"]
    rev: str
    channel: Channel


class Retry(Model):
    action: Literal["retry"]
    rev: str
    id: str


class Incident(Model):
    id: str
    key: str
    signature: str
    name: str
    reason: str
    at: str
    ackAt: str = ""
    endAt: str = ""
    status: Literal["active", "closed", "resolved"] = "active"


class Delivery(Model):
    id: str
    incident: str
    key: str
    channel: Channel
    event: Literal["firing", "resolved", "test"]
    status: Literal["queued", "sending", "sent", "skipped", "failed"]
    at: str
    title: str
    message: str
    detail: str
    attempts: int = 0


class Ledger(Model):
    rev: str = Field(default_factory=uid)
    settings: Rules = Field(default_factory=Rules)
    mutedUntil: int = 0
    active: list[Incident] = []
    history: list[Incident] = []
    deliveries: list[Delivery] = []


def _target(a, h):
    kind = "monitor" if a.get("independent") else "app"
    key = f"{kind}:{a['id']}"
    fields = (
        "probe",
        "url",
        "port",
        "health",
        "mode",
        "runtime",
        "unit",
        "path",
        "account",
        "script",
    )
    source = [h.get(x) for x in ("id", "transport", "ip", "port")] + [
        a.get(x) for x in fields
    ]
    signature = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
    return key, signature


def _observation(a, row):
    """An unknown result breaks a streak but never counts as a recovery."""
    if not row:
        return None
    if row.get("state") == "stopped":
        return STOPPED
    if a.get("probe", "none") == "none":
        return "" if row.get("state") == "running" else None
    if row.get("tcp") == "failed":
        return "无法连接服务"
    if row.get("tcp") != "ok":
        return None
    if a["probe"] == "tcp":
        return ""
    status = row.get("http")
    if status is None:
        return "服务没有返回 HTTP 响应"
    return "" if 200 <= status < 300 else f"服务返回 HTTP {status}"


class AlertCenter:
    def __init__(self, cfg, transport=None):
        self.cfg = cfg
        self.transport = transport or notifications
        self.path = cfg.store.data / "alerts.json"
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.thread = None
        self.streaks = {}
        # Mute updates the admin revision, but in-flight samples still count.
        self.rules_epoch = 0
        self.default_drives = None
        self.state = Ledger()
        self.problem = ""
        self._load()

    def _load(self):
        try:
            if self.path.is_symlink():
                raise ValueError
            if self.path.exists():
                self.state = Ledger.model_validate(read_json(self.path))
        except (OSError, ValueError, RecursionError):
            self.problem = (
                "无法读取告警记录，已暂停告警。请检查数据目录中的 alerts.json。"
            )
            LOG.warning(self.problem)

    def _commit(self, updated):
        # Publish the in-memory change only after the atomic disk write succeeds.
        try:
            write_json(self.path, updated.model_dump())
        except (OSError, ValueError):
            self.problem = (
                "无法保存告警记录，已暂停告警。请检查磁盘空间和目录权限并重启。"
            )
            self.stopped.set()
            self.wake.set()
            raise
        self.state = updated
        self.wake.set()

    def start(self):
        with self.lock:
            if self.problem:
                return
            if self.path.exists() or self.path.is_symlink():
                self._load()
                if self.problem:
                    return
            updated = deepcopy(self.state)
            for d in updated.deliveries:
                if d.status in ("sending", "queued"):
                    d.status = "failed"
                    d.detail = "上次运行中断，请先核实是否收到，再决定是否重试"
            self._reconcile(updated)
            if updated != self.state:
                try:
                    self._commit(updated)
                except (OSError, ValueError):
                    LOG.warning(self.problem)
                    return
            self.stopped.clear()
            self.thread = threading.Thread(
                target=self._worker, daemon=True, name="alerts"
            )
            self.thread.start()

    def stop(self):
        self.stopped.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=10)

    def _targets(self):
        for a, h in monitor._targets(self.cfg.current()):
            if a.get("probe", "none") == "none" and a["mode"] not in (
                "python",
                "compose",
                "docker",
                "win",
                "systemd",
                "shell",
            ):
                continue
            key, signature = _target(a, h)
            yield {"key": key, "name": a["name"], "signature": signature}

    def _conditions(self, book):
        cfg, rules = self.cfg.current(), book.settings
        targets = {t["key"]: t for t in self._targets()}
        paths = cfg["settings"].get("disks") or self.default_drives

        def valid(key, sig):
            if not cfg.get("monitor") or not rules.enabled or key in rules.excluded:
                return False
            if key in targets:
                return sig == targets[key]["signature"]
            if cfg["runtime"] not in monitor.NATIVE:
                return False
            if key.startswith("disk:"):
                return (
                    (paths is None or key[5:] in paths)
                    and sig == str(rules.disk)
                    and rules.disk
                )
            return (
                key in ("cpu", "memory")
                and sig == str(getattr(rules, key))
                and getattr(rules, key)
            )

        return targets, valid

    def _reconcile(self, book):
        targets, valid = self._conditions(book)
        for key, (sig, _) in list(self.streaks.items()):
            if not valid(key, sig):
                del self.streaks[key]
        for item in list(book.active):
            if not valid(item.key, item.signature):
                self._end(book, item, "closed")
            elif item.key in targets:
                item.name = targets[item.key]["name"]
        for d in book.deliveries:
            if d.status == "queued" and not self._eligible(book, d, valid):
                d.status, d.detail = "skipped", "已暂停通知、关闭渠道或告警状态已变化"

    def refresh(self):
        with self.lock:
            if self.problem or not (
                self.state.active or self.streaks or self.state.deliveries
            ):
                return
            updated = deepcopy(self.state)
            self._reconcile(updated)
            if updated != self.state:
                self._commit(updated)

    def begin(self, cfg):
        with self.lock:
            if (
                not self.problem
                and cfg is self.cfg.current()
                and cfg.get("monitor")
                and self.state.settings.enabled
            ):
                return (cfg, self.rules_epoch)

    def service(self, context, target, row):
        a, h = target
        key, signature = _target(a, h)
        self._observe(
            context,
            key,
            signature,
            a["name"],
            _observation(a, row),
            running=bool(row and row.get("state") == "running"),
        )

    def resources(self, context, resources, fresh_disk):
        rules = self.state.settings
        values = [
            ("cpu", "本机 CPU", rules.cpu, resources["cpu_percent"]),
            ("memory", "本机内存", rules.memory, resources["memory"]["percent"]),
        ]
        if fresh_disk:
            cfg, epoch = context
            if rules.disk and not cfg["settings"].get("disks"):
                drives = {d["drive"] for d in resources["disks"]}
                with self.lock:
                    if cfg is not self.cfg.current() or epoch != self.rules_epoch:
                        return
                    if drives != self.default_drives:
                        self.default_drives = drives
                        self.refresh()
            values.extend(
                (
                    f"disk:{d['drive']}",
                    f"本机磁盘 {d['drive']}",
                    rules.disk,
                    d["percent"],
                )
                for d in {row["drive"]: row for row in resources["disks"]}.values()
            )
        for key, name, limit, value in values:
            if limit:
                reason = (
                    None
                    if value is None
                    else (
                        f"使用率 {value:g}%，达到设定的 {limit}%"
                        if value >= limit
                        else ""
                    )
                )
                self._observe(context, key, str(limit), name, reason)

    def _observe(self, context, key, sig, name, reason, *, running=True):
        with self.lock:
            cfg, epoch = context
            rules = self.state.settings
            if (
                self.stopped.is_set()
                or cfg is not self.cfg.current()
                or epoch != self.rules_epoch
                or key in rules.excluded
            ):
                return
            # A different process may answer at the same port. After a stop,
            # require the configured service to be running as well as reachable.
            if (
                reason == ""
                and not running
                and any(
                    item.key == key and item.reason == STOPPED
                    for item in self.state.active
                )
            ):
                reason = None
            last, count = self.streaks.get(key, (sig, 0))
            if last != sig or reason is None:
                count = 0
            if reason is None:
                self.streaks.pop(key, None)
                return
            count = max(0, count) + 1 if reason else min(0, count) - 1
            self.streaks[key] = (sig, count)
            if -rules.recoveries < count < rules.failures:
                return
            item = next((x for x in self.state.active if x.key == key), None)
            if bool(item) == bool(reason):
                return
            updated = deepcopy(self.state)
            if reason:
                item = Incident(
                    id=uid(), key=key, name=name, signature=sig, at=now(), reason=reason
                )
                updated.active.insert(0, item)
                self._notify(updated, item, "firing")
            else:
                self._end(
                    updated, next(x for x in updated.active if x.key == key), "resolved"
                )
            self._commit(updated)

    def _end(self, book, item, status):
        book.active.remove(item)
        item.status, item.endAt = status, now()
        book.history.insert(0, item)
        del book.history[100:]
        if status == "resolved":
            self._notify(book, item, "resolved")

    def _notify(self, book, item, event):
        for channel in CHANNELS:
            if getattr(book.settings, channel):
                self._enqueue(book, channel, event, item)

    def _enqueue(self, book, channel, event, item=None):
        if event == "test":
            label, message = (
                "测试通知",
                "收到这条消息，说明 FastLog 的通知渠道可以使用。",
            )
        else:
            label = "异常" if event == "firing" else "已恢复"
            # Keep paths, display names, URLs and remote error text out of the payload.
            subject = (
                item.key.split(":", 1)[0] if item.key.startswith("disk:") else item.key
            )
            reason = item.reason if event == "firing" else "检查已连续通过"
            message = f"{subject} · {reason}。请在 FastLog 查看详情。"
        quiet = event != "test" and book.mutedUntil > time.time()
        d = Delivery(
            id=uid(),
            channel=channel,
            event=event,
            key=item.key if item else "",
            incident=item.id if item else "",
            at=now(),
            title=f"FastLog · {label}",
            message=message,
            status="skipped" if quiet else "queued",
            detail="暂停通知期间只记录，不补发" if quiet else "",
        )
        book.deliveries.insert(0, d)
        if len(book.deliveries) > MAX_DELIVERIES:
            obsolete = next(
                (
                    x
                    for x in reversed(book.deliveries)
                    if x.status not in ("queued", "sending")
                ),
                None,
            )
            if obsolete:
                book.deliveries.remove(obsolete)
            else:
                # Preserve the in-flight send, discard oldest pending work on overload.
                book.deliveries.remove(
                    next(x for x in reversed(book.deliveries) if x.status == "queued")
                )
                LOG.warning("通知队列已满，最早的待发送消息已丢弃")

    def _eligible(self, book, d, valid=None):
        if d.event == "test":
            return True
        if (
            not (
                book.settings.enabled
                and self.cfg.current().get("monitor")
                and getattr(book.settings, d.channel)
            )
            or book.mutedUntil > time.time()
        ):
            return False
        latest = next((x for x in book.active if x.key == d.key), None)
        if d.event == "resolved":
            if latest:
                return False
            latest = next((x for x in book.history if x.key == d.key), None)
        if latest is None or latest.id != d.incident:
            return False
        if valid is None:
            _, valid = self._conditions(book)
        return bool(valid(d.key, latest.signature))

    def _worker(self):
        while not self.stopped.is_set():
            self.wake.wait()
            self.wake.clear()
            try:
                while not self.stopped.is_set() and self._deliver_one():
                    pass
            except (OSError, ValueError):
                LOG.warning("无法写入通知记录，已停止本轮发送")

    def _deliver_one(self):
        with self.lock:
            book = deepcopy(self.state)
            d = next(
                (x for x in reversed(book.deliveries) if x.status == "queued"), None
            )
            if d is None:
                return False
            if not self._eligible(book, d):
                d.status, d.detail = "skipped", "已暂停通知、关闭渠道或告警状态已变化"
                self._commit(book)
                return True
            d.status, d.attempts = "sending", d.attempts + 1
            self._commit(book)
            payload = d.model_dump(include={"id", "event", "title", "message", "at"})
        try:
            self.transport.send(d.channel, payload)
            status, detail = "sent", "通知服务已接收"
        except ValueError as exc:
            # The transport provides fixed, redacted failure messages.
            status, detail = "failed", str(exc)
        except Exception:
            status, detail = "failed", "发送失败，请检查通知渠道"
        with self.lock:
            book = deepcopy(self.state)
            record = next(x for x in book.deliveries if x.id == d.id)
            record.status, record.detail = status, detail
            self._commit(book)
        return True

    def summary(self):
        with self.lock:
            return dict(
                enabled=self.state.settings.enabled,
                count=len(self.state.active),
                names=[x.name for x in self.state.active[:3]],
                unread=sum(not x.ackAt for x in self.state.active),
                mutedUntil=self.state.mutedUntil,
                muted=self.state.mutedUntil > time.time(),
                problem=self.problem,
            )

    def view(self):
        with self.lock:
            book = self.state
            data = book.model_dump()
            for row in data["active"] + data["history"]:
                del row["signature"]
            targets, valid = self._conditions(book)
            for row, d in zip(data["deliveries"], book.deliveries):
                row["retryable"] = d.status == "failed" and self._eligible(
                    book, d, valid
                )
            return {
                **data,
                "muted": book.mutedUntil > time.time(),
                "targets": [
                    dict(key=t["key"], name=t["name"]) for t in targets.values()
                ],
                "channels": self.transport.channels(),
                "monitoring": bool(self.cfg.current().get("monitor")),
                "interval": monitor.INTERVAL,
                "diskInterval": monitor.DISK_INTERVAL,
                "resources": self.cfg.current()["runtime"] in monitor.NATIVE,
                "problem": self.problem,
            }

    def handle(self, request):
        with self.lock:
            if self.problem:
                raise ValueError(self.problem)
            if not isinstance(request, Ack) and request.rev != self.state.rev:
                raise HTTPException(
                    status_code=409, detail="告警设置已改变，请刷新后重试"
                )
            book = deepcopy(self.state)
            channels = self.transport.channels()
            if isinstance(request, Save):
                rules = request.settings
                if rules.model_fields_set != set(Rules.model_fields):
                    raise ValueError("请提交完整的告警设置")
                allowed = {t["key"] for t in self._targets()} | set(
                    book.settings.excluded
                )
                if set(rules.excluded) - allowed or len(set(rules.excluded)) != len(
                    rules.excluded
                ):
                    raise ValueError("请重新选择要提醒的监控项目")
                for channel in CHANNELS:
                    if (
                        rules.enabled
                        and getattr(rules, channel)
                        and not channels[channel]["configured"]
                    ):
                        raise ValueError("请先在服务器上配置所选通知渠道")
                book.settings, book.rev = rules, uid()
                self._reconcile(book)
                self.rules_epoch += 1
                self.streaks.clear()
            elif isinstance(request, Mute):
                if request.minutes not in (0, 60):
                    raise ValueError("仅支持暂停一小时或恢复通知")
                book.mutedUntil = int(time.time()) + 3600 if request.minutes else 0
                book.rev = uid()
                self._reconcile(book)
            elif isinstance(request, Ack):
                item = next((x for x in book.active if x.id == request.id), None)
                if item is None:
                    raise ValueError("此告警已经结束")
                item.ackAt = item.ackAt or now()
            elif isinstance(request, TestChannel):
                if not channels[request.channel]["configured"]:
                    raise ValueError("请先在服务器上配置通知渠道")
                if any(
                    d.event == "test"
                    and d.channel == request.channel
                    and d.status in ("queued", "sending")
                    for d in book.deliveries
                ):
                    raise ValueError("测试通知正在发送，请稍后查看结果")
                self._enqueue(book, request.channel, "test")
            elif isinstance(request, Retry):
                d = next((x for x in book.deliveries if x.id == request.id), None)
                if (
                    not d
                    or d.status != "failed"
                    or not self._eligible(book, d)
                    or not channels[d.channel]["configured"]
                ):
                    raise ValueError("这条消息当前不能重试，请核对告警状态与通知设置")
                d.status, d.detail = "queued", ""
            self._commit(book)
            return self.view()

    def router(self, sessions):
        api = APIRouter(
            prefix="/api/alerts", dependencies=[Depends(sessions.admin_only)]
        )

        @api.get("")
        def alerts():
            return self.view()

        @api.get("/summary")
        def summary():
            return self.summary()

        @api.post("")
        def action(request: Save | Ack | Mute | TestChannel | Retry):
            return self.handle(request)

        return api
