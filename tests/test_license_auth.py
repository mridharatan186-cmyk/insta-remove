"""Tests for dual-Firebase HWID license verification."""

from __future__ import annotations

import urllib.error

from meta_ai_tool.license_auth import (
    FIREBASE_PANELS,
    get_machine_hwid,
    sign_license,
    verify_license_key,
)


def test_hwid_format_matches_control_auth() -> None:
    hwid = get_machine_hwid()
    parts = hwid.split("-")
    assert parts[0] == "AGY"
    assert len(parts) == 5
    assert all(len(p) == 4 for p in parts[1:])


def test_dual_firebase_panels_configured() -> None:
    names = {p["name"]: p["project_id"] for p in FIREBASE_PANELS}
    assert names == {"asik": "fb-resend-otp", "rtn": "fb-resend-rtn"}


def test_verify_license_accepts_rtn_panel_after_asik_404(monkeypatch) -> None:
    hwid = "AGY-1111-2222-3333-4444"
    key = "RTN-TEST-KEY"
    created = "2026-12-01T00:00:00Z"
    expires = "2099-12-31T00:00:00Z"
    sig = sign_license(key, hwid, expires, created)

    def fake_fs_request(project_id, api_key, doc_id, method="GET", body=None, query=""):
        if project_id == "fb-resend-otp":
            raise urllib.error.HTTPError("https://example.com", 404, "Not Found", {}, None)
        return {
            "fields": {
                "status": {"stringValue": "active"},
                "bound_hwid": {"stringValue": hwid},
                "created_at": {"stringValue": created},
                "expires_at": {"stringValue": expires},
                "auth_sig": {"stringValue": sig},
                "client_name": {"stringValue": "TestUser"},
            }
        }

    monkeypatch.setattr("meta_ai_tool.license_auth._fs_request", fake_fs_request)
    ok, msg = verify_license_key(key, machine_hwid=hwid)
    assert ok is True
    assert "rtn" in msg


def test_verify_license_rejects_hwid_mismatch(monkeypatch) -> None:
    def fake_fs_request(project_id, api_key, doc_id, method="GET", body=None, query=""):
        return {
            "fields": {
                "status": {"stringValue": "active"},
                "bound_hwid": {"stringValue": "AGY-AAAA-BBBB-CCCC-DDDD"},
            }
        }

    monkeypatch.setattr("meta_ai_tool.license_auth._fs_request", fake_fs_request)
    ok, msg = verify_license_key("KEY-1", machine_hwid="AGY-1111-2222-3333-4444")
    assert ok is False
    assert "HWID mismatch" in msg
