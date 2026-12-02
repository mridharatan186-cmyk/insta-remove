"""Toggleable local proxy bridge, Free VPN region fetcher, and Cloudflare WARP helper."""

from __future__ import annotations

import base64
import json
import os
import random
import select
import shutil
import socket
import string
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_RECENT_IP_LOCK = threading.Lock()
_RECENT_IPS: list[str] = []
_WARP_OP_LOCK = threading.Lock()
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass(frozen=True)
class ProxyConfig:
    """Parsed upstream HTTP or SOCKS5 proxy credentials."""

    host: str
    port: int
    username: str = ""
    password: str = ""
    scheme: str = "http"

    @property
    def label(self) -> str:
        return f"{self.host}:{self.port}"

    def auth_header(self) -> Optional[str]:
        if not self.username and not self.password:
            return None
        token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"


def parse_proxy_string(raw: str) -> Optional[ProxyConfig]:
    """Parse 'host:port', 'host:port:user:pass', or 'http(s)/socks5://user:pass@host:port'."""
    text = raw.strip()
    if not text:
        return None

    # Support '{rand}' in rotating proxy usernames so every browser gets a fresh sticky session IP.
    if "{rand}" in text:
        rand_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
        text = text.replace("{rand}", rand_id)

    if "://" in text or "@" in text:
        if "://" not in text:
            text = f"http://{text}"
        parsed = urllib.parse.urlparse(text)
        if parsed.hostname and parsed.port:
            scheme = "socks5" if parsed.scheme.lower().startswith("socks") else "http"
            return ProxyConfig(
                host=parsed.hostname,
                port=int(parsed.port),
                username=urllib.parse.unquote(parsed.username or ""),
                password=urllib.parse.unquote(parsed.password or ""),
                scheme=scheme,
            )

    parts = [p.strip() for p in text.split(":")]
    if len(parts) == 2 and parts[1].isdigit():
        return ProxyConfig(host=parts[0], port=int(parts[1]))
    if len(parts) >= 4 and parts[1].isdigit():
        return ProxyConfig(
            host=parts[0],
            port=int(parts[1]),
            username=parts[2],
            password=":".join(parts[3:]),
        )
    return None


def parse_proxy_pool(raw: str, exclude_labels: Optional[set[str]] = None) -> Optional[ProxyConfig]:
    """Pick a random proxy from one or multiple proxies separated by ',', ';', or newline."""
    tokens = [t.strip() for t in raw.replace(";", "\n").replace(",", "\n").splitlines() if t.strip()]
    if not tokens:
        return None
    excluded = exclude_labels or set()
    configs = [cfg for tok in tokens if (cfg := parse_proxy_string(tok)) is not None]
    if not configs:
        return None
    fresh = [c for c in configs if c.label not in excluded]
    return random.choice(fresh or configs)


def _record_used_ip(label: str) -> None:
    with _RECENT_IP_LOCK:
        _RECENT_IPS.append(label)
        if len(_RECENT_IPS) > 40:
            del _RECENT_IPS[:-40]


def _get_recent_ips() -> set[str]:
    with _RECENT_IP_LOCK:
        return set(_RECENT_IPS)


def fetch_free_vpn_proxy(
    region: str = "Auto",
    exclude_labels: Optional[set[str]] = None,
) -> Optional[ProxyConfig]:
    """Fetch and verify a fresh random working proxy (never reusing recent IPs)."""
    country_map = {
        "Auto": "all",
        "US": "US",
        "UK": "GB",
        "DE": "DE",
        "SG": "SG",
        "IN": "IN",
        "CA": "CA",
        "NL": "NL",
        "JP": "JP",
    }
    cc = country_map.get(region.strip(), "all")
    urls = [
        f"https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=4000&country={cc}&ssl=yes&anonymity=all",
        "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=4000&country=all&ssl=yes",
        "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    ]
    candidates: list[ProxyConfig] = []
    excluded = set(exclude_labels or set()) | _get_recent_ips()
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MetaAITool/1.0"})
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                lines = resp.read().decode("utf-8", errors="replace").splitlines()
            for line in lines[:120]:
                cfg = parse_proxy_string(line)
                if cfg is not None and cfg.label not in excluded:
                    candidates.append(cfg)
            if len(candidates) >= 25:
                break
        except Exception:
            continue

    random.shuffle(candidates)
    batch = candidates[:30]
    if not batch:
        return None

    def _probe(cfg: ProxyConfig) -> Optional[ProxyConfig]:
        try:
            with socket.create_connection((cfg.host, cfg.port), timeout=1.5):
                return cfg
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=min(15, len(batch))) as pool:
        futures = [pool.submit(_probe, cfg) for cfg in batch]
        for fut in as_completed(futures):
            hit = fut.result()
            if hit is not None:
                _record_used_ip(hit.label)
                return hit
    return None


