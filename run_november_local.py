"""Import all November 2026 events with the same CLI used by GitHub Actions."""

import argparse
import os
import sys
from datetime import date
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    launcher = argparse.ArgumentParser(description="Import or resume November 2026")
    launcher.add_argument(
        "--since",
        type=date.fromisoformat,
        default=date(2026, 11, 1),
        help="Start date within November; use the report's resume_since to continue",
    )
    launcher.add_argument("--max-decks", type=int, default=10000)
    launcher.add_argument("--max-runtime-minutes", type=int, default=180)
    launcher.add_argument("--html-cache", type=Path, help="Optional cache directory")
    launcher.add_argument("--dry-run", action="store_true", help="Preview without database writes")
    launcher.add_argument("--check", action="store_true", help="Check imports without any requests")
    launcher.add_argument("-v", "--verbose", action="store_true")
    options = launcher.parse_args(argv)
    if not date(2026, 11, 1) <= options.since < date(2026, 12, 1):
        launcher.error("--since must be a date in November 2026")
    for name in ("max_decks", "max_runtime_minutes"):
        if not 1 <= getattr(options, name) <= 10000:
            launcher.error(f"--{name.replace('_', '-')} must be between 1 and 10000")

    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root / "src"))
    try:
        from dc_importer.__main__ import main as cli_main
    except ModuleNotFoundError as error:
        print(
            f"Missing dependency: {error.name}. Run with the project's Python:\n"
            "  .\\.venv\\Scripts\\python.exe run_november_local.py",
            file=sys.stderr,
        )
        return 1
    if options.check:
        print(f"Imports verified using {sys.executable}; no requests or database writes made.")
        return 0

    report = (
        "data/november-local-preview-report.json"
        if options.dry_run
        else ("data/november-local-report.json")
    )
    arguments = [
        "scrape",
        "--since",
        options.since.isoformat(),
        "--until",
        "2026-12-01",
        "--full-window",
        "--max-decks",
        str(options.max_decks),
        "--max-runtime-minutes",
        str(options.max_runtime_minutes),
        "--report",
        report,
    ]
    if options.html_cache is not None:
        arguments.extend(["--html-cache", str(options.html_cache.resolve())])
    if options.dry_run:
        arguments.append("--dry-run")
    if options.verbose:
        arguments.append("--verbose")
    previous_directory = Path.cwd()
    try:
        os.chdir(root)
        return cli_main(arguments)
    finally:
        os.chdir(previous_directory)


if __name__ == "__main__":
    raise SystemExit(main())
