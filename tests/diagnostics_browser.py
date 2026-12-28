"""Verify the patch in a new instance, without an existing service or remote host."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_flow import button, field, instance
from playwright.sync_api import expect, sync_playwright


def main():
    with (
        TemporaryDirectory() as tmp,
        instance(Path(tmp)) as (origin, token),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 890})
        page.set_default_timeout(5500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(origin)
        page.locator("#token").fill(token)
        page.locator("#entry button").click()

        def click(k, scope=""):
            button(page, k, scope).first.click()

        click("nav:apps", "nav")
        click("nav:checks", ".sidebar")
        click("editPolicy")
        field(page, "policy.checks").fill("11")
        expect(button(page, "accept", "#modal")).to_be_disabled()
        field(page, "policy.checks").fill("2")
        field(page, "policy.interval").fill("1")
        click("accept", "#modal")
        expect(page.locator("#modal")).not_to_be_visible()
        click("editPolicy")
        expect(field(page, "policy.checks")).to_have_value("2")
        click("close", "#modal")
        click("nav:hosts", ".sidebar")
        click("diagnostics:local")
        click("diagnose", "#modal")
        expect(page.locator("#diagnosticExpiry")).to_be_visible(timeout=20000)
        click("close", "#modal")
        click("nav:system", ".sidebar")
        click("storage")
        expect(page.locator("#storageReport")).to_contain_text("回收", timeout=10000)
        assert not errors, errors
        browser.close()
        print(
            "PASS policy validation and persistence, host diagnostics and storage preview"
        )


if __name__ == "__main__":
    main()