def find_warp_cli() -> Optional[str]:
    """Locate Cloudflare WARP CLI executable on Windows if installed."""
    found = shutil.which("warp-cli")
    if found:
        return found
    prog = os.getenv("PROGRAMFILES", r"C:\Program Files")
    candidate = Path(prog) / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe"
    if candidate.is_file():
        return str(candidate)
    return None


def _run_warp_cli(*args: str, timeout_s: float = 8.0) -> tuple[bool, str]:
    """Execute a warp-cli command without flashing a console window."""
    cli = find_warp_cli()
    if not cli:
        return False, "warp-cli.exe not found"
    try:
        res = subprocess.run(
            [cli, "--no-ansi", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=_NO_WINDOW,
        )
        out = (res.stdout or res.stderr or "").strip()
        return res.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def get_warp_status() -> tuple[str, str]:
    """Return (status, detail) for the local Cloudflare WARP / Cloudflare One client."""
    if not find_warp_cli():
        return "Not Installed", "Cloudflare WARP CLI not found"
    ok, out = _run_warp_cli("--json", "status", timeout_s=5.0)
    if ok and out:
        try:
            data = json.loads(out)
            status = str(data.get("status") or "Unknown")
            return status, out
        except Exception:
            pass
    ok, out = _run_warp_cli("status", timeout_s=5.0)
    if not ok:
        return "Error", out or "Failed to query WARP status"
    low = out.lower()
    if "connected" in low and "disconnected" not in low:
        return "Connected", out
    if "connecting" in low:
        return "Connecting", out
    if "disconnected" in low:
        return "Disconnected", out
    return out.splitlines()[0] if out else "Unknown", out


def warp_connect(timeout_s: float = 12.0) -> tuple[bool, str]:
    """Connect the local Cloudflare WARP client and wait until Connected."""
    with _WARP_OP_LOCK:
        ok, out = _run_warp_cli("connect", timeout_s=8.0)
        if not ok:
            return False, out or "warp-cli connect failed"
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            status, detail = get_warp_status()
            if status.lower() == "connected":
                return True, "Connected"
            time.sleep(0.4)
        status, _ = get_warp_status()
        return status.lower() == "connected", f"WARP status: {status}"


def warp_disconnect(timeout_s: float = 8.0) -> tuple[bool, str]:
    """Disconnect the local Cloudflare WARP client and wait until Disconnected."""
    with _WARP_OP_LOCK:
        ok, out = _run_warp_cli("disconnect", timeout_s=8.0)
        if not ok:
            return False, out or "warp-cli disconnect failed"
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            status, _ = get_warp_status()
            if status.lower() == "disconnected":
                return True, "Disconnected"
            time.sleep(0.35)
        status, _ = get_warp_status()
        return status.lower() == "disconnected", f"WARP status: {status}"


def warp_reconnect(pause_s: float = 0.8, timeout_s: float = 15.0) -> tuple[bool, str]:
    """Disconnect and reconnect Cloudflare WARP to rotate the public IP."""
    with _WARP_OP_LOCK:
        ok, out = _run_warp_cli("disconnect", timeout_s=8.0)
        if not ok:
            return False, out or "warp-cli disconnect failed"
        disc_deadline = time.monotonic() + 5.0
        while time.monotonic() < disc_deadline:
            status, _ = get_warp_status()
            if status.lower() == "disconnected":
                break
            time.sleep(0.3)
        if pause_s > 0:
            time.sleep(pause_s)
        ok, out = _run_warp_cli("connect", timeout_s=8.0)
        if not ok:
            return False, out or "warp-cli connect failed"
        conn_deadline = time.monotonic() + timeout_s
        while time.monotonic() < conn_deadline:
            status, _ = get_warp_status()
            if status.lower() == "connected":
                return True, "Connected"
            time.sleep(0.4)
        status, _ = get_warp_status()
        return status.lower() == "connected", f"WARP status: {status}"


def resolve_warp_browser_proxy(exclude_labels: Optional[set[str]] = None) -> Optional[ProxyConfig]:
    """Return a per-browser WARP/proxy endpoint if local SOCKS5 mode is active.

    Checks Cloudflare WARP's local SOCKS5 proxy port (127.0.0.1:40000);
    if the system WARP CLI is installed in tunnel mode, returns None so Playwright
    uses the system WARP tunnel directly instead of falling back to free proxies.
    """
    excluded = exclude_labels or set()
    for port in (40000, 1080):
        label = f"127.0.0.1:{port}"
        if label in excluded:
            continue
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.6):
                return ProxyConfig(host="127.0.0.1", port=port, scheme="socks5")
        except Exception:
            continue
    if find_warp_cli():
        return None
    return fetch_free_vpn_proxy("Auto", exclude_labels=excluded)


