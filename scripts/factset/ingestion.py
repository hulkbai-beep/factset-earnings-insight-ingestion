from __future__ import annotations

import hashlib
import os
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from .manifest import ManifestStore
from .models import (
    BatchResult,
    DiscoveryResult,
    HttpResponse,
    LatestResult,
    ProbeResult,
    ReportRecord,
)
from .transport import RequestFailure, UrllibHttpClient


BASE_URL = (
    "https://advantage.factset.com/hubfs/Website/Resources%20Section/"
    "Research%20Desk/Earnings%20Insight/"
)
TEMPORARY_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}


class HttpClient(Protocol):
    def request(self, method: str, url: str, timeout: float) -> HttpResponse: ...


def generate_candidate_url(candidate_date: date | str) -> str:
    parsed = coerce_date(candidate_date)
    return f"{BASE_URL}EarningsInsight_{parsed.strftime('%m%d%y')}.pdf"


def validate_pdf(path: str | Path) -> bool:
    try:
        with Path(path).open("rb") as handle:
            return handle.read(5) == b"%PDF-"
    except (FileNotFoundError, IsADirectoryError, PermissionError, OSError):
        return False


def calculate_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def coerce_date(value: date | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class FactSetIngestion:
    def __init__(
        self,
        output_dir: str | Path = "factset_earnings",
        *,
        timeout: float = 20.0,
        max_retries: int = 2,
        force: bool = False,
        http_client: HttpClient | None = None,
        retry_backoff_seconds: float = 0.25,
    ):
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self.store = ManifestStore(output_dir)
        self.timeout = timeout
        self.max_retries = max_retries
        self.force = force
        self.http_client = http_client or UrllibHttpClient()
        self.retry_backoff_seconds = retry_backoff_seconds

    @property
    def output_dir(self) -> Path:
        return self.store.output_dir

    def probe_candidate(self, candidate_date: date | str) -> ProbeResult:
        report_date = coerce_date(candidate_date)
        candidate_url = generate_candidate_url(report_date)
        target = self.store.target_path(report_date)
        existing_record = self.store.get_report(report_date)

        if target.exists() and validate_pdf(target) and not self.force:
            return self._reuse_local(
                report_date, candidate_url, target, existing_record, http_status=None
            )

        head_response: HttpResponse | None = None
        head_error = ""
        try:
            head_response = self._request_with_retries("HEAD", candidate_url)
        except RequestFailure as exc:
            head_error = str(exc)

        if head_response is not None and head_response.status == 404:
            return self._finish(
                ProbeResult(
                    report_date,
                    candidate_url,
                    DiscoveryResult.NOT_PUBLISHED,
                    http_status=404,
                )
            )

        try:
            response = self._request_with_retries("GET", candidate_url)
        except RequestFailure as exc:
            messages = [item for item in (head_error, str(exc)) if item]
            return self._finish(
                ProbeResult(
                    report_date,
                    candidate_url,
                    DiscoveryResult.HTTP_ERROR,
                    http_status=head_response.status if head_response else None,
                    error_message="; ".join(messages),
                )
            )

        if response.status == 404:
            return self._finish(
                ProbeResult(
                    report_date,
                    candidate_url,
                    DiscoveryResult.NOT_PUBLISHED,
                    http_status=404,
                )
            )
        if not 200 <= response.status < 300:
            return self._finish(
                ProbeResult(
                    report_date,
                    candidate_url,
                    DiscoveryResult.HTTP_ERROR,
                    http_status=response.status,
                    error_message=f"GET returned HTTP {response.status}",
                )
            )

        return self._archive_response(
            report_date=report_date,
            candidate_url=candidate_url,
            target=target,
            existing_record=existing_record,
            response=response,
        )

    def backfill(self, start_date: date | str, end_date: date | str) -> BatchResult:
        start = coerce_date(start_date)
        end = coerce_date(end_date)
        if start > end:
            raise ValueError("start_date must be on or before end_date")
        checks = self._probe_dates_by_week(iter_dates(start, end))
        return BatchResult("backfill", start, end, checks)

    def find_latest(
        self, as_of_date: date | str, max_lookback_days: int = 21
    ) -> LatestResult:
        as_of = coerce_date(as_of_date)
        if max_lookback_days <= 0:
            raise ValueError("max_lookback_days must be greater than zero")
        lower_bound = as_of - timedelta(days=max_lookback_days - 1)
        resolved_weeks = self._valid_reports_by_week()
        checked_dates = 0
        for candidate_date in order_candidates_by_week(
            iter_dates(lower_bound, as_of), reverse_weeks=True
        ):
            checked_dates += 1
            archived_report = resolved_weeks.get(iso_week_key(candidate_date))
            if (
                archived_report is not None
                and lower_bound <= archived_report.report_date <= as_of
            ):
                check = self.probe_candidate(archived_report.report_date)
            else:
                check = self.probe_candidate(candidate_date)
            if check.report is not None:
                local_path = self.store.resolve_report_path(check.report).resolve()
                return LatestResult(
                    status="FOUND",
                    checked_dates=checked_dates,
                    report_date=check.report.report_date,
                    source_url=check.report.source_url,
                    local_file_path=str(local_path),
                    sha256=check.report.sha256,
                    file_size_bytes=check.report.file_size_bytes,
                    discovery_result=check.result,
                )
        return LatestResult("NOT_FOUND", checked_dates)

    def sync(
        self, as_of_date: date | str, bootstrap_lookback_days: int = 21
    ) -> BatchResult:
        as_of = coerce_date(as_of_date)
        if bootstrap_lookback_days <= 0:
            raise ValueError("bootstrap_lookback_days must be greater than zero")
        last_report_date = self._latest_successful_report_date()
        if last_report_date is None:
            normal_start = as_of - timedelta(days=bootstrap_lookback_days - 1)
        else:
            normal_start = last_report_date + timedelta(days=1)
        normal_dates = (
            list(iter_dates(normal_start, as_of)) if normal_start <= as_of else []
        )
        retry_dates = self.store.unresolved_candidate_dates(as_of)
        candidate_dates = sorted(set(normal_dates).union(retry_dates))
        if not candidate_dates:
            return BatchResult("sync", None, as_of, ())
        checks = self._probe_dates_by_week(candidate_dates)
        return BatchResult("sync", candidate_dates[0], as_of, checks)

    def _probe_dates_by_week(self, candidate_dates) -> tuple[ProbeResult, ...]:
        resolved_weeks = self._valid_reports_by_week()
        checks: list[ProbeResult] = []
        for candidate_date in order_candidates_by_week(candidate_dates):
            week_key = iso_week_key(candidate_date)
            archived_report = resolved_weeks.get(week_key)
            if archived_report is not None and archived_report.report_date != candidate_date:
                check = self._skip_resolved_week(candidate_date, archived_report)
            else:
                check = self.probe_candidate(candidate_date)
                if check.report is not None:
                    resolved_weeks[week_key] = check.report
            checks.append(check)
        return tuple(checks)

    def _valid_reports_by_week(self) -> dict[tuple[int, int], ReportRecord]:
        reports_by_week: dict[tuple[int, int], ReportRecord] = {}
        for report in sorted(self.store.read_reports(), key=lambda item: item.report_date):
            path = self.store.resolve_report_path(report)
            if validate_pdf(path) and calculate_sha256(path) == report.sha256:
                reports_by_week[iso_week_key(report.report_date)] = report
        return reports_by_week

    def _skip_resolved_week(
        self, candidate_date: date, archived_report: ReportRecord
    ) -> ProbeResult:
        iso_year, iso_week = iso_week_key(candidate_date)
        return self._finish(
            ProbeResult(
                candidate_date=candidate_date,
                candidate_url=generate_candidate_url(candidate_date),
                result=DiscoveryResult.SKIPPED_WEEK,
                error_message=(
                    f"iso_week={iso_year}-W{iso_week:02d}; "
                    f"report_date={archived_report.report_date.isoformat()}"
                ),
            )
        )

    def _latest_successful_report_date(self) -> date | None:
        for report in sorted(self.store.read_reports(), key=lambda item: item.report_date, reverse=True):
            path = self.store.resolve_report_path(report)
            if validate_pdf(path) and calculate_sha256(path) == report.sha256:
                return report.report_date
        return None

    def _request_with_retries(self, method: str, url: str) -> HttpResponse:
        last_failure: RequestFailure | None = None
        last_response: HttpResponse | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.http_client.request(method, url, self.timeout)
                last_response = response
                if response.status not in TEMPORARY_HTTP_STATUSES:
                    return response
            except RequestFailure as exc:
                last_failure = exc
            if attempt < self.max_retries and self.retry_backoff_seconds:
                time.sleep(self.retry_backoff_seconds * (2**attempt))
        if last_response is not None:
            return last_response
        raise last_failure or RequestFailure("request failed without a response")

    def _archive_response(
        self,
        *,
        report_date: date,
        candidate_url: str,
        target: Path,
        existing_record: ReportRecord | None,
        response: HttpResponse,
    ) -> ProbeResult:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        temporary_path: Path | None = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(response.body)
                handle.flush()
                os.fsync(handle.fileno())
            if not validate_pdf(temporary_path):
                return self._finish(
                    ProbeResult(
                        report_date,
                        candidate_url,
                        DiscoveryResult.VALIDATION_FAILED,
                        http_status=response.status,
                        error_message="response body does not begin with %PDF-",
                    )
                )
            sha256 = calculate_sha256(temporary_path)
            file_size = temporary_path.stat().st_size
            if target.exists() and validate_pdf(target) and not self.force:
                return self._reuse_local(
                    report_date,
                    candidate_url,
                    target,
                    existing_record,
                    http_status=response.status,
                )
            os.replace(temporary_path, target)
            temporary_path = None
            now = utc_now()
            record = ReportRecord(
                report_date=report_date,
                source_url=candidate_url,
                file_name=target.name,
                file_path=self.store.relative_path(target),
                sha256=sha256,
                file_size_bytes=file_size,
                downloaded_at=now,
                first_discovered_at=existing_record.first_discovered_at if existing_record else now,
                last_verified_at=now,
                http_etag=response.headers.get("etag", ""),
                http_last_modified=response.headers.get("last-modified", ""),
            )
            error_message = self._record_report(record, now)
            return self._finish(
                ProbeResult(
                    report_date,
                    candidate_url,
                    DiscoveryResult.FOUND,
                    http_status=response.status,
                    error_message=error_message,
                    report=record,
                ),
                checked_at=now,
            )
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    def _reuse_local(
        self,
        report_date: date,
        candidate_url: str,
        target: Path,
        existing_record: ReportRecord | None,
        *,
        http_status: int | None,
    ) -> ProbeResult:
        now = utc_now()
        record = ReportRecord(
            report_date=report_date,
            source_url=candidate_url,
            file_name=target.name,
            file_path=self.store.relative_path(target),
            sha256=calculate_sha256(target),
            file_size_bytes=target.stat().st_size,
            downloaded_at=existing_record.downloaded_at if existing_record else now,
            first_discovered_at=existing_record.first_discovered_at if existing_record else now,
            last_verified_at=now,
            http_etag=existing_record.http_etag if existing_record else "",
            http_last_modified=existing_record.http_last_modified if existing_record else "",
        )
        error_message = self._record_report(record, now)
        return self._finish(
            ProbeResult(
                report_date,
                candidate_url,
                DiscoveryResult.ALREADY_EXISTS,
                http_status=http_status,
                error_message=error_message,
                report=record,
            ),
            checked_at=now,
        )

    def _record_report(self, record: ReportRecord, checked_at: str) -> str:
        duplicate_dates = self.store.duplicate_dates(record.sha256, record.report_date)
        message = ""
        if duplicate_dates:
            self.store.log_duplicate(
                checked_at=checked_at,
                report_date=record.report_date,
                sha256=record.sha256,
                duplicate_dates=duplicate_dates,
            )
            message = "duplicate_sha256_with=" + ",".join(
                item.isoformat() for item in duplicate_dates
            )
        self.store.upsert_report(record)
        return message

    def _finish(self, check: ProbeResult, checked_at: str | None = None) -> ProbeResult:
        if check.report is None:
            existing_record = self.store.get_report(check.candidate_date)
            if existing_record is not None:
                existing_path = self.store.resolve_report_path(existing_record)
                if (
                    not validate_pdf(existing_path)
                    or calculate_sha256(existing_path) != existing_record.sha256
                ):
                    self.store.remove_report(check.candidate_date)
        self.store.append_discovery(check, checked_at or utc_now())
        return check


def iter_dates(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def iso_week_key(value: date) -> tuple[int, int]:
    iso_year, iso_week, _ = value.isocalendar()
    return iso_year, iso_week


def order_candidates_by_week(candidate_dates, *, reverse_weeks: bool = False):
    weeks: dict[tuple[int, int], set[date]] = {}
    for candidate_date in candidate_dates:
        weeks.setdefault(iso_week_key(candidate_date), set()).add(candidate_date)
    for week_key in sorted(weeks, reverse=reverse_weeks):
        yield from sorted(weeks[week_key], key=friday_first_key)


def friday_first_key(value: date) -> tuple[int, int]:
    friday_weekday = 4
    weekday = value.weekday()
    if weekday == friday_weekday:
        return 0, 0
    distance = abs(weekday - friday_weekday)
    prefer_earlier_day = 0 if weekday < friday_weekday else 1
    return distance, prefer_earlier_day


def backfill(
    start_date: date | str,
    end_date: date | str,
    *,
    output_dir: str | Path = "factset_earnings",
    **options,
) -> BatchResult:
    return FactSetIngestion(output_dir, **options).backfill(start_date, end_date)


def find_latest(
    as_of_date: date | str,
    max_lookback_days: int = 21,
    *,
    output_dir: str | Path = "factset_earnings",
    **options,
) -> LatestResult:
    return FactSetIngestion(output_dir, **options).find_latest(as_of_date, max_lookback_days)


def sync(
    as_of_date: date | str,
    *,
    output_dir: str | Path = "factset_earnings",
    bootstrap_lookback_days: int = 21,
    **options,
) -> BatchResult:
    return FactSetIngestion(output_dir, **options).sync(
        as_of_date, bootstrap_lookback_days
    )
