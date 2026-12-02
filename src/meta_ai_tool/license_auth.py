"""Dual-Firebase HWID license verification and login UI for Meta AI Tool."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import platform
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from meta_ai_tool.config import AppConfig

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

_K = 0x5A
_B_SIGN = "Gw4FHBgFFQ4KBWhqaGwFe2MCeRFtNwsFCR8ZDwgfBQkTHRQFDGg="
_B_APID = "PDh3KD8pPzQ+dzUuKg=="
_B_AKEY = "GxMgOwkjGAkIDQ8VMTIMaSgudx03AhdtFDdpDjE9MjRiCzg9ayMb"
_B_RPID = "PDh3KD8pPzQ+dyguNA=="
_B_RKEY = "GxMgOwkjGGosMQkYbj4FPAUvAi87NRkQOG8zNgsdDg88YzApKGIp"


def _dec(blob: str) -> str:
    raw = base64.b64decode(blob)
    return bytes(b ^ _K for b in raw).decode("utf-8")


SIGN_SECRET = _dec(_B_SIGN)

FIREBASE_PANELS: tuple[dict[str, str], ...] = (
    {
        "name": "asik",
        "project_id": _dec(_B_APID),
        "api_key": _dec(_B_AKEY),
    },
    {
        "name": "rtn",
        "project_id": _dec(_B_RPID),
        "api_key": _dec(_B_RKEY),
    },
)


def get_machine_hwid() -> str:
    """Compute a deterministic HWID in 'AGY-XXXX-XXXX-XXXX-XXXX' format."""
    parts: list[str] = []
    if winreg is not None:
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            parts.append(str(guid).strip().lower())
        except Exception:
            pass
    try:
        parts.append(platform.node().strip().lower())
        parts.append(str(uuid.getnode()))
    except Exception:
        pass
    raw = "##".join(parts) or "unknown-machine"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()
    return "AGY-" + "-".join(digest[i : i + 4] for i in range(0, 16, 4))


def sign_license(license_key: str, bound_hwid: str, expires_at: str, created_at: str) -> str:
    """Compute the exact HMAC-SHA256 signature used by control auth panels."""
    bound_token = bound_hwid.strip().upper() if bound_hwid.strip() else "AUTO"
    msg = f"{license_key}|{bound_token}|{expires_at}|{created_at}"
    return hmac.new(SIGN_SECRET.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def _parse_fs_fields(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if "stringValue" in v:
            out[k] = v["stringValue"]
        elif "booleanValue" in v:
            out[k] = bool(v["booleanValue"])
        elif "integerValue" in v:
            out[k] = int(v["integerValue"])
        elif "doubleValue" in v:
            out[k] = float(v["doubleValue"])
    return out


def _fs_request(
    project_id: str,
    api_key: str,
    doc_id: str,
    method: str = "GET",
    body: Optional[dict[str, Any]] = None,
    query: str = "",
) -> dict[str, Any]:
    base = (
        f"https://firestore.googleapis.com/v1/projects/{project_id}"
        f"/databases/(default)/documents/licenses/{urllib.parse.quote(doc_id, safe='')}"
    )
    sep = "&" if "?" in query else "?"
    q_part = f"?{query}" if query else ""
    url = f"{base}{q_part}{sep if q_part else '?'}key={urllib.parse.quote(api_key)}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=12.0) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {}


def _bind_hwid_if_auto(
    panel: dict[str, str],
    license_key: str,
    doc: dict[str, Any],
    machine_hwid: str,
) -> None:
    """Bind HWID on first login when license has empty/AUTO bound_hwid."""
    expires_at = str(doc.get("expires_at", ""))
    created_at = str(doc.get("created_at", ""))
    new_sig = sign_license(license_key, machine_hwid, expires_at, created_at)
    query = "updateMask.fieldPaths=bound_hwid&updateMask.fieldPaths=auth_sig"
    payload = {
        "fields": {
            "bound_hwid": {"stringValue": machine_hwid},
            "auth_sig": {"stringValue": new_sig},
        }
    }
    try:
        _fs_request(
            panel["project_id"],
            panel["api_key"],
            license_key,
            method="PATCH",
            body=payload,
            query=query,
        )
    except Exception:
        pass


def verify_license_key(
    license_key: str,
    machine_hwid: Optional[str] = None,
    panels: tuple[dict[str, str], ...] = FIREBASE_PANELS,
) -> tuple[bool, str]:
    """Verify a license key against both 'asik' and 'rtn' Firebase projects."""
    clean_key = license_key.strip()
    if not clean_key:
        return False, "Please enter a License Key."

    hwid = (machine_hwid or get_machine_hwid()).strip().upper()
    last_network_err = ""

    for panel in panels:
        try:
            raw_doc = _fs_request(panel["project_id"], panel["api_key"], clean_key, method="GET")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            last_network_err = f"Server error ({exc.code})"
            continue
        except Exception as exc:
            last_network_err = str(exc)
            continue

        fields = _parse_fs_fields(raw_doc.get("fields", {}))
        if not fields:
            continue

        status = str(fields.get("status", "active")).strip().lower()
        if status != "active":
            return False, f"License is {status}."

        expires_at = str(fields.get("expires_at", "")).strip()
        if expires_at:
            try:
                exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= datetime.now(timezone.utc):
                    return False, "License has expired."
            except ValueError:
                pass

        bound_hwid = str(fields.get("bound_hwid", "")).strip().upper()
        created_at = str(fields.get("created_at", "")).strip()
        auth_sig = str(fields.get("auth_sig", "")).strip()

        if auth_sig and created_at:
            expected_sig = sign_license(clean_key, bound_hwid, expires_at, created_at)
            if not hmac.compare_digest(auth_sig.lower(), expected_sig.lower()):
                return False, "Invalid license signature."

        if bound_hwid and bound_hwid != "AUTO" and bound_hwid != hwid:
            return False, f"HWID mismatch (locked to {bound_hwid})."

        if not bound_hwid or bound_hwid == "AUTO":
            _bind_hwid_if_auto(panel, clean_key, fields, hwid)

        client_name = str(fields.get("client_name", "")).strip()
        label = f" ({client_name})" if client_name else ""
        return True, f"Verified via {panel['name']}{label}"

    if last_network_err:
        return False, f"Connection error: {last_network_err}"
    return False, "License key not found."


def _license_cache_path() -> Path:
    return AppConfig.from_env().base_dir / "profile_data" / "license.key"


def load_cached_license() -> str:
    path = _license_cache_path()
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return ""


def save_cached_license(license_key: str) -> None:
    path = _license_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(license_key.strip(), encoding="utf-8")


def run_license_login() -> bool:
    """Show the HWID License Login window. Returns True only on successful verification."""
    hwid = get_machine_hwid()
    verified = False

    root = tk.Tk()
    root.title("Meta AI Tool - License Login")
    root.geometry("460x300")
    root.resizable(False, False)
    root.configure(bg="#0F172A")
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    ico = base / "meta_ai_tool" / "assets" / "app_icon.ico"
    if not ico.is_file():
        ico = Path(__file__).resolve().parent / "assets" / "app_icon.ico"
    if ico.is_file():
        try:
            root.iconbitmap(str(ico))
        except Exception:
            pass

    card = tk.Frame(root, bg="#1E293B", padx=20, pady=18)
    card.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

    tk.Label(
        card,
        text="License Verification",
        font=("Segoe UI", 14, "bold"),
        fg="#F8FAFC",
        bg="#1E293B",
        anchor="w",
    ).pack(fill=tk.X, pady=(0, 10))

    tk.Label(
        card,
        text="Your Machine HWID:",
        font=("Segoe UI", 8, "bold"),
        fg="#94A3B8",
        bg="#1E293B",
        anchor="w",
    ).pack(fill=tk.X)

    hwid_row = tk.Frame(card, bg="#1E293B")
    hwid_row.pack(fill=tk.X, pady=(2, 10))

    hwid_var = tk.StringVar(value=hwid)
    tk.Entry(
        hwid_row,
        textvariable=hwid_var,
        state="readonly",
        readonlybackground="#0B1120",
        fg="#38BDF8",
        font=("Consolas", 10, "bold"),
        relief=tk.FLAT,
    ).pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=5, padx=(0, 8))

    def copy_hwid() -> None:
        root.clipboard_clear()
        root.clipboard_append(hwid)
        root.update()
        status_var.set("HWID copied to clipboard.")
        status_label.configure(fg="#38BDF8")

    tk.Button(
        hwid_row,
        text="Copy HWID",
        command=copy_hwid,
        font=("Segoe UI", 9, "bold"),
        bg="#334155",
        fg="#F8FAFC",
        activebackground="#475569",
        activeforeground="#F8FAFC",
        relief=tk.FLAT,
        padx=10,
        pady=4,
        cursor="hand2",
    ).pack(side=tk.RIGHT)

    tk.Label(
        card,
        text="License Key:",
        font=("Segoe UI", 8, "bold"),
        fg="#94A3B8",
        bg="#1E293B",
        anchor="w",
    ).pack(fill=tk.X)

    key_var = tk.StringVar(value=load_cached_license())
    key_entry = tk.Entry(
        card,
        textvariable=key_var,
        font=("Consolas", 10),
        bg="#0B1120",
        fg="#F8FAFC",
        insertbackground="#F8FAFC",
        relief=tk.FLAT,
    )
    key_entry.pack(fill=tk.X, ipady=6, pady=(2, 10))

    status_var = tk.StringVar(value="Enter your license key to continue.")
    status_label = tk.Label(
        card,
        textvariable=status_var,
        font=("Segoe UI", 9),
        fg="#CBD5E1",
        bg="#1E293B",
        anchor="w",
    )
    status_label.pack(fill=tk.X, pady=(0, 12))

    def do_login(_event: object = None) -> None:
        key = key_var.get().strip()
        login_btn.configure(state=tk.DISABLED, text="Verifying...")
        status_var.set("Checking license...")
        status_label.configure(fg="#FBBF24")

        def worker() -> None:
            ok, msg = verify_license_key(key, machine_hwid=hwid)

            def finish() -> None:
                nonlocal verified
                login_btn.configure(state=tk.NORMAL, text="Login")
                if ok:
                    save_cached_license(key)
                    verified = True
                    root.destroy()
                else:
                    status_var.set(msg)
                    status_label.configure(fg="#F87171")

            root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    login_btn = tk.Button(
        card,
        text="Login",
        command=do_login,
        font=("Segoe UI", 10, "bold"),
        bg="#2563EB",
        fg="#F8FAFC",
        activebackground="#1D4ED8",
        activeforeground="#F8FAFC",
        relief=tk.FLAT,
        pady=7,
        cursor="hand2",
    )
    login_btn.pack(fill=tk.X)
    key_entry.bind("<Return>", do_login)
    key_entry.focus_set()

    root.mainloop()
    return verified
