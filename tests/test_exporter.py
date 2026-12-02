"""Tests for Markdown and JSON conversation exports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from meta_ai_tool.exporter import ChatTurn, append_result_csv, export_session


def test_export_markdown(tmp_path: Path) -> None:
    turns = [ChatTurn(prompt="Hello Meta AI", response="Hi there!")]
    out_file = export_session(turns, tmp_path, fmt="md")

    assert out_file.exists()
    assert out_file.suffix == ".md"
    content = out_file.read_text(encoding="utf-8")
    assert "Hello Meta AI" in content
    assert "Hi there!" in content


def test_export_json(tmp_path: Path) -> None:
    turns = [ChatTurn(prompt="Summarize Python", response="Python is a high-level language.")]
    out_file = export_session(turns, tmp_path, fmt="json")

    assert out_file.exists()
    assert out_file.suffix == ".json"
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["turn_count"] == 1
    assert data["turns"][0]["prompt"] == "Summarize Python"


def test_export_invalid_format(tmp_path: Path) -> None:
    turns = [ChatTurn(prompt="Hi", response="Hello")]
    with pytest.raises(ValueError, match="Unsupported export format"):
        export_session(turns, tmp_path, fmt="xml")


def test_append_result_csv(tmp_path: Path) -> None:
    out = append_result_csv(
        tmp_path,
        number="+8801657285753",
        new_password="newPass123",
        two_fa="ABCD1234",
        insta_status="Insta removed",
        two_fa_status="Old 2FA OK",
        details="Password changed",
    )
    assert out.exists()
    content = out.read_text(encoding="utf-8-sig")
    assert "Number,New Password,2FA,Time,Insta Status,2FA Status,Details" in content
    assert "+8801657285753,newPass123,ABCD1234," in content
    assert "Insta removed,Old 2FA OK,Password changed" in content
