"""Run the October import directly from a checkout, using installed dependencies."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path


def main() -> int:
    launcher = argparse.ArgumentParser(
        description="Run (or continue) the local October 2026 import"
    )
    launcher.add_argument(
        "limit",
        nargs="?",
        type=int,
        default=10000,
        help="Maximum decks to send (default: 10000)",
    )
    launcher.add_argument("event_ids", nargs="*", type=int, help="Optional targeted event IDs")
    launcher.add_argument(
        "--since",
        default="2026-10-01",
        help="Start date; to continue a stopped run, pass the reported resume_since",
    )
    launcher.add_argument(
        "--check",
        action="store_true",
        help="Verify Python imports without importing decks or making requests",
    )
    launcher.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Also log every request and the wait before it",
    )
    options = launcher.parse_args()
    if not 1 <= options.limit <= 10000:
        launcher.error("limit must be between 1 and 10000")

    root = Path(__file__).resolve().parent
    # Direct .py invocation puts the script directory on sys.path, not src/.
    sys.path.insert(0, str(root / "src"))
    try:
        from dc_importer.__main__ import parser
        from dc_importer.logs import configure_logging
        from dc_importer.scraper import scrape, write_json
    except ModuleNotFoundError as error:
        print(
            f"Missing dependency: {error.name}. This Python ({sys.executable}) is not the "
            "project's virtual environment. Run:\n"
            "  .\\.venv\\Scripts\\python.exe run_october_local.py",
            file=sys.stderr,
        )
        return 1
    if options.check:
        print(f"Imports verified using {sys.executable}")
        print("No requests or database writes were made.")
        return 0

    os.chdir(root)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    log = root / f"data/october-local-{stamp}.log"
    args = parser().parse_args(
        [
            "scrape",
            "--since",
            options.since,
            "--until",
            "2026-11-01",
            "--max-pages",
            "500",
            "--max-events",
            "10000",
            "--max-decks",
            str(options.limit),
            "--max-requests",
            "10000",
            "--max-runtime-minutes",
            "90",
            "--report",
            "data/october-local-report.json",
            *(value for identity in options.event_ids for value in ("--event-id", str(identity))),
        ]
    )
    marker_path = root / "data/october-local-process.json"
    marker = {
        "pid": os.getpid(),
        "started_at": datetime.now(UTC).isoformat(),
        "max_decks": options.limit,
        "log": str(log),
        "status": "running",
    }
    write_json(marker_path, marker)
    # Progress appears here in the console and is also saved to the log file.
    configure_logging(options.verbose, log)
    print(f"Log file: {log}", flush=True)
    try:
        result = scrape(args)
        marker.update(
            status="completed",
            report_status=result["status"],
            ended_at=datetime.now(UTC).isoformat(),
        )
        print(
            json.dumps(
                {
                    key: result[key]
                    for key in (
                        "status",
                        "inserted",
                        "updated",
                        "unchanged",
                        "elapsed_seconds",
                        "coverage_complete",
                        "resume_since",
                    )
                }
            )
        )
        return 1 if result["status"] == "error" else 0
    except KeyboardInterrupt:
        try:
            report = json.loads((root / "data/october-local-report.json").read_text("utf-8"))
            resume = report.get("resume_since")
        except (OSError, ValueError):
            resume = None
        if resume:
            print(
                "Stopped. To continue: "
                f".\\.venv\\Scripts\\python.exe run_october_local.py --since {resume}"
            )
        else:
            print("Stopped.")
        return 130
    finally:
        if marker["status"] == "running":
            marker.update(status="stopped", ended_at=datetime.now(UTC).isoformat())
        write_json(marker_path, marker)


if __name__ == "__main__":
    raise SystemExit(main())
