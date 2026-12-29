"""Browser test using a private temporary instance and a disposable production-labelled site."""

import os
import tempfile
from pathlib import Path

from browser_flow import button, field, instance, logs
from playwright.sync_api import expect, sync_playwright


def main():
    with tempfile.TemporaryDirectory(prefix="fl-backup-") as directory:
        root = Path(directory).resolve()
        site = root / "site"
        site.mkdir()
        index = site / "index.html"
        index.write_text("first")
        with instance(root) as (origin, token), sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
                args=["--no-proxy-server"],
            )
            page = browser.new_page(locale="zh-CN", service_workers="block")
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def click(k, scope=""):
                button(page, k, scope).first.click()

            def state():
                return page.request.get(origin + "/api/state").json()

            def apply(kind, item):
                res = page.request.post(
                    origin + "/api/config",
                    headers={"X-FastLog": "1"},
                    data=dict(
                        action="apply",
                        kind=kind,
                        item=item,
                        rev=state()["rev"],
                        creating=kind == "apps",
                    ),
                )
                assert res.ok, res.text()

            def responsive(label):
                for width in (320, 390, 780, 960, 1360):
                    page.set_viewport_size({"width": width, "height": 940})
                    assert page.evaluate(
                        """() => {
                          const el = document.querySelector('dialog[open] .modalB') || document.documentElement;
                          return el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth+1;
                        }"""
                    ), (label, width)
                    if (folder := os.getenv("FASTLOG_TEST_SHOTS")) and width in (
                        390,
                        1360,
                    ):
                        page.screenshot(path=str(Path(folder) / f"{label}-{width}.png"))

            dialog = page.locator("dialog[open]")
            center = page.locator(".backupCenter")
            try:
                logs(page, origin, token)
                apply(
                    "apps",
                    dict(
                        id="portal",
                        name="订单网站",
                        env="生产",
                        host="local",
                        mode="site",
                        path=str(site),
                        publish=True,
                        filename="portal.zip",
                        pattern="portal-*.zip",
                    ),
                )
                apply("settings", dict(feature=True))
                page.reload(wait_until="domcontentloaded")
                click("nav:apps", "nav")
                click("nav:backups", ".sidebar")
                expect(center).to_contain_text("还没有配置备份")
                responsive("start")
                click("saveConfigBackup")
                expect(center).to_contain_text("与当前相同")
                apply("settings", dict(feature=False))
                click("reloadBackups")
                restore = center.get_by_role("button", name="预览恢复")
                restore.click()
                expect(dialog).to_contain_text("开启业务发布")
                responsive("config-preview")
                click("close", "dialog")
                assert not state()["feature"]
                restore.click()
                field(page, "backup.confirm").fill("错误")
                click("accept")
                expect(dialog.locator("#merror")).to_contain_text("恢复配置")
                assert not state()["feature"]
                field(page, "backup.confirm").fill("恢复配置")
                click("accept")
                expect(center).to_contain_text("恢复前自动备份")
                assert state()["feature"] and index.read_text() == "first"
                responsive("config")
                click("backupClean")
                expect(dialog).to_contain_text("没有可清理")
                click("close", "dialog")
                print(
                    "PASS config backup, diff, cancel, confirmation, automatic copy and retention"
                )
                click("backupTab:files")
                click("fileSnapshot")
                expect(dialog).to_contain_text("备份当前文件")
                field(page, "backup.confirm").fill("wrong")
                click("accept")
                expect(dialog.locator("#merror")).to_contain_text("portal")
                assert not page.request.get(origin + "/api/tasks").json()["tasks"]
                field(page, "backup.confirm").fill("portal")
                click("accept")
                expect(page.locator(".task")).to_contain_text("执行成功", timeout=20000)
                click("fileCenter:portal", ".formFoot")
                expect(center).to_contain_text("手动备份")
                index.write_text("second")
                extra = site / "second.js"
                extra.write_text("keep me")
                responsive("files")
                restore.first.click()
                plan = page.locator(".confirmCard")
                expect(plan).to_contain_text("恢复确认单")
                expect(plan).to_contain_text("second.js")
                expect(plan).to_contain_text("上传文件")
                expect(plan).not_to_contain_text("站点入口自动识别")
                plan.locator("details.diff summary").click()
                responsive("file-preview")
                click("fileCenter:portal", ".formFoot")
                assert index.read_text() == "second" and extra.exists()
                for expected in ("first", "second"):
                    restore.first.click()
                    expect(plan).to_contain_text("恢复确认单")
                    field(page, "plan.prod").fill("portal")
                    click("execute")
                    expect(page.locator(".task")).to_contain_text(
                        "执行成功", timeout=20000
                    )
                    click("fileCenter:portal", ".formFoot")
                    expect(center).to_contain_text("恢复前")
                    assert index.read_text() == expected and extra.exists() == (
                        expected == "second"
                    )
                responsive("after")
                click("backupClean")
                expect(dialog).to_contain_text("保留的备份")
                assert not errors, errors
                print(
                    "PASS manual file snapshot, production ID, cancel, restore, undo, retention and five viewport widths"
                )
            except Exception:
                print(page.locator("body").inner_text()[-1800:], errors)
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    main()
