"""Isolated browser check of the read-only guide and the disposable upgrade drill."""

from __future__ import annotations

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
from fastlog.app import create_app
from scripts import demo_upgrade


@contextmanager
def instance(*, demo):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")}
    token = env["FASTLOG_OSS_ADMIN_TOKEN"] = secrets.token_urlsafe(24)
    with (
        tempfile.TemporaryDirectory(prefix="fl-upgrade-") as directory,
        patch.dict(os.environ, env, clear=True),
        socket.socket() as sock,
    ):
        sock.bind(("127.0.0.1", 0))
        root = Path(directory).resolve()
        app = demo_upgrade.build(root) if demo else create_app(root / "instance")
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="error", access_log=False, proxy_headers=False
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        thread.start()
        try:
            end = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < end:
                time.sleep(0.05)
            assert server.started, "Temporary console failed to start"
            yield origin, token
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive(), "Temporary console did not shut down"


def action(page, name):
    return page.locator(f'button[data-act="{name}"]:visible').first


def login(page, origin, token):
    page.goto(origin)
    page.locator("#token").fill(token)
    page.locator("#entry button").click()
    expect(action(page, "nav:apps")).to_be_visible()


def responsive(page, label):
    for width in (390, 1360):
        page.set_viewport_size({"width": width, "height": 940})
        overflow = page.evaluate(
            """() => [document.documentElement, ...document.querySelectorAll(
              'main, main .card, .upgrade-view, .upgrade-drill, .upgrade-view details'
            )].filter(el => el.scrollWidth > el.clientWidth + 1)
              .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth])"""
        )
        assert not overflow, (label, width, overflow)
        if folder := os.getenv("FASTLOG_TEST_SHOTS"):
            name = {
                ("drill", 1360): "desktop",
                ("drill", 390): "mobile",
                ("restore", 1360): "finish",
                ("guide-upgrade", 1360): "guide",
                ("guide-upgrade", 390): "guide-mobile",
            }.get((label, width))
            if name:
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(
                    path=Path(folder) / f"upgrade-{name}.png", full_page=True
                )


def state(page, origin):
    response = page.request.get(origin + "/api/state")
    assert response.ok
    data = response.json()
    return data["rev"], data["apps"], data["feature"], data["manual"]


def guide(page, origin, token):
    assert page.request.get(origin + "/api/maintenance").status == 401
    login(page, origin, token)
    before = state(page, origin)
    action(page, "nav:apps").click()
    action(page, "nav:backups").click()
    action(page, "backupTab:instance").click()
    view = page.locator(".upgrade-view")
    expect(view).to_contain_text("升级前检查")
    expect(page.locator(".upgrade-drill")).to_have_count(0)
    result = page.request.get(origin + "/api/maintenance")
    assert result.ok and result.json()["version"] == "1.0.0"
    assert token not in result.text()
    assert page.request.get(origin + "/api/demo/upgrade").status == 404
    responsive(page, "preflight")
    view.locator("details summary").click()
    expect(view.locator("details code")).to_have_text(result.json()["home"])
    responsive(page, "details")
    for key, command in (("restore", "restore "), ("upgrade", "upgrade --home")):
        action(page, "maintenanceGuide:" + key).click()
        command_line = view.locator(".up-guide #maintenance-1")
        expect(command_line).to_be_visible()
        expect(command_line).to_contain_text("fastlog " + command)
        responsive(page, "guide-" + key)
    assert state(page, origin) == before
    print(
        "PASS read-only checks, upgrade and restore instructions, no demo in real app"
    )


def drill(page, origin, token):
    login(page, origin, token)
    view = page.locator(".upgrade-drill")
    expect(view).to_be_visible()
    before = state(page, origin)
    responsive(page, "drill")
    for step, next_step, upgraded, restored in (
        ("check", "upgrade", None, None),
        ("upgrade", "change", 3, None),
        ("change", "restore", 8, None),
        ("restore", "again", 8, 3),
    ):
        action(page, "drill:" + step).click()
        following = action(page, "drill:" + next_step)
        expect(following).to_be_enabled(timeout=20000)
        if step == "upgrade":
            page.reload()
            expect(following).to_be_enabled(timeout=15000)
        record = page.request.get(origin + "/api/demo/upgrade").json()
        assert record["next"] == next_step and record["files"] > 0
        assert (record["old"], record["upgraded"], record["restored"]) == (
            3,
            upgraded,
            restored,
        )
        responsive(page, step)
    expect(view).to_contain_text("恢复完成")
    assert state(page, origin) == before
    action(page, "drill:again").click()
    expect(action(page, "drill:check")).to_be_enabled()
    print(
        "PASS isolated upgrade, reload, simulated change, recovery, reset and two widths"
    )


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
            args=["--no-proxy-server"],
        )
        try:
            for demo, run in ((False, guide), (True, drill)):
                with instance(demo=demo) as (origin, token):
                    page = browser.new_page(locale="zh-CN", service_workers="block")
                    page.set_default_timeout(15000)
                    errors = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    try:
                        run(page, origin, token)
                        assert not errors, errors
                    except Exception:
                        print(page.locator("body").inner_text()[-1600:], errors)
                        raise
                    finally:
                        page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
