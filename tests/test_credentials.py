"""Tests for credential parsing and formatting."""

from __future__ import annotations

from meta_ai_tool.credentials import (
    format_credentials_text,
    generate_totp_code,
    parse_bulk_credentials,
    parse_credentials,
)


def test_parse_pipe_separated() -> None:
    assert parse_credentials("01712345678|secretPass|ABCD EFGH IJKL") == (
        "01712345678",
        "secretPass",
        "ABCDEFGHIJKL",
    )


def test_parse_colon_and_tab_separated() -> None:
    assert parse_credentials("user@example.com:pass123:2FAKEY") == (
        "user@example.com",
        "pass123",
        "2FAKEY",
    )
    assert parse_credentials("01712345678\tpass123\t2FAKEY") == (
        "01712345678",
        "pass123",
        "2FAKEY",
    )


def test_parse_space_separated_and_spaced_phone() -> None:
    assert parse_credentials("01712345678 mypass123 2FAKEY") == (
        "01712345678",
        "mypass123",
        "2FAKEY",
    )
    assert parse_credentials("+880 1712 345678") == (
        "+880 1712 345678",
        "",
        "",
    )


def test_parse_and_format_bulk_credentials() -> None:
    raw = """
    01711111111|pass1|ABCD 1234
    01722222222:pass2:EFGH5678

    01733333333\tpass3
    """
    parsed = parse_bulk_credentials(raw)
    assert parsed == [
        ("01711111111", "pass1", "ABCD1234"),
        ("01722222222", "pass2", "EFGH5678"),
        ("01733333333", "pass3", ""),
    ]
    assert format_credentials_text(parsed) == (
        "01711111111 | pass1 | ABCD1234\n"
        "01722222222 | pass2 | EFGH5678\n"
        "01733333333 | pass3"
    )


def test_generate_totp_code_rfc6238_and_passthrough() -> None:
    # RFC 6238 SHA1 test vector: secret = b"12345678901234567890" (Base32: GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ)
    assert generate_totp_code("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", for_time=59) == "287082"
    assert generate_totp_code("654321") == "654321"


def test_extract_base32_secret_from_setup_text() -> None:
    from meta_ai_tool.session import extract_base32_secret

    sample = """
    2. Scan this barcode/QR code or copy the key
    24HI KOMQ TQCF H4LA
    Copy key
    3. Copy and enter 6-digit code
    """
    assert extract_base32_secret(sample) == "24HIKOMQTQCFH4LA"
