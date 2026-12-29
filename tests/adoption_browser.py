"""Local Chromium acceptance for adopting, releasing and returning an existing app.

Only use the ephemeral Python and Compose fixtures. The console is created by
browser_flow.instance, and the trial image must already be available locally.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from browser_flow import button, field, instance
from playwright.sync_api import expect, sync_playwright


def exercise(
    base,
    spec,
    source_root,
    managed_root="",
    *,
    package=None,
    image=None,
    next_version="1.5.0",
    verify=None,
):
    """Drive the shared flow. Verify the original and new runtime after each step."""
    assert (package is None) != (image is None)
    original = spec["release"]
    project = spec["id"]
    data = {**spec, "kind": "auto", "env": "生产"}
    with instance(Path(base)) as (origin, token), sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path=os.getenv("FASTLOG_TEST_CHROMIUM")
        )
        page = browser.new_page(viewport={"width": 1380, "height": 940}, locale="zh-CN")
        page.set_default_timeout(25000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: (
                errors.append((r.status, r.url))
                if r.status >= 400 and "/api/" in r.url
                else None
            ),
        )
        dialog = page.locator("#modal")

        def click(key, scope=""):
            button(page, key, scope).first.click()

        def fill(key, value):
            field(page, key).fill(str(value))

        def enable(key):
            item = field(page, key)
            expect(item).not_to_be_checked()
            item.locator("..").click()
            expect(item).to_be_checked()

        def accept():
            click("accept", "#modal")

        def closed():
            expect(dialog).not_to_be_visible(timeout=60000)

        def state():
            response = page.request.get(origin + "/api/state")
            assert response.ok, response.status
            return response.json()

        def application():
            return next(a for a in state()["apps"] if a["id"] == project)

        def check_runtime(version):
            if verify:
                verify(version)
            assert not errors, errors

        def stage(expected):
            for width in (390, 1380):
                page.set_viewport_size({"width": width, "height": 940})
                overflow = page.evaluate(
                    "() => document.documentElement.scrollWidth - window.innerWidth"
                )
                assert overflow <= 1, (expected, width, overflow)
            record = next(r for r in state()["adoptions"] if r["id"] == project)
            assert record["stage"] == expected, (record["stage"], record["error"])
            assert not record["busy"], record["busy"]
            check_runtime(original)
            print("PASS project onboarding", expected, flush=True)

        def run(op, target, stage_name):
            click("joinPreview:" + op)
            expect(field(page, "joinAck")).to_be_attached(timeout=60000)
            if op in {"adopt", "undo", "detach", "reconcile"}:
                fill("joinConfirm", project)
            enable("joinAck")
            accept()
            closed()
            if op == "trial":
                page.reload()
            area = ".formFoot" if target.startswith("joinStep:") else ".joinWizard"
            expect(button(page, target, area).first).to_be_visible(timeout=180000)
            stage(stage_name)

        def wait_release(label, expected):
            expect(page.locator(".task .bar h2")).to_contain_text(
                "执行成功", timeout=180000
            )
            check_runtime(expected)
            assert application()["current"] == expected
            print("PASS", label, expected, flush=True)

        try:
            page.goto(origin)
            page.locator("#token").fill(token)
            page.locator("#entry button").click()
            click("nav:apps", "nav")
            click("nav:system", ".sidebar")
            if image:
                enable("setting.docker")
                click("saveSettings")
                accept()
                closed()

            click("onboarding")
            fill("onboard.sourceRoot", source_root)
            fill("onboard.managedRoot", managed_root)
            if image:
                enable("onboard.trial")
                enable("onboard.adopt")
            accept()
            closed()
            expect(page.locator(".joinAccess")).to_contain_text(str(source_root))
            assert not state()["feature"]

            click("nav:apps", "nav")
            click("qGoal:publish")
            click("scene:existing")
            click("qOpen:auto")
            fill("quick.path", spec["directory"])
            click("qCheck")
            if image:
                expect(
                    page.locator(".qChoice").filter(has_text="worker").first
                ).to_be_visible(timeout=30000)
                page.locator("button.qChoice").filter(has_text="api").first.click()
            expect(field(page, "quick.health")).to_be_visible(timeout=30000)
            assert not state()["adoptions"]
            click("nav:apps", "nav")
            click("qGoal:publish")
            click("scene:existing")
            click("adopt")
            click("importAdoption")
            fill("adoptJSON", json.dumps(data, ensure_ascii=False))
            accept()
            closed()
            expect(field(page, "join.id")).to_have_value(project)
            click("joinDraft")
            expect(field(page, "join.id")).to_be_disabled()
            stage("draft")
            page.reload()
            expect(field(page, "join.id")).to_have_value(project)
            click("joinScan")
            if spec.get("allowStatus") and spec.get("scripts"):
                accept()
            expect(page.locator(".joinProof")).to_be_visible(timeout=60000)
            stage("review")
            if image:
                click("composeView:record:" + project)
                expect(dialog.locator(".composeView")).to_contain_text("worker")
                expect(dialog.locator(".composeView")).to_contain_text("只更新")
                click("close", "#modal")
                check_runtime(original)
            expect(button(page, "joinObserve")).to_have_count(0)
            assert not state()["apps"] and not state()["monitors"]
            click("nav:myApps", ".formFoot")
            click("adopt:" + project, ".joinList")
            click("joinStep:3", ".formFoot")
            if package:
                expect(button(page, "joinPreview:trial")).to_be_disabled()
                click("grant:docker:local")
                expect(dialog).to_contain_text("其他容器")
                accept()
                expect(dialog.locator("#merror")).to_contain_text("勾选")
                click("close", "#modal")
                assert not state()["settings"].get("docker", False)
                for grant in ["docker:local", "trial:" + project]:
                    click("grant:" + grant)
                    enable("grantAck")
                    accept()
                    closed()
                assert not state()["onboarding"]["adopt"]
                assert not state()["feature"]
            run("trial", "joinStep:5", "passed")
            click("joinStep:5", ".formFoot")
            if package:
                click("grant:adopt:" + project)
                enable("grantAck")
                accept()
                closed()
                assert not state()["feature"]
            run("prepare", "joinPreview:adopt", "ready")
            page.reload()
            run("adopt", "joinPreview:undo", "managed")
            app = application()
            if image:
                click("composeView:app:" + project)
                expect(dialog.locator(".composeView")).to_contain_text("worker")
                click("close", "#modal")
            assert app["current"] == original and not app["publish"]
            assert not app["monitor"] and not state()["monitors"]
            expect(button(page, "appLogs:" + project)).to_be_visible()
            expect(button(page, "qMonitor:" + project)).to_be_visible()
            assert not app["control"] and state()["schema_version"] == 3

            click("edit:" + project, ".formFoot")
            enable("w.publish")
            expect(field(page, "w.control")).not_to_be_checked()
            accept()
            expect(dialog.locator(".modalH")).to_contain_text("核对配置", timeout=60000)
            accept()
            closed()
            assert application()["publish"]
            if package:
                click("grant:publish:" + project)
                enable("grantAck")
                accept()
                closed()
                assert not state()["manual"]
                click("overview:" + project)
                expect(page.locator(".overview")).to_contain_text(original)
                for tab in ("logs", "watches", "settings", "history", "about"):
                    click("overviewTab:" + tab)
                click("overviewProbe")
                expect(page.locator(".statLine b").nth(1)).to_have_text(original)
                stage("managed")
            else:
                click("nav:apps", "nav")
                click("nav:system", ".sidebar")
                enable("admin.feature")
                click("saveSettings")
                accept()
                closed()
                click("nav:apps", "nav")
            click("open:" + project)

            if package is not None:
                with page.expect_file_chooser() as chooser:
                    click("localFile")
                chooser.value.set_files(package)
                expect(page.locator(".pkgRow.chosen")).to_contain_text(next_version)
            else:
                fill("release.image", image)
            fill("release.version", next_version)
            click("preview")
            click("execute")
            wait_release("prepare", original)
            click("continueCandidate")
            fill("plan.prod", project)
            click("execute")
            wait_release("release", next_version)
            click("adopt:" + project, ".joinBanner")
            expect(button(page, "joinPreview:undo")).to_be_disabled()
            click("open:" + project, ".formFoot")
            if package:
                click("overview:" + project)
                expect(page.locator(".overview")).to_contain_text(next_version)
                click("overviewTab:history")
                expect(page.locator(".overview .historyRow").first).to_contain_text("发布新版")
                click("overviewBack:" + project)
                expect(field(page, "plan.prod")).to_be_visible()
                check_runtime(next_version)
            else:
                click("rollback")
            fill("plan.prod", project)
            click("execute")
            wait_release("rollback", original)
            click("adopt:" + project, ".joinBanner")
            run("undo", "joinStep:1", "returned")
            app = application()
            assert app["mode"] == "none" and not app["publish"] and not app["control"]
            assert not errors, errors
        except Exception:
            print(page.locator("body").inner_text()[-1400:], errors, flush=True)
            raise
        finally:
            browser.close()


def main():
    from adopt_python_smoke import demo

    with demo() as (base, spec):

        def verify(expected):
            url = f"http://127.0.0.1:{spec['port']}/version"
            with urllib.request.urlopen(url, timeout=5) as response:
                assert json.load(response)["version"] == expected

        legacy = base / "adopt" / "legacy"
        exercise(
            base,
            spec,
            legacy,
            base / "adopt" / "managed",
            package=legacy / "packages" / "orders-1.5.0.zip",
            verify=verify,
        )


if __name__ == "__main__":
    main()
