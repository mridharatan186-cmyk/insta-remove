"""Credential parsing and formatting helpers for Meta AI Tool."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time


def parse_credentials(raw: str) -> tuple[str, str, str]:
    """Parse a pasted credential string into (identifier, password, two_fa).

    Supports delimiters like '|', tab, ':', ';', ',', newlines, or
    whitespace-separated tokens (e.g. '01712345678 mypass ABCD1234').
    """
    text = raw.strip()
    if not text:
        return "", "", ""

    parts: list[str] = []
    for sep in ("|", "\t", ";", ","):
        if sep in text:
            parts = [p.strip() for p in text.split(sep)]
            break

    if not parts and ":" in text:
        parts = [p.strip() for p in text.split(":")]

    if not parts and "\n" in text:
        parts = [line.strip() for line in text.splitlines() if line.strip()]

    if not parts:
        tokens = re.split(r"\s+", text)
        # Only treat space-separated text as multi-field when it has 2-3 parts
        # and isn't just a spaced phone number (e.g. '+880 1712 345678').
        if len(tokens) in (2, 3) and not all(
            re.fullmatch(r"[+\d()\-\s]+", tok) for tok in tokens
        ):
            parts = tokens
        else:
            parts = [text]

    identifier = parts[0] if len(parts) >= 1 else ""
    password = parts[1] if len(parts) >= 2 else ""
    two_fa = "".join(parts[2].split()) if len(parts) >= 3 else ""
    return identifier, password, two_fa


def parse_bulk_credentials(raw: str) -> list[tuple[str, str, str]]:
    """Parse multi-line credential text into a list of (identifier, password, two_fa)."""
    accounts: list[tuple[str, str, str]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parsed = parse_credentials(line)
        if any(parsed):
            accounts.append(parsed)
    return accounts


def format_credentials_text(accounts: list[tuple[str, str, str]]) -> str:
    """Format parsed accounts into clean 'identifier | password | two_fa' lines."""
    lines: list[str] = []
    for identifier, password, two_fa in accounts:
        parts = [identifier]
        if password or two_fa:
            parts.append(password)
        if two_fa:
            parts.append(two_fa)
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def generate_totp_code(secret_or_code: str, for_time: int | None = None) -> str:
    """Return a 6-digit TOTP code from a Base32 secret key (or pass through a 6-digit code)."""
    cleaned = "".join(secret_or_code.split()).upper()
    if not cleaned:
        raise ValueError("2FA secret or code cannot be empty.")
    if re.fullmatch(r"\d{6,8}", cleaned):
        return cleaned

    padding = (-len(cleaned)) % 8
    padded = cleaned + ("=" * padding)
    try:
        key = base64.b32decode(padded, casefold=True)
    except Exception as exc:
        raise ValueError(f"Invalid 2FA Base32 secret key: {exc}") from exc

    counter = int((time.time() if for_time is None else for_time) // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code_int:06d}"
