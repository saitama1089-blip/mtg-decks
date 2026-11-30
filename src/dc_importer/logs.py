"""Readable progress lines on the console (and optionally a file) for every command."""

import logging
import sys
from pathlib import Path

log = logging.getLogger("dc_importer")


class _Format(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        if record.levelno >= logging.WARNING:
            stamp, _, message = line.partition(" ")
            return f"{stamp} {record.levelname}: {message}"
        return line


def configure_logging(verbose: bool = False, log_file: Path | None = None):
    """INFO shows each listing page, event, and deck; --verbose adds every request and wait."""
    if hasattr(sys.stderr, "reconfigure"):
        # A redirected Windows console may not be UTF-8; never fail on a deck or player name.
        sys.stderr.reconfigure(errors="backslashreplace")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(_Format("%(asctime)s %(message)s", "%H:%M:%S"))
    log.handlers = handlers
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False


def duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{secs:02d}s"
