"""Tests for configuration loading and directory creation."""

from __future__ import annotations

from pathlib import Path

from meta_ai_tool.config import DEFAULT_META_AI_URL, AppConfig


def test_from_env_defaults(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("META_AI_PROFILE_DIR", raising=False)
    monkeypatch.delenv("META_AI_LOGS_DIR", raising=False)
    monkeypatch.delenv("META_AI_EXPORTS_DIR", raising=False)
    monkeypatch.delenv("META_AI_URL", raising=False)
    monkeypatch.delenv("META_AI_HEADLESS", raising=False)

    cfg = AppConfig.from_env(base_dir=tmp_path)

    assert cfg.base_dir == tmp_path.resolve()
    assert cfg.profile_dir == (tmp_path / "profile_data" / "primary_account").resolve()
    assert cfg.logs_dir == (tmp_path / "logs").resolve()
    assert cfg.exports_dir == (tmp_path / "exports").resolve()
    assert cfg.meta_ai_url == DEFAULT_META_AI_URL
    assert cfg.headless is False


def test_from_env_overrides(tmp_path: Path, monkeypatch) -> None:
    custom_profile = tmp_path / "custom_profile"
    monkeypatch.setenv("META_AI_PROFILE_DIR", str(custom_profile))
    monkeypatch.setenv("META_AI_HEADLESS", "true")
    monkeypatch.setenv("META_AI_TIMEOUT_MS", "60000")

    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.ensure_directories()

    assert cfg.profile_dir == custom_profile.resolve()
    assert cfg.headless is True
    assert cfg.timeout_ms == 60000
    assert cfg.profile_dir.exists()
    assert cfg.logs_dir.exists()
    assert cfg.exports_dir.exists()