class ToggleableProxyBridge:
    """Local HTTP/CONNECT proxy that dynamically switches between upstream proxy and direct."""

    def __init__(self, upstream: Optional[ProxyConfig] = None) -> None:
        self.upstream: Optional[ProxyConfig] = upstream
        self.proxy_enabled: bool = False
        self._server: Optional[socket.socket] = None
        self._stop_event = threading.Event()
        self.port: int = 0

    def start(self) -> int:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(64)
        srv.settimeout(0.5)
        self._server = srv
        self.port = int(srv.getsockname()[1])
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port

    def stop(self) -> None:
        self._stop_event.set()
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server = None

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._stop_event.is_set():
            try:
                client, _ = self._server.accept()
            except socket.timeout:
                continue
            except Exception:
                break
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()

    def _handle_client(self, client: socket.socket) -> None:
        remote: Optional[socket.socket] = None
        try:
            client.settimeout(15.0)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 32768:
                chunk = client.recv(4096)
                if not chunk:
                    return
                buf += chunk

            header_end = buf.find(b"\r\n\r\n")
            if header_end == -1:
                return
            head_bytes = buf[:header_end]
            rest = buf[header_end + 4 :]
            lines = head_bytes.decode("latin-1", errors="replace").split("\r\n")
            if not lines:
                return
            parts = lines[0].split(" ", 2)
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]

            use_upstream = self.proxy_enabled and self.upstream is not None
            if use_upstream:
                assert self.upstream is not None
                if self.upstream.scheme == "socks5":
                    remote = self._connect_via_socks5(self.upstream, method, target, lines, parts, rest, client)
                    if remote is None:
                        return
                else:
                    remote = socket.create_connection((self.upstream.host, self.upstream.port), timeout=12.0)
                    auth = self.upstream.auth_header()
                    out_lines = [lines[0]]
                    for ln in lines[1:]:
                        if not ln.lower().startswith("proxy-authorization:"):
                            out_lines.append(ln)
                    if auth:
                        out_lines.append(f"Proxy-Authorization: {auth}")
                    out_head = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1")
                    remote.sendall(out_head + rest)
            else:
                if method == "CONNECT":
                    host, _, port_str = target.partition(":")
                    port = int(port_str) if port_str.isdigit() else 443
                    remote = socket.create_connection((host, port), timeout=12.0)
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                else:
                    parsed = urllib.parse.urlparse(target)
                    host = parsed.hostname or ""
                    port = parsed.port or 80
                    if not host:
                        return
                    remote = socket.create_connection((host, port), timeout=12.0)
                    path = parsed.path or "/"
                    if parsed.query:
                        path += f"?{parsed.query}"
                    first_line = f"{method} {path} {parts[2] if len(parts) > 2 else 'HTTP/1.1'}"
                    out_lines = [first_line]
                    for ln in lines[1:]:
                        if not ln.lower().startswith("proxy-connection:") and not ln.lower().startswith("proxy-authorization:"):
                            out_lines.append(ln)
                    remote.sendall(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1") + rest)

            self._tunnel(client, remote)
        except Exception:
            pass
        finally:
            for sock in (client, remote):
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass

    def _tunnel(self, a: socket.socket, b: socket.socket) -> None:
        a.settimeout(None)
        b.settimeout(None)
        sockets = [a, b]
        while not self._stop_event.is_set():
            r, _, _ = select.select(sockets, [], [], 1.0)
            if not r:
                continue
            for s in r:
                data = s.recv(16384)
                if not data:
                    return
                other = b if s is a else a
                other.sendall(data)


def check_proxy_live(
    raw_proxy: str,
    network_mode: str = "proxy",
    vpn_region: str = "Auto",
    timeout_s: float = 8.0,
) -> tuple[bool, str]:
    """Verify proxy/VPN/WARP connectivity and return the resolved public IP."""
    mode = network_mode.strip().lower()
    if mode == "off":
        return False, "Select Network = Proxy, Free VPN, or WARP first."

    if mode in {"proxy", "proxy+warp"}:
        upstream = parse_proxy_string(raw_proxy)
        if upstream is None:
            return False, "Invalid proxy format. Use host:port or host:port:user:pass."
        if mode == "proxy+warp" and find_warp_cli():
            w_status, _ = get_warp_status()
            if w_status.lower() != "connected":
                return False, f"WARP is {w_status}. Connect WARP first (or it will auto-connect on Run)."
    elif mode in {"free vpn", "vpn"}:
        upstream = fetch_free_vpn_proxy(vpn_region)
        if upstream is None:
            return False, f"No working Free VPN proxy found for {vpn_region}."
    elif mode == "warp":
        upstream = resolve_warp_browser_proxy()
        if upstream is None:
            if find_warp_cli():
                status, _ = get_warp_status()
                if status.lower() != "connected":
                    return False, f"WARP is {status}. Click 'Connect WARP' first."
                try:
                    req = urllib.request.Request(
                        "https://api.ipify.org?format=json",
                        headers={"User-Agent": "MetaAITool/1.0"},
                    )
                    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    ip = data.get("ip", "unknown")
                    return True, f"WARP Connected! IP: {ip}"
                except Exception as exc:
                    return False, f"WARP IP check failed: {exc}"
            return False, "No local WARP or fallback proxy available."
    else:
        return False, f"Unsupported network mode: {network_mode}"

    bridge = ToggleableProxyBridge(upstream)
    port = bridge.start()
    bridge.proxy_enabled = True
    try:
        handler = urllib.request.ProxyHandler(
            {"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}
        )
        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request(
            "https://api.ipify.org?format=json",
            headers={"User-Agent": "MetaAITool/1.0"},
        )
        with opener.open(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        ip = data.get("ip", "unknown")
        return True, f"Connected! IP: {ip} ({upstream.label})"
    except Exception as exc:
        return False, f"Proxy check failed ({upstream.label}): {exc}"
    finally:
        bridge.stop()

    def _connect_via_socks5(
        self,
        upstream: ProxyConfig,
        method: str,
        target: str,
        lines: list[str],
        parts: list[str],
        rest: bytes,
        client: socket.socket,
    ) -> Optional[socket.socket]:
        """Establish a SOCKS5 tunnel to target host/port."""
        if method == "CONNECT":
            host, _, port_str = target.partition(":")
            port = int(port_str) if port_str.isdigit() else 443
        else:
            parsed = urllib.parse.urlparse(target)
            host = parsed.hostname or ""
            port = parsed.port or 80
        if not host:
            return None

        sock = socket.create_connection((upstream.host, upstream.port), timeout=12.0)
        sock.sendall(b"\x05\x01\x00")
        greeting = sock.recv(2)
        if len(greeting) < 2 or greeting[0] != 5 or greeting[1] != 0:
            sock.close()
            return None

        host_bytes = host.encode("utf-8")
        req = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + port.to_bytes(2, "big")
        sock.sendall(req)
        resp = sock.recv(10)
        if len(resp) < 4 or resp[1] != 0:
            sock.close()
            return None

        if method == "CONNECT":
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        else:
            parsed = urllib.parse.urlparse(target)
            path = parsed.path or "/"
            if parsed.query:
                path += f"?{parsed.query}"
            first_line = f"{method} {path} {parts[2] if len(parts) > 2 else 'HTTP/1.1'}"
            out_lines = [first_line]
            for ln in lines[1:]:
                if not ln.lower().startswith("proxy-connection:") and not ln.lower().startswith("proxy-authorization:"):
                    out_lines.append(ln)
            sock.sendall(("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1") + rest)
        return sock
