"""No Docker daemon, project process or external connection is used in these tests."""

import json
import os
import secrets
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from fastlog import adoption_schema, compose, monitor, schema
from fastlog.app import create_app
from fastlog.engine_io import Endpoint

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX Compose project paths")


class Project:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir()
        self.file = directory / "compose.yaml"
        self.file.write_text("services: {api: {image: 'orders:1'}}")
        self.spec = dict(
            id="shop",
            name="订单",
            kind="compose",
            project="orders",
            directory=str(directory),
            service="api",
            files=["compose.yaml"],
            platform="linux/amd64",
            repository="orders",
            port=8000,
            internalPort=8000,
        )
        self.app = dict(
            id="shop",
            name="订单",
            mode="compose",
            host="local",
            account=schema.LOCAL,
            publish=False,
            control=False,
            delivery=dict(kind="image", repository="orders", platform="linux/amd64"),
            runtime=dict(
                kind="compose",
                directory=str(directory),
                project="orders",
                files=["compose.yaml"],
                service="api",
                managed_override="compose.fastlog.yaml",
            ),
        )
        self.model = dict(
            name="orders",
            services={
                "api": dict(
                    image="orders:1",
                    depends_on={"db": {"required": True}},
                    environment={"key": "HIDDEN"},
                    command=["HIDDEN"],
                ),
                "db": dict(
                    image="postgres:16",
                    volumes=[dict(type="volume", source="data", target="/data")],
                ),
                "worker": dict(image="worker:2", depends_on={"api": {}}),
                "cache": dict(
                    image="redis:7",
                    volumes=[
                        dict(
                            type="bind",
                            source="/srv/cache",
                            target="/data",
                            read_only=True,
                        )
                    ],
                ),
            },
        )
        self.items = [
            self.make_container(name, str(i))
            for i, name in enumerate(["api", "db", "worker"], 1)
        ]
        self.items[1]["Mounts"] = [
            dict(
                Type="volume",
                Name="orders_data",
                Source="/HIDDEN",
                Destination="/data",
                RW=True,
            )
        ]
        self.items[2]["State"]["Status"] = "exited"
        self.calls = []
        self.on_logs = None

    def make_container(self, name, letter):
        labels = {
            compose.LABEL + "project": "orders",
            compose.LABEL + "project.working_dir": str(self.directory),
            compose.LABEL + "project.config_files": str(self.file),
            compose.LABEL + "service": name,
            compose.LABEL + "oneoff": "False",
            "unrelated": "HIDDEN",
        }
        return {
            "Id": letter * 64,
            "Image": "sha256:" + letter * 64,
            "Config": dict(
                Labels=labels,
                Image=self.model["services"][name]["image"],
                Env=["TOKEN=HIDDEN"],
            ),
            "State": {"Status": "running"},
            "Mounts": [],
            "HostConfig": {},
        }

    def command(self, fs, args, **kwargs):
        prefix = compose.docker(fs)
        assert args[: len(prefix)] == prefix
        cmd = args[len(prefix) :]
        self.calls.append(cmd)
        if cmd[0] == "compose":
            assert cmd[-3:] == ["config", "--format", "json"]
            return 0, json.dumps(self.model)
        if cmd[:2] == ["container", "ls"]:
            assert "label=com.docker.compose.project=orders" in cmd
            assert (
                "label=com.docker.compose.project.working_dir=" + str(self.directory)
                in cmd
            )
            return 0, "\n".join(item["Id"] for item in self.items)
        if cmd[:2] == ["container", "inspect"]:
            assert cmd[2:] == [item["Id"] for item in self.items]
            return 0, json.dumps(self.items)
        if cmd[:2] == ["container", "logs"]:
            if self.on_logs:
                self.on_logs()
            return (
                0,
                'old\nworker ready\npassword=HIDDEN\n{"api_key":"HIDDEN"}\npostgres://x:HIDDEN@db/test\nBearer HIDDEN',
            )
        pytest.fail(f"Unexpected Docker operation {cmd[:2]}")


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    p = Project(root / "shop")
    admin = secrets.token_hex(15)
    p.viewer = secrets.token_hex(15)
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", admin)
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", p.viewer)
    monkeypatch.setattr(schema, "platform", lambda: "linux")
    for name in ("start", "stop", "refresh"):
        monkeypatch.setattr(monitor.Monitor, name, lambda self: None)
    monkeypatch.setattr(
        Endpoint, "command", lambda fs, *args, **kwargs: p.command(fs, *args, **kwargs)
    )
    app = create_app(root / "state")
    p.cfg = app.state.cfg
    p.cfg.doc["settings"]["docker"] = True
    p.cfg.doc["apps"].append(p.app)
    with TestClient(app, headers={"X-FastLog": "1"}) as client:
        p.client = client
        assert client.post("/api/login", json=dict(token=admin)).status_code == 200
        yield p


def get(p, url="details", code=200, **params):
    if "record" not in params:
        params.setdefault("app", "shop")
    response = p.client.get("/api/compose/" + url, params=params)
    assert response.status_code == code, response.text
    assert "HIDDEN" not in response.text
    return response.json()


