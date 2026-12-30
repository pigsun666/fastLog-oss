"""Quick setup acceptance. Run with Playwright from the OSS root.

    python tests/quick_browser.py

All files, the control plane and the example HTTP server are temporary.
No real project is executed, managed or published.
"""

from __future__ import annotations

import os
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from browser_flow import HOST, button, field, instance
from playwright.sync_api import Page, expect, sync_playwright

VERSION = "1.8.2"
LOG_LINE = "member-login-ok"


class Orders(BaseHTTPRequestHandler):
    def do_GET(self):
        replies = {"/ready": b"ok", "/version": ('{"version":"%s"}' % VERSION).encode()}
        body = replies.get(self.path, b"")
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextmanager
def orders():
    with ThreadingHTTPServer((HOST, 0), Orders) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            yield httpd.server_port
        finally:
            httpd.shutdown()
            worker.join(timeout=5)


def exercise(page: Page, origin: str, token: str, tmp: Path, port: int):
    def click(action, scope=""):
        button(page, action, scope).first.click()

    def fill(key, value):
        field(page, "quick." + key).fill(str(value))

    def state():
        reply = page.request.get(origin + "/api/state")
        assert reply.ok, reply.status
        data = reply.json()
        assert not data["feature"] and not data["manual"]
        assert not any(app["control"] or app["publish"] for app in data["apps"])
        return data

    def dimensions():
        for width in (390, 1360):
            page.set_viewport_size({"width": width, "height": 900})
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - window.innerWidth"
            )
            assert overflow <= 1, (width, overflow)

    def save(name):
        click("qCheck")
        fill("name", name)
        click("qSave")

    page.goto(origin, wait_until="domcontentloaded")
    page.locator("#token").fill(token)
    page.locator("#entry button").click()
    click("nav:apps", "nav")
    expect(page.locator(".qHome .qProject")).to_have_count(4)
    assert not state()["apps"] and not state()["monitors"]
    dimensions()
    click("addHost")
    expect(page.locator("#modal")).to_contain_text("SSH")
    click("close", "#modal")
    for kind in ("java", "site", "python", "compose"):
        click("qGoal:publish")
        expect(button(page, "qOpen:" + kind)).to_have_count(0)
        click("scene:new")
        expect(button(page, "setup:" + kind)).to_be_visible()
        click("scene:existing")
        expect(button(page, "qOpen:" + kind)).to_be_visible()
        expect(field(page, "quick.url")).to_have_count(0)
        dimensions()
        click("nav:apps", "nav")
    click("qGoal:status")
    expect(field(page, "quick.url")).to_be_visible()
    expect(button(page, "qMode:dir")).to_have_count(0)
    dimensions()
    click("qMode:http")
    fill("port", port)
    fill("health", "/ready")
    page.locator(".qExtra summary").first.click()
    fill("version", "/version")
    save("本机订单")
    expect(page.locator(".watchItem").filter(has_text="本机订单")).to_be_visible()
    assert not state()["apps"]
    watched = next(a for a in state()["monitors"] if a["name"] == "本机订单")
    assert watched["enabled"] and not watched["appId"]
    assert watched["probe"] == "http" and watched["port"] == port
    reply = page.request.get(origin + "/api/probe", params={"monitor": watched["id"]})
    assert reply.ok and reply.json()["version"] == VERSION
    print("PASS quick status, actual localhost HTTP and version", flush=True)

    logs = tmp / "member-logs"
    logs.mkdir()
    (logs / "member.log").write_text(LOG_LINE + "\n", encoding="utf-8")
    click("nav:apps", "nav")
    click("qGoal:logs")
    expect(field(page, "quick.url")).to_have_count(0)
    fill("path", logs)
    save("会员记录")
    expect(page.locator("#logText")).to_contain_text(LOG_LINE)
    source_id = next(s["id"] for s in state()["sources"] if Path(s["path"]) == logs)
    assert not state()["apps"] and len(state()["monitors"]) == 1
    print("PASS quick log preview and real log viewer", flush=True)

    site = tmp / "company"
    site.mkdir()
    home = site / "index.html"
    home.write_bytes(b"<h1>existing site</h1>")
    click("nav:apps", "nav")
    click("qGoal:publish")
    click("scene:existing")
    click("qOpen:site")
    fill("path", site)
    click("qCheck")
    field(page, "quick.publish").locator("..").click()
    expect(field(page, "quick.publish")).to_be_checked()
    click("qBack")
    fill("path", str(site) + "/")
    fill("path", site)
    click("qCheck")
    expect(field(page, "quick.publish")).not_to_be_checked()
    fill("name", "已有官网")
    click("qSave")
    expect(page.locator("#appRows")).to_contain_text("已有官网")
    saved = next(a for a in state()["apps"] if a["name"] == "已有官网")
    assert saved["mode"] == "site" and Path(saved["path"]) == site
    assert not saved["monitor"] and not saved["logs"]
    click("appLogs:" + saved["id"], "#modal")
    field(page, "linked." + source_id).check()
    click("accept", "#modal")
    expect(page.locator("#modal .modalH")).to_contain_text("核对配置")
    click("accept", "#modal")
    expect(page.locator("#modal")).not_to_be_visible()
    linked = state()["apps"][0]
    assert linked["logs"] == [source_id] and linked["defaultSource"] == source_id
    assert not linked["monitor"]
    click("extra:" + saved["id"])
    click("qMonitor:" + saved["id"], "#modal")
    click("qMode:tcp")
    expect(field(page, "quick.account")).to_have_count(0)
    expect(field(page, "quick.health")).to_have_count(0)
    fill("port", port)
    click("qCheck")
    expect(field(page, "quick.appId")).to_have_value(saved["id"])
    fill("name", "订单端口")
    click("qSave")
    expect(page.locator(".watchItem").filter(has_text="订单端口")).to_be_visible()
    assert state()["apps"] == [linked]
    monitor = next(m for m in state()["monitors"] if m["probe"] == "tcp")
    assert monitor["appId"] == saved["id"]
    mid = monitor["id"]
    click("nav:checks")
    dimensions()
    click("qEditMonitor:" + mid)
    click("qCheck")
    field(page, "quick.appId").select_option("")
    fill("name", "端口检查")
    click("qSave")
    expect(page.locator(".content")).to_contain_text("端口检查")
    assert not next(m for m in state()["monitors"] if m["id"] == mid)["appId"]
    for action in ("toggleMonitor:", "remove:monitors:"):
        click(action + mid)
        click("accept", "#modal")
        expect(page.locator("#modal")).not_to_be_visible()
        if action == "toggleMonitor:":
            expect(button(page, action + mid)).to_have_text("启用")
    assert len(state()["monitors"]) == 1 and state()["apps"] == [linked]
    print("PASS optional log and TCP links, edit, unlink, pause, delete")

    new_logs = tmp / "site-logs"
    new_logs.mkdir()
    (new_logs / "access.log").write_text("site-online\n", encoding="utf-8")
    click("nav:myApps", ".sidebar")
    click("extra:" + saved["id"])
    click("appLogs:" + saved["id"], "#modal")
    click("qLinkFile:" + saved["id"], "#modal")
    fill("path", new_logs)
    click("qCheck")
    expect(field(page, "quick.link")).to_be_checked()
    fill("name", "网站访问记录")
    click("qSave")
    expect(page.locator("#logText")).to_contain_text("site-online")
    result = state()
    assert result["apps"][0]["defaultSource"] == source_id
    assert result["apps"][0]["logs"] == [source_id, "site-logs"]
    assert not result["apps"][0]["monitor"] and len(result["monitors"]) == 1
    print("PASS new log linked from existing site, preserving the default")

    assert (
        list(site.iterdir()) == [home]
        and home.read_bytes() == b"<h1>existing site</h1>"
    )
    print(
        "PASS existing static site saved without writing or granting release",
        flush=True,
    )

    if os.name == "posix":
        click("nav:apps", "nav")
        click("qGoal:publish")
        click("scene:existing")
        click("qOpen:java")
        if field(page, "quick.method").count():
            field(page, "quick.method").select_option("shell")
        jar = tmp / "member.jar"
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
        before_jar = jar.read_bytes()
        script = tmp / "update.sh"
        script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        script.chmod(0o700)
        fill("path", jar)
        fill("script", script)
        fill("handoff", tmp / "new-member.jar")
        save("会员服务")
        expect(page.locator("#appRows")).to_contain_text("会员服务")
        click("close", "#modal")
        saved = next(a for a in state()["apps"] if a["name"] == "会员服务")
        assert not saved["monitor"]
        assert saved["mode"] == "shell" and jar.read_bytes() == before_jar
        assert not (tmp / "new-member.jar").exists()
        print("PASS JAR and script settings checked without replacing any file")

    click("nav:apps", "nav")
    click("qGoal:status")
    fill("url", "http://localhost/private")
    click("qCheck")
    expect(page.locator("#error")).not_to_be_empty()
    assert not field(page, "quick.name").count()
    assert not any(a["probe"] == "url" for a in state()["apps"])
    print("PASS public URL mode refuses a local address")

    source = tmp / "orders"
    source.mkdir()
    marker = source / "main.py"
    marker.write_text("raise RuntimeError('must not execute')\n", encoding="utf-8")
    (source / "VERSION").write_text(VERSION, encoding="utf-8")
    before = state()
    click("nav:apps", "nav")
    click("qGoal:publish")
    click("scene:existing")
    click("qOpen:auto")
    fill("path", source)
    click("qCheck")
    accept = button(page, "accept", "#modal")
    found = page.locator(
        '.qChoice:visible, [data-key="quick.health"]:visible, [data-key="quick.port"]:visible'
    ).first
    # Permission confirmation starts the lookup. A second click would review
    # the draft immediately if the first response arrived between clicks.
    expect(accept).to_be_visible()
    with page.expect_response(
        lambda res: (
            res.url == origin + "/api/adopt"
            and res.request.method == "POST"
            and res.request.post_data_json["action"] == "locate"
        )
    ) as lookup:
        accept.click()
    assert lookup.value.ok, lookup.value.status
    expect(page.locator("#modal")).not_to_be_visible()
    expect(found).to_be_visible()
    expect(button(page, "qCheck")).to_contain_text("核对草稿")
    expect(button(page, "qSave")).to_have_count(0)
    dimensions()
    after = state()
    assert before["apps"] == after["apps"]
    assert before.get("adoptions") == after.get("adoptions")
    assert {f.name for f in source.iterdir()} == {"VERSION", "main.py"}
    print("PASS read-only Python directory detection without registering a service")
    click("qBack")
    click("qBack")
    click("qOpen:auto")
    fill("path", source)
    (source / "compose.yaml").touch()
    click("qCheck")
    expect(button(page, "qType:python")).to_be_visible()
    click("qType:python")
    fill("port", port)
    fill("health", "/ready")
    page.locator(".qExtra summary").first.click()
    fill("version", "/version")
    save("待接入的订单")
    expect(field(page, "join.name")).to_have_value("待接入的订单")
    expect(field(page, "join.directory")).to_have_value(str(source))
    assert not field(page, "join.id").is_visible()
    expect(field(page, "join.python")).to_be_visible()
    expect(field(page, "join.python")).to_have_value("")
    assert not field(page, "join.scripts").is_visible()
    dimensions()
    record = state()["adoptions"][0]
    assert record["stage"] == "draft" and record["spec"]["entry"] == "main.py"
    assert not record["spec"]["allowStatus"]
    assert before["apps"] == state()["apps"]
    print("PASS mixed project requires a choice, then saves only a draft")

    # Only read the dedicated test directory. No Docker connection is needed.
    child = source / "billing"
    child.mkdir()
    (child / "app.py").write_text("from fastapi import FastAPI\nraise SystemExit(4)")
    (child / "start.sh").write_text("uvicorn app:api --port 5000")
    (child / "orders.jar").write_bytes(b"dummy")
    (child / "index.html").write_text("<h1>Website</h1>")
    (child / ".env").write_text("SENTINEL_MUST_NOT_APPEAR=1")
    click("nav:apps", "nav")
    click("nav:hosts", ".sidebar")
    click("inventory:local")
    expect(field(page, "inv.directory")).to_have_value(str(source))
    click("searchProjects")
    results = page.locator("#inventoryResults")
    expect(results).to_contain_text("Uvicorn")
    expect(results).to_contain_text("FastAPI")
    expect(results).to_contain_text("Docker Compose")
    expect(results).not_to_contain_text("SENTINEL_MUST_NOT_APPEAR")
    dimensions()
    field(page, "inv.filter").select_option("java")
    expect(results.locator("article")).to_have_count(1)
    results.locator("article button").click()
    expect(field(page, "quick.path")).to_have_value(str(child / "orders.jar"))
    click("qBack")
    expect(field(page, "inv.filter")).to_have_value("java")
    expect(results.locator("article")).to_have_count(1)
    click("nav:apps", "nav")
    click("qGoal:publish")
    click("scene:existing")
    click("inventory")
    click("searchProjects")
    field(page, "inv.filter").select_option("python")
    results.locator("article").filter(has_text="Uvicorn").locator("button").click()
    expect(field(page, "quick.path")).to_have_value(str(child))
    click("qCheck")
    expect(field(page, "quick.port")).to_be_visible()
    assert state()["adoptions"] == [record]
    assert not state()["onboarding"]["trial"] and not state()["onboarding"]["adopt"]
    click("nav:apps", "nav")
    click("nav:hosts", ".sidebar")
    click("inventory:local")
    field(page, "inv.directory").fill(str(logs))
    click("searchProjects")
    expect(page.locator("#modal")).to_contain_text("将替换")
    click("close", "#modal")
    assert state()["onboarding"]["sourceRoot"] == str(source)
    click("searchProjects")
    click("accept", "#modal")
    expect(results).to_contain_text("找到 0 条线索")
    assert state()["onboarding"]["sourceRoot"] == str(logs)
    print("PASS project discovery, filter, handoff, read-only changes and cancellation")

    click("nav:myApps", ".sidebar")
    site_id = next(a["id"] for a in state()["apps"] if a["mode"] == "site")
    click("overview:" + site_id, "#appRows")
    expect(page.locator(".overview")).to_contain_text("静态文件")
    dimensions()
    click("overviewTab:logs")
    expect(page.locator(".overview")).to_contain_text("会员记录")
    click("appLogs:" + site_id)
    click("qLinkFile:" + site_id, "#modal")
    click("qBack")
    expect(page.locator(".overview")).to_contain_text("会员记录")
    click("overviewTab:watches")
    expect(page.locator(".overview")).to_contain_text("没有单独关联的监控")
    click("qMonitor:" + site_id)
    click("qBack")
    expect(page.locator(".overview")).to_contain_text("没有单独关联的监控")
    click("overviewTab:settings")
    expect(page.locator(".overview")).to_contain_text(str(site))
    click("overviewTab:history")
    expect(page.locator(".overview")).to_contain_text("还没有发布记录")
    print("PASS overview for saved app with optional logs and no active monitors")

    click("nav:apps", "nav")
    click("qGoal:logs")
    fill("path", logs)
    with page.expect_popup() as popup:
        page.locator(".qHelp a").first.click()
    guide = popup.value
    expect(guide.locator("#watch")).to_be_visible()
    assert guide.locator("aside nav a").count() == 14
    for width in (390, 1280):
        guide.set_viewport_size({"width": width, "height": 850})
        for name in ("java", "site", "python", "compose", "alerts", "upgrade"):
            guide.goto(origin + "/static/guide.html#" + name)
            expect(guide.locator("#" + name)).to_be_visible()
            assert (
                guide.evaluate("document.documentElement.scrollWidth-innerWidth") <= 1
            )
    guide.locator("#lookup input").fill("WinSW")
    expect(guide.locator("#matches button").first).to_be_visible()
    guide.close()
    expect(field(page, "quick.path")).to_have_value(str(logs))
    print("PASS six help chapters, search and return to the same form")


def main():
    with tempfile.TemporaryDirectory(prefix="fastlog-quick-") as work:
        tmp = Path(work).resolve()
        with (
            instance(tmp) as (origin, token),
            orders() as port,
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch(
                headless=True,
                executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
                args=["--no-proxy-server"],
            )
            errors = []
            try:
                page = browser.new_page(locale="zh-CN", service_workers="block")
                page.set_default_timeout(12000)

                def local_only(route):
                    if route.request.url.startswith(origin + "/"):
                        route.continue_()
                    else:
                        errors.append("unexpected non-console request")
                        route.abort()

                page.route("**/*", local_only)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                exercise(page, origin, token, tmp, port)
                assert not errors, errors
            finally:
                browser.close()


if __name__ == "__main__":
    main()
