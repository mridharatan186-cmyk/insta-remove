"""Structured logging setup using Rich and rotating file handlers."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.logging import RichHandler


def setup_logger(logs_dir: Path, verbose: bool = False) -> logging.Logger:
    """Configure and return the application logger."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("meta_ai_tool")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

    if logger.handlers:
        return logger

    console_handler = RichHandler(
        rich_tracebacks=True,
        show_path=verbose,
        markup=True,
    )
    console_handler.setLevel(logging.DEBUG if verbose else logging.WARNING)

    file_handler = RotatingFileHandler(
        logs_dir / "meta_ai_tool.log",
        maxBytes=1_048_576,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
    )

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    return logger
