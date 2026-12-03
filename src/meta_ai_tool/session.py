"""Single-account persistent browser session manager for Meta AI."""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from meta_ai_tool.config import AppConfig
from meta_ai_tool.credentials import generate_totp_code
from meta_ai_tool.network_proxy import (
    ToggleableProxyBridge,
    fetch_free_vpn_proxy,
    find_warp_cli,
    parse_proxy_pool,
    resolve_warp_browser_proxy,
    warp_reconnect,
)

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Playwright


PROMPT_SELECTORS = (
    'textarea[placeholder*="Ask Meta AI" i]',
    'textarea[placeholder*="Message" i]',
    'div[role="textbox"][contenteditable="true"]',
    "textarea",
    '[contenteditable="true"]',
)

RESPONSE_SELECTORS = (
    '[data-testid*="assistant" i]',
    '[data-testid*="message" i]',
    'div[dir="auto"]',
    "article",
)


class SessionError(RuntimeError):
    """Raised when the Meta AI browser session encounters an unrecoverable error."""


def extract_base32_secret(text: str) -> str:
    """Find a grouped or continuous Base32 2FA secret key (16+ chars) in text."""
    # Match grouped 4-char blocks like '24HI KOMQ TQCF H4LA' or continuous 16-64 char Base32.
    grouped = re.search(r"\b([A-Z2-7]{4}(?:\s+[A-Z2-7]{4}){3,})\b", text)
    if grouped:
        return "".join(grouped.group(1).split())
    continuous = re.search(r"\b([A-Z2-7]{16,64})\b", text)
    if continuous:
        return continuous.group(1)
    return ""


