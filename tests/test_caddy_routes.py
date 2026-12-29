"""Offline Caddy routing examples. No Caddy process or real sites are used."""

import json
from pathlib import Path

import pytest

from fastlog.caddy_routes import MAX_CONFIG, MAX_ROUTES, parse


def native(*routes):
    servers = {"web": {"listen": [":443"], "routes": list(routes)}}
    return json.dumps({"apps": {"http": {"servers": servers}}})


def test_shared_site_addresses_handle_path_and_file_fallback():
    data = parse(
        """{
    email PRIVATE@example.invalid
}
Shop.example.org,
www.example.org {
    # reverse_proxy unused:7000
    handle_path /api/* {
        reverse_proxy 127.0.0.1:8100 [::1]:8101 {
            header_up X-Key PRIVATE
        }
    }
    handle {
        root * "/srv/shop web"
        file_server
    }
}
"""
    )
    assert data["format"] == "Caddyfile"
    rows = data["routes"]
    assert len(rows) == 6
    assert "PRIVATE" not in repr(data)
    for site in ("shop.example.org", "www.example.org"):
        matches = [r for r in rows if r["site"] == site]
        proxy = [r for r in matches if r["kind"] == "proxy"]
        assert {r["backend"] for r in proxy} == {"127.0.0.1:8100", "[::1]:8101"}
        assert all(r["path"] == "/api/*" and r["notes"] for r in proxy)
        static = [r for r in matches if r["kind"] == "static"]
        assert len(static) == 1
        assert static[0]["backend"] == "/srv/shop web" and not static[0]["path"]


def test_named_matcher_and_nested_route_do_not_cross_sites():
    data = parse(
        """*.example.org {
    @shop {
        host shop.example.org
        path /api/* /items/*
        method GET
    }
    route {
        handle @shop {
            reverse_proxy {
                to h2c://orders:7000
                to https://standby.example.org:8443
                health_uri /PRIVATE
            }
        }
    }
    @outside host other.example.net
    reverse_proxy @outside unrelated:8000
}
"""
    )
    rows = data["routes"]
    assert len(rows) == 2
    assert {r["backend"] for r in rows} == {
        "h2c://orders:7000",
        "https://standby.example.org:8443",
    }
    assert {r["site"] for r in rows} == {"shop.example.org"}
    assert all("/api/*" in r["path"] and "/items/*" in r["path"] for r in rows)
    assert all(r["notes"] for r in rows)  # Additional method constraint.
    assert "PRIVATE" not in repr(data)


def test_simple_site_without_braces_and_original_line_number():
    text = "\ufeff\n\nhttp://api.example.org:8080\nreverse_proxy /orders/* localhost:7000\n"
    (row,) = parse(text)["routes"]
    assert (row["site"], row["path"], row["backend"]) == (
        "http://api.example.org:8080",
        "/orders/*",
        "localhost:7000",
    )
    assert "4" in row["source"]


def test_import_snippets_and_placeholders_stay_unresolved(monkeypatch):
    def no_read(*args, **kwargs):
        pytest.fail("An import must not open another file")

    monkeypatch.setattr("builtins.open", no_read)
    monkeypatch.setattr(Path, "open", no_read)
    monkeypatch.setenv("ORDERS_SERVER", "PRIVATE:9000")
    data = parse(
        """(shared) {
    reverse_proxy PRIVATE:8000
}
import /srv/PRIVATE/*
api.example.org {
    import shared
    reverse_proxy {$ORDERS_SERVER}
}
www.example.org {
    redir https://shop.example.org/{uri}?key=PRIVATE
}
"""
    )
    assert any("import" in message for message in data["warnings"])
    assert "PRIVATE" not in repr(data) and "ORDERS_SERVER" not in repr(data)
    assert {(r["site"], r["kind"]) for r in data["routes"]} == {
        ("api.example.org", "unknown"),
        ("www.example.org", "redirect"),
    }
    assert not any(r["backend"] for r in data["routes"])


