"""Browser acceptance using only the local fixture in compose_smoke.

Install the project's dependencies, Playwright and Chromium. Preload the
two Python images named in compose_smoke.py before running this file.
"""

import compose_smoke
import yaml
from browser_flow import button, field, instance
from playwright.sync_api import expect, sync_playwright


def exercise(root, app, port, old, new, verify, sibling, initial, call):
    target = app["runtime"]
    with (
        instance(root.parent) as (origin, token),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1320, "height": 900}, locale="zh-CN")
        page.set_default_timeout(60000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on(
            "response",
            lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None,
        )

        def click(key, scope=""):
            button(page, key, scope).first.click()

        def fill(key, value):
            field(page, key).fill(str(value))

        def wait_task():
            expect(page.locator(".task .bar h2")).to_contain_text(
                "执行成功", timeout=180000
            )
            print(page.locator(".task .bar h2").inner_text(), flush=True)

        try:
            page.goto(origin)
            page.locator("#token").fill(token)
            page.locator("#entry button").click()
            click("nav:apps", "nav")
            click("nav:system", ".sidebar")
            for key in ("admin.feature", "setting.docker"):
                field(page, key).locator("..").click()
            click("saveSettings")
            expect(page.locator("#modal .modalB")).to_contain_text("v2")
            click("accept", "#modal")
            expect(page.locator("#modal")).not_to_be_visible(timeout=30000)
            click("nav:apps", "nav")
            click("qGoal:publish")
            click("scene:new")
            click("setup:compose")
            fill("w.name", "Compose 订单服务")
            fill("w.id", "shop-api")
            field(page, "w.env").select_option("生产")
            expect(field(page, "w.publish")).not_to_be_checked()
            field(page, "w.publish").locator("..").click()
            click("next")
            fill("runtime.directory", root)
            fill("runtime.project", target["project"])
            fill("runtime.env_file", "")
            click("discover")
            page.locator(".serviceItem").filter(has_text="api").click()
            expect(field(page, "runtime.service")).to_have_value("api")
            expect(page.locator("#discovery")).to_contain_text("worker")
            click("next")
            fill("delivery.repository", app["delivery"]["repository"])
            fill("delivery.platform", app["delivery"]["platform"])
            click("next")
            fill("w.port", port)
            fill("w.health", "/ready")
            fill("w.version", "/version")
            fill("w.timeout", "30")
            click("next")
            click("apply")
            click("open:shop-api", "#modal")
            expect(button(page, "localFile")).to_have_count(0)
            click("composeView:app:shop-api")
            expect(page.locator(".composeView")).to_contain_text("worker")
            expect(page.locator(".composeView")).to_contain_text("不会一起重建")
            expect(page.locator(".composeMember")).to_have_count(2)
            click("memberLog:0:0", "#modal")
            expect(page.locator(".memberLog")).to_contain_text("GET /ready")
            click("memberReturn", "#modal")
            page.locator(".composeMember summary").nth(1).click()
            click("memberLog:1:0", "#modal")
            expect(page.locator(".memberLog")).to_be_visible()
            click("close", "#modal")
            assert sibling() == initial
            fill("release.image", new)
            fill("release.version", "3.13")
            click("preview")
            expect(page.locator(".deltaTable")).to_contain_text("worker", timeout=45000)
            click("execute")
            wait_task()
            verify("3.12")
            assert sibling() == initial
            page.reload()
            click("nav:release", "nav")
            click("continueCandidate")
            fill("plan.prod", "shop-api")
            click("composeView:app:shop-api", ".confirmCard")
            expect(page.locator(".composeView")).to_contain_text("worker")
            click("close", "#modal")
            expect(field(page, "plan.prod")).to_have_value("shop-api")
            click("execute")
            wait_task()
            verify("3.13")
            assert sibling() == initial
            click("serviceOutput")
            expect(page.locator("#logText")).to_contain_text(
                "GET /ready", timeout=45000
            )
            click("pauseOutput")
            fill("output.keyword", "GET /ready")
            expect(page.locator("#syncInfo")).to_contain_text("命中")
            click("nav:release", "nav")
            click("rollback")
            fill("plan.prod", "shop-api")
            click("execute")
            wait_task()
            verify("3.12")
            assert sibling() == initial
            assert (
                yaml.safe_load((root / target["managed_override"]).read_bytes())[
                    "services"
                ]["api"]["image"]
                == old
            )
            assert not errors, errors
            print(
                "PASS actual Compose browser setup, discovery, prepare, reload, switch, output search and rollback"
            )
        except Exception:
            print(page.locator("body").inner_text()[-1600:], errors, flush=True)
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    compose_smoke.main(browser=exercise)
