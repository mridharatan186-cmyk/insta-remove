"""Tkinter desktop launcher UI for meta-ai-tool."""

from __future__ import annotations

import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk
from typing import Optional

from meta_ai_tool import __version__
from meta_ai_tool.config import AppConfig
from meta_ai_tool.credentials import (
    format_credentials_text,
    parse_bulk_credentials,
    parse_credentials,
)
from meta_ai_tool.network_proxy import (
    check_proxy_live,
    find_warp_cli,
    get_warp_status,
    warp_connect,
    warp_disconnect,
    warp_reconnect,
)
from meta_ai_tool.sheets import GOOGLE_APPS_SCRIPT, verify_google_sheet_connection
from meta_ai_tool.updater import (
    UpdateInfo,
    download_and_apply_update,
    fetch_update_info,
    is_newer_version,
)


def _apply_window_icon(win: tk.Misc) -> None:
    """Apply the bundled app_icon.ico to a Tkinter window if available."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    ico = base / "meta_ai_tool" / "assets" / "app_icon.ico"
    if not ico.is_file():
        ico = Path(__file__).resolve().parent / "assets" / "app_icon.ico"
    if ico.is_file():
        try:
            win.iconbitmap(str(ico))
        except Exception:
            pass


class MetaAILauncherUI:
    """Desktop UI with bulk queue, multi-threading, browser selection, Google Sheets & logs."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Meta AI Tool v{__version__}")
        self.root.geometry("1020x800")
        self.root.minsize(840, 680)
        self.root.configure(bg="#0F172A")
        _apply_window_icon(self.root)

        self._procs_lock = threading.Lock()
        self._active_procs: set[subprocess.Popen[str]] = set()
        self._batch_futures: list[object] = []
        self._stop_requested = False
        self._accounts: list[tuple[str, str, str]] = []
        self._row_states: list[tuple[str, str]] = []
        self._account_index: int = 0
        self._run_status_override: Optional[tuple[str, str]] = None
        self._ui_queue: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self._status_queue: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self._run_started_at: Optional[float] = None
        self._run_timer_active: bool = False
        self._warp_status: str = "Checking..."
        self._warp_busy: bool = False

        self._configure_ttk_styles()
        self._build_ui()
        self._load_ui_settings()
        self.refresh_status()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Map>", lambda _e: self._sync_queue_display())
        self.root.after(100, self._drain_ui_queue)
        self.root.after(400, self._poll_warp_status)
        self.root.after(1200, lambda: self._check_for_updates(silent=True))

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Queue.Treeview",
            background="#0B1120",
            foreground="#E2E8F0",
            fieldbackground="#0B1120",
            borderwidth=0,
            rowheight=24,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Queue.Treeview.Heading",
            background="#1E293B",
            foreground="#94A3B8",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Queue.Treeview",
            background=[("selected", "#1D4ED8")],
            foreground=[("selected", "#FFFFFF")],
        )

    def _build_ui(self) -> None:
        bg = "#0F172A"
        card_bg = "#1E293B"
        input_bg = "#0B1120"
        fg = "#F8FAFC"
        muted = "#94A3B8"
        accent = "#2563EB"
        success = "#059669"
        danger = "#DC2626"
        secondary = "#334155"

        container = tk.Frame(self.root, bg=bg, padx=16, pady=14)
        container.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(container, bg=bg)
        header.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            header,
            text=f"Meta AI Tool  v{__version__}",
            font=("Segoe UI", 16, "bold"),
            fg=fg,
            bg=bg,
        ).pack(side=tk.LEFT)

        self.queue_summary_label = tk.Label(
            header,
            text="Pending: 0  |  Running: 0  |  Done: 0  |  Error: 0",
            font=("Segoe UI", 9, "bold"),
            fg="#CBD5E1",
            bg=bg,
        )
        self.queue_summary_label.pack(side=tk.LEFT, padx=(18, 0))

        self.run_time_label = tk.Label(
            header,
            text="Run Time: 00:00:00",
            font=("Consolas", 9, "bold"),
            fg="#38BDF8",
            bg=bg,
        )
        self.run_time_label.pack(side=tk.LEFT, padx=(16, 0))

        self.status_badge = tk.Label(
            header,
            text="Ready",
            font=("Segoe UI", 9, "bold"),
            fg=fg,
            bg="#065F46",
            padx=10,
            pady=4,
        )
        self.status_badge.pack(side=tk.RIGHT)

        # Top Settings Card (Google Sheet + Browser + Threads + Fresh + Portrait; Target URL hidden)
        cfg_card = tk.Frame(container, bg=card_bg, padx=12, pady=10)
        cfg_card.pack(fill=tk.X, pady=(0, 10))

        sheet_row = tk.Frame(cfg_card, bg=card_bg)
        sheet_row.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            sheet_row,
            text="Google Sheet URL:",
            font=("Segoe UI", 9, "bold"),
            fg=fg,
            bg=card_bg,
        ).pack(side=tk.LEFT, padx=(0, 6))

        self.sheet_url_var = tk.StringVar(value=os.getenv("META_AI_SHEET_URL", ""))
        tk.Entry(
            sheet_row,
            textvariable=self.sheet_url_var,
            font=("Segoe UI", 9),
            bg=input_bg,
            fg=fg,
            insertbackground=fg,
            relief=tk.FLAT,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=4, padx=(0, 8))

        tk.Button(
            sheet_row,
            text="Save",
            command=self._save_sheet_clicked,
            font=("Segoe UI", 8, "bold"),
            bg=success,
            fg=fg,
            activebackground="#047857",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            sheet_row,
            text="Test Connection",
            command=self._test_sheet_connection,
            font=("Segoe UI", 8, "bold"),
            bg="#0284C7",
            fg=fg,
            activebackground="#0369A1",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            sheet_row,
            text="Copy Script",
            command=self._copy_sheet_script,
            font=("Segoe UI", 8, "bold"),
            bg=secondary,
            fg=fg,
            activebackground="#475569",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        opts_row = tk.Frame(cfg_card, bg=card_bg)
        opts_row.pack(fill=tk.X)

        tk.Label(opts_row, text="Browser:", font=("Segoe UI", 9, "bold"), fg=fg, bg=card_bg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.browser_var = tk.StringVar(value="Chrome")
        ttk.Combobox(
            opts_row,
            textvariable=self.browser_var,
            values=("Chrome", "Brave", "Edge", "Chromium"),
            state="readonly",
            width=11,
        ).pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(opts_row, text="Threads:", font=("Segoe UI", 9, "bold"), fg=fg, bg=card_bg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.threads_var = tk.IntVar(value=2)
        tk.Spinbox(
            opts_row,
            from_=1,
            to=10,
            textvariable=self.threads_var,
            width=3,
            font=("Segoe UI", 9, "bold"),
            bg=input_bg,
            fg=fg,
            buttonbackground=secondary,
            relief=tk.FLAT,
        ).pack(side=tk.LEFT, padx=(0, 14))

        self.fresh_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            opts_row,
            text="Fresh",
            variable=self.fresh_var,
            font=("Segoe UI", 9),
            fg=fg,
            bg=card_bg,
            selectcolor=input_bg,
            activebackground=card_bg,
            activeforeground=fg,
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.portrait_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            opts_row,
            text="Portrait",
            variable=self.portrait_var,
            font=("Segoe UI", 9),
            fg=fg,
            bg=card_bg,
            selectcolor=input_bg,
            activebackground=card_bg,
            activeforeground=fg,
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.hidden_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            opts_row,
            text="Hidden",
            variable=self.hidden_var,
            font=("Segoe UI", 9, "bold"),
            fg="#FBBF24",
            bg=card_bg,
            selectcolor=input_bg,
            activebackground=card_bg,
            activeforeground="#FBBF24",
        ).pack(side=tk.LEFT)

        self.profile_label = tk.Label(
            opts_row,
            text="Profile: ...",
            font=("Segoe UI", 8),
            fg=muted,
            bg=card_bg,
            anchor="e",
        )
        self.profile_label.pack(side=tk.RIGHT, fill=tk.X, expand=True)

        net_row = tk.Frame(cfg_card, bg=card_bg)
        net_row.pack(fill=tk.X, pady=(8, 0))

        tk.Label(net_row, text="Network:", font=("Segoe UI", 9, "bold"), fg=fg, bg=card_bg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.network_mode_var = tk.StringVar(value="Off")
        ttk.Combobox(
            net_row,
            textvariable=self.network_mode_var,
            values=("Off", "Proxy", "Free VPN", "WARP", "Proxy + WARP"),
            state="readonly",
            width=12,
        ).pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(
            net_row,
            text="Proxy (host:port:user:pass):",
            font=("Segoe UI", 8, "bold"),
            fg=muted,
            bg=card_bg,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.proxy_var = tk.StringVar()
        tk.Entry(
            net_row,
            textvariable=self.proxy_var,
            font=("Segoe UI", 9),
            bg=input_bg,
            fg=fg,
            insertbackground=fg,
            relief=tk.FLAT,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3, padx=(0, 10))

        tk.Label(net_row, text="Region:", font=("Segoe UI", 8, "bold"), fg=muted, bg=card_bg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.vpn_region_var = tk.StringVar(value="Auto")
        ttk.Combobox(
            net_row,
            textvariable=self.vpn_region_var,
            values=("Auto", "US", "UK", "DE", "SG", "IN", "CA", "NL", "JP"),
            state="readonly",
            width=7,
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            net_row,
            text="Save Proxy",
            command=self._save_proxy_clicked,
            font=("Segoe UI", 8, "bold"),
            bg=success,
            fg=fg,
            activebackground="#047857",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=9,
            pady=3,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            net_row,
            text="Check Proxy",
            command=self._check_proxy_clicked,
            font=("Segoe UI", 8, "bold"),
            bg="#0284C7",
            fg=fg,
            activebackground="#0369A1",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=9,
            pady=3,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        warp_row = tk.Frame(cfg_card, bg=card_bg)
        warp_row.pack(fill=tk.X, pady=(8, 0))

        tk.Label(warp_row, text="WARP App:", font=("Segoe UI", 9, "bold"), fg=fg, bg=card_bg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.warp_status_label = tk.Label(
            warp_row,
            text="Checking...",
            font=("Segoe UI", 8, "bold"),
            bg="#334155",
            fg=fg,
            padx=10,
            pady=3,
        )
        self.warp_status_label.pack(side=tk.LEFT, padx=(0, 8))

        self.warp_toggle_btn = tk.Button(
            warp_row,
            text="Connect WARP",
            command=self._toggle_warp_clicked,
            font=("Segoe UI", 8, "bold"),
            bg=success,
            fg=fg,
            activebackground="#047857",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=3,
            cursor="hand2",
        )
        self.warp_toggle_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.warp_rotate_btn = tk.Button(
            warp_row,
            text="Reconnect (New IP)",
            command=self._reconnect_warp_clicked,
            font=("Segoe UI", 8, "bold"),
            bg="#0284C7",
            fg=fg,
            activebackground="#0369A1",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=3,
            cursor="hand2",
        )
        self.warp_rotate_btn.pack(side=tk.LEFT, padx=(0, 12))

        self.auto_retry_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            warp_row,
            text="Auto-Retry Failed (with WARP) & Remove Succeeded",
            variable=self.auto_retry_var,
            font=("Segoe UI", 8, "bold"),
            bg=card_bg,
            fg=fg,
            selectcolor=input_bg,
            activebackground=card_bg,
            activeforeground=fg,
        ).pack(side=tk.LEFT)

        # Middle Full-Width Card: Bulk Accounts + Fields
        bulk_card = tk.Frame(container, bg=card_bg, padx=12, pady=10)
        bulk_card.pack(fill=tk.X, pady=(0, 10))

        bulk_header = tk.Frame(bulk_card, bg=card_bg)
        bulk_header.pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            bulk_header,
            text="Bulk Accounts (one per line: Num|Pass|2FA)",
            font=("Segoe UI", 9, "bold"),
            fg=fg,
            bg=card_bg,
        ).pack(side=tk.LEFT)

        for btn_text, cmd in (
            ("Clear", self._clear_bulk_accounts),
            ("Next ▶", self._next_account),
            ("◀ Prev", self._prev_account),
            ("Format & Load", self._load_bulk_accounts),
        ):
            tk.Button(
                bulk_header,
                text=btn_text,
                command=cmd,
                font=("Segoe UI", 8, "bold"),
                bg=secondary,
                fg=fg,
                activebackground="#475569",
                activeforeground=fg,
                relief=tk.FLAT,
                padx=8,
                pady=2,
                cursor="hand2",
            ).pack(side=tk.RIGHT, padx=(6, 0))

        self.bulk_text = scrolledtext.ScrolledText(
            bulk_card,
            height=4,
            font=("Consolas", 9),
            bg=input_bg,
            fg=fg,
            insertbackground=fg,
            relief=tk.FLAT,
            wrap=tk.NONE,
        )
        self.bulk_text.pack(fill=tk.X, pady=(0, 8))
        self.bulk_text.bind("<<Paste>>", lambda _e: self.root.after(20, self._load_bulk_accounts))
        self.bulk_text.bind("<FocusOut>", lambda _e: self._load_bulk_accounts(reformat=False))

        fields_row = tk.Frame(bulk_card, bg=card_bg)
        fields_row.pack(fill=tk.X)

        self.identifier_var = tk.StringVar()
        self.password_var = tk.StringVar()
        self.two_fa_var = tk.StringVar()
        self.new_password_var = tk.StringVar()

        for col_idx, (label_text, var) in enumerate(
            (
                ("Number / Email:", self.identifier_var),
                ("Password:", self.password_var),
                ("2FA:", self.two_fa_var),
                ("New Password:", self.new_password_var),
            )
        ):
            col = tk.Frame(fields_row, bg=card_bg)
            col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0 if col_idx == 0 else 8, 0))
            tk.Label(col, text=label_text, font=("Segoe UI", 8), fg=muted, bg=card_bg, anchor="w").pack(
                fill=tk.X, pady=(0, 2)
            )
            entry = tk.Entry(
                col,
                textvariable=var,
                font=("Segoe UI", 9),
                bg=input_bg,
                fg=fg,
                insertbackground=fg,
                relief=tk.FLAT,
            )
            entry.pack(fill=tk.X, ipady=4)
            if col_idx == 0:
                entry.bind("<<Paste>>", lambda _e: self.root.after(20, self._format_from_identifier_box))

        # Action buttons bar
        btn_row = tk.Frame(container, bg=bg)
        btn_row.pack(fill=tk.X, pady=(0, 10))

        self.run_all_btn = tk.Button(
            btn_row,
            text="▶ Run All (Threaded)",
            command=self.run_all_accounts,
            font=("Segoe UI", 10, "bold"),
            bg=success,
            fg=fg,
            activebackground="#047857",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=14,
            pady=6,
            cursor="hand2",
        )
        self.run_all_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.start_btn = tk.Button(
            btn_row,
            text="Start Selected",
            command=self.start_browser,
            font=("Segoe UI", 10, "bold"),
            bg=accent,
            fg=fg,
            activebackground="#1D4ED8",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.start_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_btn = tk.Button(
            btn_row,
            text="Stop All",
            command=self.stop_process,
            font=("Segoe UI", 10, "bold"),
            bg="#B45309",
            fg=fg,
            activebackground="#92400E",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=12,
            pady=6,
            state=tk.DISABLED,
            cursor="hand2",
        )
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            btn_row,
            text="Clear Log",
            command=self._clear_log,
            font=("Segoe UI", 9),
            bg=secondary,
            fg=fg,
            activebackground="#475569",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            btn_row,
            text="Open Excel",
            command=self._open_excel_csv,
            font=("Segoe UI", 9, "bold"),
            bg="#0F766E",
            fg=fg,
            activebackground="#115E59",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            btn_row,
            text="Update",
            command=lambda: self._check_for_updates(silent=False),
            font=("Segoe UI", 9, "bold"),
            bg="#7C3AED",
            fg=fg,
            activebackground="#6D28D9",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            btn_row,
            text="Reset Session",
            command=self.reset_session,
            font=("Segoe UI", 9, "bold"),
            bg=danger,
            fg=fg,
            activebackground="#B91C1C",
            activeforeground=fg,
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        # Bottom Split: Left = Live Output Log, Right = Number Logs / Queue Status
        bottom_row = tk.Frame(container, bg=bg)
        bottom_row.pack(fill=tk.BOTH, expand=True)

        log_panel = tk.Frame(bottom_row, bg=card_bg, padx=10, pady=10)
        log_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))

        tk.Label(
            log_panel,
            text="Live Output Log",
            font=("Segoe UI", 9, "bold"),
            fg=fg,
            bg=card_bg,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        self.log_box = scrolledtext.ScrolledText(
            log_panel,
            font=("Consolas", 9),
            bg=input_bg,
            fg="#E2E8F0",
            insertbackground=fg,
            relief=tk.FLAT,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)

        queue_panel = tk.Frame(bottom_row, bg=card_bg, padx=10, pady=10)
        queue_panel.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        tk.Label(
            queue_panel,
            text="Number Logs (Pending / Running / Status)",
            font=("Segoe UI", 9, "bold"),
            fg=fg,
            bg=card_bg,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        tree_wrap = tk.Frame(queue_panel, bg=input_bg)
        tree_wrap.pack(fill=tk.BOTH, expand=True)

        self.queue_tree = ttk.Treeview(
            tree_wrap,
            columns=("idx", "account", "status", "result"),
            show="headings",
            style="Queue.Treeview",
        )
        self.queue_tree.heading("idx", text="#")
        self.queue_tree.heading("account", text="Number / Email")
        self.queue_tree.heading("status", text="Status")
        self.queue_tree.heading("result", text="Result")

        self.queue_tree.column("idx", width=34, anchor="center", stretch=False)
        self.queue_tree.column("account", width=150, anchor="w")
        self.queue_tree.column("status", width=80, anchor="center", stretch=False)
        self.queue_tree.column("result", width=190, anchor="w")

        self.queue_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.queue_tree.bind("<<TreeviewSelect>>", self._on_queue_select)

        tree_scroll = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.queue_tree.yview)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.queue_tree.configure(yscrollcommand=tree_scroll.set)

    def _save_sheet_clicked(self) -> None:
        self._save_ui_settings()
        self._append_log("[Sheet] Settings & Google Sheet URL saved.")
        self._run_status_override = ("URL Saved ✓", "#065F46")
        self.refresh_status()

    def _save_proxy_clicked(self) -> None:
        self._save_ui_settings()
        self._append_log("[Network] Proxy & network settings saved.")
        self._run_status_override = ("Proxy Saved ✓", "#065F46")
        self.refresh_status()

    def _check_proxy_clicked(self) -> None:
        mode = self.network_mode_var.get().strip()
        raw_proxy = self.proxy_var.get().strip()
        region = self.vpn_region_var.get().strip()
        self._save_ui_settings()
        self._append_log(f"[Network] Checking {mode}...")

        def worker() -> None:
            ok, msg = check_proxy_live(raw_proxy, network_mode=mode, vpn_region=region)
            self.root.after(0, self._append_log, f"[Network] {msg}")
            if ok:
                self._run_status_override = ("Proxy OK ✓", "#065F46")
                self.root.after(0, self.refresh_status)
                self.root.after(0, lambda: messagebox.showinfo("Check Proxy", msg))
            else:
                self._run_status_override = ("Proxy Error ✗", "#DC2626")
                self.root.after(0, self.refresh_status)
                self.root.after(0, lambda: messagebox.showerror("Check Proxy", msg))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_warp_status_ui(self, status: str) -> None:
        self._warp_status = status
        low = status.lower()
        if low == "connected":
            self.warp_status_label.configure(text="Connected ✓", bg="#065F46")
            self.warp_toggle_btn.configure(text="Disconnect WARP", bg="#DC2626", activebackground="#B91C1C")
        elif low == "connecting":
            self.warp_status_label.configure(text="Connecting...", bg="#D97706")
            self.warp_toggle_btn.configure(text="Disconnect WARP", bg="#DC2626", activebackground="#B91C1C")
        elif low == "disconnected":
            self.warp_status_label.configure(text="Disconnected", bg="#991B1B")
            self.warp_toggle_btn.configure(text="Connect WARP", bg="#059669", activebackground="#047857")
        elif low == "not installed":
            self.warp_status_label.configure(text="Not Installed", bg="#475569")
            self.warp_toggle_btn.configure(text="Connect WARP", bg="#475569", state=tk.DISABLED)
            self.warp_rotate_btn.configure(state=tk.DISABLED)
        else:
            self.warp_status_label.configure(text=status[:22], bg="#475569")

    def _poll_warp_status(self) -> None:
        def worker() -> None:
            status, _ = get_warp_status()
            try:
                self.root.after(0, self._apply_warp_status_ui, status)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()
        try:
            self.root.after(2500, self._poll_warp_status)
        except Exception:
            pass

    def _toggle_warp_clicked(self) -> None:
        if self._warp_busy:
            return
        self._warp_busy = True
        currently_connected = self._warp_status.lower() in {"connected", "connecting"}
        action_label = "Disconnecting WARP..." if currently_connected else "Connecting WARP..."
        self._append_log(f"[WARP] {action_label}")
        self.warp_status_label.configure(text=action_label, bg="#D97706")

        def worker() -> None:
            try:
                ok, msg = warp_disconnect() if currently_connected else warp_connect()
                status, _ = get_warp_status()
                self.root.after(0, self._apply_warp_status_ui, status)
                self.root.after(0, self._append_log, f"[WARP] {'OK' if ok else 'Error'}: {msg}")
            finally:
                self._warp_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _reconnect_warp_clicked(self) -> None:
        if self._warp_busy:
            return
        self._warp_busy = True
        self._append_log("[WARP] Reconnecting WARP for a fresh IP...")
        self.warp_status_label.configure(text="Reconnecting...", bg="#0284C7")

        def worker() -> None:
            try:
                ok, msg = warp_reconnect()
                status, _ = get_warp_status()
                self.root.after(0, self._apply_warp_status_ui, status)
                self.root.after(
                    0,
                    self._append_log,
                    f"[WARP] Reconnected (New IP): {msg}" if ok else f"[WARP] Reconnect failed: {msg}",
                )
            finally:
                self._warp_busy = False

        threading.Thread(target=worker, daemon=True).start()

    def _copy_sheet_script(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(GOOGLE_APPS_SCRIPT)
        self.root.update()
        self._append_log("[Sheet] Google Apps Script copied to clipboard.")
        messagebox.showinfo(
            "Script Copied",
            "Google Apps Script copied!\n\n"
            "1. Open Google Sheet -> Extensions -> Apps Script\n"
            "2. Paste the script and Save\n"
            "3. Deploy -> New deployment -> Web app (Anyone)\n"
            "4. Paste the Web App URL here and click Test Connection.",
        )

    def _test_sheet_connection(self) -> None:
        url = self.sheet_url_var.get().strip()
        if not url:
            messagebox.showinfo("Google Sheet", "Paste your Google Apps Script Web App URL first.")
            return

        self._append_log("[Sheet] Testing connection...")
        self._save_ui_settings()

        def worker() -> None:
            ok, msg = verify_google_sheet_connection(url)
            self.root.after(0, self._append_log, f"[Sheet] {msg}")
            if ok:
                self._run_status_override = ("Sheet Connected", "#065F46")
                self.root.after(0, self.refresh_status)
                self.root.after(0, lambda: messagebox.showinfo("Google Sheet", msg))
            else:
                self._run_status_override = ("Sheet Error", "#DC2626")
                self.root.after(0, self.refresh_status)
                self.root.after(0, lambda: messagebox.showerror("Google Sheet Error", msg))

        threading.Thread(target=worker, daemon=True).start()

    def _settings_path(self) -> Path:
        return AppConfig.from_env().base_dir / "profile_data" / "ui_settings.json"

    def _load_ui_settings(self) -> None:
        path = self._settings_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if data.get("sheet_url") and not self.sheet_url_var.get().strip():
            self.sheet_url_var.set(str(data["sheet_url"]))
        if data.get("new_password"):
            self.new_password_var.set(str(data["new_password"]))
        if data.get("browser") in {"Chrome", "Brave", "Edge", "Chromium"}:
            self.browser_var.set(str(data["browser"]))
        if isinstance(data.get("threads"), int):
            self.threads_var.set(max(1, min(10, data["threads"])))
        if isinstance(data.get("hidden"), bool):
            self.hidden_var.set(data["hidden"])
        if data.get("network_mode") in {"Off", "Proxy", "Free VPN", "WARP", "Proxy + WARP"}:
            self.network_mode_var.set(str(data["network_mode"]))
        if data.get("proxy"):
            self.proxy_var.set(str(data["proxy"]))
        if data.get("vpn_region"):
            self.vpn_region_var.set(str(data["vpn_region"]))
        if isinstance(data.get("auto_retry"), bool):
            self.auto_retry_var.set(data["auto_retry"])

    def _save_ui_settings(self) -> None:
        path = self._settings_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "sheet_url": self.sheet_url_var.get().strip(),
                "new_password": self.new_password_var.get().strip(),
                "browser": self.browser_var.get().strip(),
                "threads": int(self.threads_var.get()),
                "hidden": bool(self.hidden_var.get()),
                "network_mode": self.network_mode_var.get().strip(),
                "proxy": self.proxy_var.get().strip(),
                "vpn_region": self.vpn_region_var.get().strip(),
                "auto_retry": bool(self.auto_retry_var.get()),
            }
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _append_log(self, text: str) -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, text.rstrip() + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _clear_log(self) -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _open_excel_csv(self) -> None:
        csv_path = AppConfig.from_env().exports_dir / "meta_results.csv"
        if not csv_path.exists():
            messagebox.showinfo("Open Excel", f"No results saved yet at:\n{csv_path}")
            return
        os.startfile(str(csv_path))

    def _set_running_ui(self, running: bool) -> None:
        self.stop_btn.configure(state=tk.NORMAL if running else tk.DISABLED)
        self.run_all_btn.configure(state=tk.DISABLED if running else tk.NORMAL)

    def _update_queue_summary(self) -> None:
        pending = sum(1 for st, _ in self._row_states if st == "Pending")
        running = sum(1 for st, _ in self._row_states if st == "Running")
        done = sum(1 for st, _ in self._row_states if st == "✓ Done")
        errors = sum(1 for st, _ in self._row_states if st == "✗ Error")
        self.queue_summary_label.configure(
            text=f"Pending: {pending}  |  Running: {running}  |  Done: {done}  |  Error: {errors}"
        )

    def _refresh_queue_tree(self) -> None:
        for item in self.queue_tree.get_children():
            self.queue_tree.delete(item)
        for idx, (acc, (status, detail)) in enumerate(zip(self._accounts, self._row_states)):
            self.queue_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(idx + 1, acc[0], status, detail),
            )
        self._update_queue_summary()

    def _update_row_state(self, idx: int, status: str, detail: str = "") -> None:
        if 0 <= idx < len(self._row_states):
            old_status, old_detail = self._row_states[idx]
            new_detail = detail if detail else old_detail
            self._row_states[idx] = (status, new_detail)
            if self.queue_tree.exists(str(idx)):
                self.queue_tree.item(
                    str(idx),
                    values=(idx + 1, self._accounts[idx][0], status, new_detail),
                )
            self._update_queue_summary()

    def _on_queue_select(self, _event: object) -> None:
        sel = self.queue_tree.selection()
        if sel:
            self._account_index = int(sel[0])
            self._show_current_account()

    def refresh_status(self) -> None:
        config = AppConfig.from_env()
        profile_exists = config.profile_dir.exists() and any(config.profile_dir.iterdir())
        export_count = (
            len(list(config.exports_dir.glob("meta_ai_chat_*")))
            if config.exports_dir.exists()
            else 0
        )
        if self._run_status_override is not None:
            text, color = self._run_status_override
            self.status_badge.configure(text=text, bg=color)
        elif profile_exists:
            self.status_badge.configure(text="Session Saved", bg="#065F46")
        else:
            self.status_badge.configure(text="Ready", bg="#1D4ED8")
        self.profile_label.configure(
            text=f"Profile: {config.profile_dir}  |  Exports: {export_count}"
        )

    def _show_current_account(self) -> None:
        if not self._accounts:
            return
        self._account_index = max(0, min(self._account_index, len(self._accounts) - 1))
        identifier, password, two_fa = self._accounts[self._account_index]
        self.identifier_var.set(identifier)
        self.password_var.set(password)
        self.two_fa_var.set(two_fa)

    def _load_bulk_accounts(self, reformat: bool = True) -> None:
        raw = self.bulk_text.get("1.0", tk.END)
        accounts = parse_bulk_credentials(raw)
        self._accounts = accounts
        self._row_states = [("Pending", "-") for _ in accounts]
        if not accounts:
            self._refresh_queue_tree()
            return
        if self._account_index >= len(accounts):
            self._account_index = 0
        if reformat:
            formatted = format_credentials_text(accounts)
            self.bulk_text.delete("1.0", tk.END)
            self.bulk_text.insert("1.0", formatted)
        self._refresh_queue_tree()
        self._show_current_account()

    def _prev_account(self) -> None:
        if not self._accounts:
            self._load_bulk_accounts(reformat=False)
        if self._accounts:
            self._account_index = (self._account_index - 1) % len(self._accounts)
            self._show_current_account()

    def _next_account(self) -> None:
        if not self._accounts:
            self._load_bulk_accounts(reformat=False)
        if self._accounts:
            self._account_index = (self._account_index + 1) % len(self._accounts)
            self._show_current_account()

    def _clear_bulk_accounts(self) -> None:
        self.bulk_text.delete("1.0", tk.END)
        self._accounts = []
        self._row_states = []
        self._account_index = 0
        self.identifier_var.set("")
        self.password_var.set("")
        self.two_fa_var.set("")
        self._refresh_queue_tree()

    def _format_from_identifier_box(self) -> None:
        raw = self.identifier_var.get()
        if any(sep in raw for sep in ("|", "\t", ":", ";", ",", "\n")):
            identifier, password, two_fa = parse_credentials(raw)
            self.identifier_var.set(identifier)
            if password:
                self.password_var.set(password)
            if two_fa:
                self.two_fa_var.set(two_fa)

    def _compute_tile_rect(self, slot_idx: int, total_slots: int) -> str:
        """Compute 'x,y,w,h' so all active browser windows tile neatly across the screen."""
        screen_w = max(800, self.root.winfo_screenwidth())
        screen_h = max(600, self.root.winfo_screenheight() - 48)
        cols = max(1, min(total_slots, math.ceil(math.sqrt(total_slots * (screen_w / screen_h)))))
        rows = max(1, math.ceil(total_slots / cols))
        col = slot_idx % cols
        row = (slot_idx // cols) % rows
        w = max(360, screen_w // cols)
        h = max(420, screen_h // rows)
        x = col * (screen_w // cols)
        y = row * (screen_h // rows)
        return f"{x},{y},{w},{h}"

    def _build_open_args(
        self,
        identifier: str,
        password: str,
        two_fa: str,
        auto_close: bool = False,
        win_rect: str = "",
    ) -> list[str]:
        new_password = self.new_password_var.get().strip()
        browser = self.browser_var.get().strip().lower() or "chrome"
        sheet_url = self.sheet_url_var.get().strip()

        args = ["open", "--browser", browser]
        if identifier:
            args.extend(["--identifier", identifier])
        if password:
            args.extend(["--password", password])
        if two_fa:
            args.extend(["--two-fa", two_fa])
        if new_password:
            args.extend(["--new-password", new_password])
        if sheet_url:
            args.extend(["--sheet-url", sheet_url])

        net_label = self.network_mode_var.get().strip().lower()
        net_cli = {
            "off": "off",
            "proxy": "proxy",
            "free vpn": "vpn",
            "warp": "warp",
            "proxy + warp": "proxy+warp",
        }.get(net_label, "off")
        args.extend(["--network", net_cli])
        proxy_val = self.proxy_var.get().strip()
        if proxy_val:
            args.extend(["--proxy", proxy_val])
        region_val = self.vpn_region_var.get().strip()
        if region_val:
            args.extend(["--vpn-region", region_val])

        if self.hidden_var.get():
            args.append("--headless")
        elif win_rect:
            args.extend(["--win-rect", win_rect])
        if self.portrait_var.get():
            args.append("--portrait")
        args.append("--fresh" if self.fresh_var.get() else "--persistent")
        if auto_close:
            args.append("--auto-close")
        return args

    def _drain_ui_queue(self) -> None:
        """Drain all row/badge status updates first, then batch log lines."""
        try:
            while True:
                try:
                    item = self._status_queue.get_nowait()
                except queue.Empty:
                    break
                kind = item[0]
                if kind == "row":
                    _, idx, status, detail = item
                    self._update_row_state(idx, status, detail)
                elif kind == "badge":
                    _, text, color = item
                    self._run_status_override = (text, color)
                    self.refresh_status()

            processed = 0
            while processed < 400:
                try:
                    item = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                kind = item[0]
                if kind == "log":
                    _, text = item
                    self._append_log(text)
                processed += 1

            if self._run_timer_active and self._run_started_at is not None:
                elapsed = max(0, int(time.monotonic() - self._run_started_at))
                hrs, rem = divmod(elapsed, 3600)
                mins, secs = divmod(rem, 60)
                self.run_time_label.configure(text=f"Run Time: {hrs:02d}:{mins:02d}:{secs:02d}")
        except Exception:
            pass
        finally:
            try:
                self.root.after(80, self._drain_ui_queue)
            except Exception:
                pass

    def _sync_queue_display(self) -> None:
        """Re-sync visible Treeview rows and summary when window is restored from minimize."""
        for idx, (status, detail) in enumerate(self._row_states):
            if idx < len(self._accounts) and self.queue_tree.exists(str(idx)):
                self.queue_tree.item(
                    str(idx),
                    values=(idx + 1, self._accounts[idx][0], status, detail),
                )
        self._update_queue_summary()

    def _run_account_worker(self, idx: Optional[int], args: list[str], tag: str) -> None:
        if self._stop_requested:
            return
        if idx is not None:
            self._status_queue.put(("row", idx, "Running", "Opening..."))

        result_notes: list[str] = []
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, *args]
        else:
            cmd = [sys.executable, "-m", "meta_ai_tool", *args]
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            with self._procs_lock:
                self._active_procs.add(proc)

            assert proc.stdout is not None
            for line in proc.stdout:
                stripped = line.strip()
                if "Status: Error -" in stripped:
                    err_msg = stripped.split("Status: Error -", 1)[1].strip()
                    result_notes.append(f"✗ {err_msg}")
                    self._status_queue.put(("badge", f"✗ {err_msg[:30]}", "#DC2626"))
                elif "Insta not found" in stripped:
                    result_notes.append("Insta ✗")
                    self._status_queue.put(("badge", "Insta ✗", "#92400E"))
                elif "Insta removed" in stripped:
                    result_notes.append("Insta ✓")
                elif "Password changed" in stripped:
                    result_notes.append("Pass ✓")
                elif "Old 2FA OK" in stripped:
                    result_notes.append("Old 2FA ✓")
                    self._status_queue.put(("badge", "Old 2FA ✓", "#065F46"))
                elif "New 2FA OK" in stripped:
                    result_notes.append("New 2FA ✓")
                    self._status_queue.put(("badge", "New 2FA ✓", "#065F46"))
                self._ui_queue.put(("log", f"[{tag}] {stripped}"))

            code = proc.wait()
            with self._procs_lock:
                self._active_procs.discard(proc)

            summary = " | ".join(dict.fromkeys(result_notes)) or f"Exit {code}"
            if idx is not None:
                has_error = code != 0 or any(n.startswith("✗") for n in result_notes)
                final_status = "✗ Error" if has_error else "✓ Done"
                self._status_queue.put(("row", idx, final_status, summary))
            self._ui_queue.put(("log", f"[{tag}] Finished (code {code})"))
        except Exception as exc:
            if idx is not None:
                self._status_queue.put(("row", idx, "✗ Error", str(exc)[:30]))
            self._ui_queue.put(("log", f"[{tag}] [Error] {exc}"))

    def _prune_succeeded_accounts(self) -> tuple[int, int]:
        """Remove all accounts marked '✓ Done' from the queue and Bulk Accounts box."""
        while True:
            try:
                item = self._status_queue.get_nowait()
            except queue.Empty:
                break
            if item[0] == "row":
                _, r_idx, r_status, r_detail = item
                self._update_row_state(r_idx, r_status, r_detail)

        kept_accounts: list[tuple[str, str, str]] = []
        kept_states: list[tuple[str, str]] = []
        removed = 0
        for acc, state in zip(self._accounts, self._row_states):
            if state[0] == "✓ Done":
                removed += 1
            else:
                kept_accounts.append(acc)
                kept_states.append(state)

        if removed > 0:
            self._accounts = kept_accounts
            self._row_states = kept_states
            self._account_index = 0
            self.bulk_text.delete("1.0", tk.END)
            if kept_accounts:
                self.bulk_text.insert("1.0", format_credentials_text(kept_accounts))
                self._show_current_account()
            else:
                self.identifier_var.set("")
                self.password_var.set("")
                self.two_fa_var.set("")
            self._refresh_queue_tree()
        return removed, len(kept_accounts)

    def _run_ui_sync(self, fn: Any) -> Any:
        """Execute a callable on the Tkinter main thread and return its result."""
        done = threading.Event()
        box: dict[str, Any] = {}

        def _call() -> None:
            try:
                box["val"] = fn()
            finally:
                done.set()

        self.root.after(0, _call)
        done.wait(timeout=10.0)
        return box.get("val")

    def start_browser(self) -> None:
        if not self.new_password_var.get().strip():
            messagebox.showwarning("New Password Required", "Please enter New Password first!")
            return
        if self.bulk_text.get("1.0", tk.END).strip() and not self._accounts:
            self._load_bulk_accounts(reformat=False)
        self._format_from_identifier_box()

        identifier = self.identifier_var.get().strip()
        password = self.password_var.get().strip()
        two_fa = self.two_fa_var.get().strip()
        idx = self._account_index if self._accounts else None

        args = self._build_open_args(identifier, password, two_fa, auto_close=False)
        self._stop_requested = False
        self._run_started_at = time.monotonic()
        self._run_timer_active = True
        self._save_ui_settings()
        self._run_status_override = None
        self._set_running_ui(True)
        tag = f"#{idx + 1} {identifier}" if idx is not None else (identifier or "Single")

        def _is_warp_enabled() -> bool:
            return self.network_mode_var.get().strip().lower() in {"warp", "proxy + warp", "proxy+warp"}

        def _connect_warp_for_login(reason: str = "login") -> None:
            if not _is_warp_enabled() or not find_warp_cli():
                return
            self._status_queue.put(("badge", "WARP Connecting...", "#0284C7"))
            cur_status, _ = get_warp_status()
            if cur_status.lower() == "connected":
                self._ui_queue.put(("log", f"[WARP] Reconnecting WARP for fresh IP ({reason})..."))
                ok, msg = warp_reconnect()
            else:
                self._ui_queue.put(("log", f"[WARP] Connecting WARP ({reason})..."))
                ok, msg = warp_connect()
            status, _ = get_warp_status()
            self.root.after(0, self._apply_warp_status_ui, status)
            self._ui_queue.put(("log", f"[WARP] {'Connected: ' + msg if ok else 'Warning: ' + msg}"))
            if ok:
                time.sleep(1.2)

        def _disconnect_warp_after_login(reason: str = "done") -> None:
            if not _is_warp_enabled() or not find_warp_cli():
                return
            ok, msg = warp_disconnect()
            status, _ = get_warp_status()
            self.root.after(0, self._apply_warp_status_ui, status)
            self._ui_queue.put(("log", f"[WARP] Disconnected ({reason}): {msg}" if ok else f"[WARP] Disconnect note: {msg}"))

        def run_single() -> None:
            _connect_warp_for_login("single")
            try:
                self._run_account_worker(idx, args, tag)
            finally:
                _disconnect_warp_after_login("single")
            removed, remaining = self._run_ui_sync(self._prune_succeeded_accounts) or (0, len(self._accounts))
            if removed > 0:
                self._ui_queue.put(("log", f"[Queue] Removed {removed} succeeded account ({remaining} remaining)."))
            with self._procs_lock:
                still_running = len(self._active_procs) > 0
            if not still_running:
                self._run_timer_active = False
                self.root.after(0, self._set_running_ui, False)
                self.root.after(0, self.refresh_status)

        threading.Thread(target=run_single, daemon=True).start()

    def run_all_accounts(self) -> None:
        if not self.new_password_var.get().strip():
            messagebox.showwarning("New Password Required", "Please enter New Password first!")
            return
        if self.bulk_text.get("1.0", tk.END).strip() and not self._accounts:
            self._load_bulk_accounts(reformat=False)
        if not self._accounts:
            messagebox.showinfo("No Accounts", "Please paste accounts in Bulk Accounts first.")
            return

        try:
            threads = max(1, min(10, int(self.threads_var.get())))
        except Exception:
            threads = 1

        self._stop_requested = False
        self._run_started_at = time.monotonic()
        self._run_timer_active = True
        self._save_ui_settings()
        self._run_status_override = ("Running Batch", "#1D4ED8")
        self.refresh_status()
        self._set_running_ui(True)
        self._append_log(f"--- Starting batch: {len(self._accounts)} accounts | {threads} threads ---")

        def batch_runner() -> None:
            def run_round(accounts_snapshot: list[tuple[str, str, str]]) -> None:
                with ThreadPoolExecutor(max_workers=threads) as pool:
                    futures = []
                    for idx, (identifier, password, two_fa) in enumerate(accounts_snapshot):
                        if self._stop_requested:
                            break
                        rect = (
                            self._compute_tile_rect(idx % threads, threads)
                            if threads > 1 and not self.hidden_var.get()
                            else ""
                        )
                        args = self._build_open_args(
                            identifier,
                            password,
                            two_fa,
                            auto_close=True,
                            win_rect=rect,
                        )
                        tag = f"#{idx + 1} {identifier}"
                        futures.append(pool.submit(self._run_account_worker, idx, args, tag))
                    self._batch_futures = futures
                    for fut in futures:
                        if self._stop_requested:
                            fut.cancel()
                            continue
                        try:
                            fut.result()
                        except Exception:
                            pass

            warp_active = self.network_mode_var.get().strip().lower() in {"warp", "proxy + warp", "proxy+warp"} and bool(find_warp_cli())

            def connect_warp_round(label: str) -> None:
                if not warp_active:
                    return
                self._status_queue.put(("badge", "WARP Connecting...", "#0284C7"))
                cur_status, _ = get_warp_status()
                if cur_status.lower() == "connected":
                    self._ui_queue.put(("log", f"[WARP] Reconnecting WARP for fresh IP ({label})..."))
                    ok, msg = warp_reconnect()
                else:
                    self._ui_queue.put(("log", f"[WARP] Connecting WARP ({label})..."))
                    ok, msg = warp_connect()
                status, _ = get_warp_status()
                self.root.after(0, self._apply_warp_status_ui, status)
                self._ui_queue.put(("log", f"[WARP] {'Connected: ' + msg if ok else 'Warning: ' + msg}"))

            def disconnect_warp_round(label: str) -> None:
                if not warp_active:
                    return
                ok, msg = warp_disconnect()
                status, _ = get_warp_status()
                self.root.after(0, self._apply_warp_status_ui, status)
                self._ui_queue.put(("log", f"[WARP] Disconnected after {label}: {msg}" if ok else f"[WARP] Disconnect note: {msg}"))

            connect_warp_round("Round 1")
            try:
                run_round(list(self._accounts))
            finally:
                disconnect_warp_round("Round 1")
            removed, remaining = self._run_ui_sync(self._prune_succeeded_accounts) or (0, len(self._accounts))
            if removed > 0:
                self._ui_queue.put(("log", f"[Queue] Removed {removed} succeeded account(s); {remaining} remaining."))

            if not self._stop_requested and self.auto_retry_var.get() and remaining > 0:
                for retry_round in range(1, 3):
                    if self._stop_requested or remaining == 0:
                        break
                    connect_warp_round(f"Retry #{retry_round}")
                    self._ui_queue.put(("log", f"--- Auto-Retry Round {retry_round}: {remaining} failed account(s) ---"))
                    self._status_queue.put(("badge", f"Retry #{retry_round} ({remaining})", "#D97706"))

                    def _prep_retry() -> list[tuple[str, str, str]]:
                        self._row_states = [("Pending", "Retrying...") for _ in self._accounts]
                        self._refresh_queue_tree()
                        return list(self._accounts)

                    retry_snapshot = self._run_ui_sync(_prep_retry) or []
                    if not retry_snapshot:
                        disconnect_warp_round(f"Retry #{retry_round}")
                        break
                    try:
                        run_round(retry_snapshot)
                    finally:
                        disconnect_warp_round(f"Retry #{retry_round}")
                    removed, remaining = self._run_ui_sync(self._prune_succeeded_accounts) or (0, len(self._accounts))
                    if removed > 0:
                        self._ui_queue.put(
                            ("log", f"[Queue] Retry #{retry_round}: removed {removed} succeeded; {remaining} remaining.")
                        )

            self._batch_futures = []
            self._run_timer_active = False
            self._run_status_override = (
                ("Stopped", "#92400E") if self._stop_requested else ("Batch Done", "#065F46")
            )
            self.root.after(0, self._set_running_ui, False)
            self.root.after(0, self.refresh_status)
            self.root.after(
                0,
                self._append_log,
                "--- Batch stopped ---" if self._stop_requested else "--- Batch completed ---",
            )

        threading.Thread(target=batch_runner, daemon=True).start()

    def stop_process(self) -> None:
        self._stop_requested = True
        self._run_timer_active = False
        for fut in list(self._batch_futures):
            try:
                fut.cancel()
            except Exception:
                pass

        with self._procs_lock:
            procs = list(self._active_procs)
        for proc in procs:
            if proc.poll() is None:
                try:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            check=False,
                        )
                    else:
                        proc.terminate()
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        self._run_status_override = ("Stopped", "#92400E")
        self._set_running_ui(False)
        self.refresh_status()
        if procs:
            self._append_log(f"[Stopped {len(procs)} active browser process(es).]")
        else:
            self._append_log("[Stop requested.]")

    def reset_session(self) -> None:
        with self._procs_lock:
            busy = len(self._active_procs) > 0
        if busy:
            messagebox.showwarning("Busy", "Stop active processes before resetting.")
            return
        config = AppConfig.from_env()
        if not config.profile_dir.exists():
            messagebox.showinfo("Reset Session", "No saved profile found.")
            return
        if not messagebox.askyesno("Reset Session", f"Delete saved profile at:\n{config.profile_dir}?"):
            return
        shutil.rmtree(config.profile_dir)
        self._append_log("Single-account profile cleared.")
        self.refresh_status()

    def _on_close(self) -> None:
        self._save_ui_settings()
        self.stop_process()
        self.root.destroy()

    def _check_for_updates(self, silent: bool = False) -> None:
        if not silent:
            self._append_log("[Update] Checking for updates...")

        def worker() -> None:
            info, msg = fetch_update_info()

            def handle() -> None:
                if info is None:
                    if not silent:
                        self._append_log(f"[Update] {msg}")
                        messagebox.showinfo("Update Check", msg)
                    return
                if not is_newer_version(info.version, __version__):
                    if not silent:
                        up_msg = f"You already have the latest version (v{__version__})."
                        self._append_log(f"[Update] {up_msg}")
                        messagebox.showinfo("Update Check", up_msg)
                    return
                self._show_update_popup(info)

            self.root.after(0, handle)

        threading.Thread(target=worker, daemon=True).start()

    def _show_update_popup(self, info: UpdateInfo) -> None:
        win = tk.Toplevel(self.root)
        win.title("Update Available")
        win.geometry("420x250")
        win.resizable(False, False)
        win.configure(bg="#0F172A")
        win.transient(self.root)
        win.grab_set()

        card = tk.Frame(win, bg="#1E293B", padx=18, pady=16)
        card.pack(fill=tk.BOTH, expand=True, padx=14, pady=14)

        tk.Label(
            card,
            text=f"New Update Available: v{info.version}",
            font=("Segoe UI", 12, "bold"),
            fg="#F8FAFC",
            bg="#1E293B",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            card,
            text=f"Current: v{__version__}  →  New: v{info.version}",
            font=("Segoe UI", 9),
            fg="#38BDF8",
            bg="#1E293B",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        notes_text = info.notes or "New features and bug fixes are ready."
        tk.Label(
            card,
            text=notes_text,
            font=("Segoe UI", 9),
            fg="#CBD5E1",
            bg="#1E293B",
            anchor="w",
            justify=tk.LEFT,
            wraplength=350,
        ).pack(fill=tk.X, pady=(0, 12))

        status_lbl = tk.Label(
            card,
            text="",
            font=("Segoe UI", 8, "bold"),
            fg="#FBBF24",
            bg="#1E293B",
            anchor="w",
        )
        status_lbl.pack(fill=tk.X, pady=(0, 8))

        btn_frame = tk.Frame(card, bg="#1E293B")
        btn_frame.pack(fill=tk.X, side=tk.BOTTOM)

        def do_update() -> None:
            upd_btn.configure(state=tk.DISABLED, text="Updating...")
            later_btn.configure(state=tk.DISABLED)
            status_lbl.configure(text="Downloading update, please wait...")

            def dl_worker() -> None:
                ok, msg = download_and_apply_update(
                    info,
                    on_progress=lambda m: self.root.after(0, lambda: status_lbl.configure(text=m)),
                )

                def done() -> None:
                    if ok:
                        self._append_log(f"[Update] {msg}")
                        win.destroy()
                        self._on_close()
                    else:
                        upd_btn.configure(state=tk.NORMAL, text="Update Now")
                        later_btn.configure(state=tk.NORMAL)
                        status_lbl.configure(text=msg, fg="#F87171")

                self.root.after(0, done)

            threading.Thread(target=dl_worker, daemon=True).start()

        upd_btn = tk.Button(
            btn_frame,
            text="Update Now",
            command=do_update,
            font=("Segoe UI", 9, "bold"),
            bg="#059669",
            fg="#F8FAFC",
            activebackground="#047857",
            activeforeground="#F8FAFC",
            relief=tk.FLAT,
            padx=14,
            pady=6,
            cursor="hand2",
        )
        upd_btn.pack(side=tk.LEFT)

        later_btn = tk.Button(
            btn_frame,
            text="Later",
            command=win.destroy,
            font=("Segoe UI", 9),
            bg="#334155",
            fg="#F8FAFC",
            activebackground="#475569",
            activeforeground="#F8FAFC",
            relief=tk.FLAT,
            padx=14,
            pady=6,
            cursor="hand2",
        )
        later_btn.pack(side=tk.RIGHT)


def launch_ui() -> None:
    """Launch the Tkinter desktop UI after HWID license verification."""
    from meta_ai_tool.license_auth import run_license_login

    if not run_license_login():
        return
    root = tk.Tk()
    MetaAILauncherUI(root)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {"open", "chat", "status", "reset", "version"}:
        from meta_ai_tool.cli import app

        app()
    else:
        launch_ui()
