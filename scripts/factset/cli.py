from __future__ import annotations

import argparse
import json
import re
from datetime import date

from .ingestion import FactSetIngestion


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.factset",
        description="Discover and archive FactSet Earnings Insight reports.",
    )
    parser.add_argument("--output-dir", default="factset_earnings")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--force", action="store_true")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--output-dir", default=argparse.SUPPRESS)
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS)
    common.add_argument("--max-retries", type=int, default=argparse.SUPPRESS)
    common.add_argument("--force", action="store_true", default=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command")

    backfill = commands.add_parser("backfill", parents=[common])
    backfill.add_argument("--start-date", required=True)
    backfill.add_argument("--end-date", required=True)

    latest = commands.add_parser("latest", parents=[common])
    latest.add_argument("--as-of-date", required=True)
    latest.add_argument("--lookback-days", type=int, default=21)

    sync = commands.add_parser("sync", parents=[common])
    sync.add_argument("--as-of-date", required=True)
    sync.add_argument(
        "--lookback-days",
        type=int,
        default=21,
        help="Bootstrap scan window used only when no valid archived report exists.",
    )
    return parser


def prompt_operation() -> str:
    print("Choose a FactSet Earnings Insight operation:")
    print("1. Backfill")
    print("2. Latest")
    print("3. Sync")
    while True:
        choice = input("Enter 1, 2, or 3: ").strip()
        if choice == "1":
            return "backfill"
        if choice == "2":
            return "latest"
        if choice == "3":
            return "sync"
        print("Invalid choice. Enter 1 for Backfill, 2 for Latest, or 3 for Sync.")


def prompt_date(label: str) -> str:
    while True:
        value = input(f"{label} (YYYY-MM-DD): ").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                date.fromisoformat(value)
                return value
            except ValueError:
                pass
        print("Invalid date. Use YYYY-MM-DD, for example 2026-08-09.")


def prompt_backfill_dates() -> tuple[str, str]:
    start_date = prompt_date("Start date")
    while True:
        end_date = prompt_date("End date")
        if date.fromisoformat(end_date) >= date.fromisoformat(start_date):
            return start_date, end_date
        print("End date must be on or after the start date.")


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    ingestion = FactSetIngestion(
        arguments.output_dir,
        timeout=arguments.timeout,
        max_retries=arguments.max_retries,
        force=arguments.force,
    )
    command = arguments.command or prompt_operation()
    if command == "backfill":
        if arguments.command is None:
            arguments.start_date, arguments.end_date = prompt_backfill_dates()
        result = ingestion.backfill(arguments.start_date, arguments.end_date).to_dict(
            str(ingestion.output_dir)
        )
    elif command == "latest":
        as_of_date = (
            arguments.as_of_date
            if arguments.command is not None
            else prompt_date("As-of date")
        )
        lookback_days = arguments.lookback_days if arguments.command is not None else 21
        result = ingestion.find_latest(as_of_date, lookback_days).to_dict()
    else:
        as_of_date = (
            arguments.as_of_date
            if arguments.command is not None
            else prompt_date("As-of date")
        )
        lookback_days = arguments.lookback_days if arguments.command is not None else 21
        result = ingestion.sync(as_of_date, lookback_days).to_dict(
            str(ingestion.output_dir)
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0
