"""Configuration management for Meta AI Tool."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_META_AI_URL = "https://auth.meta.com/"


@dataclass(frozen=True)
class AppConfig:
    """Application configuration for the single-account Meta AI tool."""

    base_dir: Path
    profile_dir: Path
    logs_dir: Path
    exports_dir: Path
    meta_ai_url: str = DEFAULT_META_AI_URL
    headless: bool = False
    portrait: bool = False
    fresh: bool = False
    browser: str = "chromium"
    win_rect: str = ""
    network_mode: str = "off"
    proxy: str = ""
    vpn_region: str = "Auto"
    timeout_ms: int = 45_000
    slow_mo_ms: int = 0

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> AppConfig:
        """Load configuration from environment variables with sensible defaults."""
        root = (base_dir or Path.cwd()).resolve()
        profile_dir = Path(
            os.getenv("META_AI_PROFILE_DIR", root / "profile_data" / "primary_account")
        ).resolve()
        logs_dir = Path(os.getenv("META_AI_LOGS_DIR", root / "logs")).resolve()
        exports_dir = Path(os.getenv("META_AI_EXPORTS_DIR", root / "exports")).resolve()
        meta_ai_url = os.getenv("META_AI_URL", DEFAULT_META_AI_URL).strip() or DEFAULT_META_AI_URL
        headless = os.getenv("META_AI_HEADLESS", "false").lower() in {"1", "true", "yes"}
        portrait = os.getenv("META_AI_PORTRAIT", "false").lower() in {"1", "true", "yes"}
        browser = os.getenv("META_AI_BROWSER", "chromium").strip().lower() or "chromium"
        timeout_ms = int(os.getenv("META_AI_TIMEOUT_MS", "45000"))
        slow_mo_ms = int(os.getenv("META_AI_SLOW_MO_MS", "0"))

        return cls(
            base_dir=root,
            profile_dir=profile_dir,
            logs_dir=logs_dir,
            exports_dir=exports_dir,
            meta_ai_url=meta_ai_url,
            headless=headless,
            portrait=portrait,
            browser=browser,
            timeout_ms=timeout_ms,
            slow_mo_ms=slow_mo_ms,
        )

    def ensure_directories(self) -> None:
        """Create required local directories if they do not exist."""
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)
