"""Standalone local browser acceptance test. Never connects to an existing instance.

Run from the FastLog-OSS root with Playwright and its Chromium installed:
    python tests/browser_flow.py

FASTLOG_TEST_PYTHON may point at a different Python with FastLog's dependencies.
FASTLOG_TEST_CHROMIUM may point at an installed Chromium executable.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
APP = "site-e2e"
NAME = "验收站点"
INDEX = "<!doctype html><title>FastLog OSS</title><p>首次发布成功</p>\n"


def wait_ready(server: subprocess.Popen, port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"FastLog stopped during startup ({server.returncode})")
        connection = http.client.HTTPConnection(HOST, port, timeout=1)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            if response.status == 200 and server.poll() is None:
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(0.1)
    raise TimeoutError("Temporary FastLog instance failed its health check")


@contextmanager
def instance(tmp: Path, *, server_script=None):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")}
    env.update(
        FASTLOG_OSS_HOME=str(tmp / "instance"),
        FASTLOG_OSS_LISTEN=HOST,
        FASTLOG_OSS_PORT=str(port),
        FASTLOG_OSS_ADMIN_TOKEN=token,
        PYTHONUNBUFFERED="1",
    )
    command = [os.environ.get("FASTLOG_TEST_PYTHON") or sys.executable, "-m", "fastlog"]
    log = tmp / "server.log"
    with log.open("wb") as stream:
        kwargs = {
            "cwd": ROOT,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": stream,
            "stderr": subprocess.STDOUT,
        }
        try:
            subprocess.run(
                [*command, "init", "--sample"], check=True, timeout=30, **kwargs
            )
            serve = (
                [command[0], str(server_script), "--serve-fixture"]
                if server_script
                else [*command, "serve"]
            )
            server = subprocess.Popen(serve, **kwargs)
            try:
                wait_ready(server, port)
                yield f"http://{HOST}:{port}", token
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
        except Exception:
            messages = log.read_text(encoding="utf-8", errors="replace")
            print(messages[-5000:].replace(token, "***"), file=sys.stderr)
            raise


def button(page: Page, action: str, scope: str = ""):
    return page.locator(f'{scope} button[data-act="{action}"]:visible')


def field(page: Page, key: str):
    return page.locator(f'[data-key="{key}"]')


def logs(page: Page, origin: str, token: str) -> str:
    page.goto(origin, wait_until="domcontentloaded")
    page.locator("#token").fill(token)
    page.locator("#entry button").click()
    output = page.locator("#logText")
    expect(output).to_have_text(re.compile(r"\S"))
    source = field(page, "source").input_value()
    assert source
    button(page, "pause").click()
    expect(button(page, "pause")).to_have_text("继续跟踪")
    word = re.search(r"[\w-]{2,24}", output.inner_text())
    assert word, "The sample log should contain searchable text"
    field(page, "keyword").fill(word.group())
    button(page, "find").click()
    button(page, "context:0").click()
    expect(page.locator("#modal mark")).to_contain_text(word.group())
    page.get_by_role("button", name="返回结果").click()
    button(page, "closeSearch").click()
    button(page, "pause").click()
    expect(button(page, "pause")).to_have_text("暂停跟踪")
    print("PASS login, sample log, pause, search, context, resume")
    return source


def configure(page: Page, target: Path, source: str) -> None:
    button(page, "nav:apps", "nav").click()
    button(page, "qGoal:publish").click()
    button(page, "scene:new").click()
    button(page, "setup:site").click()
    expect(button(page, "step:1")).to_have_class("now")
    field(page, "w.name").fill(NAME)
    field(page, "w.id").fill(APP)
    field(page, "w.env").select_option("生产")
    expect(field(page, "w.publish")).not_to_be_checked()
    field(page, "w.publish").locator("..").click()

    button(page, "next").click()
    expect(button(page, "step:2")).to_have_class("now")
    expect(button(page, "mode:first")).to_have_attribute("aria-pressed", "true")
    field(page, "w.parent").fill(str(target.parent))
    field(page, "w.leaf").fill(target.name)

    button(page, "next").click()
    expect(button(page, "step:3")).to_have_class("now")
    expect(field(page, "w.ext")).to_have_value("zip")
    expect(field(page, "w.pattern")).to_have_value(f"{APP}-*.zip")
    expect(field(page, "w.rootMode")).to_have_value("auto")

    button(page, "next").click()
    expect(button(page, "step:4")).to_have_class("now")
    expect(field(page, f"log.{source}")).to_have_count(0)
    expect(field(page, "w.monitor")).to_have_count(0)
    field(page, "w.probe").select_option("none")

    button(page, "next").click()
    expect(button(page, "step:5")).to_have_class("now")
    expect(page.locator(".formcontent .kv")).to_contain_text(str(target))
    expect(button(page, "apply")).to_be_enabled()
    button(page, "apply").click()
    expect(page.locator("#modal h2.centered")).to_contain_text(NAME)
    assert not target.exists(), "Saving configuration must leave the target untouched"

    button(page, f"appLogs:{APP}", "#modal").click()
    field(page, f"linked.{source}").check()
    button(page, "accept", "#modal").click()
    expect(page.locator("#modal .modalH")).to_contain_text("核对配置")
    button(page, "accept", "#modal").click()
    expect(page.locator("#modal")).not_to_be_visible()
    button(page, f"open:{APP}", "#appRows").click()
    expect(page.locator(".releaseContent")).to_contain_text("当前已关闭业务发布")
    expect(button(page, "localFile")).to_have_count(0)
    button(page, "nav:system", ".releaseContent").click()
    feature = field(page, "admin.feature")
    expect(feature).not_to_be_checked()
    feature.locator("..").click()
    expect(feature).to_be_checked()
    expect(field(page, "admin.manual")).not_to_be_checked()
    button(page, "saveSettings").click()
    button(page, "accept", "#modal").click()
    expect(page.locator("#modal")).not_to_be_visible()
    expect(page.locator(".sideStatus")).to_contain_text("业务发布已开启")
    print(
        "PASS five-step site setup, default write restriction, explicit release permission"
    )


def publish(page: Page, tmp: Path, target: Path) -> str:
    archive = tmp / f"{APP}-1.0.0.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("dist/index.html", INDEX)
        package.writestr("dist/assets/site.css", "body { color: #123; }\n")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    button(page, "nav:release", "nav").click()
    expect(page.locator(".releaseContent h1")).to_contain_text(NAME)
    with page.expect_file_chooser() as chooser:
        button(page, "localFile").click()
    chooser.value.set_files(archive)
    expect(page.locator(".pkgRow.chosen")).to_contain_text(archive.name)
    expect(page.locator(".pkgRow.chosen")).to_contain_text(digest)
    assert not target.exists(), "Upload must not deploy"

    # Restoring global access in place must reload existing packages.
    button(page, "nav:apps", "nav").click()
    button(page, "nav:system", ".sideItems").click()
    feature = field(page, "admin.feature")
    expect(feature).to_be_checked()
    feature.locator("..").click()
    button(page, "saveSettings").click()
    button(page, "accept", "#modal").click()
    expect(page.locator(".sideStatus")).to_contain_text("业务发布已关闭")
    button(page, "nav:release", "nav").click()
    button(page, f"grant:publish:{APP}").click()
    field(page, "grantAck").locator("..").click()
    button(page, "accept", "#modal").click()
    expect(page.locator(".pkgRow.chosen")).to_contain_text(digest)
    assert not target.exists()

    button(page, "preview").click()
    confirmation = page.locator(".confirmCard")
    expect(confirmation).to_contain_text(str(target))
    expect(confirmation).to_contain_text(digest)
    expect(confirmation).to_contain_text("生产")
    assert not target.exists(), "Preview must not deploy"
    field(page, "plan.prod").fill(APP)
    button(page, "execute").click()
    task = page.locator(".task")
    expect(task.locator(".bar h2")).to_contain_text("执行成功", timeout=45000)
    task_id = task.locator(".bar .badge").inner_text().strip()
    assert task_id
    assert (target / "index.html").read_text(encoding="utf-8") == INDEX
    assert (target / "assets/site.css").read_bytes() == b"body { color: #123; }\n"
    assert not (target / "dist").exists(), (
        "The selected entry must become the site root"
    )
    print(
        f"PASS real ZIP upload, preview, confirmation, task polling and on-disk switch ({task_id})"
    )
    return task_id


def after_reload(page: Page, task_id: str) -> None:
    page.reload(wait_until="domcontentloaded")
    button(page, "nav:release", "nav").click()
    button(page, "history", ".releaseContent .sectionHead").click()
    detail = button(page, "detail:" + task_id, "#modal")
    expect(detail).to_have_text("执行成功")
    detail.click()
    expect(page.locator("#modal .modalH")).to_contain_text(task_id)
    expect(page.locator("#modal .modalB")).to_contain_text(NAME)
    page.get_by_role("button", name="关闭", exact=True).last.click()
    button(page, "openLogs", ".releaseContent .sectionHead").click()
    expect(page.locator("#logText")).to_have_text(re.compile(r"\S"))
    button(page, "logout").click()
    expect(page.locator("#token")).to_be_visible()
    print("PASS task recovery after reload, linked logs and logout")


def browser_flow(origin: str, token: str, tmp: Path) -> None:
    target = tmp / "www" / "published"
    target.parent.mkdir()
    errors: list[str] = []
    with sync_playwright() as runner:
        browser = runner.chromium.launch(
            headless=True,
            executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
            args=["--no-proxy-server"],
        )
        try:
            context = browser.new_context(locale="zh-CN", service_workers="block")

            def local_only(route):
                if route.request.url.startswith(origin + "/"):
                    route.continue_()
                else:
                    errors.append("Unexpected non-local request")
                    route.abort()

            context.route("**/*", local_only)
            page = context.new_page()
            page.set_default_timeout(15000)
            expect.set_options(timeout=15000)
            page.on("pageerror", lambda exc: errors.append(f"page error: {exc}"))
            page.on(
                "console",
                lambda msg: errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "response",
                lambda r: (
                    errors.append(f"HTTP {r.status} {urlsplit(r.url).path}")
                    if r.status >= 400
                    else None
                ),
            )
            try:
                source = logs(page, origin, token)
                configure(page, target, source)
                task_id = publish(page, tmp, target)
                after_reload(page, task_id)
                assert not errors, errors
            except Exception:
                if not page.is_closed():
                    visible = page.locator(
                        ".error:visible, .notice.danger:visible, .task:visible"
                    )
                    print(visible.all_inner_texts(), errors, file=sys.stderr)
                raise
            finally:
                context.close()
        finally:
            browser.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="fastlog-oss-browser-") as directory:
        tmp = Path(directory).resolve()
        with instance(tmp) as (origin, token):
            browser_flow(origin, token, tmp)


if __name__ == "__main__":
    main()
