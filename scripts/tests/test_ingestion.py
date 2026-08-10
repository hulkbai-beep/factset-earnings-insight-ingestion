from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from scripts.factset import DiscoveryResult, FactSetIngestion, generate_candidate_url
from scripts.factset.models import HttpResponse


PDF_A = b"%PDF-1.7\nreport-a\n%%EOF"
PDF_B = b"%PDF-1.7\nreport-b\n%%EOF"
HTML = b"<html><body>not a report</body></html>"


class FakeHttpClient:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def request(self, method: str, url: str, timeout: float) -> HttpResponse:
        self.calls.append((method, url))
        response = self.responses.get(url, HttpResponse(404))
        if method == "HEAD":
            return HttpResponse(response.status, response.headers)
        return response


class ScriptedHttpClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method: str, url: str, timeout: float) -> HttpResponse:
        self.calls.append((method, url))
        return self.responses.pop(0)


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.output_dir = Path(self.temporary_directory.name) / "factset_earnings"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def service(self, responses=None):
        client = FakeHttpClient(responses)
        service = FactSetIngestion(
            self.output_dir,
            http_client=client,
            max_retries=0,
            retry_backoff_seconds=0,
        )
        return service, client

    @staticmethod
    def response(body=PDF_A, status=200):
        return HttpResponse(
            status,
            {"etag": '"abc123"', "last-modified": "Thu, 06 Aug 2026 12:00:00 GMT"},
            body,
        )

    def report_rows(self):
        with (self.output_dir / "manifest" / "reports.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            return list(csv.DictReader(handle))

    def discovery_rows(self):
        with (self.output_dir / "manifest" / "discovery_checks.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            return list(csv.DictReader(handle))

    def test_backfill_discovers_a_thursday_report(self):
        thursday = date(2026, 8, 6)
        service, _ = self.service({generate_candidate_url(thursday): self.response()})

        result = service.backfill("2026-08-06", "2026-08-07")

        self.assertEqual(
            [check.result for check in result.checks],
            [DiscoveryResult.NOT_PUBLISHED, DiscoveryResult.FOUND],
        )
        self.assertEqual(
            [check.candidate_date for check in result.checks],
            [date(2026, 8, 7), date(2026, 8, 6)],
        )
        self.assertEqual(self.report_rows()[0]["report_date"], "2026-08-06")

    def test_backfill_probes_until_found_then_skips_the_resolved_week(self):
        thursday = date(2026, 8, 6)
        service, client = self.service({generate_candidate_url(thursday): self.response()})

        service.backfill("2026-08-05", "2026-08-07")

        head_dates = [url[-10:-4] for method, url in client.calls if method == "HEAD"]
        self.assertEqual(head_dates, ["080726", "080626"])
        self.assertEqual(
            service.backfill("2026-08-07", "2026-08-07").checks[0].result,
            DiscoveryResult.SKIPPED_WEEK,
        )

    def test_backfill_tries_other_dates_when_friday_is_not_published(self):
        sunday = date(2026, 8, 9)
        service, client = self.service({generate_candidate_url(sunday): self.response()})

        service.backfill("2026-08-03", "2026-08-09")

        head_dates = [url[-10:-4] for method, url in client.calls if method == "HEAD"]
        self.assertEqual(
            head_dates,
            ["080726", "080626", "080826", "080526", "080926"],
        )

    def test_backfill_stops_after_friday_report_is_found(self):
        friday = date(2026, 8, 7)
        service, client = self.service({generate_candidate_url(friday): self.response()})

        result = service.backfill("2026-08-03", "2026-08-09")

        self.assertEqual(
            [check.result for check in result.checks],
            [DiscoveryResult.FOUND] + [DiscoveryResult.SKIPPED_WEEK] * 6,
        )
        self.assertEqual(
            [url[-10:-4] for method, url in client.calls if method == "HEAD"],
            ["080726"],
        )

    def test_find_latest_scans_backward_correctly(self):
        friday = date(2026, 8, 14)
        service, client = self.service({generate_candidate_url(friday): self.response()})

        result = service.find_latest("2026-08-16")

        self.assertEqual(result.report_date, friday)
        head_dates = [url[-10:-4] for method, url in client.calls if method == "HEAD"]
        self.assertEqual(head_dates, ["081426"])

    def test_find_latest_returns_first_valid_report_encountered(self):
        friday = date(2026, 8, 14)
        prior_thursday = date(2026, 8, 6)
        service, _ = self.service(
            {
                generate_candidate_url(friday): self.response(PDF_A),
                generate_candidate_url(prior_thursday): self.response(PDF_B),
            }
        )

        result = service.find_latest("2026-08-16")

        self.assertEqual(result.report_date, friday)
        self.assertEqual(result.checked_dates, 1)

    def test_find_latest_never_probes_a_friday_after_as_of_date(self):
        thursday = date(2026, 8, 13)
        future_friday = date(2026, 8, 14)
        service, client = self.service({generate_candidate_url(thursday): self.response()})

        result = service.find_latest(thursday)

        self.assertEqual(result.report_date, thursday)
        requested_urls = [url for _, url in client.calls]
        self.assertNotIn(generate_candidate_url(future_friday), requested_urls)

    def test_backfill_never_probes_friday_outside_requested_range(self):
        saturday = date(2026, 8, 8)
        prior_friday = date(2026, 8, 7)
        service, client = self.service({generate_candidate_url(saturday): self.response()})

        result = service.backfill(saturday, "2026-08-09")

        self.assertEqual(result.checks[0].candidate_date, saturday)
        requested_urls = [url for _, url in client.calls]
        self.assertNotIn(generate_candidate_url(prior_friday), requested_urls)

    def test_find_latest_respects_max_lookback_days(self):
        outside_window = date(2026, 8, 13)
        service, _ = self.service(
            {generate_candidate_url(outside_window): self.response()}
        )

        result = service.find_latest("2026-08-16", max_lookback_days=3)

        self.assertEqual(result.status, "NOT_FOUND")
        self.assertEqual(result.checked_dates, 3)

    def test_sync_downloads_every_report_since_latest_archived(self):
        baseline = date(2026, 7, 31)
        service, client = self.service({generate_candidate_url(baseline): self.response()})
        service.probe_candidate(baseline)
        new_dates = [date(2026, 8, 6), date(2026, 8, 14), date(2026, 8, 27)]
        client.responses = {
            generate_candidate_url(item): self.response(PDF_A + item.isoformat().encode())
            for item in new_dates
        }

        service.sync("2026-08-31")

        self.assertEqual(
            [row["report_date"] for row in self.report_rows()],
            ["2026-07-31", "2026-08-06", "2026-08-14", "2026-08-27"],
        )

    def test_sync_does_not_miss_intermediate_reports(self):
        baseline = date(2026, 8, 1)
        service, client = self.service({generate_candidate_url(baseline): self.response()})
        service.probe_candidate(baseline)
        intermediate = date(2026, 8, 10)
        newest = date(2026, 8, 20)
        client.responses = {
            generate_candidate_url(intermediate): self.response(PDF_A),
            generate_candidate_url(newest): self.response(PDF_B),
        }

        result = service.sync("2026-08-20")

        found = [
            check.candidate_date
            for check in result.checks
            if check.result == DiscoveryResult.FOUND
        ]
        self.assertEqual(found, [intermediate, newest])

    def test_rerunning_sync_is_idempotent(self):
        as_of = date(2026, 8, 20)
        service, client = self.service({generate_candidate_url(as_of): self.response()})

        first = service.sync(as_of, bootstrap_lookback_days=1)
        second = service.sync(as_of, bootstrap_lookback_days=1)

        self.assertEqual(first.checks[0].result, DiscoveryResult.FOUND)
        self.assertEqual(second.checks, ())
        self.assertEqual(len(self.report_rows()), 1)
        self.assertEqual(
            sum(1 for method, _ in client.calls if method == "GET"),
            1,
        )

    def test_reports_manifest_contains_only_valid_reports(self):
        valid_date = date(2026, 8, 6)
        html_date = date(2026, 8, 7)
        service, _ = self.service(
            {
                generate_candidate_url(valid_date): self.response(PDF_A),
                generate_candidate_url(html_date): self.response(HTML),
            }
        )

        service.backfill(valid_date, html_date)

        self.assertEqual([row["report_date"] for row in self.report_rows()], ["2026-08-06"])

    def test_discovery_manifest_records_missing_candidate_dates(self):
        service, _ = self.service()

        service.backfill("2026-08-08", "2026-08-08")

        row = self.discovery_rows()[0]
        self.assertEqual(row["candidate_date"], "2026-08-08")
        self.assertEqual(row["result"], "NOT_PUBLISHED")
        self.assertEqual(row["http_status"], "404")

    def test_duplicate_sha256_across_dates_is_archived_and_logged(self):
        first = date(2026, 8, 6)
        second = date(2026, 8, 13)
        service, _ = self.service(
            {
                generate_candidate_url(first): self.response(PDF_A),
                generate_candidate_url(second): self.response(PDF_A),
            }
        )

        service.backfill(first, second)

        rows = self.report_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sha256"], rows[1]["sha256"])
        duplicate_log = (self.output_dir / "logs" / "duplicate_sha256.log").read_text(
            encoding="utf-8"
        )
        self.assertIn("2026-08-06", duplicate_log)
        self.assertIn("2026-08-13", duplicate_log)
        second_check = next(
            row for row in self.discovery_rows() if row["candidate_date"] == "2026-08-13"
        )
        self.assertIn("duplicate_sha256_with=2026-08-06", second_check["error_message"])

    def test_valid_existing_local_file_is_reused_without_http(self):
        report_date = date(2026, 8, 6)
        target = self.output_dir / "raw" / "2026" / "EarningsInsight_080626.pdf"
        target.parent.mkdir(parents=True)
        target.write_bytes(PDF_A)
        service, client = self.service()

        result = service.probe_candidate(report_date)

        self.assertEqual(result.result, DiscoveryResult.ALREADY_EXISTS)
        self.assertEqual(client.calls, [])
        self.assertEqual(len(self.report_rows()), 1)

    def test_sync_reuses_valid_existing_file_without_http_download(self):
        report_date = date(2026, 8, 6)
        target = self.output_dir / "raw" / "2026" / "EarningsInsight_080626.pdf"
        target.parent.mkdir(parents=True)
        target.write_bytes(PDF_A)
        service, client = self.service()

        result = service.sync(report_date, bootstrap_lookback_days=1)

        self.assertEqual(result.checks[0].result, DiscoveryResult.ALREADY_EXISTS)
        self.assertEqual(client.calls, [])
        self.assertEqual(len(self.report_rows()), 1)

    def test_sync_skips_remaining_dates_in_an_archived_iso_week(self):
        friday = date(2026, 8, 7)
        service, client = self.service({generate_candidate_url(friday): self.response()})
        service.probe_candidate(friday)
        client.calls.clear()

        result = service.sync("2026-08-09")

        self.assertEqual(
            [check.result for check in result.checks],
            [DiscoveryResult.SKIPPED_WEEK, DiscoveryResult.SKIPPED_WEEK],
        )
        self.assertEqual(client.calls, [])

    def test_find_latest_reuses_archived_report_for_week_without_http(self):
        friday = date(2026, 8, 7)
        service, client = self.service({generate_candidate_url(friday): self.response()})
        service.probe_candidate(friday)
        client.calls.clear()

        result = service.find_latest("2026-08-09")

        self.assertEqual(result.report_date, friday)
        self.assertEqual(client.calls, [])

    def test_http_200_html_is_validation_failed(self):
        report_date = date(2026, 8, 6)
        service, _ = self.service(
            {generate_candidate_url(report_date): self.response(HTML)}
        )

        result = service.probe_candidate(report_date)

        self.assertEqual(result.result, DiscoveryResult.VALIDATION_FAILED)
        self.assertEqual(self.report_rows(), [])

    def test_temporary_http_failures_are_retried(self):
        report_date = date(2026, 8, 6)
        client = ScriptedHttpClient(
            [
                HttpResponse(503),
                HttpResponse(200),
                HttpResponse(503),
                self.response(PDF_A),
            ]
        )
        service = FactSetIngestion(
            self.output_dir,
            http_client=client,
            max_retries=1,
            retry_backoff_seconds=0,
        )

        result = service.probe_candidate(report_date)

        self.assertEqual(result.result, DiscoveryResult.FOUND)
        self.assertEqual([method for method, _ in client.calls], ["HEAD", "HEAD", "GET", "GET"])

    def test_stale_manifest_row_is_removed_when_local_archive_is_missing(self):
        report_date = date(2026, 8, 6)
        service, client = self.service(
            {generate_candidate_url(report_date): self.response(PDF_A)}
        )
        service.probe_candidate(report_date)
        service.store.target_path(report_date).unlink()
        client.responses = {}

        result = service.probe_candidate(report_date)

        self.assertEqual(result.result, DiscoveryResult.NOT_PUBLISHED)
        self.assertEqual(self.report_rows(), [])

    def test_sync_retries_an_earlier_http_error_after_a_later_report_is_archived(self):
        baseline = date(2026, 8, 1)
        failed_date = date(2026, 8, 10)
        later_report = date(2026, 8, 20)
        service, client = self.service(
            {generate_candidate_url(baseline): self.response(PDF_A)}
        )
        service.probe_candidate(baseline)
        client.responses = {
            generate_candidate_url(failed_date): HttpResponse(503),
            generate_candidate_url(later_report): self.response(PDF_B),
        }
        service.sync(later_report)
        client.responses = {generate_candidate_url(failed_date): self.response(PDF_A)}

        result = service.sync("2026-08-21")

        self.assertIn(failed_date, [check.candidate_date for check in result.checks])
        self.assertEqual(
            [row["report_date"] for row in self.report_rows()],
            ["2026-08-01", "2026-08-10", "2026-08-20"],
        )


if __name__ == "__main__":
    unittest.main()