def resolve_browser_executable(browser: str) -> str | None:
    """Return an executable path for 'brave' or 'chrome' on Windows if found."""
    kind = browser.strip().lower()
    if kind in {"", "chromium", "default"}:
        return None

    local_app = os.getenv("LOCALAPPDATA", "")
    prog_files = os.getenv("PROGRAMFILES", r"C:\Program Files")
    prog_files_x86 = os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")

    candidates_by_kind = {
        "brave": [
            Path(prog_files) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            Path(prog_files_x86) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        ],
        "chrome": [
            Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(prog_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ],
        "edge": [
            Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(prog_files_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ],
    }

    for path in candidates_by_kind.get(kind, ()):
        if path.is_file():
            return str(path)

    custom = Path(browser)
    if custom.is_file():
        return str(custom)
    return None


class MetaAISession:
    """Manages a single-account persistent Chromium session for Meta AI."""

    def __init__(self, config: AppConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._temp_profile_dir: tempfile.TemporaryDirectory[str] | None = None
        self._proxy_bridge: ToggleableProxyBridge | None = None
        self.last_error: str | None = None

    def __enter__(self) -> MetaAISession:
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise SessionError("Browser session is not started.")
        return self._page

    def start(self) -> None:
        """Launch Chromium with either a fresh temporary profile or the persistent profile."""
        self.config.ensure_directories()
        if self.config.fresh:
            self._temp_profile_dir = tempfile.TemporaryDirectory(prefix="meta_ai_fresh_")
            user_data_dir = self._temp_profile_dir.name
            self.logger.info("Starting fresh browser profile at %s", user_data_dir)
        else:
            user_data_dir = str(self.config.profile_dir)
            self.logger.info("Starting persistent browser profile at %s", user_data_dir)

        self._playwright = sync_playwright().start()
        launch_args = [
            "--disable-infobars",
        ]
        if self.config.win_rect:
            parts = [p.strip() for p in self.config.win_rect.split(",")]
            if len(parts) == 4:
                x, y, w, h = parts
                launch_args.append(f"--window-position={x},{y}")
                launch_args.append(f"--window-size={w},{h}")
        elif self.config.portrait:
            launch_args.append("--window-size=430,860")

        launch_kwargs: dict[str, object] = {
            "user_data_dir": user_data_dir,
            "headless": self.config.headless,
            "slow_mo": self.config.slow_mo_ms,
            "no_viewport": True,
            "args": launch_args,
            "ignore_default_args": ["--enable-automation", "--no-sandbox"],
        }

        net_mode = self.config.network_mode.strip().lower()
        if net_mode in {"proxy", "vpn", "warp", "proxy+warp"}:
            if net_mode in {"proxy", "proxy+warp"}:
                upstream = parse_proxy_pool(self.config.proxy)
            elif net_mode == "vpn":
                upstream = fetch_free_vpn_proxy(self.config.vpn_region)
            else:
                upstream = resolve_warp_browser_proxy()
            if upstream is not None:
                self._proxy_bridge = ToggleableProxyBridge(upstream)
                port = self._proxy_bridge.start()
                launch_kwargs["proxy"] = {"server": f"http://127.0.0.1:{port}"}
                self.logger.info("Local proxy bridge ready on 127.0.0.1:%d -> %s", port, upstream.label)
            elif net_mode == "warp" and find_warp_cli():
                self.logger.info("Using system Cloudflare WARP tunnel directly.")
            else:
                self.logger.warning("No working %s endpoint found; using direct connection.", net_mode)
        exec_path = resolve_browser_executable(self.config.browser)
        if exec_path:
            launch_kwargs["executable_path"] = exec_path
            self.logger.info("Using browser executable: %s", exec_path)
        elif self.config.browser.strip().lower() == "chrome":
            launch_kwargs["channel"] = "chrome"
            self.logger.info("Using Playwright Chrome channel.")
        elif self.config.browser.strip().lower() == "edge":
            launch_kwargs["channel"] = "msedge"
            self.logger.info("Using Playwright Edge channel.")

        self._context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
        self._page = (
            self._context.pages[0]
            if self._context.pages
            else self._context.new_page()
        )
        self._page.set_default_timeout(self.config.timeout_ms)

    def close(self) -> None:
        """Close the browser context and Playwright cleanly."""
        if self._context is not None:
            try:
                self._context.close()
            except Exception as exc:
                self.logger.debug("Ignoring error while closing context: %s", exc)
            self._context = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception as exc:
                self.logger.debug("Ignoring error while stopping Playwright: %s", exc)
            self._playwright = None
        self._page = None
        if self._proxy_bridge is not None:
            self._proxy_bridge.stop()
            self._proxy_bridge = None
        if self._temp_profile_dir is not None:
            try:
                self._temp_profile_dir.cleanup()
            except Exception as exc:
                self.logger.debug("Ignoring error cleaning temp profile: %s", exc)
            self._temp_profile_dir = None

    def navigate(self) -> None:
        """Navigate to the configured Meta AI URL, recovering if proxy or WARP network flickers."""
        self.logger.info("Navigating to %s", self.config.meta_ai_url)
        proxy_err_tokens = (
            "ERR_INVALID_AUTH_CREDENTIALS",
            "ERR_PROXY_CONNECTION_FAILED",
            "ERR_TUNNEL_CONNECTION_FAILED",
            "ERR_SOCKS_CONNECTION_FAILED",
            "ERR_CONNECTION_RESET",
            "ERR_TIMED_OUT",
        )
        net_flicker_tokens = (
            "ERR_NETWORK_CHANGED",
            "ERR_NAME_NOT_RESOLVED",
            "ERR_INTERNET_DISCONNECTED",
            "ERR_CONNECTION_ABORTED",
            "ERR_ADDRESS_UNREACHABLE",
        )
        for attempt in range(3):
            try:
                self.page.goto(self.config.meta_ai_url, wait_until="domcontentloaded")
                return
            except Exception as exc:
                err = str(exc)
                if (
                    self._proxy_bridge is not None
                    and self._proxy_bridge.proxy_enabled
                    and any(tok in err for tok in proxy_err_tokens)
                ):
                    self.logger.warning(
                        "Proxy failed during navigation (%s); disabling proxy bridge and retrying.",
                        err.splitlines()[0],
                    )
                    self._proxy_bridge.proxy_enabled = False
                    self.page.goto(self.config.meta_ai_url, wait_until="domcontentloaded")
                    self._show_browser_toast("Proxy Error (407/Dead) - Direct", "#DC2626")
                    return
                if attempt < 2 and any(tok in err for tok in net_flicker_tokens):
                    self.logger.warning(
                        "Network changed during WARP/VPN navigation (%s); retrying in 1.5s...",
                        err.splitlines()[0],
                    )
                    self.page.wait_for_timeout(1_500)
                    continue
                raise

    def accept_cookies_if_shown(self, page: Page | None = None, timeout_ms: int = 400) -> bool:
        """If Meta's cookie consent page is shown, scroll down and click 'Allow all cookies'."""
        target = page or self.page
        consent_markers = (
            target.get_by_text("Allow the use of cookies from Meta", exact=False).first,
            target.get_by_role("button", name="Allow all cookies").last,
            target.locator('button:has-text("Allow all cookies"), [role="button"]:has-text("Allow all cookies")').last,
        )
        if self._wait_first_visible(consent_markers, timeout_ms) is None:
            return False

        try:
            target.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        except Exception:
            pass

        allow_btns = (
            target.get_by_role("button", name="Allow all cookies").last,
            target.get_by_text("Allow all cookies", exact=True).last,
            target.locator('button:has-text("Allow all cookies"), [role="button"]:has-text("Allow all cookies")').last,
        )
        btn = self._wait_first_visible(allow_btns, 5_000)
        if btn is None:
            return False
        try:
            btn.scroll_into_view_if_needed()
        except Exception:
            pass
        btn.click()
        self.logger.info("Accepted cookies ('Allow all cookies').")
        try:
            target.wait_for_load_state("domcontentloaded", timeout=6_000)
        except PlaywrightTimeoutError:
            pass
        return True

    def click_use_mobile_or_email(self, timeout_ms: int = 10_000) -> bool:
        """Click 'Use mobile number or email address' if the auth landing screen is shown."""
        candidates = (
            self.page.get_by_role("button", name="Use mobile number or email address").first,
            self.page.get_by_text("Use mobile number or email address", exact=False).first,
        )
        per_candidate_timeout = max(1_000, timeout_ms // len(candidates))
        for locator in candidates:
            try:
                locator.wait_for(state="visible", timeout=per_candidate_timeout)
                locator.click()
                self.logger.info("Clicked 'Use mobile number or email address'.")
                return True
            except PlaywrightTimeoutError:
                continue
        self.logger.debug("'Use mobile number or email address' option not visible; skipping.")
        return False

    def submit_mobile_or_email(self, identifier: str, timeout_ms: int = 10_000) -> bool:
        """Fill the mobile number or email input and click Continue."""
        value = identifier.strip()
        if not value:
            return False
        self._last_identifier = value

        input_candidates = (
            self.page.get_by_label("Mobile number or email address", exact=False).first,
            self.page.get_by_placeholder("Mobile number or email address", exact=False).first,
            self.page.locator('input[type="text"], input[type="email"], input[type="tel"]').first,
        )
        per_timeout = max(1_000, timeout_ms // len(input_candidates))
        input_box: Locator | None = None
        for locator in input_candidates:
            try:
                locator.wait_for(state="visible", timeout=per_timeout)
                input_box = locator
                break
            except PlaywrightTimeoutError:
                continue

        if input_box is None:
            self.logger.debug("'Mobile number or email address' input not visible; skipping.")
            return False

        input_box.click()
        input_box.fill(value)
        self.logger.info("Filled mobile number or email address.")

        net_mode = self.config.network_mode.strip().lower()
        if self._proxy_bridge is not None and self._proxy_bridge.upstream is not None:
            self._proxy_bridge.proxy_enabled = True
            mode_label = "WARP" if net_mode == "warp" else "Proxy"
            self._show_browser_toast(
                f"{mode_label} Connected: {self._proxy_bridge.upstream.label}", "#059669"
            )
            self.logger.info("%s enabled for number Continue (%s).", mode_label, self._proxy_bridge.upstream.label)

        clicked = False
        continue_candidates = (
            self.page.get_by_role("button", name="Continue").first,
            self.page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').first,
        )
        for btn in continue_candidates:
            try:
                btn.wait_for(state="visible", timeout=3_000)
                btn.click()
                self.logger.info("Clicked 'Continue'.")
                clicked = True
                break
            except PlaywrightTimeoutError:
                continue

        if not clicked:
            self.logger.debug("'Continue' button not clickable; skipping.")
        return clicked

    def _disable_proxy_after_number_step(self, net_mode: str = "") -> None:
        if self._proxy_bridge is not None and self._proxy_bridge.proxy_enabled:
            self._proxy_bridge.proxy_enabled = False
            mode = (net_mode or self.config.network_mode).strip().lower()
            mode_label = "WARP" if mode == "warp" else "Proxy"
            self._show_browser_toast(f"{mode_label} Disconnected (Direct)", "#DC2626")
            self.logger.info("%s disabled after reaching Accounts Center Manage.", mode_label)

    def _rotate_proxy_ip(self, used_labels: set[str]) -> bool:
        """Switch the active proxy bridge or system WARP to a fresh IP when rate-limited."""
        net_mode = self.config.network_mode.strip().lower()
        if net_mode == "warp" and self._proxy_bridge is None and find_warp_cli():
            self._show_browser_toast("WARP Reconnecting (New IP)...", "#0284C7")
            ok, msg = warp_reconnect()
            if ok:
                self._show_browser_toast("WARP Connected (New IP)", "#059669")
                self.logger.info("Rotated system WARP connection for fresh IP.")
                return True
            self.logger.warning("WARP reconnect failed: %s", msg)
            return False
        if self._proxy_bridge is None:
            return False
        if net_mode == "warp":
            new_up = resolve_warp_browser_proxy(exclude_labels=used_labels)
        elif net_mode == "vpn":
            new_up = fetch_free_vpn_proxy(self.config.vpn_region, exclude_labels=used_labels)
        elif net_mode in {"proxy", "proxy+warp"}:
            new_up = parse_proxy_pool(self.config.proxy, exclude_labels=used_labels)
        else:
            return False
        if net_mode == "proxy+warp" and find_warp_cli():
            self._show_browser_toast("WARP Reconnecting (New IP)...", "#0284C7")
            warp_reconnect()
        if new_up is None:
            return False
        used_labels.add(new_up.label)
        self._proxy_bridge.upstream = new_up
        self._proxy_bridge.proxy_enabled = True
        mode_label = "WARP" if net_mode == "warp" else "Proxy"
        self._show_browser_toast(f"{mode_label} New IP: {new_up.label}", "#0284C7")
        self.logger.info("Rotated %s to new IP: %s", mode_label, new_up.label)
        return True

    def _show_browser_toast(self, message: str, bg_color: str = "#059669") -> None:
        """Render a brief non-blocking status toast inside the browser window."""
        try:
            self.page.evaluate(
                """([msg, bg]) => {
                    const id = '__meta_ai_net_toast__';
                    const old = document.getElementById(id);
                    if (old) old.remove();
                    const el = document.createElement('div');
                    el.id = id;
                    el.textContent = msg;
                    Object.assign(el.style, {
                        position: 'fixed',
                        top: '12px',
                        right: '12px',
                        zIndex: '2147483647',
                        background: bg,
                        color: '#ffffff',
                        padding: '8px 14px',
                        borderRadius: '8px',
                        fontFamily: 'Segoe UI, sans-serif',
                        fontSize: '12px',
                        fontWeight: '600',
                        boxShadow: '0 4px 12px rgba(0,0,0,0.35)',
                        pointerEvents: 'none',
                    });
                    (document.body || document.documentElement).appendChild(el);
                    setTimeout(() => { try { el.remove(); } catch (_) {} }, 3200);
                }""",
                [message, bg_color],
            )
        except Exception:
            pass

    def submit_password(self, password: str, timeout_ms: int = 12_000) -> bool:
        """Fill the password input and click Continue."""
        if not password:
            return False

        pw_candidates = (
            self.page.locator('input[type="password"]').first,
            self.page.get_by_label("Password", exact=False).first,
            self.page.get_by_placeholder("Password", exact=False).first,
        )
        enter_pw_instead = (
            self.page.get_by_role("button", name="Enter password instead").last,
            self.page.get_by_text("Enter password instead", exact=False).last,
        )
        not_found_candidates = (
            self.page.get_by_text("We can't find a Meta", exact=False).first,
            self.page.get_by_text("Create a Meta Account", exact=False).first,
            self.page.get_by_text("Create a new Meta account", exact=False).first,
        )
        rate_limit_candidates = (
            self.page.get_by_text("Try again later", exact=False).first,
            self.page.get_by_text("too many codes", exact=False).first,
            self.page.get_by_text("Something went wrong", exact=False).first,
        )
        used_ips: set[str] = set()
        if self._proxy_bridge is not None and self._proxy_bridge.upstream is not None:
            used_ips.add(self._proxy_bridge.upstream.label)

        first_seen = self._wait_first_visible(
            (*pw_candidates, *enter_pw_instead, *not_found_candidates, *rate_limit_candidates),
            timeout_ms,
        )
        if first_seen is None and self._page_has_any_text("check your sms messages", "resend code"):
            if self._wait_first_visible(enter_pw_instead, 600) is None:
                self.last_error = "No password option"
                self.logger.warning("SMS-only verification (no password option); skipping this number.")
                return False
        for _retry in range(3):
            if first_seen not in rate_limit_candidates:
                break
            ok_btn = self._wait_first_visible(
                (
                    self.page.get_by_role("button", name="OK", exact=True).last,
                    self.page.get_by_text("OK", exact=True).last,
                ),
                3_000,
            )
            if ok_btn is not None:
                try:
                    ok_btn.click()
                except Exception:
                    pass
            self._rotate_proxy_ip(used_ips)
            self.page.wait_for_timeout(1_200)
            last_id = getattr(self, "_last_identifier", "")
            if last_id:
                self.logger.info("Refreshing auth.meta.com with new IP and retrying same number...")
                self.navigate()
                self.accept_cookies_if_shown(timeout_ms=400)
                self.click_use_mobile_or_email()
                self.submit_mobile_or_email(last_id)
            else:
                cont_btn = self._wait_first_visible(
                    (
                        self.page.get_by_role("button", name="Continue").last,
                        self.page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
                    ),
                    3_000,
                )
                if cont_btn is not None:
                    try:
                        cont_btn.click()
                    except Exception:
                        pass
            first_seen = self._wait_first_visible(
                (*pw_candidates, *enter_pw_instead, *not_found_candidates, *rate_limit_candidates),
                8_000,
            )

        if first_seen in rate_limit_candidates:
            self._disable_proxy_after_number_step()
            self.last_error = "Rate limit: Try again later"
            self.logger.warning("Rate limited by Meta ('Try again later' / 'Something went wrong') after IP retries.")
            return False

        if first_seen in not_found_candidates:
            self.last_error = "Account not found"
            self.logger.warning("No Meta Account found for this number/email.")
            return False

        if first_seen in enter_pw_instead:
            try:
                first_seen.click()
            except Exception:
                first_seen.evaluate("el => el.click()")
            self.logger.info("Clicked 'Enter password instead'.")
            first_seen = self._wait_first_visible(pw_candidates, timeout_ms)

        pw_box = first_seen
        if pw_box is None:
            self.last_error = "No password option"
            self.logger.warning("No password login option available; skipping this number.")
            return False

        pw_box.click()
        pw_box.fill(password)
        self.logger.info("Filled password.")

        continue_candidates = (
            self.page.get_by_role("button", name="Continue").last,
            self.page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
        )
        cont_btn = self._wait_first_visible(continue_candidates, 5_000)
        if cont_btn is not None:
            for _ in range(15):
                try:
                    if cont_btn.is_enabled():
                        break
                except Exception:
                    pass
                self.page.wait_for_timeout(120)
            pw_heading = self.page.get_by_text("Enter your password", exact=False).first
            for attempt in range(3):
                try:
                    if attempt == 0:
                        cont_btn.click()
                    elif attempt == 1:
                        cont_btn.click(force=True)
                    else:
                        cont_btn.evaluate("el => el.click()")
                    self.logger.info("Clicked 'Continue' after password (attempt %d).", attempt + 1)
                except Exception:
                    pass
                self.page.wait_for_timeout(1_200)
                try:
                    if not pw_heading.is_visible():
                        return True
                except Exception:
                    return True
                cont_btn = self._wait_first_visible(continue_candidates, 2_000) or cont_btn
            return True

        self.page.keyboard.press("Enter")
        return True

    def _page_has_any_text(self, *phrases: str) -> bool:
        """Read visible page text and return True if any phrase (case-insensitive) is present."""
        try:
            body = (self.page.inner_text("body") or "").lower()
        except Exception:
            return False
        return any(p.lower() in body for p in phrases)

    def click_two_factor_next(self, timeout_ms: int = 12_000) -> bool:
        """Click 'Next' on the 'Confirm your Meta Account' 2FA method screen if shown."""
        next_candidates = (
            self.page.get_by_role("button", name="Next").last,
            self.page.get_by_role("button", name="Next").first,
            self.page.locator('button:has-text("Next"), [role="button"]:has-text("Next")').last,
            self.page.locator('button:has-text("Next"), [role="button"]:has-text("Next")').first,
        )
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            if self._page_has_any_text("save your login info", "authentication app", "enter the code", "login code", "6-digit"):
                # Note: 'Confirm your Meta Account' also contains 'authenticator app',
                # so only break if 'confirm your meta account' is NOT on screen.
                if not self._page_has_any_text("confirm your meta account", "two-factor method"):
                    break
            if self._page_has_any_text("confirm your meta account", "choose a way to confirm", "two-factor method", "two-factor"):
                for btn in next_candidates:
                    try:
                        if not btn.is_visible():
                            continue
                        for _ in range(10):
                            try:
                                if btn.is_enabled():
                                    break
                            except Exception:
                                pass
                            self.page.wait_for_timeout(100)
                        for attempt in range(3):
                            try:
                                if attempt == 0:
                                    btn.click()
                                elif attempt == 1:
                                    btn.click(force=True)
                                else:
                                    btn.evaluate("el => el.click()")
                                self.logger.info("Clicked 'Next' on 2FA method screen (attempt %d).", attempt + 1)
                            except Exception:
                                pass
                            self.page.wait_for_timeout(900)
                            if not self._page_has_any_text("confirm your meta account", "two-factor method"):
                                return True
                        return True
                    except Exception:
                        continue
            self.page.wait_for_timeout(250)
        self.logger.debug("2FA method 'Next' button not needed or not visible; skipping.")
        return False

    def submit_two_factor_code(self, secret_or_code: str, timeout_ms: int = 12_000) -> bool:
        """Read page state, then generate TOTP code, fill the 2FA input, and click Next."""
        if not secret_or_code.strip():
            return False

        # Always read the page state first so we never type the 2FA code into a password/number box.
        wait_deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < wait_deadline:
            if self._page_has_any_text("incorrect password", "wrong password", "password you entered is incorrect"):
                self.last_error = "Incorrect password"
                self.logger.warning("Password rejected by Meta.")
                return False
            if self._page_has_any_text("save your login info"):
                self.logger.info("Already past login ('Save your login info'); skipping 2FA.")
                return True
            if self._page_has_any_text("enter your password", "what's your mobile number"):
                self.page.wait_for_timeout(350)
                continue
            if self._page_has_any_text("code", "authentication", "two-factor", "2fa", "6-digit", "confirm your"):
                break
            self.page.wait_for_timeout(300)

        if self._page_has_any_text("enter your password", "what's your mobile number"):
            self.logger.warning("Still on password/number screen; refusing to type 2FA code there.")
            return False

        code = generate_totp_code(secret_or_code)
        code_candidates = (
            self.page.locator('input[autocomplete="one-time-code"]').first,
            self.page.locator('input[inputmode="numeric"]').first,
            self.page.get_by_label("Code", exact=False).first,
            self.page.get_by_placeholder("Code", exact=False).first,
            self.page.locator('input[type="text"]:not([type="password"]), input[type="tel"], input[type="number"]').first,
        )
        code_box = self._wait_first_visible(code_candidates, min(timeout_ms, 6_000))
        if code_box is None:
            self.logger.debug("2FA code input not visible; skipping.")
            return False

        code_box.click()
        code_box.fill(code)
        self.logger.info("Filled 2FA code.")

        submit_next = (
            self.page.get_by_role("button", name="Continue").last,
            self.page.get_by_role("button", name="Next").last,
            self.page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
            self.page.locator('button:has-text("Next"), [role="button"]:has-text("Next")').last,
        )
        self._click_first_visible(submit_next, timeout_ms, "Continue / Next (2FA)")

        # Check if Meta rejects the 2FA code with 'Incorrect login code'.
        bad_code = self._wait_first_visible(
            (
                self.page.get_by_text("Incorrect login code", exact=False).first,
                self.page.get_by_text("login code you entered is invalid", exact=False).first,
            ),
            3_500,
        )
        if bad_code is not None:
            self.last_error = "Incorrect 2FA login code"
            self.logger.warning("2FA login failed: Incorrect login code.")
            return False
        return True

    def click_save_login_info(self, timeout_ms: int = 12_000) -> bool:
        """Click 'Save' on the 'Save your login info?' prompt if shown."""
        for btn in (
            self.page.get_by_role("button", name="Save", exact=True).first,
            self.page.locator('button:has-text("Save"), [role="button"]:has-text("Save")').first,
        ):
            try:
                btn.wait_for(state="visible", timeout=max(1_000, timeout_ms // 2))
                btn.click()
                self.logger.info("Clicked 'Save' on login info prompt.")
                try:
                    self.page.wait_for_load_state("domcontentloaded", timeout=8_000)
                except PlaywrightTimeoutError:
                    pass
                return True
            except PlaywrightTimeoutError:
                continue
        self.logger.debug("'Save' login info button not visible; skipping.")
        return False

    def open_accounts_center_in_new_tab(
        self, url: str = "https://accountscenter.meta.com/manage"
    ) -> Page:
        """Open the Meta Accounts Center URL in a new browser tab."""
        if self._context is None:
            raise SessionError("Browser context is not started.")
        # Brief pause so post-login cookies finish settling before opening the new tab.
        self.page.wait_for_timeout(500)
        # Login is complete; disconnect per-browser proxy/VPN before opening Accounts Center Manage.
        self._disable_proxy_after_number_step()
        new_page = self._context.new_page()
        new_page.set_default_timeout(self.config.timeout_ms)
        self.logger.info("Opening Accounts Center in new tab: %s", url)
        new_page.goto(url, wait_until="domcontentloaded")
        new_page.bring_to_front()
        self.accept_cookies_if_shown(new_page, timeout_ms=400)
        return new_page

    def move_instagram_out_of_meta_account(
        self,
        page: Page,
        password: str,
        new_password: str = "",
        timeout_ms: int = 15_000,
        max_profiles: int = 20,
    ) -> bool:
        """On Accounts Center Manage, move all Instagram profiles out using the login password."""
        if not password:
            self.logger.warning("No password available for moving Instagram out.")
            return False

        moved_any = False
        manage_url = "https://accountscenter.meta.com/manage"

        # Wait for the Manage account page to render before checking for Instagram.
        self._wait_first_visible(
            (
                page.get_by_text("Manage account", exact=False).first,
                page.get_by_text("AI, devices and more", exact=False).first,
            ),
            timeout_ms,
        )

        for idx in range(max_profiles):
            # Step 1: Click 'Manage' inside the first remaining Instagram section.
            ig_manage_candidates = (
                page.locator(
                    'xpath=(//*[normalize-space()="Instagram"]/ancestor::div[.//*[normalize-space()="Manage"]])[last()]//*[normalize-space()="Manage"]'
                ).first,
                page.locator(
                    'xpath=//*[normalize-space()="Instagram"]/following::*[normalize-space()="Manage"][1]'
                ).first,
            )
            check_timeout = 1_500
            if not self._click_first_visible(
                ig_manage_candidates, check_timeout, f"Instagram Manage (#{idx + 1})"
            ):
                break

            # Step 2: Click 'Move into a new Meta Account' or 'Move out of this Meta Account'.
            move_out_candidates = (
                page.get_by_text("Move into a new Meta Account", exact=False).first,
                page.get_by_text("Move out of this Meta Account", exact=False).first,
                page.get_by_text("Move your Instagram profile out", exact=False).first,
            )
            if not self._click_first_visible(move_out_candidates, timeout_ms, "Move out option"):
                break

            # Step 3: Click 'Yes, continue'.
            yes_continue_candidates = (
                page.get_by_role("button", name="Yes, continue").first,
                page.get_by_text("Yes, continue", exact=False).first,
            )
            if not self._click_first_visible(yes_continue_candidates, timeout_ms, "Yes, continue"):
                break

            # Step 4 (optional): Either 'You will lose access...' -> Continue, OR Password input directly.
            pw_candidates = (
                page.locator('input[type="password"]').first,
                page.get_by_label("Password", exact=False).first,
                page.get_by_placeholder("Password", exact=False).first,
            )
            features_notice = page.get_by_text("You will lose access", exact=False).first
            first_seen = self._wait_first_visible(
                (*pw_candidates, features_notice),
                timeout_ms,
            )
            if first_seen is None:
                self.logger.debug("Neither password input nor features notice appeared; stopping.")
                break
            if first_seen is features_notice:
                notice_continue = (
                    page.get_by_role("button", name="Continue").last,
                    page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
                )
                self._click_first_visible(notice_continue, 5_000, "Continue (features notice)")

            # Step 5: Enter the login password and click 'Continue'.
            pw_box = self._wait_first_visible(pw_candidates, timeout_ms)
            if pw_box is None:
                self.logger.debug("Password input on move-out screen not visible; stopping.")
                break

            pw_box.click()
            pw_box.fill(password)
            self.logger.info("Filled password on move-out screen.")

            continue_candidates = (
                page.get_by_role("button", name="Continue").last,
                page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
            )
            cont_btn = self._wait_first_visible(continue_candidates, timeout_ms)
            if cont_btn is None:
                self.logger.debug("'Continue' button not visible; stopping.")
                break
            for _ in range(15):
                try:
                    if cont_btn.is_enabled():
                        break
                except Exception:
                    pass
                page.wait_for_timeout(150)

            move_heading = page.get_by_text("Create a password to set up the new Meta Account", exact=False).first
            for attempt in range(3):
                try:
                    if attempt == 0:
                        cont_btn.click()
                    elif attempt == 1:
                        cont_btn.click(force=True)
                    else:
                        cont_btn.evaluate("el => el.click()")
                    self.logger.info("Clicked 'Continue' (attempt %d).", attempt + 1)
                except Exception:
                    pass
                page.wait_for_timeout(1_500)
                if self._detect_real_error(page):
                    break
                try:
                    if not move_heading.is_visible():
                        break
                except Exception:
                    break
                cont_btn = self._wait_first_visible(continue_candidates, 2_000) or cont_btn

            # Step 6 & 7: Wait up to 30s for inline password error OR 'Yes, finish moving'.
            finish_btn = page.get_by_role("button", name="Yes, finish moving").last
            finish_text = page.get_by_text("Yes, finish moving", exact=False).last
            error_locators = (
                page.get_by_text("same password", exact=False).first,
                page.get_by_text("incorrect", exact=False).first,
                page.get_by_text("Something went wrong", exact=False).first,
            )
            outcome = self._wait_first_visible(
                (finish_btn, finish_text, *error_locators),
                max(timeout_ms, 30_000),
            )
            if outcome in error_locators:
                err_text = self._read_error_text(page, outcome)
                if (
                    ("same password" in err_text.lower() or "incorrect" in err_text.lower())
                    and new_password
                    and new_password != password
                ):
                    self.logger.info("Password error (%s); retrying move-out with New Password.", err_text)
                    retry_pw = self._wait_first_visible(pw_candidates, 5_000)
                    if retry_pw is not None:
                        retry_pw.click()
                        retry_pw.press("Control+a")
                        retry_pw.press("Backspace")
                        retry_pw.fill(new_password)
                        # Wait for Continue button to become enabled, then click with retry.
                        cont_btn = self._wait_first_visible(continue_candidates, 5_000)
                        if cont_btn is not None:
                            for _ in range(15):
                                try:
                                    if cont_btn.is_enabled():
                                        break
                                except Exception:
                                    pass
                                page.wait_for_timeout(150)
                            for attempt in range(2):
                                try:
                                    if attempt == 0:
                                        cont_btn.click()
                                    else:
                                        cont_btn.evaluate("el => el.click()")
                                    self.logger.info("Clicked 'Continue (New Password)' (attempt %d).", attempt + 1)
                                except Exception:
                                    pass
                                page.wait_for_timeout(600)
                                if self._wait_first_visible((finish_btn, finish_text), 2_000) is not None:
                                    break
                            outcome = self._wait_first_visible(
                                (finish_btn, finish_text, *error_locators),
                                max(timeout_ms, 30_000),
                            )
                            if outcome in error_locators:
                                err_text = self._read_error_text(page, outcome)
                                self.last_error = err_text
                                self.logger.warning("Move-out error detected: %s", err_text)
                                break
                        else:
                            self.last_error = err_text
                            break
                    else:
                        self.last_error = err_text
                        break
                else:
                    self.last_error = err_text
                    self.logger.warning("Move-out error detected: %s", err_text)
                    break

            if outcome is None:
                self.last_error = "Timed out waiting for 'Yes, finish moving'"
                self.logger.warning("Timed out waiting for 'Yes, finish moving'.")
                break

            # Click 'Yes, finish moving' and verify it transitions to 'You're all set'.
            all_set_text = page.get_by_text("You're all set", exact=False).first
            ok_candidates = (
                page.get_by_role("button", name="OK", exact=True).last,
                page.get_by_text("OK", exact=True).last,
                page.locator('button:has-text("OK"), [role="button"]:has-text("OK")').last,
            )
            for attempt in range(3):
                try:
                    target_btn = self._wait_first_visible((finish_btn, finish_text), 2_000) or outcome
                    if attempt == 0:
                        target_btn.click()
                    elif attempt == 1:
                        target_btn.click(force=True)
                    else:
                        target_btn.evaluate("el => el.click()")
                    self.logger.info("Clicked 'Yes, finish moving' (attempt %d).", attempt + 1)
                except Exception:
                    pass
                if self._wait_first_visible((all_set_text, *ok_candidates), 10_000) is not None:
                    break

            # Wait up to 30s for 'OK' on 'You're all set' and ensure it closes cleanly.
            ok_btn = self._wait_first_visible(ok_candidates, max(timeout_ms, 30_000))
            if ok_btn is None:
                self.last_error = "Timed out waiting for 'OK (You're all set)'"
                self.logger.warning("Timed out waiting for 'OK (You're all set)'.")
                break
            for attempt in range(3):
                try:
                    if attempt == 0:
                        ok_btn.click()
                    elif attempt == 1:
                        ok_btn.click(force=True)
                    else:
                        ok_btn.evaluate("el => el.click()")
                    self.logger.info("Clicked 'OK (You're all set)' (attempt %d).", attempt + 1)
                except Exception:
                    pass
                page.wait_for_timeout(800)
                try:
                    if not all_set_text.is_visible():
                        break
                except Exception:
                    break
                ok_btn = self._wait_first_visible(ok_candidates, 3_000) or ok_btn
            else:
                self.last_error = "Could not dismiss 'You're all set' dialog"
                break

            moved_any = True
            page.wait_for_timeout(500)
            if manage_url not in page.url:
                page.goto(manage_url, wait_until="domcontentloaded")
            self._wait_first_visible(
                (
                    page.get_by_text("Manage account", exact=False).first,
                    page.get_by_text("AI, devices and more", exact=False).first,
                ),
                8_000,
            )

        return moved_any

    def change_meta_password(
        self,
        page: Page,
        current_password: str,
        new_password: str,
        timeout_ms: int = 15_000,
    ) -> bool:
        """Fill current/new/retype password, tick 'Log out of other devices', and submit."""
        if not current_password or not new_password:
            return False

        current_box = self._wait_first_visible(
            (
                page.get_by_label("Current password", exact=False).first,
                page.get_by_placeholder("Current password", exact=False).first,
                page.locator('input[type="password"]').nth(0),
            ),
            timeout_ms,
        )
        if current_box is None:
            self.logger.debug("Current password input not visible; skipping password change.")
            return False
        current_box.click()
        current_box.fill(current_password)

        new_box = self._wait_first_visible(
            (
                page.get_by_label("New password", exact=True).first,
                page.get_by_placeholder("New password", exact=True).first,
                page.locator('input[type="password"]').nth(1),
            ),
            timeout_ms,
        )
        if new_box is None:
            self.logger.debug("New password input not visible; skipping password change.")
            return False
        new_box.click()
        new_box.fill(new_password)

        retype_box = self._wait_first_visible(
            (
                page.get_by_label("Re-type new password", exact=False).first,
                page.get_by_label("Retype new password", exact=False).first,
                page.get_by_placeholder("Re-type new password", exact=False).first,
                page.get_by_placeholder("Retype new password", exact=False).first,
                page.locator('input[type="password"], input[type="text"]').nth(2),
            ),
            timeout_ms,
        )
        if retype_box is None:
            self.logger.debug("Re-type new password input not visible; skipping password change.")
            return False
        retype_box.click()
        retype_box.fill(new_password)
        self.logger.info("Filled current, new, and retype password fields.")

        checkbox = self._wait_first_visible(
            (
                page.get_by_label("Log out of other devices", exact=False).first,
                page.get_by_role("checkbox").first,
                page.locator('input[type="checkbox"]').first,
                page.get_by_text("Log out of other devices", exact=False).first,
            ),
            5_000,
        )
        if checkbox is not None:
            try:
                if not checkbox.is_checked():
                    checkbox.check()
            except Exception:
                checkbox.click()
            self.logger.info("Checked 'Log out of other devices'.")

        if not self._click_first_visible(
            (
                page.get_by_role("button", name="Change password").first,
                page.locator(
                    'button:has-text("Change password"), [role="button"]:has-text("Change password")'
                ).first,
            ),
            timeout_ms,
            "Change password",
        ):
            return False

        # Wait for Change password request to finish (ignore screen-reader 'Input ... is' live alerts).
        deadline = time.monotonic() + 4.5
        while time.monotonic() < deadline:
            err_text = self._detect_real_error(page)
            if err_text:
                self.last_error = err_text
                self.logger.warning("Password change error detected: %s", err_text)
                return False
            try:
                if not current_box.is_visible():
                    return True
            except Exception:
                return True
            time.sleep(0.2)
        return True

    def _detect_real_error(self, page: Page) -> str | None:
        """Return visible error text on page, ignoring accessibility 'Input ...' live regions."""
        for phrase in (
            "same password",
            "You can't use",
            "You can’t use",
            "incorrect",
            "wrong password",
            "doesn't match",
            "do not match",
            "too short",
            "too common",
            "try again",
            "Something went wrong",
        ):
            loc = page.get_by_text(phrase, exact=False).first
            try:
                if loc.is_visible():
                    txt = " ".join(loc.inner_text(timeout=300).split())
                    if txt and not txt.lower().startswith("input "):
                        return txt
            except Exception:
                continue
        return None

    def _read_error_text(self, page: Page, locator: Locator) -> str:
        try:
            text = locator.inner_text(timeout=500).strip()
            if text:
                return " ".join(text.split())
        except Exception:
            pass
        return "Unknown page error"

    def check_two_factor_status(self, page: Page, timeout_ms: int = 8_000) -> bool:
        """Return True if existing 2FA setup screen is visible."""
        found = self._wait_first_visible(
            (
                page.get_by_text("Your two-factor authentication has been set up", exact=False).first,
                page.get_by_text("Your two-factor authentication is set up", exact=False).first,
                page.get_by_role("button", name="Manage authentication").first,
            ),
            timeout_ms,
        )
        if found is not None:
            self.logger.info("Detected existing 2FA setup ('Old 2FA OK').")
            return True
        return False

    def setup_new_two_factor(self, page: Page, timeout_ms: int = 15_000) -> str | None:
        """Walk through 'Set up extra protection', extract the secret key, submit TOTP, and return the key."""
        # Step 1: Click 'Get started' if shown.
        get_started = (
            page.get_by_role("button", name="Get started").last,
            page.locator('button:has-text("Get started"), [role="button"]:has-text("Get started")').last,
        )
        if not self._click_first_visible(get_started, 6_000, "Get started (2FA)"):
            return None

        # Step 2: 'Help protect your account' -> ensure 'Authentication app' & click 'Continue'.
        auth_app = page.get_by_text("Authentication app", exact=False).first
        if self._wait_first_visible((auth_app,), 5_000) is not None:
            try:
                auth_app.click()
            except Exception:
                pass
        continue_btn = (
            page.get_by_role("button", name="Continue").last,
            page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue")').last,
        )
        if not self._click_first_visible(continue_btn, timeout_ms, "Continue (Authentication app)"):
            return None

        # Step 3 (optional): 'Connect device' -> fill device name & click 'Next'.
        name_box = page.get_by_label("Name", exact=False).first
        name_placeholder = page.get_by_placeholder("Name", exact=False).first
        copy_key_link = page.get_by_text("Copy key", exact=False).first

        seen = self._wait_first_visible(
            (name_box, name_placeholder, copy_key_link),
            timeout_ms,
        )
        if seen is name_box or seen is name_placeholder:
            seen.click()
            seen.fill("MyPhone")
            self.logger.info("Filled 2FA device name.")
            next_btn = (
                page.get_by_role("button", name="Next").last,
                page.locator('button:has-text("Next"), [role="button"]:has-text("Next")').last,
            )
            if not self._click_first_visible(next_btn, timeout_ms, "Next (Connect device)"):
                return None

        # Step 4: 'Instructions for setup' -> extract secret key from page DOM (thread-safe).
        if self._wait_first_visible((copy_key_link,), timeout_ms) is None:
            self.logger.debug("'Copy key' not visible on 2FA setup page.")
            return None

        secret_key = self._extract_2fa_secret_from_page(page)
        if not secret_key:
            self.logger.warning("Could not extract 2FA secret key from setup page.")
            return None
        self.logger.info("Extracted new 2FA secret key.")

        # Click 'Copy key' as well, then click bottom 'Enter code' / 'Next' button.
        try:
            copy_key_link.click()
        except Exception:
            pass

        next_step_btns = (
            page.get_by_role("button", name="Enter code").last,
            page.get_by_role("button", name="Next").last,
            page.locator(
                'button:has-text("Enter code"), button:has-text("Next"), '
                '[role="button"]:has-text("Enter code"), [role="button"]:has-text("Next")'
            ).last,
        )
        if not self._click_first_visible(next_step_btns, timeout_ms, "Enter code / Next (2FA)"):
            return None

        # Step 5: 'Get your code from your authentication app' -> fill 6-digit TOTP & click 'Next'.
        code_box = self._wait_first_visible(
            (
                page.get_by_label("Enter code", exact=False).first,
                page.get_by_placeholder("Enter code", exact=False).first,
                page.locator('input[type="text"], input[type="tel"], input[inputmode="numeric"]').first,
            ),
            timeout_ms,
        )
        if code_box is None:
            self.logger.debug("2FA 'Enter code' input not visible.")
            return None

        totp_code = generate_totp_code(secret_key)
        code_box.click()
        code_box.fill(totp_code)
        self.logger.info("Filled generated 2FA code from new secret key.")

        submit_next = (
            page.get_by_role("button", name="Next").last,
            page.locator('button:has-text("Next"), [role="button"]:has-text("Next")').last,
        )
        self._click_first_visible(submit_next, timeout_ms, "Next (Submit 2FA code)")

        # Step 6: Click 'Done' on 'Your two-factor authentication is set up'.
        done_heading = page.get_by_text("Your two-factor authentication is set up", exact=False).first
        done_btns = (
            page.get_by_role("button", name="Done", exact=True).last,
            page.get_by_text("Done", exact=True).last,
            page.locator('button:has-text("Done"), [role="button"]:has-text("Done")').last,
        )
        done_btn = self._wait_first_visible(done_btns, max(timeout_ms, 25_000))
        if done_btn is not None:
            for attempt in range(3):
                try:
                    done_btn.click(force=(attempt > 0))
                    self.logger.info("Clicked 'Done (2FA setup complete)' (attempt %d).", attempt + 1)
                except Exception:
                    pass
                page.wait_for_timeout(800)
                try:
                    if not done_heading.is_visible():
                        break
                except Exception:
                    break
                done_btn = self._wait_first_visible(done_btns, 3_000) or done_btn
        return secret_key

    def _extract_2fa_secret_from_page(self, page: Page) -> str:
        """Extract the Base32 2FA secret key displayed above 'Copy key'."""
        try:
            body_text = page.locator("body").inner_text(timeout=2_000)
        except Exception:
            return ""
        return extract_base32_secret(body_text)

    def _wait_first_visible(
        self,
        candidates: tuple[Locator, ...],
        timeout_ms: int,
        poll_interval_s: float = 0.15,
    ) -> Locator | None:
        """Poll all candidate locators concurrently and return the first visible one."""
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while True:
            for locator in candidates:
                try:
                    if locator.is_visible():
                        return locator
                except Exception:
                    continue
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll_interval_s)

    def _click_first_visible(
        self, candidates: tuple[Locator, ...], timeout_ms: int, label: str
    ) -> bool:
        locator = self._wait_first_visible(candidates, timeout_ms)
        if locator is None:
            self.logger.debug("'%s' not visible; skipping.", label)
            return False
        locator.click()
        self.logger.info("Clicked '%s'.", label)
        return True

    def find_prompt_input(self, timeout_ms: int = 4_000) -> Locator | None:
        """Return the first visible prompt input locator, or None if not ready."""
        per_selector_timeout = max(500, timeout_ms // len(PROMPT_SELECTORS))
        for selector in PROMPT_SELECTORS:
            locator = self.page.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=per_selector_timeout)
                return locator
            except PlaywrightTimeoutError:
                continue
        return None

    def send_prompt(self, prompt: str) -> str:
        """Submit a prompt in the Meta AI UI and wait for the response text to settle."""
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("Prompt cannot be empty.")

        input_box = self.find_prompt_input(timeout_ms=10_000)
        if input_box is None:
            raise SessionError(
                "Could not find the Meta AI chat input. Please ensure you are signed in "
                "and the chat page is loaded."
            )

        before_texts = self._snapshot_response_blocks()
        input_box.click()
        input_box.fill(prompt)
        self.page.keyboard.press("Enter")
        self.logger.info("Submitted prompt (%d chars).", len(prompt))

        return self._wait_for_stable_response(before_texts)

    def _snapshot_response_blocks(self) -> list[str]:
        """Collect visible candidate response text blocks from the page."""
        for selector in RESPONSE_SELECTORS:
            locator = self.page.locator(selector)
            try:
                count = locator.count()
            except Exception:
                continue
            if count > 0:
                texts: list[str] = []
                for idx in range(count):
                    try:
                        txt = locator.nth(idx).inner_text(timeout=500).strip()
                        if txt:
                            texts.append(txt)
                    except Exception:
                        continue
                if texts:
                    return texts
        return []

    def _wait_for_stable_response(
        self,
        before_texts: list[str],
        poll_interval_s: float = 0.5,
        stable_window_s: float = 1.5,
    ) -> str:
        """Wait until a new response appears and stops streaming."""
        deadline = time.monotonic() + (self.config.timeout_ms / 1000.0)
        last_candidate = ""
        last_change = time.monotonic()

        while time.monotonic() < deadline:
            current_texts = self._snapshot_response_blocks()
            candidate = ""
            if len(current_texts) > len(before_texts):
                candidate = current_texts[-1]
            elif current_texts and current_texts != before_texts:
                candidate = current_texts[-1]

            if candidate and candidate != last_candidate:
                last_candidate = candidate
                last_change = time.monotonic()
            elif last_candidate and (time.monotonic() - last_change) >= stable_window_s:
                return last_candidate

            time.sleep(poll_interval_s)

        if last_candidate:
            return last_candidate
        raise SessionError("Timed out waiting for a response from Meta AI.")

    def wait_until_closed(self) -> None:
        """Block until the user closes the browser window or interrupts."""
        if self._context is None:
            return
        while len(self._context.pages) > 0:
            try:
                self.page.wait_for_timeout(500)
            except Exception:
                break
