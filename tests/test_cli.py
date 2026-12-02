"""Tests for CLI commands using Typer's CliRunner."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from meta_ai_tool import __version__
from meta_ai_tool.cli import app

runner = CliRunner()


def test_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_status_command(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("META_AI_PROFILE_DIR", str(tmp_path / "profile"))
    monkeypatch.setenv("META_AI_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("META_AI_EXPORTS_DIR", str(tmp_path / "exports"))

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "Meta AI Single-Account Status" in result.stdout
    assert "primary_account" in result.stdout


def test_reset_command_clears_profile(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "Cookies").write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("META_AI_PROFILE_DIR", str(profile))

    result = runner.invoke(app, ["reset", "--yes"])
    assert result.exit_code == 0
    assert not profile.exists()


def test_ui_command_invokes_launcher(monkeypatch) -> None:
    called = False

    def fake_launch_ui() -> None:
        nonlocal called
        called = True

    monkeypatch.setattr("meta_ai_tool.gui.launch_ui", fake_launch_ui)
    result = runner.invoke(app, ["ui"])
    assert result.exit_code == 0
    assert called is True


def test_resolve_browser_executable_defaults_and_custom(tmp_path: Path) -> None:
    from meta_ai_tool.session import resolve_browser_executable

    assert resolve_browser_executable("chromium") is None
    fake_exe = tmp_path / "brave.exe"
    fake_exe.write_text("exe", encoding="utf-8")
    assert resolve_browser_executable(str(fake_exe)) == str(fake_exe)
