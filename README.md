# Meta AI Tool (Single-Account Edition)

A clean, professional Python CLI and browser launcher for **Meta** (`https://auth.meta.com/`), built for **one persistent account** using Playwright, Typer, and Rich.

## Features

- **Single Persistent Account**: Stores browser session state locally in `profile_data/primary_account` so you sign in once and stay signed in.
- **One-Command Launcher (`meta-ai open`)**: Opens `https://auth.meta.com/` (or any `--url`) in a dedicated Chromium window.
- **Interactive & One-Shot CLI Chat (`meta-ai chat`)**: Send prompts from your terminal, render responses in Markdown, and export sessions to `.md` or `.json`.
- **Diagnostics & Reset (`meta-ai status`, `meta-ai reset`)**: Inspect local session status, logs, and exports, or cleanly reset your saved profile.

## Setup

```powershell
cd C:\Users\poresenjit\.gemini\antigravity\scratch\meta-ai-tool
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
playwright install chromium
```

## Usage

### 1. Open Meta AI & Sign In (First Time)
```powershell
meta-ai open
```
Sign in to your Meta AI account in the browser window that opens. Your session is saved automatically in `profile_data/primary_account`.

### 2. Check Account Status
```powershell
meta-ai status
```

### 3. Chat from the Terminal
Interactive mode with Markdown export on exit:
```powershell
meta-ai chat --export md
```

One-shot prompt:
```powershell
meta-ai chat --prompt "Give me 3 Python project ideas"
```

### 4. Reset Saved Session
```powershell
meta-ai reset
```

## Configuration (Optional Environment Variables)

| Variable | Default | Description |
|---|---|---|
| `META_AI_URL` | `https://auth.meta.com/` | Target URL |
| `META_AI_PROFILE_DIR` | `./profile_data/primary_account` | Persistent Chromium profile directory |
| `META_AI_LOGS_DIR` | `./logs` | Rotating log output directory |
| `META_AI_EXPORTS_DIR` | `./exports` | Exported chat files directory |
| `META_AI_HEADLESS` | `false` | Run Chromium headlessly |
| `META_AI_TIMEOUT_MS` | `45000` | Default response timeout in milliseconds |

## Running Tests

```powershell
pytest
```
