from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum
from typing import Any


class DiscoveryResult(str, Enum):
    FOUND = "FOUND"
    NOT_PUBLISHED = "NOT_PUBLISHED"
    HTTP_ERROR = "HTTP_ERROR"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    SKIPPED_WEEK = "SKIPPED_WEEK"


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


@dataclass(frozen=True)
class ReportRecord:
    report_date: date
    source_url: str
    file_name: str
    file_path: str
    sha256: str
    file_size_bytes: int
    downloaded_at: str
    first_discovered_at: str
    last_verified_at: str
    http_etag: str = ""
    http_last_modified: str = ""

    @classmethod
    def from_row(cls, row: dict[str, str]) -> "ReportRecord":
        return cls(
            report_date=date.fromisoformat(row["report_date"]),
            source_url=row["source_url"],
            file_name=row["file_name"],
            file_path=row["file_path"],
            sha256=row["sha256"],
            file_size_bytes=int(row["file_size_bytes"]),
            downloaded_at=row["downloaded_at"],
            first_discovered_at=row["first_discovered_at"],
            last_verified_at=row["last_verified_at"],
            http_etag=row.get("http_etag", ""),
            http_last_modified=row.get("http_last_modified", ""),
        )

    def to_row(self) -> dict[str, str]:
        values = asdict(self)
        values["report_date"] = self.report_date.isoformat()
        values["file_size_bytes"] = str(self.file_size_bytes)
        return values


@dataclass(frozen=True)
class ProbeResult:
    candidate_date: date
    candidate_url: str
    result: DiscoveryResult
    http_status: int | None = None
    error_message: str = ""
    report: ReportRecord | None = None


@dataclass(frozen=True)
class BatchResult:
    operation: str
    start_date: date | None
    end_date: date
    checks: tuple[ProbeResult, ...]

    def to_dict(self, output_dir: str) -> dict[str, Any]:
        counts = {result.value: 0 for result in DiscoveryResult}
        reports: list[dict[str, Any]] = []
        for check in self.checks:
            counts[check.result.value] += 1
            if check.report is not None:
                reports.append(report_to_dict(check.report, output_dir))
        return {
            "operation": self.operation,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat(),
            "counts": counts,
            "reports": reports,
        }


@dataclass(frozen=True)
class LatestResult:
    status: str
    checked_dates: int
    report_date: date | None = None
    source_url: str | None = None
    local_file_path: str | None = None
    sha256: str | None = None
    file_size_bytes: int | None = None
    discovery_result: DiscoveryResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "checked_dates": self.checked_dates,
            "report_date": self.report_date.isoformat() if self.report_date else None,
            "source_url": self.source_url,
            "local_file_path": self.local_file_path,
            "sha256": self.sha256,
            "file_size_bytes": self.file_size_bytes,
            "discovery_result": self.discovery_result.value if self.discovery_result else None,
        }


def report_to_dict(report: ReportRecord, output_dir: str) -> dict[str, Any]:
    from pathlib import Path

    local_path = (Path(output_dir) / Path(report.file_path)).resolve()
    return {
        "report_date": report.report_date.isoformat(),
        "source_url": report.source_url,
        "local_file_path": str(local_path),
        "sha256": report.sha256,
        "file_size_bytes": report.file_size_bytes,
        "http_etag": report.http_etag,
        "http_last_modified": report.http_last_modified,
    }
