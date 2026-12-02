"""Conversation export utilities for Markdown and JSON formats."""

from __future__ import annotations

import csv
import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_CSV_LOCK = threading.Lock()
RESULT_CSV_HEADERS = [
    "Number",
    "New Password",
    "2FA",
    "Time",
    "Insta Status",
    "2FA Status",
    "Details",
]


@dataclass
class ChatTurn:
    """Represents a single prompt/response exchange."""

    prompt: str
    response: str
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


def export_session(
    turns: list[ChatTurn],
    exports_dir: Path,
    fmt: str = "md",
) -> Path:
    """Export conversation turns to a timestamped Markdown or JSON file."""
    exports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    normalized_fmt = fmt.lower().strip()

    if normalized_fmt == "json":
        target = exports_dir / f"meta_ai_chat_{stamp}.json"
        payload = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "turn_count": len(turns),
            "turns": [asdict(t) for t in turns],
        }
        target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return target

    if normalized_fmt in {"md", "markdown"}:
        target = exports_dir / f"meta_ai_chat_{stamp}.md"
        lines = [
            "# Meta AI Conversation Export",
            f"- Exported: {datetime.now(timezone.utc).isoformat()}",
            f"- Turns: {len(turns)}",
            "",
        ]
        for idx, turn in enumerate(turns, start=1):
            lines.extend(
                [
                    f"## Turn {idx}",
                    f"*Timestamp:* `{turn.timestamp}`",
                    "",
                    "### Prompt",
                    turn.prompt,
                    "",
                    "### Response",
                    turn.response,
                    "",
                    "---",
                    "",
                ]
            )
        target.write_text("\n".join(lines), encoding="utf-8")
        return target

    raise ValueError(f"Unsupported export format: {fmt!r}. Use 'md' or 'json'.")


def append_result_csv(
    exports_dir: Path,
    number: str,
    new_password: str,
    two_fa: str,
    insta_status: str,
    two_fa_status: str,
    details: str = "",
    filename: str = "meta_results.csv",
) -> Path:
    """Append an account run result row to an Excel-compatible UTF-8 BOM CSV file."""
    exports_dir.mkdir(parents=True, exist_ok=True)
    target = exports_dir / filename
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with _CSV_LOCK:
        write_header = not target.exists() or target.stat().st_size == 0
        with target.open("a", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            if write_header:
                writer.writerow(RESULT_CSV_HEADERS)
            writer.writerow(
                [
                    number,
                    new_password,
                    two_fa,
                    timestamp,
                    insta_status,
                    two_fa_status,
                    details,
                ]
            )
    return target
