"""End-to-end standalone monitoring and legacy URL compatibility with mocked SSH and HTTP."""

import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fastlog import hosts, public_url
    from fastlog.app import create_app

    with (
        tempfile.TemporaryDirectory(prefix="fastlog-url-") as tmp,
        socket.socket() as sock,
        patch.dict(
            os.environ,
            {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")},
            clear=True,
        ),
        patch.object(hosts, "test", return_value=["模拟连接已通过"]),
        patch.object(
            public_url,
            "check",
            return_value=("ok", 200, "网址可以打开（模拟 HTTP 200）"),
        ),
        patch.object(public_url, "resolve", return_value=[]),
    ):
        secret = secrets.token_urlsafe(22)
        os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = secret
        app = create_app(Path(tmp).resolve())
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        srv = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=lambda: srv.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            for _ in range(80):
                if srv.started:
                    break
                time.sleep(0.1)
            assert srv.started
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.environ.get("FASTLOG_TEST_CHROMIUM") or None
                )
                p = browser.new_page()
                p.set_default_timeout(5000)
                errors = []
                p.on("pageerror", lambda e: errors.append(str(e)))

                def click(act):
                    p.locator('button[data-act="' + act + '"]:visible').first.click()

                def field(key):
                    return p.locator('[data-key="quick.' + key + '"]')

                p.goto(origin)
                p.locator("#token").fill(secret)
                p.locator("#entry button").click()

                def state():
                    return p.request.get(origin + "/api/state").json()

                click("addHost")
                for name, value in [
                    ("resource.id", "demo"),
                    ("resource.name", "远程 Linux 演示机"),
                    ("resource.ip", "demo.invalid"),
                    ("resource.known_hosts", tmp + "/hosts"),
                    ("account.0.id", "demo"),
                    ("account.0.username", "demo"),
                    ("account.0.key_file", tmp + "/key"),
                ]:
                    p.locator('[data-key="' + name + '"]').fill(value)
                click("testResource")
                expect(p.locator("#sampleRead")).to_contain_text("模拟连接已通过")
                assert len(state()["hosts"]) == 1
                click("resourceCheck")
                click("accept")
                expect(p.locator(".content")).to_contain_text("远程 Linux 演示机")
                assert (
                    len(state()["hosts"]) == 2
                    and not state()["monitors"]
                    and not state()["apps"]
                )
                print("PASS add server with mocked SSH, no other configuration created")
                click("nav:apps")
                click("qGoal:status")
                field("url").fill("https://www.example.com/status")
                click("qCheck")
                field("name").fill("官网")
                click("qSave")
                expect(p.locator(".watchItem").first).to_be_visible(timeout=12000)
                x = state()["monitors"][0]
                assert x["probe"] == "url" and x["enabled"] and not state()["apps"]
                click("nav:release")
                expect(p.locator(".empty").first).to_contain_text("尚未配置应用")
                click("nav:apps")
                click("nav:checks")
                click("qEditMonitor:" + x["id"])
                click("qCheck")
                expect(field("enabled")).to_be_checked()
                field("enabled").locator("..").click()
                click("qSave")
                expect(p.locator(".content")).to_contain_text("已暂停")
                assert not state()["monitors"][0]["enabled"]
                click("qEditMonitor:" + x["id"])
                click("qCheck")
                expect(field("enabled")).not_to_be_checked()
                field("name").fill("新版官网")
                click("qSave")
                expect(p.locator(".content")).to_contain_text("新版官网")
                assert not state()["monitors"][0]["enabled"]
                print(
                    "PASS mocked independent URL, pause, edit without reactivation and release isolation",
                    flush=True,
                )

                def add_legacy(legacy):
                    resp = p.request.post(
                        origin + "/api/config",
                        headers={"X-FastLog": "1", "Origin": origin},
                        data=dict(
                            rev=state()["rev"],
                            kind="apps",
                            action="apply",
                            creating=True,
                            item=legacy,
                        ),
                    )
                    assert resp.ok, (resp.status, resp.text()[:180])

                add_legacy(
                    dict(
                        id="oldsite",
                        name="旧站点",
                        host="local",
                        account=state()["hosts"][0]["accounts"][0],
                        mode="none",
                        probe="url",
                        url="https://old.example.com/",
                        monitor=True,
                    )
                )
                p.reload()
                click("nav:apps")
                click("nav:myApps")
                expect(p.locator("#appRows")).not_to_contain_text("旧站点")
                click("nav:release")
                expect(p.locator(".empty").first).to_contain_text("尚未配置应用")
                click("nav:apps")
                click("nav:checks")
                click("edit:oldsite")
                click("qCheck")
                expect(field("enabled")).to_be_checked()
                field("enabled").locator("..").click()
                field("name").fill("旧站点已暂停")
                click("qSave")
                expect(p.locator(".qLegacy")).to_contain_text("旧站点已暂停")
                assert (
                    not state()["apps"][0]["monitor"] and len(state()["monitors"]) == 1
                )
                print("PASS legacy URL edit, disable and no migration")
                assert not errors, errors
                browser.close()
        finally:
            srv.should_exit = True
            thread.join(8)


if __name__ == "__main__":
    main()
