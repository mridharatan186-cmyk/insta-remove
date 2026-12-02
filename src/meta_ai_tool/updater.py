"""In-app auto-updater using Firebase metadata and self-replacing Windows batch restart."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from meta_ai_tool import __version__
from meta_ai_tool.license_auth import FIREBASE_PANELS

UPDATE_DOC_ID = "_APP_UPDATE_"


@dataclass(frozen=True)
class UpdateInfo:
    """Remote update metadata fetched from Firebase."""

    version: str
    download_url: str
    notes: str = ""


def parse_version(ver: str) -> tuple[int, ...]:
    """Convert a version string like '0.1.2' into a comparable integer tuple."""
    parts: list[int] = []
    for token in ver.strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer_version(remote_ver: str, current_ver: str = __version__) -> bool:
    """Return True if remote_ver is strictly greater than current_ver."""
    return parse_version(remote_ver) > parse_version(current_ver)


def fetch_update_info() -> tuple[Optional[UpdateInfo], str]:
    """Fetch _APP_UPDATE_ metadata from Firebase Firestore."""
    panel = FIREBASE_PANELS[0]
    url = (
        f"https://firestore.googleapis.com/v1/projects/{panel['project_id']}"
        f"/databases/(default)/documents/licenses/{UPDATE_DOC_ID}"
        f"?key={urllib.parse.quote(panel['api_key'])}"
    )
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, "No updates published yet."
        return None, f"Update check failed (HTTP {exc.code})."
    except Exception as exc:
        return None, f"Update check error: {exc}"

    fields = data.get("fields", {})
    version = str(fields.get("version", {}).get("stringValue", "")).strip()
    download_url = str(fields.get("download_url", {}).get("stringValue", "")).strip()
    notes = str(fields.get("notes", {}).get("stringValue", "")).strip()
    if not version or not download_url:
        return None, "No valid update available."
    return UpdateInfo(version=version, download_url=download_url, notes=notes), ""


def publish_update_metadata(version: str, download_url: str, notes: str = "") -> tuple[bool, str]:
    """Publish _APP_UPDATE_ metadata to Firebase Firestore."""
    panel = FIREBASE_PANELS[0]
    url = (
        f"https://firestore.googleapis.com/v1/projects/{panel['project_id']}"
        f"/databases/(default)/documents/licenses/{UPDATE_DOC_ID}"
        f"?key={urllib.parse.quote(panel['api_key'])}"
    )
    payload = {
        "fields": {
            "version": {"stringValue": version.strip()},
            "download_url": {"stringValue": download_url.strip()},
            "notes": {"stringValue": notes.strip()},
        }
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="PATCH",
    )
    try:
        with urllib.request.urlopen(req, timeout=15.0):
            return True, f"Published v{version} to Firebase."
    except Exception as exc:
        return False, str(exc)


def download_and_apply_update(
    info: UpdateInfo,
    on_progress: Optional[Callable[[str], None]] = None,
) -> tuple[bool, str]:
    """Download the new EXE and launch a self-replacing batch script to restart."""
    if not getattr(sys, "frozen", False):
        return False, "Auto-EXE replace works in compiled MetaAITool.exe."

    current_exe = Path(sys.executable).resolve()
    new_exe = current_exe.with_name(f"{current_exe.stem}_new{current_exe.suffix}")

    if on_progress:
        on_progress(f"Downloading v{info.version}...")

    try:
        req = urllib.request.Request(
            info.download_url,
            headers={"User-Agent": "MetaAITool-Updater/1.0"},
        )
        with urllib.request.urlopen(req, timeout=60.0) as resp, new_exe.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
    except Exception as exc:
        return False, f"Download failed: {exc}"

    with new_exe.open("rb") as chk:
        magic = chk.read(2)
    if new_exe.stat().st_size < 1_000_000 or magic != b"MZ":
        try:
            new_exe.unlink(missing_ok=True)
        except Exception:
            pass
        return False, "Downloaded file is invalid or not a valid EXE."

    bat_path = Path(tempfile.gettempdir()) / "meta_ai_apply_update.bat"
    bat_content = (
        "@echo off\r\n"
        "set _MEIPASS=\r\n"
        "set _MEIPASS2=\r\n"
        "set _PYI_APPLICATION_HOME_DIR=\r\n"
        "set _PYI_PARENT_PROCESS_LEVEL=\r\n"
        "set _PYI_ARCHIVE_FILE=\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f':retry\r\nmove /y "{new_exe}" "{current_exe}" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        "  timeout /t 1 /nobreak >nul\r\n"
        "  goto retry\r\n"
        ")\r\n"
        f'start "" "{current_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    bat_path.write_text(bat_content, encoding="utf-8")

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("_MEI") and not k.startswith("_PYI_")
    }
    if "PATH" in clean_env:
        clean_env["PATH"] = os.pathsep.join(
            p for p in clean_env["PATH"].split(os.pathsep) if "_MEI" not in p
        )

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        env=clean_env,
        creationflags=creationflags,
        close_fds=True,
    )
    return True, "Restarting with new update..."
