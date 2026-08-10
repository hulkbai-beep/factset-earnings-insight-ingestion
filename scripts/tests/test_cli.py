from __future__ import annotations

import io
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.factset import cli


class FakeBatchResult:
    def __init__(self, operation):
        self.operation = operation

    def to_dict(self, output_dir):
        return {"operation": self.operation, "output_dir": output_dir}


class FakeLatestResult:
    def to_dict(self):
        return {"operation": "latest"}


class FakeIngestion:
    latest_instance = None

    def __init__(self, output_dir, **options):
        self.output_dir = Path(output_dir)
        self.options = options
        self.calls = []
        FakeIngestion.latest_instance = self

    def backfill(self, start_date, end_date):
        self.calls.append(("backfill", start_date, end_date))
        return FakeBatchResult("backfill")

    def sync(self, as_of_date, lookback_days):
        self.calls.append(("sync", as_of_date, lookback_days))
        return FakeBatchResult("sync")

    def find_latest(self, as_of_date, lookback_days):
        self.calls.append(("latest", as_of_date, lookback_days))
        return FakeLatestResult()


class InteractiveCliTests(unittest.TestCase):
    def test_interactive_backfill_asks_start_then_end_date(self):
        answers = ["1", "2026/01/01", "2026-01-01", "2025-12-31", "2026-02-01"]
        with (
            patch.object(cli, "FactSetIngestion", FakeIngestion),
            patch("builtins.input", side_effect=answers),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            exit_code = cli.main([])

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            FakeIngestion.latest_instance.calls,
            [("backfill", "2026-01-01", "2026-02-01")],
        )
        self.assertIn("Invalid date", output.getvalue())
        self.assertIn("End date must be", output.getvalue())

    def test_interactive_sync_asks_for_as_of_date(self):
        with (
            patch.object(cli, "FactSetIngestion", FakeIngestion),
            patch("builtins.input", side_effect=["3", "2026-08-09"]),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            exit_code = cli.main([])

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            FakeIngestion.latest_instance.calls,
            [("sync", "2026-08-09", 21)],
        )

    def test_interactive_latest_asks_for_as_of_date(self):
        with (
            patch.object(cli, "FactSetIngestion", FakeIngestion),
            patch("builtins.input", side_effect=["2", "2026-08-09"]),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            exit_code = cli.main([])

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            FakeIngestion.latest_instance.calls,
            [("latest", "2026-08-09", 21)],
        )

    def test_explicit_subcommand_does_not_prompt(self):
        with (
            patch.object(cli, "FactSetIngestion", FakeIngestion),
            patch("builtins.input", side_effect=AssertionError("unexpected prompt")),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            exit_code = cli.main(
                [
                    "backfill",
                    "--start-date",
                    "2026-01-01",
                    "--end-date",
                    "2026-01-02",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            FakeIngestion.latest_instance.calls,
            [("backfill", "2026-01-01", "2026-01-02")],
        )


if __name__ == "__main__":
    unittest.main()
