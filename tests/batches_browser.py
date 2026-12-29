"""Use three disposable local sites to check batch approval and per-site recovery."""

import io
import os
import re
import tempfile
import zipfile
from pathlib import Path

from browser_flow import button, field, instance, logs
from playwright.sync_api import expect, sync_playwright

APPS = {
    "portal": "订单中心 · 主站",
    "east": "订单中心 · 东区",
    "west": "订单中心 · 西区",
}
HEADERS = {"X-FastLog": "1"}


def prepare(page, origin, root):
    def apply(kind, **item):
        rev = page.request.get(origin + "/api/state").json()["rev"]
        response = page.request.post(
            origin + "/api/config",
            headers=HEADERS,
            data=dict(
                action="apply", kind=kind, item=item, rev=rev, creating=kind == "apps"
            ),
        )
        assert response.ok, response.text()

    for app, name in APPS.items():
        site = root / app
        site.mkdir()
        (site / "index.html").write_text("old-" + app)
        (site / "env.js").write_text(app)
        apply(
            "apps",
            id=app,
            name=name,
            env="生产",
            host="local",
            mode="site",
            path=str(site),
            keep=[{"path": "env.js", "must": True}],
            publish=True,
            filename=app + ".zip",
            pattern="portal-*.zip",
        )
    apply("settings", feature=True, monitor=False)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("index.html", "1.1.0")
    response = page.request.post(
        origin + "/api/packages",
        headers=HEADERS,
        multipart={
            "app": "portal",
            "file": {
                "name": "portal-1.1.0.zip",
                "mimeType": "application/zip",
                "buffer": data.getvalue(),
            },
        },
    )
    assert response.ok, response.text()
    return response.json()["sha"]


def responsive(page, label):
    for width in (320, 390, 780, 960, 1360):
        page.set_viewport_size({"width": width, "height": 940})
        assert page.evaluate(
            """() => {
                const items = [...document.querySelectorAll('main, .batchGrid .card, dialog[open] .modalB')];
                return items.every(el => el.scrollWidth <= el.clientWidth + 1) &&
                    document.documentElement.scrollWidth <= innerWidth + 1;
            }"""
        ), (label, width)
        if (folder := os.getenv("FASTLOG_TEST_SHOTS")) and width in (390, 1360):
            page.screenshot(path=str(Path(folder) / f"batch-{label}-{width}.png"))


def exercise(page, origin, root, sha):
    def click(k, scope=""):
        button(page, k, scope).first.click()

    def records():
        result = page.request.get(origin + "/api/batches")
        assert result.ok, result.text()
        return result.json()["batches"]

    def check_sites(*updated):
        for app in APPS:
            expected = "1.1.0" if app in updated else "old-" + app
            assert (root / app / "index.html").read_text() == expected, app
            assert (root / app / "env.js").read_text() == app, app

    def open_release():
        page.reload(wait_until="domcontentloaded")
        click("nav:release", "nav")

    open_release()
    click("open:portal", ".releaseRail")
    expect(page.locator(".pkgRow.chosen")).to_contain_text(sha)
    click("newBatch")
    size = field(page, "batch.size")
    expect(size).to_have_value("2")
    expect(button(page, "batchPreview")).to_be_disabled()
    for app in ("east", "west"):
        field(page, "batch.pick." + app).check()
    size.select_option("1")
    expect(page.locator(".batchSteps li")).to_have_count(3)
    size.select_option("2")
    expect(page.locator(".batchSteps li")).to_have_count(2)
    preview = button(page, "batchPreview")
    expect(preview).to_have_text("预览分批更新")
    responsive(page, "pick")
    preview.click()
    confirm = field(page, "batch.confirm")
    expect(confirm).to_be_visible()
    for name in APPS.values():
        expect(page.locator("main")).to_contain_text(name)
    responsive(page, "preview")
    click("batchBack")
    expect(preview).to_be_enabled()
    check_sites()
    assert not records()
    preview.click()
    page.locator(".batchArtifact summary").click()
    expect(page.locator(".batchArtifact code")).to_have_text(sha)
    page.locator(".batchChecks summary").first.click()
    responsive(page, "expanded")
    confirm.fill("wrong")
    click("batchExecute")
    expect(page.locator("#error")).to_contain_text(re.compile("输入|确认"))
    check_sites()
    assert not records() and not page.request.get(origin + "/api/tasks").json()["tasks"]
    confirm.fill("portal")
    click("batchExecute")
    expect(button(page, "batchNext")).to_be_enabled(timeout=30000)
    check_sites("portal")
    (first,) = records()
    assert first["status"] == "waiting" and first["wave"] == 1
    assert [x["status"] for x in first["targets"]] == ["success", "pending", "pending"]
    responsive(page, "waiting")
    click("batchStop")
    expect(page.locator("#modal .modalH")).to_contain_text("结束")
    click("close", "#modal .modalF")
    expect(button(page, "batchNext")).to_be_enabled()
    print("PASS cancel preview, refuse wrong production ID, update only first site")

    open_release()
    click("batchHistory")
    link = button(page, "batchDetail:" + first["id"])
    expect(link).to_be_visible()
    responsive(page, "history")
    link.click()
    click("batchNext")
    expect(confirm).to_be_visible()
    check_sites("portal")
    expect(button(page, "batchExecute")).to_contain_text("第 2 批")
    confirm.fill("west,east")
    click("batchExecute")
    expect(page.locator("#error")).to_contain_text(re.compile("输入|确认"))
    check_sites("portal")
    assert records()[0]["status"] == "waiting"
    confirm.fill("east,west")
    click("batchExecute")
    expect(page.locator("main")).to_contain_text("全部目标均已完成更新", timeout=30000)
    check_sites(*APPS)
    (result,) = records()
    assert result["id"] == first["id"] and result["status"] == "success"
    assert [row["wave"] for row in result["targets"]] == [1, 2, 2]
    tasks = {row["app"]: row["task"] for row in result["targets"]}
    assert len(set(tasks.values())) == len(APPS)
    for task in tasks.values():
        expect(button(page, "detail:" + task)).to_be_visible()
        expect(button(page, "backup:" + task)).to_be_visible()
    responsive(page, "success")
    print(
        "PASS resume from history, explicitly confirm second wave, keep local settings"
    )

    click("detail:" + tasks["east"])
    expect(page.locator("#modal .modalH")).to_contain_text(tasks["east"])
    expect(page.locator("#modal .modalB")).to_contain_text(APPS["east"])
    click("close", "#modal")
    click("backup:" + tasks["east"])
    plan = page.locator(".confirmCard")
    expect(plan).to_contain_text("恢复确认单")
    expect(plan).to_contain_text(str(root / "east"))
    check_sites(*APPS)
    field(page, "plan.prod").fill("east")
    click("execute")
    expect(page.locator(".task")).to_contain_text("执行成功", timeout=30000)
    check_sites("portal", "west")
    print("PASS individual task details and restore only east, five viewport widths")


def main():
    with tempfile.TemporaryDirectory(prefix="fl-batches-") as directory:
        root = Path(directory).resolve()
        with instance(root) as (origin, token), sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
                args=["--no-proxy-server"],
            )
            page = browser.new_page(locale="zh-CN", service_workers="block")
            page.set_default_timeout(15000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            try:
                logs(page, origin, token)
                sha = prepare(page, origin, root)
                exercise(page, origin, root, sha)
                assert not errors, errors
            except Exception:
                print(page.locator("body").inner_text()[-2200:], errors)
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    main()
