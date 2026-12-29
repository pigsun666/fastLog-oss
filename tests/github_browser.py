"""Run the real release UI against an isolated console with offline GitHub responses."""

import io
import os
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
SHA = "abc12345" * 5
REPO = "demo/orders"


def serve():
    # Only the test child process uses this transport. No server setting or
    # request can turn the fixture on in the application.
    sys.path.insert(0, str(ROOT))
    import uvicorn

    from fastlog import github
    from fastlog.app import create_app

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("repo-sha/web/index.html", "GitHub preview")
        z.writestr("repo-sha/docs/index.html", "not selected")
        z.write(ROOT / "examples/python/server.py", "repo-sha/api/server.py")
        z.writestr("repo-sha/api/requirements.lock", "")
        z.writestr("repo-sha/api/VERSION", "1.5.0")

    @contextmanager
    def offline(host, path, *, sha=False):
        assert path.startswith(("/repos/" + REPO + "/", "/" + REPO + "/"))
        if host == github.API:
            yield io.BytesIO(
                SHA.encode() if sha else b'[{"name":"main"},{"name":"v1.5.0"}]'
            )
        else:
            assert host == github.ARCHIVES and path.endswith("/zip/" + SHA)
            stream = io.BytesIO(archive.getvalue())
            stream.getheader = lambda _: None
            yield stream

    with patch.object(github, "_get", offline):
        uvicorn.run(create_app(), host=HOST, port=int(os.environ["FASTLOG_OSS_PORT"]))


def choose_github(page, directory):
    from browser_flow import button, field
    from playwright.sync_api import expect

    def accept():
        button(page, "accept", "#modal").click()

    def fit():
        for width in (390, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth + 1"
            )
            if page.locator("#modal").is_visible():
                assert page.locator(".modalB").evaluate(
                    "e => e.scrollWidth <= e.clientWidth + 1"
                )

    button(page, "github").click()
    field(page, "gh.repo").fill("https://github.com/" + REPO)
    field(page, "gh.directory").fill(directory)
    page.locator("#ghList").click()
    expect(page.locator("#ghRef select")).to_be_visible()
    field(page, "gh.kind").select_option("commit")
    field(page, "gh.ref").fill(SHA)
    accept()
    expect(page.locator("#modal")).to_contain_text(SHA)
    page.locator("#ghEdit").click()
    field(page, "gh.kind").select_option("tag")
    page.locator("#ghList").click()
    page.locator("#ghRef select").select_option("v1.5.0")
    fit()
    accept()
    expect(page.locator("#modal")).to_contain_text(SHA)
    expect(page.locator("#modal")).to_contain_text("v1.5.0")
    fit()
    expect(page.locator(".pkgRow")).to_have_count(0)
    accept()
    expect(page.locator(".pkgRow.chosen")).to_contain_text(SHA[:12])
    expect(page.locator(".pkgRow.chosen")).to_contain_text(REPO)
    fit()


def main():
    from browser_flow import APP, button, configure, field, instance, logs
    from playwright.sync_api import expect, sync_playwright

    with tempfile.TemporaryDirectory(prefix="fastlog-gh-") as tmp:
        root = Path(tmp).resolve()
        target = root / "site" / "test"
        target.parent.mkdir()
        with (
            instance(root, server_script=Path(__file__).resolve()) as (origin, token),
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(locale="zh-CN")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                source = logs(page, origin, token)
                configure(page, target, source)
                button(page, "nav:release", "nav").click()
                button(page, "github").click()
                button(page, "close", "#modal").first.click()
                expect(page.locator(".pkgRow")).to_have_count(0)
                choose_github(page, "web")
                # Finish a second download while the dialog is closed. The
                # selected website must not change to the docs subdirectory.
                pending = []
                page.route("**/api/github/import", lambda route: pending.append(route))
                button(page, "github").click()
                expect(field(page, "gh.directory")).to_have_value("web")
                field(page, "gh.directory").fill("docs")
                button(page, "accept", "#modal").click()
                expect(page.locator("#modal")).to_contain_text(SHA)
                with page.expect_request("**/api/github/import"):
                    button(page, "accept", "#modal").click()
                button(page, "close", "#modal").first.click()
                expect(button(page, "github")).to_be_disabled()
                pending[0].continue_()
                expect(page.locator(".pkgRow")).to_have_count(2)
                expect(page.locator(".pkgRow.chosen")).to_contain_text("web")
                expect(button(page, "github")).to_be_enabled()
                assert not target.exists()
                button(page, "preview").click()
                expect(page.locator(".confirmCard")).to_contain_text(SHA)
                assert not target.exists()
                assert not page.request.get(origin + "/api/tasks").json()["tasks"]
                field(page, "plan.prod").fill(APP)
                button(page, "execute").click()
                task = page.locator(".task")
                expect(task.locator(".bar h2")).to_contain_text(
                    "执行成功", timeout=45000
                )
                assert (target / "index.html").read_text() == "GitHub preview"
                assert [p.name for p in target.iterdir()] == ["index.html"]
                ident = task.locator(".bar .badge").inner_text().strip()
                page.reload()
                button(page, "nav:release", "nav").click()
                button(page, "history", ".sectionHead").click()
                button(page, "detail:" + ident, "#modal").click()
                expect(page.locator("#modal")).to_contain_text(SHA)
                expect(page.locator("#modal")).to_contain_text(REPO)
                assert not errors, errors
                print(
                    "PASS GitHub import, review, production confirmation, site and history"
                )
            except Exception:
                print(page.locator("body").inner_text()[-1200:], errors)
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve-fixture"]:
        serve()
    else:
        main()
