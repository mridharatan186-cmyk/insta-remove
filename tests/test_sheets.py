"""Tests for Google Sheets script template and helpers."""

from __future__ import annotations

from meta_ai_tool.sheets import GOOGLE_APPS_SCRIPT, verify_google_sheet_connection


def test_apps_script_contains_renamed_sheets() -> None:
    for tab in ("All Accounts", "Insta Removed", "Insta Not Found", "Old 2FA OK", "Errors"):
        assert tab in GOOGLE_APPS_SCRIPT


def test_empty_sheet_url_returns_error() -> None:
    ok, msg = verify_google_sheet_connection("   ")
    assert ok is False
    assert "empty" in msg.lower()
