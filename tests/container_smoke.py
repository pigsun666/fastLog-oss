"""Exercise a disposable Compose project on a clean GitHub-hosted Linux worker."""

import http.cookiejar
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request


def main():
    if (
        os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("GITHUB_ACTIONS") != "true"
    ):
        raise SystemExit("Only run on an isolated GitHub-hosted runner")
    token = secrets.token_urlsafe(32)
    env = {
        **os.environ,
        "FASTLOG_OSS_ADMIN_TOKEN": token,
        "COMPOSE_PROJECT_NAME": "fastlog-" + secrets.token_hex(6),
    }

    def compose(*args):
        return subprocess.run(["docker", "compose", *args], env=env, check=True)

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )

    def api(url, data=None):
        req = urllib.request.Request(
            "http://127.0.0.1:18088/api/" + url,
            data=None if data is None else json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-FastLog": "1"},
        )
        with opener.open(req, timeout=8) as res:
            return json.load(res)

    def wait():
        for _ in range(60):
            try:
                if api("health")["status"] == "ok":
                    return
            except OSError:
                pass
            time.sleep(1)
        raise RuntimeError("Container did not start")

    try:
        compose("up", "--build", "-d")
        wait()
        api("login", dict(token=token))
        state = api("state")
        assert state["runtime"] == "docker" and not state["feature"]
        api(
            "config",
            dict(
                rev=state["rev"],
                action="apply",
                kind="sources",
                creating=True,
                item=dict(
                    id="mounted",
                    host="local",
                    path="/logs",
                    name="Container example",
                    pattern="*.txt",
                ),
            ),
        )
        compose(
            "exec",
            "-T",
            "fastlog",
            "python",
            "-c",
            "import os; assert os.statvfs('/logs').f_flag & os.ST_RDONLY; assert os.getuid()!=0; assert not os.path.exists('/var/run/docker.sock')",
        )
        compose("up", "-d", "--force-recreate")
        wait()
        assert not api("session")["role"]
        api("login", dict(token=token))
        assert api("state")["audit"]
        assert "status=200" in api("tail?source_id=mounted&file=demo.txt")["content"]
        assert not api("monitor")["resources"]

        before = api("maintenance")
        assert all(row["ok"] for row in before["checks"]), before["checks"]
        paths, old = before["paths"], before["home"]
        compose("stop", "fastlog")

        def offline(*args):
            compose("run", "--rm", "--no-deps", "fastlog", *args)

        offline("doctor", "--home", old)
        offline(
            "upgrade",
            "--home",
            old,
            "--backup",
            paths["backup"],
            "--to",
            paths["upgrade"],
        )
        offline("verify", paths["backup"])
        offline("restore", paths["backup"], "--to", paths["restore"])
        for path in (paths["upgrade"], paths["restore"], old):
            env["FASTLOG_OSS_CONTAINER_HOME"] = path
            compose("up", "-d", "--force-recreate")
            wait()
            api("login", dict(token=token))
            assert api("maintenance")["home"] == path
            assert (
                "status=200" in api("tail?source_id=mounted&file=demo.txt")["content"]
            )
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