def test_summary_explains_members_dependencies_and_data(project):
    p = project
    data = get(p)
    assert data["target"] == "api" and data["project"] == "orders"
    assert data["impact"]["unchanged"] == ["cache", "db", "worker"]
    assert data["impact"]["blockers"] == []
    rows = {s["name"]: s for s in data["services"]}
    assert rows["api"]["dependsOn"] == ["db"] and rows["api"]["usedBy"] == ["worker"]
    assert rows["api"]["image"] == rows["api"]["declared"] == "orders:1"
    assert rows["api"]["imageId"] == "sha256:" + "1" * 64
    assert rows["worker"]["state"] == "stopped"
    assert rows["cache"]["state"] == "missing" and not rows["cache"]["logs"]
    assert rows["cache"]["kind"] == "缓存" and rows["cache"]["mounts"][0]["readOnly"]
    db = rows["db"]
    assert db["state"] == "running" and db["kind"] == "数据库"
    assert db["mounts"] == [
        dict(
            type="volume",
            source="orders_data",
            target="/data",
            readOnly=False,
            origin="实际",
        )
    ]
    assert "不会恢复" in str(db["warnings"])
    assert not p.app["publish"] and not p.app["control"]


@pytest.mark.parametrize(
    "source,readonly,changed",
    [
        ("/srv/old", True, False),
        ("/srv/new", True, True),
        ("/srv/old", False, True),
    ],
)
def test_compare_mounts_at_same_destination(project, source, readonly, changed):
    p = project
    p.items[0]["Mounts"] = [
        dict(Type="bind", Source="/srv/old", Destination="/data", RW=False)
    ]
    p.model["services"]["api"]["volumes"] = [
        dict(type="bind", source=source, target="/data", read_only=readonly)
    ]
    row = get(p)["services"][0]
    assert [m["origin"] for m in row["mounts"]] == (
        ["实际", "声明"] if changed else ["实际"]
    )
    assert ("实际挂载与项目文件不同" in str(row["warnings"])) is changed
    assert ("有可写挂载" in str(row["warnings"])) is not readonly


def test_read_named_sibling_logs_uses_full_container_id(project):
    p = project
    result = get(p, "logs", service="worker", tail=5, since=900)
    assert "worker ready" in result["text"] and "old" not in result["text"]
    assert p.calls[-1] == [
        "container",
        "logs",
        "--timestamps",
        "--tail",
        "5",
        "--since",
        "900s",
        "3" * 64,
    ]
    p.calls.clear()
    for params in [
        dict(service="cache"),
        dict(service="missing"),
        dict(service="--all"),
        dict(service="worker", tail=0),
        dict(service="worker", since=604801),
    ]:
        get(p, "logs", 400, **params)
    assert all(cmd[:2] != ["container", "logs"] for cmd in p.calls)


@pytest.mark.parametrize(
    "key,value",
    [
        ("project", "different"),
        ("project.working_dir", "/other/shop"),
        ("project.config_files", "/other/compose.yaml"),
        ("oneoff", "True"),
        ("service", "orphan"),
    ],
)
def test_reject_foreign_unlisted_or_temporary_log_source(project, key, value):
    project.items[2]["Config"]["Labels"][compose.LABEL + key] = value
    get(project, "logs", 400, service="worker")
    assert all(cmd[:2] != ["container", "logs"] for cmd in project.calls)


def test_reject_other_roles_invalid_requests_and_missing_grants_before_docker(project):
    p = project
    get(p, code=400, app="missing")
    get(p, code=400, app="shop", record="shop")
    p.app["mode"] = "none"
    get(p, code=400)
    p.app["mode"] = "compose"
    p.cfg.doc["settings"]["docker"] = False
    get(p, code=400)
    p.cfg.doc["settings"]["docker"] = True
    p.cfg.current()["hosts"][0]["transport"] = "ssh"
    p.cfg.current()["hosts"][0]["docker"] = False
    get(p, code=400)
    p.client.post("/api/logout")
    get(p, code=401)
    assert p.client.post("/api/login", json={"token": p.viewer}).status_code == 200
    get(p, "logs", 403, service="worker")
    get(p, code=403)
    assert not p.calls


def test_record_must_still_be_authorized_and_recognized(project, monkeypatch):
    p = project
    p.cfg.doc["apps"].clear()
    manager = p.client.app.state.adoption
    manager.configure(dict(rev=p.cfg.rev(), sourceRoot=str(p.directory)))
    manager.draft(dict(rev=p.cfg.rev(), id="shop", action="draft", spec=p.spec))
    get(p, code=400, record="shop")
    assert not p.calls
    monkeypatch.setattr(
        adoption_schema, "scan", lambda *args: dict(identity="shop", evidence=[])
    )
    manager.draft(dict(rev=p.cfg.rev(), id="shop", action="scan", spec=p.spec))
    assert get(p, record="shop")["target"] == "api"
    assert get(p, "logs", record="shop", service="worker")["text"]
    p.calls.clear()
    manager.configure(
        dict(rev=p.cfg.rev(), sourceRoot=str(p.directory.parent / "sibling"))
    )
    get(p, "logs", 400, record="shop", service="worker")
    assert not p.calls


