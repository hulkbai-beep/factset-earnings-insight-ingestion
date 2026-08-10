from __future__ import annotations

import csv
import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Iterable

from .models import DiscoveryResult, ProbeResult, ReportRecord


REPORT_FIELDS = (
    "report_date",
    "source_url",
    "file_name",
    "file_path",
    "sha256",
    "file_size_bytes",
    "downloaded_at",
    "first_discovered_at",
    "last_verified_at",
    "http_etag",
    "http_last_modified",
)

DISCOVERY_FIELDS = (
    "candidate_date",
    "candidate_url",
    "checked_at",
    "http_status",
    "result",
    "error_message",
)


class ManifestStore:
    def __init__(self, output_dir: str | Path):
        self.output_dir = Path(output_dir).resolve()
        self.raw_dir = self.output_dir / "raw"
        self.manifest_dir = self.output_dir / "manifest"
        self.logs_dir = self.output_dir / "logs"
        self.reports_path = self.manifest_dir / "reports.csv"
        self.discovery_path = self.manifest_dir / "discovery_checks.csv"
        self.duplicate_log_path = self.logs_dir / "duplicate_sha256.log"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_csv(self.reports_path, REPORT_FIELDS)
        self._ensure_csv(self.discovery_path, DISCOVERY_FIELDS)

    def target_path(self, report_date: date) -> Path:
        file_name = f"EarningsInsight_{report_date.strftime('%m%d%y')}.pdf"
        return self.raw_dir / str(report_date.year) / file_name

    def relative_path(self, path: Path) -> str:
        return path.resolve().relative_to(self.output_dir).as_posix()

    def resolve_report_path(self, report: ReportRecord) -> Path:
        return self.output_dir / Path(report.file_path)

    def read_reports(self) -> list[ReportRecord]:
        with self.reports_path.open("r", encoding="utf-8", newline="") as handle:
            return [ReportRecord.from_row(row) for row in csv.DictReader(handle)]

    def get_report(self, report_date: date) -> ReportRecord | None:
        return next((item for item in self.read_reports() if item.report_date == report_date), None)

    def upsert_report(self, report: ReportRecord) -> None:
        reports = {item.report_date: item for item in self.read_reports()}
        previous = reports.get(report.report_date)
        if previous is not None:
            report = ReportRecord(
                report_date=report.report_date,
                source_url=report.source_url,
                file_name=report.file_name,
                file_path=report.file_path,
                sha256=report.sha256,
                file_size_bytes=report.file_size_bytes,
                downloaded_at=report.downloaded_at,
                first_discovered_at=previous.first_discovered_at,
                last_verified_at=report.last_verified_at,
                http_etag=report.http_etag or previous.http_etag,
                http_last_modified=report.http_last_modified or previous.http_last_modified,
            )
        reports[report.report_date] = report
        rows = [reports[key].to_row() for key in sorted(reports)]
        self._atomic_write_csv(self.reports_path, REPORT_FIELDS, rows)

    def remove_report(self, report_date: date) -> None:
        rows = [
            report.to_row()
            for report in self.read_reports()
            if report.report_date != report_date
        ]
        self._atomic_write_csv(self.reports_path, REPORT_FIELDS, rows)

    def append_discovery(self, check: ProbeResult, checked_at: str) -> None:
        rows = self._read_rows(self.discovery_path)
        rows.append(
            {
                "candidate_date": check.candidate_date.isoformat(),
                "candidate_url": check.candidate_url,
                "checked_at": checked_at,
                "http_status": "" if check.http_status is None else str(check.http_status),
                "result": check.result.value,
                "error_message": check.error_message,
            }
        )
        self._atomic_write_csv(self.discovery_path, DISCOVERY_FIELDS, rows)

    def duplicate_dates(self, sha256: str, report_date: date) -> list[date]:
        return sorted(
            item.report_date
            for item in self.read_reports()
            if item.sha256 == sha256 and item.report_date != report_date
        )

    def unresolved_candidate_dates(self, as_of_date: date) -> list[date]:
        latest_results: dict[date, str] = {}
        for row in self._read_rows(self.discovery_path):
            try:
                candidate_date = date.fromisoformat(row["candidate_date"])
            except (KeyError, ValueError):
                continue
            if candidate_date <= as_of_date:
                latest_results[candidate_date] = row.get("result", "")
        archived_dates = {report.report_date for report in self.read_reports()}
        retryable_results = {
            DiscoveryResult.HTTP_ERROR.value,
            DiscoveryResult.VALIDATION_FAILED.value,
        }
        return sorted(
            candidate_date
            for candidate_date, result in latest_results.items()
            if result in retryable_results and candidate_date not in archived_dates
        )

    def log_duplicate(
        self, *, checked_at: str, report_date: date, sha256: str, duplicate_dates: Iterable[date]
    ) -> None:
        entry = {
            "logged_at": checked_at,
            "report_date": report_date.isoformat(),
            "sha256": sha256,
            "duplicate_report_dates": [item.isoformat() for item in duplicate_dates],
        }
        with self.duplicate_log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")

    @staticmethod
    def _read_rows(path: Path) -> list[dict[str, str]]:
        with path.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    @classmethod
    def _ensure_csv(cls, path: Path, fieldnames: tuple[str, ...]) -> None:
        if not path.exists():
            cls._atomic_write_csv(path, fieldnames, [])

    @staticmethod
    def _atomic_write_csv(
        path: Path, fieldnames: tuple[str, ...], rows: Iterable[dict[str, str]]
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", text=True
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, path)
        except BaseException:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
