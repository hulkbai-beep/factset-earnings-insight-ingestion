---
name: factset-earnings-insight-ingestion
description: Discover, validate, download, and archive dated FactSet Earnings Insight PDF reports with canonical and audit manifests. Use for historical backfills, latest-report lookup, incremental synchronization, archive repair, or automation involving EarningsInsight_MMDDYY.pdf files; publication weekday must never be treated as authoritative. Do not use for PDF metric extraction, earnings scoring, or dashboards.
---

# FactSet Earnings Insight Ingestion

Discover reports from the dated FactSet URL, validate the returned bytes, and maintain an idempotent raw archive. Treat a report as published only when its candidate URL resolves to a file beginning with `%PDF-`.

## Start interactively

When the user invokes the skill without already specifying an operation and all required dates, ask which operation to run before accessing the network:

1. `Backfill`
2. `Latest`
3. `Sync`

If the user chooses `Backfill`, ask for the start date in `YYYY-MM-DD` format. After receiving a valid start date, ask separately for the end date in `YYYY-MM-DD` format. Require the end date to be on or after the start date.

If the user chooses `Latest`, ask for the as-of date in `YYYY-MM-DD` format. Scan backward and return the first valid report available on or before that date.

If the user chooses `Sync`, ask for the as-of date in `YYYY-MM-DD` format. Archive every newly discovered report through that date.

Do not infer dates. If a value is missing or malformed, ask again. If the user already supplied the operation and every required date explicitly, run it without repeating the questions.

The CLI provides the same wizard when run without a subcommand:

```powershell
python -m scripts.factset
```

## Run an explicit operation

- Run `backfill` for an inclusive historical date range. Within each unresolved ISO week (Monday–Sunday), probe Friday first when it is inside the requested range. If Friday is not a valid report, probe every other eligible date, closest to Friday first, until one succeeds; then skip the remaining dates in that week.
- Run `sync` to consider every date after the latest valid archived report through the as-of date and retry unresolved prior HTTP or validation failures. Skip network checks for any ISO week that already has a validated archived report. Do not replace sync with a latest-only lookup because that can miss intermediate reports.
- Run `latest` to locate one most-recent report on or before the requested as-of date.

Run commands from this skill directory:

```powershell
python -m scripts.factset backfill --start-date 2026-01-01 --end-date 2026-08-09 --output-dir factset_earnings
python -m scripts.factset latest --as-of-date 2026-08-16 --lookback-days 21 --output-dir factset_earnings
python -m scripts.factset sync --as-of-date 2026-08-31 --output-dir factset_earnings
```

Use `--timeout`, `--max-retries`, and `--force` when needed. `sync` uses `--lookback-days` only to bootstrap an empty archive; after the first archived report it always starts at the following calendar day.

For Python workflows, import `FactSetIngestion`, `backfill`, `find_latest`, or `sync` from `scripts.factset`. Inject an HTTP client implementing `request(method, url, timeout)` for deterministic tests.

## Preserve the archive invariants

Use the implementation in `scripts/factset/` rather than reimplementing discovery in ad hoc CLI code.

- Construct candidates as `EarningsInsight_` plus `candidate_date.strftime("%m%d%y")` plus `.pdf`.
- Follow redirects, retry temporary failures, prefer HEAD, and fall back to GET where HEAD is not useful.
- Classify 404 as `NOT_PUBLISHED`, transport or non-success HTTP failures as `HTTP_ERROR`, and non-PDF success bodies as `VALIDATION_FAILED`.
- Download to a temporary file, validate, hash with SHA256, then atomically rename.
- Reuse a valid local file unless `--force` is supplied.
- During sync, validate and reuse any valid candidate already present in the output directory; record `ALREADY_EXISTS` and do not issue an HTTP request for that file.
- Treat one validated report as resolving its ISO week. Record remaining unprobed dates in that Monday–Sunday week as `SKIPPED_WEEK`; do not assume which weekday will contain the report.
- For an unresolved week, use Friday only as the first candidate. Never probe outside the user’s requested range or after an as-of date, and never skip the other eligible dates merely because Friday failed.
- Keep only validated reports in `manifest/reports.csv`; key rows by `report_date` and sort ascending.
- Append every discovery outcome to `manifest/discovery_checks.csv`.
- Retry unresolved `HTTP_ERROR` and `VALIDATION_FAILED` dates during later syncs, even if a newer report has since been archived.
- Archive duplicate hashes for distinct dates, but record the collision in the discovery row and `logs/duplicate_sha256.log` for investigation.
- Keep raw files immutable unless force is explicit. Repeated backfills and syncs must not duplicate files or report rows.

## Verify changes

Run the mocked unit suite; it must not contact the live FactSet site:

```powershell
python -m unittest discover -s scripts/tests -v
```

The offline suite in `scripts/tests/` verifies the CLI prompts and ingestion behavior with temporary archives and mocked HTTP clients. It must not contact the live FactSet site or modify a real archive.

Keep Friday as an ordering optimization only. It must not filter candidate dates or change the invariant that validated source content determines publication.
