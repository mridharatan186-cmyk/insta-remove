"""Professional CLI entry point for the single-account Meta AI tool."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from meta_ai_tool import __version__
from meta_ai_tool.config import AppConfig
from meta_ai_tool.exporter import ChatTurn, append_result_csv, export_session
from meta_ai_tool.logger import setup_logger
from meta_ai_tool.session import MetaAISession, SessionError
from meta_ai_tool.sheets import send_to_google_sheet

app = typer.Typer(
    name="meta-ai",
    help="Professional single-account launcher and CLI companion for Meta AI.",
    add_completion=False,
    no_args_is_help=True,
)
console = Console()


def _load_runtime(verbose: bool = False) -> tuple[AppConfig, object]:
    config = AppConfig.from_env()
    logger = setup_logger(config.logs_dir, verbose=verbose)
    return config, logger


@app.command()
def version() -> None:
    """Show the installed version of meta-ai-tool."""
    console.print(f"[bold cyan]meta-ai-tool[/bold cyan] v{__version__}")


@app.command()
def status() -> None:
    """Show single-account profile, logs, and export status."""
    config = AppConfig.from_env()
    profile_exists = config.profile_dir.exists() and any(config.profile_dir.iterdir())
    export_count = (
        len(list(config.exports_dir.glob("meta_ai_chat_*")))
        if config.exports_dir.exists()
        else 0
    )

    table = Table(title="Meta AI Single-Account Status", show_header=True, header_style="bold cyan")
    table.add_column("Setting", style="bold")
    table.add_column("Value")

    table.add_row("Target URL", config.meta_ai_url)
    table.add_row("Account Mode", "Single Persistent Account (primary_account)")
    table.add_row("Profile Directory", str(config.profile_dir))
    table.add_row(
        "Session Saved",
        "[green]Yes[/green]" if profile_exists else "[yellow]Not yet (run 'meta-ai open' to sign in)[/yellow]",
    )
    table.add_row("Logs Directory", str(config.logs_dir))
    table.add_row("Exports Directory", f"{config.exports_dir} ({export_count} files)")

    console.print(table)


@app.command()
def open(
    url: Optional[str] = typer.Option(None, "--url", "-u", help="Target URL to open (overrides META_AI_URL)."),
    identifier: Optional[str] = typer.Option(
        None,
        "--identifier",
        "-i",
        help="Mobile number or email address to fill and continue.",
    ),
    password: Optional[str] = typer.Option(
        None,
        "--password",
        "-p",
        help="Account password to fill and continue.",
    ),
    two_fa: Optional[str] = typer.Option(
        None,
        "--two-fa",
        "--2fa",
        help="2FA Base32 secret key or 6-digit code.",
    ),
    new_password: Optional[str] = typer.Option(
        None,
        "--new-password",
        help="New password to set on Accounts Center after login.",
    ),
    portrait: bool = typer.Option(False, "--portrait", "-P", help="Open browser in portrait window (430x860)."),
    headless: bool = typer.Option(False, "--headless", "-H", help="Run browser in hidden/headless mode."),
    win_rect: Optional[str] = typer.Option(None, "--win-rect", help="Window tile 'x,y,w,h'."),
    fresh: bool = typer.Option(
        True,
        "--fresh/--persistent",
        help="Open a fresh clean browser profile each time (default) or reuse saved profile.",
    ),
    browser: str = typer.Option(
        "chromium",
        "--browser",
        "-b",
        help="Browser engine to launch: chromium, chrome, brave, or edge.",
    ),
    sheet_url: Optional[str] = typer.Option(
        None,
        "--sheet-url",
        help="Optional Google Apps Script Web App URL to log account results.",
    ),
    network: str = typer.Option(
        "off",
        "--network",
        help="Network mode for number Continue step: off, proxy, vpn, or warp.",
    ),
    proxy: Optional[str] = typer.Option(
        None,
        "--proxy",
        help="Proxy 'host:port' or 'host:port:user:pass'.",
    ),
    vpn_region: str = typer.Option(
        "Auto",
        "--vpn-region",
        help="Free VPN region (Auto, US, UK, DE, SG, IN, CA, NL, JP).",
    ),
    auto_close: bool = typer.Option(
        False,
        "--auto-close",
        help="Close browser automatically after automation steps finish (used in batch mode).",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging."),
) -> None:
    """Open Meta AI in a persistent or fresh browser window."""
    config, logger = _load_runtime(verbose=verbose)
    config = AppConfig(
        base_dir=config.base_dir,
        profile_dir=config.profile_dir,
        logs_dir=config.logs_dir,
        exports_dir=config.exports_dir,
        meta_ai_url=url.strip() if url else config.meta_ai_url,
        headless=headless or config.headless,
        portrait=portrait or config.portrait,
        fresh=fresh,
        browser=browser.strip().lower() or config.browser,
        win_rect=(win_rect or "").strip(),
        network_mode=network.strip().lower() or "off",
        proxy=(proxy or "").strip(),
        vpn_region=vpn_region.strip() or "Auto",
        timeout_ms=config.timeout_ms,
        slow_mo_ms=config.slow_mo_ms,
    )
    console.print(
        Panel.fit(
            f"[bold cyan]Opening Meta AI[/bold cyan]\n"
            f"URL: [link={config.meta_ai_url}]{config.meta_ai_url}[/link]\n"
            f"Profile: [dim]{config.profile_dir}[/dim]\n\n"
            "Sign in once if prompted. Close the browser window or press [bold]Ctrl+C[/bold] to exit.",
            title="Meta AI Launcher",
        )
    )

    try:
        with MetaAISession(config, logger) as session:
            session.navigate()
            session.accept_cookies_if_shown(timeout_ms=400)
            session.click_use_mobile_or_email()
            if identifier:
                session.submit_mobile_or_email(identifier)
            if password:
                session.submit_password(password)

            if session.last_error in {"Account not found", "Rate limit: Try again later", "No password option"}:
                err_label = session.last_error
                console.print(f"[red]Status: Error - {err_label}[/red]")
                csv_path = append_result_csv(
                    config.exports_dir,
                    number=identifier or "",
                    new_password=password or "",
                    two_fa=two_fa or "",
                    insta_status=f"✗ {err_label}",
                    two_fa_status="✗ None",
                    details=f"✗ {err_label}",
                )
                console.print(f"[dim]Saved Excel/CSV: {csv_path}[/dim]")
                if not auto_close:
                    session.wait_until_closed()
                return

            if two_fa:
                session.click_two_factor_next()
                if not session.submit_two_factor_code(two_fa) and session.last_error:
                    console.print(f"[red]Status: Error - {session.last_error}[/red]")
                    append_result_csv(
                        config.exports_dir,
                        number=identifier or "",
                        new_password=password or "",
                        two_fa=two_fa or "",
                        insta_status="✗ Error",
                        two_fa_status="✗ Invalid 2FA",
                        details=f"✗ {session.last_error}",
                    )
                    if not auto_close:
                        session.wait_until_closed()
                    return
            if identifier or password or two_fa:
                session.accept_cookies_if_shown(timeout_ms=400)
                session.click_save_login_info()
                session.accept_cookies_if_shown(timeout_ms=400)
                accounts_page = session.open_accounts_center_in_new_tab(
                    "https://accountscenter.meta.com/manage"
                )
                if password:
                    insta_status = "✗ Insta not found"
                    two_fa_status = "✗ None"
                    details_parts: list[str] = []
                    moved = session.move_instagram_out_of_meta_account(
                        accounts_page,
                        password,
                        new_password=new_password or "",
                    )
                    if session.last_error:
                        insta_status = "✗ Error"
                        details_parts.append(session.last_error)
                        console.print(f"[red]Status: Error - {session.last_error}[/red]")
                    elif not moved:
                        console.print("[yellow]Status: Insta not found[/yellow]")
                    else:
                        insta_status = "✓ Insta removed"
                        console.print("[green]Status: Insta removed[/green]")

                    saved_password = password
                    saved_two_fa = two_fa or ""
                    password_confirmed = False
                    if new_password and not session.last_error:
                        session.last_error = None
                        pw_page = session.open_accounts_center_in_new_tab(
                            "https://accountscenter.meta.com/password_and_security/password/change"
                        )
                        changed = session.change_meta_password(
                            pw_page,
                            current_password=password,
                            new_password=new_password,
                        )
                        if changed:
                            saved_password = new_password
                            password_confirmed = True
                            details_parts.append("✓ OK")
                            console.print("[green]Status: Password changed[/green]")
                        elif session.last_error:
                            details_parts.append(f"✗ {session.last_error}")
                            console.print(f"[red]Status: Error - {session.last_error}[/red]")

                        tf_page = session.open_accounts_center_in_new_tab(
                            "https://accountscenter.meta.com/password_and_security/two_factor"
                        )
                        if session.check_two_factor_status(tf_page):
                            two_fa_status = "✓ Old 2FA OK"
                            console.print("[green]Status: Old 2FA OK[/green]")
                        else:
                            new_secret = session.setup_new_two_factor(tf_page)
                            if new_secret:
                                saved_two_fa = new_secret
                                two_fa_status = "✓ New 2FA OK"
                                console.print(f"[green]Status: New 2FA OK ({new_secret})[/green]")

                    is_account_ok = (
                        not session.last_error
                        and insta_status != "✗ Error"
                        and (password_confirmed or not new_password)
                    )
                    csv_path = append_result_csv(
                        config.exports_dir,
                        number=identifier or "",
                        new_password=saved_password,
                        two_fa=saved_two_fa,
                        insta_status=insta_status,
                        two_fa_status=two_fa_status,
                        details="; ".join(details_parts),
                    )
                    console.print(f"[dim]Saved Excel/CSV: {csv_path}[/dim]")
                    if sheet_url and sheet_url.strip() and is_account_ok:
                        ok, msg = send_to_google_sheet(
                            sheet_url.strip(),
                            number=identifier or "",
                            new_password=saved_password,
                            two_fa=saved_two_fa,
                            time_str=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            insta_status=insta_status,
                            two_fa_status=two_fa_status,
                            details="; ".join(details_parts),
                            is_ok=is_account_ok,
                        )
                        if ok:
                            console.print("[green]Saved to Google Sheet[/green]")
                        else:
                            console.print(f"[yellow]Google Sheet error: {msg}[/yellow]")
            if auto_close:
                session.page.wait_for_timeout(1_500)
            else:
                session.wait_until_closed()
    except KeyboardInterrupt:
        console.print("\n[yellow]Session closed by user.[/yellow]")
    except Exception as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1)


@app.command()
def chat(
    prompt: Optional[str] = typer.Option(None, "--prompt", "-p", help="Send a single prompt and exit."),
    export: Optional[str] = typer.Option(
        None,
        "--export",
        "-e",
        help="Export conversation on exit ('md' or 'json').",
    ),
    headless: bool = typer.Option(False, "--headless", help="Run Chromium in headless mode (requires saved session)."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging."),
) -> None:
    """Start an interactive terminal chat or send a single prompt via your Meta AI account."""
    config = AppConfig.from_env()
    if headless:
        config = AppConfig(
            base_dir=config.base_dir,
            profile_dir=config.profile_dir,
            logs_dir=config.logs_dir,
            exports_dir=config.exports_dir,
            meta_ai_url=config.meta_ai_url,
            headless=True,
            timeout_ms=config.timeout_ms,
            slow_mo_ms=config.slow_mo_ms,
        )
    logger = setup_logger(config.logs_dir, verbose=verbose)
    turns: list[ChatTurn] = []

    try:
        with MetaAISession(config, logger) as session:
            session.navigate()

            if session.find_prompt_input(timeout_ms=6_000) is None:
                if config.headless:
                    raise SessionError(
                        "Chat input not found in headless mode. Run 'meta-ai open' first to sign in."
                    )
                console.print(
                    Panel(
                        "Please sign in to your Meta AI account in the opened browser window.\n"
                        "Once the chat input is visible, press [bold]Enter[/bold] here to continue.",
                        title="Login Required",
                        border_style="yellow",
                    )
                )
                Prompt.ask("Press Enter when ready", default="")

            if prompt is not None:
                with console.status("[cyan]Waiting for Meta AI response...[/cyan]"):
                    reply = session.send_prompt(prompt)
                turns.append(ChatTurn(prompt=prompt, response=reply))
                console.print(Panel(Markdown(reply), title="Meta AI", border_style="cyan"))
            else:
                console.print(
                    "[bold green]Connected.[/bold green] Type your prompt below, or type [bold]/exit[/bold] to quit."
                )
                while True:
                    user_text = Prompt.ask("\n[bold cyan]You[/bold cyan]").strip()
                    if not user_text:
                        continue
                    if user_text.lower() in {"/exit", "/quit", "exit", "quit"}:
                        break
                    with console.status("[cyan]Waiting for Meta AI response...[/cyan]"):
                        reply = session.send_prompt(user_text)
                    turns.append(ChatTurn(prompt=user_text, response=reply))
                    console.print(Panel(Markdown(reply), title="Meta AI", border_style="cyan"))

    except KeyboardInterrupt:
        console.print("\n[yellow]Chat interrupted.[/yellow]")
    except (SessionError, ValueError) as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1)

    if export and turns:
        try:
            saved_path = export_session(turns, config.exports_dir, fmt=export)
            console.print(f"[green]Conversation exported to:[/green] {saved_path}")
        except ValueError as exc:
            console.print(f"[bold red]Export error:[/bold red] {exc}")
            raise typer.Exit(code=1)


@app.command()
def reset(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
) -> None:
    """Clear the saved single-account browser profile data."""
    config = AppConfig.from_env()
    if not config.profile_dir.exists():
        console.print("[yellow]No saved profile found. Nothing to reset.[/yellow]")
        return

    if not yes:
        confirmed = Confirm.ask(
            f"Delete saved single-account profile at [bold]{config.profile_dir}[/bold]?",
            default=False,
        )
        if not confirmed:
            console.print("[dim]Reset cancelled.[/dim]")
            return

    shutil.rmtree(config.profile_dir)
    console.print("[green]Single-account profile cleared.[/green]")


@app.command()
def ui() -> None:
    """Launch the desktop GUI launcher for Meta AI Tool."""
    from meta_ai_tool.gui import launch_ui

    launch_ui()