def test_dynamic_upstream_keeps_literal_fallback_with_warning():
    data = parse(
        """api.example.org {
    reverse_proxy standby:8100 {
        dynamic a PRIVATE.internal 8080
    }
}
"""
    )
    (row,) = data["routes"]
    assert row["backend"] == "standby:8100" and row["notes"]
    assert data["warnings"] and "PRIVATE" not in repr(data)


def test_json_subroute_preserves_outer_host_and_independent_matches():
    proxy = {
        "handler": "reverse_proxy",
        "upstreams": [{"dial": "api:8000"}, {"dial": "127.0.0.1:8001"}],
        "headers": {"request": {"set": {"X-Key": ["PRIVATE"]}}},
    }
    nested = {
        "match": [{"path": ["/api/*"]}, {"path": ["/orders/*"]}],
        "handle": [proxy],
    }
    data = parse(
        native(
            {
                "match": [{"host": ["api.example.org"]}],
                "handle": [{"handler": "subroute", "routes": [nested]}],
            },
            {
                "match": [{"host": ["www.example.org"]}],
                "handle": [{"handler": "file_server", "root": "/srv/public"}],
            },
        )
    )
    assert data["format"] == "Caddy JSON" and "PRIVATE" not in repr(data)
    rows = data["routes"]
    assert len(rows) == 5
    assert {
        (r["site"], r["path"], r["backend"]) for r in rows if r["kind"] == "proxy"
    } == {
        ("api.example.org", path, target)
        for path in ("/api/*", "/orders/*")
        for target in ("api:8000", "127.0.0.1:8001")
    }
    (page,) = [r for r in rows if r["kind"] == "static"]
    assert (page["site"], page["backend"]) == ("www.example.org", "/srv/public")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  \n",
        "# Only a comment",
        "site.example.org {\n reverse_proxy localhost:8000",
        '{"apps":{"http":{"servers":[]}}}',
        native({"match": [{"host": "not-a-list"}]}),
        "api.example.org {\n reverse_proxy api:8000\n}\n#" + "大" * (MAX_CONFIG // 3),
        "api.example.org {\n reverse_proxy " + "api:8000 " * (MAX_ROUTES + 1) + "\n}",
    ],
    ids=["empty", "spaces", "comment", "braces", "servers", "hosts", "bytes", "routes"],
)
def test_invalid_or_oversized_configuration_is_rejected(text):
    with pytest.raises(ValueError):
        parse(text)


@pytest.mark.parametrize(
    "listener,expected",
    [
        (":8443", "shop.example.org:8443"),
        ("http://", "http://shop.example.org"),
        ("https://*.example.org:9443", "https://shop.example.org:9443"),
    ],
)
def test_host_match_preserves_listener(listener, expected):
    data = parse(
        listener
        + """ {
    @store host shop.example.org
    reverse_proxy @store orders:9100
}
"""
    )
    (row,) = data["routes"]
    assert row["site"] == expected
    assert row["backend"] == "orders:9100"


def test_caddy_adapter_output_matches_all_seven_example_routes():
    # The JSON is from the official Caddy adapter for this synthetic example.
    folder = Path(__file__).resolve().parents[1] / "examples" / "caddy"

    def entries(name):
        rows = parse((folder / name).read_text(encoding="utf-8"))["routes"]
        return sorted((r["site"], r["path"], r["kind"], r["backend"]) for r in rows)

    routes = entries("Caddyfile")
    assert len(routes) == 7
    assert entries("caddy.json") == routes


def test_json_root_does_not_escape_a_conditional_subroute():
    root = {"handler": "vars", "root": "/srv/one"}
    files = {"handler": "file_server"}
    first = {"match": [{"host": ["one.test"]}], "handle": [root, files]}
    second = {"match": [{"host": ["two.test"]}], "handle": [files]}
    rows = parse(native(first, second))["routes"]
    assert [r["backend"] for r in rows] == ["/srv/one", ""]
