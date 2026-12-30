"""Browser acceptance for the isolated alert demo. No real recipients or services."""

import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog import monitor
from fastlog.app import create_app
from scripts.demo_alerts import Inbox, build


@contextmanager
def instance(*, demo=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")}
    token = env["FASTLOG_OSS_ADMIN_TOKEN"] = secrets.token_urlsafe(24)
    with (
        tempfile.TemporaryDirectory(prefix="fl-alerts-") as folder,
        patch.dict(os.environ, env, clear=True),
        patch.object(monitor, "INTERVAL", monitor.INTERVAL),
        socket.socket() as sock,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        root = Path(folder).resolve()
        app = build(root, port) if demo else create_app(root / "instance")
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="error", access_log=False, proxy_headers=False
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            end = time.monotonic() + 12
            while not server.started and thread.is_alive() and time.monotonic() < end:
                time.sleep(0.05)
            assert server.started, "Temporary alert console failed to start"
            yield f"http://127.0.0.1:{port}", token
        finally:
            server.should_exit = True
            thread.join(12)
            assert not thread.is_alive(), "Temporary console did not shut down"


def responsive(page, label):
    for width in (390, 1360):
        page.set_viewport_size({"width": width, "height": 940})
        overflow = page.evaluate(
            """() => [document.documentElement, ...document.querySelectorAll(
                'main, .alert-summary, .alert-incident, main .card, dialog[open] .modalB'
            )].filter(el => el.scrollWidth > el.clientWidth + 1)
              .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth])"""
        )
        assert not overflow, (label, width, overflow)


def exercise(page, origin, token):
    def click(action):
        page.locator(f'button[data-act="{action}"]:visible').first.click()

    def center():
        click("nav:apps")
        click("nav:alerts")
        expect(page.locator(".alert-demo")).to_be_visible()

    def deployment_state():
        state = page.request.get(origin + "/api/state").json()
        tasks = page.request.get(origin + "/api/tasks").json()["tasks"]
        return state["apps"], state["feature"], state["manual"], tasks

    page.goto(origin)
    page.locator("#token").fill(token)
    page.locator("#entry button").click()
    center()
    before = deployment_state()
    responsive(page, "active")
    incident = page.locator(".alert-incident").filter(has_text="订单 API")
    expect(incident).to_have_count(0)
    click("alert:fault")
    expect(incident).to_have_count(1, timeout=30000)
    responsive(page, "fault")
    expect(page.locator(".alert-unread")).to_have_text("1")
    incident.locator('button[data-act^="alert:ack:"]').click()
    expect(incident).to_contain_text("已知晓")
    print("PASS isolated HTTP fault and acknowledgement")

    # Acknowledging an incident does not fix the service or issue a release.
    page.reload()
    center()
    expect(incident).to_contain_text("已知晓")
    expect(page.locator(".alert-unread")).to_be_empty()
    click("nav:monitor")
    summary = page.locator(".alert-summary")
    expect(summary).to_contain_text("1 条告警")
    responsive(page, "summary")
    summary.locator('button[data-act="nav:alerts"]').click()
    expect(incident).to_have_count(1)
    click("alert:recover")
    expect(incident).to_have_count(0, timeout=30000)
    click("alert:tab:history")
    main = page.locator("main")
    expect(incident).to_contain_text("已恢复", timeout=20000)
    responsive(page, "history")
    click("alert:tab:deliveries")
    sent = main.locator(".alert-delivery").filter(has_text="已发送")
    expect(sent).to_have_count(2, timeout=20000)
    # Both messages must concern the same incident, with no repeat on ack/reload.
    alerts = page.request.get(origin + "/api/alerts").json()
    (record,) = alerts["history"]
    assert record["ackAt"] and record["status"] == "resolved"
    assert [
        (d["incident"], d["event"], d["status"]) for d in reversed(alerts["deliveries"])
    ] == [
        (record["id"], "firing", "sent"),
        (record["id"], "resolved", "sent"),
    ]
    responsive(page, "deliveries")
    click("alert:tab:settings")
    responsive(page, "settings")
    failures = page.locator('[data-key="alert.failures"]')
    failures.select_option("3")
    with patch.object(Inbox, "send", side_effect=ValueError("模拟通知暂不可用")):
        click("alert:test:email")
        click("accept")
        expect(page.locator("#alert-test-email")).to_contain_text(
            "模拟通知暂不可用", timeout=15000
        )
    expect(failures).to_have_value("3")
    click("alert:test:webhook")
    click("accept")
    expect(page.locator("#alert-test-webhook")).to_contain_text(
        "模拟收件箱已接收", timeout=15000
    )
    expect(failures).to_have_value("3")
    assert page.request.get(origin + "/api/alerts").json()["settings"]["failures"] == 2
    responsive(page, "draft test result")
    click("alert:save")
    expect(main).to_contain_text("连续 3 次异常")
    click("alert:tab:deliveries")
    failed = main.locator(".alert-delivery").filter(has_text="模拟通知暂不可用")
    failed.get_by_role("button", name="重试").click()
    expect(page.locator("dialog[open]")).to_contain_text("重试发送")
    click("accept")
    expect(sent.filter(has_text="共尝试 2 次")).to_have_count(1, timeout=15000)
    click("alert:mute:60")
    expect(main).to_contain_text("自动通知已暂停")
    # A browser clock jump must never turn a resume click into another mute.
    page.evaluate("window.savedNow = Date.now; Date.now = () => 4102444800000")
    click("alert:mute:0")
    page.evaluate("Date.now = window.savedNow; delete window.savedNow")
    assert not page.request.get(origin + "/api/alerts").json()["muted"]
    expect(main).not_to_contain_text("自动通知已暂停")
    click("alert:tab:settings")
    click("alert:test:email")
    expect(page.locator("dialog[open]")).to_contain_text("模拟收件箱")
    click("accept")
    expect(sent.filter(has_text="邮件 · 测试通知")).to_have_count(2, timeout=20000)
    click("alert:tab:active")
    expect(incident).to_have_count(0)
    assert deployment_state() == before
    print(
        "PASS reload, recovery, unsaved drafts, failed test notification, retry, mute and resume"
    )
    print("PASS responsive layout and unchanged deployment state")


def first_use(page, origin, token):
    def click(action):
        page.locator(f'button[data-act="{action}"]:visible').first.click()

    page.goto(origin)
    page.locator("#token").fill(token)
    page.locator("#entry button").click()
    click("nav:apps")
    click("nav:alerts")
    expect(page.locator("main")).to_contain_text("需要异常提醒吗")
    expect(page.locator(".alert-demo")).to_have_count(0)
    assert page.request.get(origin + "/demo/orders").status == 404
    assert not page.request.get(origin + "/api/alerts").json()["settings"]["enabled"]
    click("alert:tab:settings")
    expect(page.locator(".alert-channel").filter(has_text="未配置")).to_have_count(2)
    responsive(page, "empty channels")
    page.locator('[data-key="alert.enabled"] + i').click()
    cpu = page.locator('[data-key="alert.cpu"]')
    cpu.fill("101")
    click("alert:save")
    expect(page.locator("#error")).to_contain_text("0 到 100")
    cpu.fill("95")
    click("nav:monitor")
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("放弃未保存")
    dialog.get_by_text("取消", exact=True).click()
    expect(cpu).to_have_value("95")
    click("alert:save")
    expect(page.locator("main")).to_contain_text("仅站内记录")
    data = page.request.get(origin + "/api/alerts").json()
    assert data["settings"]["enabled"] and data["settings"]["cpu"] == 95
    assert not data["deliveries"]
    print(
        "PASS clean install, channels off, draft protection, thresholds and local-only alerts"
    )


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
            args=["--no-proxy-server"],
        )
        page = browser.new_page(locale="zh-CN", service_workers="block")
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            with instance(demo=False) as (origin, token):
                first_use(page, origin, token)
            with instance() as (origin, token):
                exercise(page, origin, token)
            assert not errors, errors
        except Exception:
            print(page.locator("body").inner_text()[-1600:], errors)
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
