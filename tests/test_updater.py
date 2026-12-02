"""Tests for auto-updater version checks and Firebase metadata parsing."""

from __future__ import annotations

from meta_ai_tool.updater import is_newer_version, parse_version


def test_parse_version_and_comparison() -> None:
    assert parse_version("v0.1.2") == (0, 1, 2)
    assert is_newer_version("0.1.1", "0.1.0") is True
    assert is_newer_version("0.2.0", "0.1.9") is True
    assert is_newer_version("0.1.0", "0.1.0") is False
    assert is_newer_version("0.0.9", "0.1.0") is False
