"""Tests for generic plugin credentials schema, probe-before-save, lifecycle close, and optional routing."""
from __future__ import annotations

import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import secrets_store
from app.api import settings as settings_api
from app.api.auth import require_management
from app.data_providers.custom import loader
from app.services import preferences


def _make_client(*, allow_manage: bool = True) -> TestClient:
    app = FastAPI()
    if allow_manage:
        app.dependency_overrides[require_management] = lambda: None
    app.include_router(settings_api.router)
    return TestClient(app)


def test_credentials_schema_probe_redaction_and_save_clear_flow(monkeypatch, tmp_path):
    secrets_file = tmp_path / "secrets.json"
    monkeypatch.setattr(secrets_store, "_path", lambda: secrets_file)
    monkeypatch.setattr(secrets_store, "_cache", None)
    monkeypatch.setattr(secrets_store, "_cache_sig", None)

    fake_manifest = {
        "name": "demo_cred",
        "display_name": "Demo Cred",
        "runtime": "python",
        "entry": "fake_demo_cred_mod:DemoProvider",
        "datasets": ["futures_daily"],
        "credentials": [
            {"key": "demo_user", "env": "DEMO_USER", "label": "账号", "type": "text", "required": True},
            {"key": "demo_pass", "env": "DEMO_PASS", "label": "密码", "type": "password", "required": True, "secret": True},
        ],
    }

    fake_mod = types.ModuleType("fake_demo_cred_mod")
    probe_state = {"ok": False}

    def probe_credentials(values: dict[str, str]):
        if probe_state["ok"]:
            return True, "ok"
        # Intentionally echo secret to verify loader redaction
        return False, f"auth failed for {values.get('demo_pass')}"

    from app.data_providers import custom as custom_sources

    fake_mod.probe_credentials = probe_credentials  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "fake_demo_cred_mod", fake_mod)
    monkeypatch.setattr(loader, "plugin_manifest", lambda name: fake_manifest if name == "demo_cred" else None)
    monkeypatch.setattr(custom_sources, "plugin_manifest", lambda name: fake_manifest if name == "demo_cred" else None)

    refreshed: list[str] = []

    def fake_refresh(name: str, **_kwargs):
        refreshed.append(name)

    monkeypatch.setattr(loader, "refresh_plugin", fake_refresh)
    monkeypatch.setattr(custom_sources, "refresh_plugin", fake_refresh)
    monkeypatch.setattr(
        loader,
        "list_plugins",
        lambda: [loader._manifest_status(fake_manifest, True, "ok")],
    )
    monkeypatch.setattr(
        custom_sources,
        "list_plugins",
        lambda: [loader._manifest_status(fake_manifest, True, "ok")],
    )

    client = _make_client()

    # 1) Missing required field -> ok=False, nothing saved
    r_missing = client.post(
        "/api/settings/plugin-credentials",
        json={"plugin": "demo_cred", "values": {"demo_user": "alice"}},
    )
    assert r_missing.status_code == 200
    assert r_missing.json()["ok"] is False
    assert not secrets_file.exists()

    # 2) Probe failure -> NOT saved & password redacted from error message
    r_fail = client.post(
        "/api/settings/plugin-credentials",
        json={"plugin": "demo_cred", "values": {"demo_user": "alice", "demo_pass": "SuperSecret!99"}},
    )
    assert r_fail.status_code == 200
    body_fail = r_fail.json()
    assert body_fail["ok"] is False
    assert "SuperSecret!99" not in body_fail["error"]
    assert "[已隐藏]" in body_fail["error"]
    assert not secrets_file.exists()

    # 3) Probe success -> saved to secrets.json, masked in response (never plaintext)
    probe_state["ok"] = True
    r_ok = client.post(
        "/api/settings/plugin-credentials",
        json={"plugin": "demo_cred", "values": {"demo_user": "alice", "demo_pass": "SuperSecret!99"}},
    )
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    assert body_ok["ok"] is True
    assert "SuperSecret!99" not in r_ok.text
    assert secrets_store.load()["demo_user"] == "alice"
    assert secrets_store.load()["demo_pass"] == "SuperSecret!99"
    schema_resp = body_ok["plugin"]["credentials_schema"]
    assert len(schema_resp) == 2
    assert schema_resp[1]["configured"] is True
    assert schema_resp[1]["source"] == "secrets"
    assert schema_resp[1]["masked"] != "SuperSecret!99"
    assert refreshed == ["demo_cred"]

    # 4) Clear credentials -> removed from secrets.json; env_still_active reflects env
    monkeypatch.setenv("DEMO_USER", "env_alice")
    r_del = client.delete("/api/settings/plugin-credentials/demo_cred")
    assert r_del.status_code == 200
    assert r_del.json()["ok"] is True
    assert r_del.json()["env_still_active"] is True
    assert "demo_user" not in secrets_store.load()
    assert "demo_pass" not in secrets_store.load()

    # 5) Check availability endpoint triggers refresh_plugin
    r_chk = client.post("/api/settings/plugins/demo_cred/check")
    assert r_chk.status_code == 200
    assert r_chk.json()["ok"] is True
    assert len(refreshed) == 3


def test_validated_optional_provider_keeps_declared_unavailable_plugin(monkeypatch):
    from app.data_providers import custom as custom_sources

    monkeypatch.setattr(custom_sources, "names", lambda: set())
    monkeypatch.setattr(
        custom_sources,
        "list_plugins",
        lambda: [{"name": "tqsdk", "available": False}],
    )
    # Declared but currently unavailable plugin is retained so UI shows "能力不可用"
    assert preferences._validated_optional_provider("tqsdk", "futures_minute_provider") == "tqsdk"
    # Truly unknown provider still self-heals to ""
    assert preferences._validated_optional_provider("nonexistent_src", "futures_minute_provider") == ""


def test_close_all_closes_loaded_providers(monkeypatch):
    closed: list[str] = []

    class DummyProvider:
        def close(self):
            closed.append("closed")

    monkeypatch.setattr(loader, "_PROVIDERS", {"dummy": DummyProvider()})
    loader.close_all()
    assert closed == ["closed"]