def test_changed_approval_discards_log_result(project):
    p = project
    p.on_logs = lambda: setattr(p.cfg, "access_revision", b"updated")
    get(p, "logs", 409, service="api")


def test_unapproved_include_never_expands(project):
    project.file.write_text("include: [../outside.yaml]")
    get(project, code=400)
    assert not project.calls


def test_multi_instance_unhealthy_and_mount_warnings(project):
    p = project
    p.items.append(p.make_container("worker", "4"))
    p.items[1]["State"]["Health"] = {"Status": "unhealthy"}
    p.items[0]["Mounts"] = [
        dict(Type="bind", Source="/srv/orders", Destination="/data", RW=True)
    ]
    data = get(p)
    assert "挂载" in str(data["impact"]["blockers"]) and "db" in str(
        data["impact"]["blockers"]
    )
    assert data["services"][0]["mounts"][0]["source"] == "/srv/orders"
    worker = next(s for s in data["services"] if s["name"] == "worker")
    assert worker["replicas"] == 2 and not worker["logs"]
    get(p, "logs", 400, service="worker")


def test_original_sibling_still_visible_after_target_adoption(project):
    p = project
    ref = "orders@sha256:" + "a" * 64
    override = p.directory / "compose.fastlog.yaml"
    override.write_text(json.dumps(dict(services=dict(api=dict(image=ref)))))
    p.items[0]["Config"]["Labels"][compose.LABEL + "project.config_files"] += "," + str(
        override
    )
    p.app["publish"] = True
    p.model["services"]["api"]["image"] = ref
    p.items[0]["Config"]["Image"] = ref
    before = override.read_bytes()
    assert get(p)["services"][0]["image"] == ref
    assert override.read_bytes() == before and not get(p)["impact"]["blockers"]
    assert get(p, "logs", service="worker")["text"]


@pytest.mark.parametrize(
    "host",
    [
        {"Binds": ["/srv/data:/data"]},
        {"Mounts": [{"Type": "volume"}]},
        {"Tmpfs": {"/run": "rw"}},
        {"VolumesFrom": ["worker"]},
    ],
)
def test_active_release_rejects_undeclared_runtime_storage_before_changing_image(
    project, monkeypatch, host
):
    p = project
    ref = "orders@sha256:" + "a" * 64
    spec = deepcopy(p.model)
    spec["services"]["api"]["image"] = ref
    target = p.items[0]
    target["HostConfig"] = host
    monkeypatch.setattr(compose.Project, "engine", lambda self: "engine")
    monkeypatch.setattr(
        compose.Project,
        "body",
        lambda self: json.dumps({"services": {"api": {"image": ref}}}).encode(),
    )
    monkeypatch.setattr(compose.Project, "model", lambda self: spec)
    monkeypatch.setattr(
        compose.Project, "containers", lambda self, strict: (target, {})
    )
    with pytest.raises(ValueError, match="挂载"):
        compose.preview(p.app, dict(transport="local"), dict(image="2"), None)
    assert not p.calls


def test_named_replica_must_belong_to_exact_service(project):
    p = project
    p.items.append(p.make_container("worker", "4"))
    data = get(p)
    worker = next(s for s in data["services"] if s["name"] == "worker")
    assert [x["id"] for x in worker["containers"]] == ["3" * 12, "4" * 12]
    assert [x["state"] for x in worker["containers"]] == ["stopped", "running"]
    assert get(p, "logs", service="worker", container="4" * 12)["text"]
    assert p.calls[-1][-1] == "4" * 64
    p.calls.clear()
    for wrong in ["1" * 12, "g" * 12, "z", "4" * 64]:
        get(p, "logs", 400, service="worker", container=wrong)
    p.items[-1]["Id"] = "3" * 12 + "4" * 52
    get(p, "logs", 400, service="worker", container="3" * 12)
    assert all(cmd[:2] != ["container", "logs"] for cmd in p.calls)


def test_registry_credentials_and_signed_urls_are_never_displayed(project):
    p = project
    p.app["publish"] = True
    p.model["services"]["api"]["image"] = "https://registry/HIDDEN@sha256:" + "a" * 64
    p.items[0]["Config"]["Image"] = "person:HIDDEN@registry.local/orders:1"
    p.items[0]["Image"] = "HIDDEN"
    p.items[0]["Mounts"] = [
        {"Type": "bind", "Source": "/HIDDEN/raw?key=value", "Destination": "/config"}
    ]
    original = p.command

    def signed_logs(fs, args, **kwargs):
        code, text = original(fs, args, **kwargs)
        if "logs" in args:
            text += "\nhttps://download/HIDDEN/file?sig=HIDDEN\nGET /private?auth=HIDDEN HTTP/1.1"
        return code, text

    p.command = signed_logs
    data = get(p)
    assert "回退版本" in str(data["impact"]["blockers"])
    row = data["services"][0]
    assert not row["image"] and not row["declared"] and not row["imageId"]
    assert not row["containers"][0]["image"] and not row["mounts"][0]["source"]
    assert "地址已隐藏" in get(p, "logs", service="api")["text"]
