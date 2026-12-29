"""Run against an isolated console, synthetic files and no business services."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from browser_flow import button, field, instance, logs
from playwright.sync_api import expect, sync_playwright


def main():
    with tempfile.TemporaryDirectory(prefix="fl-caddy-") as directory:
        root = Path(directory).resolve()
        config = root / "Caddyfile"
        site = root / "static"
        site.mkdir()
        (site / "index.html").write_text("demo")
        config.write_text(
            f"""shop.example.org, www.example.org {{
    handle_path /api/* {{
        reverse_proxy 127.0.0.1:8123 [::1]:8020 {{
            header_up X-Other PRIVATE
        }}
    }}
    handle {{
        root * "{site}"
        file_server
    }}
}}
import PRIVATE.caddy
""",
            encoding="utf-8",
        )
        with instance(root) as (origin, token), sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None,
                args=["--no-proxy-server"],
            )
            page = browser.new_page(locale="zh-CN", service_workers="block")
            page.set_default_timeout(10000)
            errors, requests = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def local(route):
                if not route.request.url.startswith(origin + "/"):
                    errors.append("unexpected outgoing request")
                    route.abort()
                    return
                requests.append(route.request.url[len(origin) :])
                route.continue_()

            def state():
                return page.request.get(origin + "/api/state").json()

            def fit():
                for width in (320, 390, 780, 960, 1360):
                    page.set_viewport_size({"width": width, "height": 920})
                    assert page.evaluate(
                        "document.documentElement.scrollWidth - innerWidth <= 1"
                    ), width

            def click(k, scope=""):
                button(page, k, scope).first.click()

            page.route("**/*", local)
            try:
                logs(page, origin, token)
                app = dict(
                    id="portal",
                    name="演练网页",
                    host="local",
                    mode="site",
                    path=str(site),
                    filename="portal.zip",
                    pattern="portal-*.zip",
                )
                reply = page.request.post(
                    origin + "/api/config",
                    headers={"X-FastLog": "1"},
                    data=dict(
                        action="apply",
                        kind="apps",
                        item=app,
                        rev=state()["rev"],
                        creating=True,
                    ),
                )
                assert reply.ok, reply.text()
                page.reload(wait_until="domcontentloaded")
                click("nav:apps", "nav")
                click("nav:hosts", ".sidebar")
                fit()
                click("caddy")
                snapshot = state()
                requests.clear()
                results = page.locator("#caddyResults")
                for width in (390, 1280):
                    page.set_viewport_size({"width": width, "height": 800})
                    with page.expect_response("**/api/caddy"):
                        click("caddyExample")
                    expect(results).to_contain_text("orders.example.com")
                    expect(results).to_contain_text("示例结果")
                    assert page.evaluate(
                        """() => {
                            const header = document.querySelector('header').getBoundingClientRect();
                            const search = document.querySelector('#caddyResults input').getBoundingClientRect();
                            return search.top >= header.bottom && search.bottom <= innerHeight;
                        }"""
                    ), width
                fit()
                field(page, "caddy.path").fill(str(config))
                expect(results).to_be_empty()
                click("readCaddy")
                expect(results).to_contain_text("演练网页")
                expect(results).to_contain_text("8123")
                expect(results).to_contain_text("import")
                expect(results).not_to_contain_text("PRIVATE")
                rows = page.locator("#caddyRows .caddyRow")
                expect(rows).to_have_count(6)
                fit()
                field(page, "caddy.search").fill("8020")
                expect(rows).to_have_count(2)
                field(page, "caddy.search").fill("演练网页")
                expect(rows).to_have_count(2)
                field(page, "caddy.path").fill(str(root / "absent.caddy"))
                expect(results).to_be_empty()
                click("readCaddy")
                expect(page.locator("#error")).to_contain_text("无法读取")
                click("caddyMode:copy")
                page.locator("#caddyCopy").set_input_files(config)
                click("readCaddy")
                expect(results).to_contain_text("未对照应用")
                expect(results).not_to_contain_text("演练网页")
                field(page, "caddy.owner").select_option("local")
                expect(results).to_be_empty()
                click("readCaddy")
                expect(results).to_contain_text("演练网页")
                fit()
                doc = {
                    "apps": {
                        "http": {
                            "servers": {
                                "app": {
                                    "routes": [
                                        {
                                            "match": [{"host": ["api.example.org"]}],
                                            "handle": [
                                                {
                                                    "handler": "reverse_proxy",
                                                    "upstreams": [{"dial": "api:8000"}],
                                                }
                                            ],
                                        }
                                    ]
                                }
                            }
                        }
                    }
                }
                page.locator("#caddyCopy").set_input_files(
                    dict(
                        name="caddy.json",
                        mimeType="application/json",
                        buffer=json.dumps(doc).encode(),
                    )
                )
                expect(results).to_be_empty()
                click("readCaddy")
                expect(results).to_contain_text("api.example.org")
                expect(results).to_contain_text("api:8000")
                assert not errors, errors
                assert set(requests) == {"/api/caddy"}, requests
                current = state()
                for key in (
                    "rev",
                    "apps",
                    "monitors",
                    "sources",
                    "onboarding",
                    "adoptions",
                    "feature",
                    "manual",
                    "activeTask",
                ):
                    assert current[key] == snapshot[key], key
                assert not page.request.get(origin + "/api/tasks").json()["tasks"]
                pending = []
                page.route("**/api/caddy", lambda route: pending.append(route))
                with page.expect_request("**/api/caddy"):
                    click("readCaddy")
                click("nav:hosts", ".breadcrumbs")
                click("caddy")
                with page.expect_response("**/api/caddy"):
                    pending[0].continue_()
                expect(results).to_be_empty()
                expect(field(page, "caddy.path")).to_have_value("")
                assert not errors, errors
                print(
                    "PASS Caddy sample, path, file copy, matches, search, late response and five viewport sizes"
                )
            except Exception:
                print(page.locator("body").inner_text()[-1150:], errors, requests[-10:])
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    main()
