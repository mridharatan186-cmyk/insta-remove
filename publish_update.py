"""Admin script to publish a new MetaAITool.exe update to all member PCs (password-protected)."""

from __future__ import annotations

import getpass
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from meta_ai_tool import __version__
from meta_ai_tool.updater import publish_update_metadata

ADMIN_UPDATE_PASS = "2026"
DEFAULT_DOWNLOAD_URL = (
    "https://github.com/mridharatan186-cmyk/insta-remove/raw/main/member/MetaAITool.exe"
)


def _bump_patch(version: str) -> str:
    parts = [int(p) for p in version.strip().split(".")]
    while len(parts) < 3:
        parts.append(0)
    parts[-1] += 1
    return ".".join(str(p) for p in parts)


def _write_new_version(new_version: str) -> None:
    init_file = ROOT / "src" / "meta_ai_tool" / "__init__.py"
    text = init_file.read_text(encoding="utf-8")
    updated = re.sub(
        r'__version__\s*=\s*"[^"]+"',
        f'__version__ = "{new_version}"',
        text,
    )
    init_file.write_text(updated, encoding="utf-8")

    pyproject = ROOT / "pyproject.toml"
    ptext = pyproject.read_text(encoding="utf-8")
    pupdated = re.sub(
        r'version\s*=\s*"[^"]+"',
        f'version = "{new_version}"',
        ptext,
        count=1,
    )
    pyproject.write_text(pupdated, encoding="utf-8")


def main() -> None:
    print(f"Current version: v{__version__}")
    pwd = getpass.getpass("Enter Admin Update Password: ").strip()
    if pwd != ADMIN_UPDATE_PASS:
        print("[ERROR] Wrong password! Update cancelled.")
        sys.exit(1)

    suggested = _bump_patch(__version__)
    new_ver = input(f"New version [{suggested}]: ").strip() or suggested
    notes = input("Update notes [Bug fixes and improvements]: ").strip() or "Bug fixes and improvements"
    download_url = (
        input(f"Direct download URL [{DEFAULT_DOWNLOAD_URL}]: ").strip() or DEFAULT_DOWNLOAD_URL
    )

    _write_new_version(new_ver)
    print(f"Updated version to v{new_ver}. Building member/MetaAITool.exe...")

    build_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "MetaAITool",
        "--icon",
        str(ROOT / "src" / "meta_ai_tool" / "assets" / "app_icon.ico"),
        "--add-data",
        f"{ROOT / 'src' / 'meta_ai_tool' / 'assets'};meta_ai_tool/assets",
        "--distpath",
        str(ROOT / "member"),
        "--workpath",
        str(ROOT / ".build_tmp"),
        "--specpath",
        str(ROOT / ".build_tmp"),
        "--paths",
        str(ROOT / "src"),
        "--collect-all",
        "playwright",
        "--collect-submodules",
        "meta_ai_tool",
        "--hidden-import",
        "typer",
        "--hidden-import",
        "rich",
        "--hidden-import",
        "tkinter",
        str(ROOT / "src" / "meta_ai_tool" / "gui.py"),
    ]
    res = subprocess.run(build_cmd, check=False)
    if res.returncode != 0:
        print("[ERROR] PyInstaller build failed.")
        sys.exit(res.returncode)

    ok, msg = publish_update_metadata(new_ver, download_url, notes)
    if ok:
        print(f"[SUCCESS] {msg}")
        if download_url == DEFAULT_DOWNLOAD_URL:
            print("Pushing updated code & MetaAITool.exe to GitHub...")
            subprocess.run(["git", "add", "."], cwd=str(ROOT), check=False)
            subprocess.run(
                ["git", "commit", "-m", f"Release v{new_ver}: {notes}"],
                cwd=str(ROOT),
                check=False,
            )
            subprocess.run(["git", "push", "origin", "main"], cwd=str(ROOT), check=False)
    else:
        print(f"[ERROR] Failed to publish to Firebase: {msg}")
        sys.exit(1)


if __name__ == "__main__":
    main()
