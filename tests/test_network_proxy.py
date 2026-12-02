"""Tests for proxy parsing and toggleable local proxy bridge."""

from __future__ import annotations

from meta_ai_tool.network_proxy import (
    ToggleableProxyBridge,
    check_proxy_live,
    parse_proxy_pool,
    parse_proxy_string,
)


def test_parse_proxy_string_variants() -> None:
    p1 = parse_proxy_string("1.2.3.4:8080")
    assert p1 is not None
    assert (p1.host, p1.port, p1.username, p1.password) == ("1.2.3.4", 8080, "", "")
    assert p1.auth_header() is None

    p2 = parse_proxy_string("1.2.3.4:8080:myuser:my:pass")
    assert p2 is not None
    assert (p2.host, p2.port, p2.username, p2.password) == ("1.2.3.4", 8080, "myuser", "my:pass")
    assert p2.auth_header() is not None and p2.auth_header().startswith("Basic ")

    p3 = parse_proxy_string("http://alice:secret@9.8.7.6:3128")
    assert p3 is not None
    assert (p3.host, p3.port, p3.username, p3.password) == ("9.8.7.6", 3128, "alice", "secret")


def test_toggleable_proxy_bridge_lifecycle() -> None:
    bridge = ToggleableProxyBridge(parse_proxy_string("127.0.0.1:9999"))
    port = bridge.start()
    try:
        assert port > 0
        assert bridge.proxy_enabled is False
        bridge.proxy_enabled = True
        assert bridge.proxy_enabled is True
        bridge.proxy_enabled = False
        assert bridge.proxy_enabled is False
    finally:
        bridge.stop()


def test_check_proxy_live_validation() -> None:
    ok, msg = check_proxy_live("", network_mode="Off")
    assert ok is False
    assert "select network" in msg.lower()

    ok2, msg2 = check_proxy_live("bad-proxy", network_mode="Proxy")
    assert ok2 is False
    assert "invalid proxy" in msg2.lower()


def test_parse_proxy_pool_and_rand_session() -> None:
    p1 = parse_proxy_string("1.1.1.1:8080:user-{rand}:pass")
    p2 = parse_proxy_string("1.1.1.1:8080:user-{rand}:pass")
    assert p1 is not None and p2 is not None
    assert p1.username != p2.username

    chosen = parse_proxy_pool("1.1.1.1:8000, 2.2.2.2:8000", exclude_labels={"1.1.1.1:8000"})
    assert chosen is not None
    assert chosen.label == "2.2.2.2:8000"
