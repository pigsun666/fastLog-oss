"""Local browser + real scripts, isolated account, order API, old and bad versions.

Use Playwright Python with FASTLOG_TEST_PYTHON pointing at the FastLog venv.
"""

import os
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from browser_flow import ROOT, button, field, instance
from github_browser import SHA, choose_github
from playwright.sync_api import expect, sync_playwright


def main():
    with tempfile.TemporaryDirectory(prefix="fl-v2-web-") as folder:
        base = Path(folder).resolve()
        target = base / "orders"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        exe = os.environ.get("FASTLOG_TEST_PYTHON", sys.executable)
        setup = subprocess.check_output(
            [
                exe,
                str(ROOT / "examples/python/setup_demo.py"),
                "--root",
                str(target),
                "--port",
                str(port),
            ],
            text=True,
        )
        path = re.search(r"解释器 (.+)", setup)[1]
        try:
            server = ROOT / "tests" / "github_browser.py"
            with (
                instance(base, server_script=server) as (origin, token),
                sync_playwright() as pw,
            ):
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1380, "height": 940})
                page.set_default_timeout(11000)
                expect.set_options(timeout=25000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: (
                        print(r.status, r.url, r.text()[:400], flush=True)
                        if r.status >= 400 and "/api/" in r.url
                        else None
                    ),
                )

                def click(key, scope=""):
                    button(page, key, scope).first.click()

                def fill(key, value):
                    field(page, key).fill(str(value))

                def first_run():
                    page.goto(origin)
                    page.locator("#token").fill(token)
                    page.locator("#entry button").click()
                    click("nav:apps", "nav")
                    click("qGoal:publish")
                    click("scene:new")
                    click("setup:python")
                    fill("w.name", "本地订单服务")
                    fill("w.id", "orders")
                    field(page, "w.env").select_option("生产")
                    if not field(page, "w.publish").is_checked():
                        field(page, "w.publish").locator("..").click()
                    click("next")
                    field(page, "runtime.kind").select_option("shell")
                    fill("delivery.root", target)
                    fill("delivery.python", path)
                    fill("runtime.scripts", target / "bin")
                    click("next")
                    field(page, "dependencies.strategy").select_option("stdlib")
                    click("next")
                    fill("w.port", port)
                    fill("w.health", "/ready")
                    fill("w.version", "/version")
                    fill("w.timeout", 10)
                    click("next")
                    click("apply")
                    click("accept", "#modal")
                    click("open:orders", "#modal")
                    click("nav:system", ".releaseContent")
                    field(page, "admin.feature").locator("..").click()
                    click("saveSettings")
                    click("accept", "#modal")
                    expect(page.locator("#modal")).not_to_be_visible()
                    click("nav:release", "nav")

                def choose(version):
                    if version == "1.5.0":
                        choose_github(page, "api")
                        expect(field(page, "release.version")).to_have_value("")
                    else:
                        with page.expect_file_chooser() as chooser:
                            click("localFile")
                        chooser.value.set_files(
                            target / "packages" / ("orders-" + version + ".zip")
                        )
                        expect(page.locator(".pkgRow.chosen")).to_contain_text(version)
                    fill("release.version", version)
                    click("preview")
                    if version == "1.5.0":
                        expect(page.locator(".confirmCard")).to_contain_text(SHA)
                    click("execute")
                    expect(
                        button(page, "continueCandidate", ".card.task")
                    ).to_be_visible(timeout=90000)
                    assert (target / "current").resolve().name == "r-0142"
                    click("continueCandidate")
                    if version == "1.5.0":
                        expect(page.locator(".confirmCard")).to_contain_text(SHA)
                    fill("plan.prod", "orders")
                    click("execute")

                try:
                    first_run()
                    print("PASS migration and application setup", flush=True)
                    choose("1.5.0")
                    expect(button(page, "rollback", ".card.task")).to_be_visible(
                        timeout=90000
                    )
                    assert (target / "current").resolve().name != "r-0142"
                    click("rollback")
                    fill("plan.prod", "orders")
                    click("execute")
                    expect(button(page, "backPick", ".card.task")).to_be_visible(
                        timeout=90000
                    )
                    assert (target / "current").resolve().name == "r-0142"
                    print("PASS prepare, switch, explicit rollback", flush=True)
                    click("backPick")
                    choose("1.5.1")
                    expect(button(page, "backPick", ".card.task")).to_be_visible(
                        timeout=90000
                    )
                    assert (target / "current").resolve().name == "r-0142"
                    tasks = page.request.get(origin + "/api/tasks").json()["tasks"]
                    assert tasks[0]["recovery"] == "restored", tasks[0]["detail"]
                    assert not errors, errors
                    print(
                        "PASS bad release -> automatic recovery, service v1.4.2",
                        flush=True,
                    )
                except Exception:
                    print(
                        "page",
                        page.locator("body").inner_text()[-1250:],
                        errors,
                        flush=True,
                    )
                    raise
                finally:
                    browser.close()
        finally:
            subprocess.run([target / "bin/stop"], timeout=20, check=True)


if __name__ == "__main__":
    main()
