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
    expect(button(page, "qOpen:python").first).to_be_visible()
    dimensions()
    click("qOpen:python")
    click("qMode:http")
    fill("port", port)
    fill("health", "/ready")
    page.locator(".qExtra summary").first.click()
    fill("version", "/version")
    save("本机订单")
    expect(page.locator(".watchItem").filter(has_text="本机订单")).to_be_visible()
    watched = next(a for a in state()["apps"] if a["name"] == "本机订单")
    assert watched["monitor"] and watched["mode"] == "none"
    assert watched["probe"] == "http" and watched["port"] == port
    reply = page.request.get(origin + "/api/probe", params={"app": watched["id"]})
    assert reply.ok and reply.json()["version"] == VERSION
    print("PASS quick status, actual localhost HTTP and version", flush=True)

    logs = tmp / "member-logs"
    logs.mkdir()
    (logs / "member.log").write_text(LOG_LINE + "\n", encoding="utf-8")
    click("nav:apps", "nav")
    click("qGoal:logs")
    click("qOpen:java")
    fill("path", logs)
    save("会员记录")
    expect(page.locator("#logText")).to_contain_text(LOG_LINE)
    assert any(Path(s["path"]) == logs for s in state()["sources"])
    print("PASS quick log preview and real log viewer", flush=True)

    site = tmp / "company"
    site.mkdir()
    home = site / "index.html"
    home.write_bytes(b"<h1>existing site</h1>")
    click("nav:apps", "nav")
    click("qGoal:publish")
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
        saved = next(a for a in state()["apps"] if a["name"] == "会员服务")
        assert saved["mode"] == "shell" and jar.read_bytes() == before_jar
        assert not (tmp / "new-member.jar").exists()
        print("PASS JAR and script settings checked without replacing any file")

    click("nav:apps", "nav")
    click("qGoal:status")
    click("qOpen:url")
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
    click("qGoal:status")
    click("qOpen:auto")
    fill("path", source)
    click("qCheck")
    accept = button(page, "accept", "#modal")
    found = page.locator(
        '.qChoice:visible, [data-key="quick.health"]:visible, [data-key="quick.port"]:visible'
    ).first
    expect(accept.or_(found).first).to_be_visible()
    if accept.is_visible():
        accept.click()
        expect(page.locator("#modal")).not_to_be_visible()
        if not found.is_visible() and button(page, "qCheck").is_visible():
            click("qCheck")
    expect(found).to_be_visible()
    dimensions()
    after = state()
    assert before["apps"] == after["apps"]
    assert before.get("adoptions") == after.get("adoptions")
    assert {f.name for f in source.iterdir()} == {"VERSION", "main.py"}
    print("PASS read-only Python directory detection without registering a service")
    click("qBack")
    click("qBack")
    click("qGoal:publish")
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

    click("nav:apps", "nav")
    click("qGoal:logs")
    click("qOpen:compose")
    fill("path", logs)
    with page.expect_popup() as popup:
        page.locator(".qHelp a").first.click()
    guide = popup.value
    expect(guide.locator("#compose")).to_be_visible()
    assert guide.locator("aside nav a").count() == 12
    for width in (390, 1280):
        guide.set_viewport_size({"width": width, "height": 850})
        for name in ("java", "site", "python", "compose"):
            guide.goto(origin + "/static/guide.html#" + name)
            expect(guide.locator("#" + name)).to_be_visible()
            assert (
                guide.evaluate("document.documentElement.scrollWidth-innerWidth") <= 1
            )
    guide.locator("#lookup input").fill("WinSW")
    expect(guide.locator("#matches button").first).to_be_visible()
    guide.close()
    expect(field(page, "quick.path")).to_have_value(str(logs))
    print("PASS four help chapters, search and return to the same form")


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
