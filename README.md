# 📊 FactSet Earnings Insight Ingestion

This Codex skill discovers, validates, downloads, and archives weekly FactSet Earnings Insight PDF reports. It supports historical backfills, latest-report lookup, and incremental synchronization without assuming that publication must occur on Friday.

The skill does not extract metrics from PDFs, calculate earnings scores, or build dashboards. Its responsibility is to maintain a trustworthy raw PDF archive for downstream workflows.

## 🔒 Repository data policy

This repository contains only the Codex skill instructions, Python implementation, documentation, and mocked tests. It does not contain downloaded FactSet PDFs, generated manifests, logs, or other ingested data.

The included `.gitignore` excludes the default `factset_earnings/` archive, raw PDF directories, manifests, logs, temporary downloads, and all PDF files. Keep real ingestion output outside version control.

## ✨ What the skill can do

### Backfill

Search an inclusive historical date range and archive every available weekly report.

- Accept a start date and end date in `YYYY-MM-DD` format.
- Process ISO weeks from Monday through Sunday.
- Check Friday first when Friday is within the requested range.
- If Friday is unavailable, check every other eligible date until a valid PDF is found.
- Stop checking a week after finding its single valid report.

### Latest

Find the most recent valid report available on or before an as-of date.

- Accept an as-of date in `YYYY-MM-DD` format.
- Search up to 21 days by default.
- Check Friday first within each eligible week.
- Reuse an archived local report without downloading it again.
- Return `NOT_FOUND` cleanly when the lookback window contains no report.

### Sync

Incrementally update an existing archive through an as-of date.

- Start after the newest valid archived report.
- Scan every unresolved week through the as-of date.
- Download all newly discovered reports, not only the latest report.
- Retry earlier `HTTP_ERROR` and `VALIDATION_FAILED` dates.
- Skip network requests for weeks that already contain a validated archived report.
- Use a 21-day bootstrap window when the archive is empty.

## 🔍 Discovery and validation rules

Candidate URLs follow this pattern:

```text
https://advantage.factset.com/hubfs/Website/Resources%20Section/Research%20Desk/Earnings%20Insight/EarningsInsight_MMDDYY.pdf
```

For each unresolved ISO week, the candidate order is:

1. Friday, if it is inside the requested date bounds.
2. Other eligible dates, ordered closest to Friday first.
3. Stop after the first successfully validated PDF.

Friday is only an ordering optimization. If Friday fails, the skill still checks the other eligible dates. It never checks a date outside the requested range or after an as-of date.

A response is archived only when its bytes begin with `%PDF-`. HTTP 200 HTML pages, login pages, and other non-PDF responses are rejected.

Downloads use this sequence:

```text
temporary file -> PDF validation -> SHA256 -> atomic rename
```

Valid existing raw files are validated, hashed, and reused. They are not downloaded again unless `--force` is explicitly supplied.

## 🤖 Using the skill in Codex

Ask Codex to run the FactSet Earnings Insight ingestion skill. When the operation and dates are not already provided, the skill presents this menu:

```text
1. Backfill
2. Latest
3. Sync
```

The prompts are:

- **Backfill:** start date, followed by end date.
- **Latest:** as-of date.
- **Sync:** as-of date.

All dates must use `YYYY-MM-DD`, such as `2026-08-31`.

You can also provide a complete request directly:

```text
Run the FactSet Earnings Insight ingestion skill.
Backfill from 2026-01-01 through 2026-08-07.
```

```text
Run Latest as of 2026-08-15.
```

```text
Sync the archive through 2026-08-31.
```

## 💻 Using the CLI

Use Python 3.10 or newer. The implementation uses only the Python standard library.

Open PowerShell in this skill directory:

```powershell
cd C:\path\to\factset-earnings-insight-ingestion
```

### Interactive wizard

Run without a subcommand:

```powershell
python -m scripts.factset
```

The CLI asks you to choose Backfill, Latest, or Sync and then requests the required dates.

### Explicit backfill

```powershell
python -m scripts.factset backfill `
  --start-date 2026-01-01 `
  --end-date 2026-08-07 `
  --output-dir C:\data\factset_earnings
```

### Explicit latest lookup

```powershell
python -m scripts.factset latest `
  --as-of-date 2026-08-15 `
  --lookback-days 21 `
  --output-dir C:\data\factset_earnings
```

### Explicit sync

```powershell
python -m scripts.factset sync `
  --as-of-date 2026-08-31 `
  --output-dir C:\data\factset_earnings
```

### Common options

| Option | Purpose | Default |
| --- | --- | --- |
| `--output-dir` | Archive root containing raw files, manifests, and logs | `factset_earnings` |
| `--timeout` | HTTP timeout in seconds | `20` |
| `--max-retries` | Retries for temporary HTTP or network failures | `2` |
| `--force` | Permit replacement of a valid existing report | Disabled |
| `--lookback-days` | Latest search window or empty-archive Sync bootstrap window | `21` |

If `--output-dir` is relative, it is resolved relative to the current working directory. Supplying an absolute path makes the archive location unambiguous.

## 📁 Archive layout

For `--output-dir C:\data\factset_earnings`, the skill creates:

```text
C:\data\factset_earnings\
|-- raw\
|   `-- 2026\
|       `-- EarningsInsight_080726.pdf
|-- manifest\
|   |-- reports.csv
|   `-- discovery_checks.csv
`-- logs\
    `-- duplicate_sha256.log
```

Raw PDF paths follow:

```text
<output-dir>\raw\<year>\EarningsInsight_MMDDYY.pdf
```

### `reports.csv`

The canonical archive manifest contains only validated reports. It stores the report date, source URL, relative file path, SHA256, file size, download and verification timestamps, ETag, and HTTP last-modified value.

`report_date` is the unique logical key, and rows are sorted in ascending date order.

### `discovery_checks.csv`

The operational audit records URL checks and weekly skips. Result values include:

| Result | Meaning |
| --- | --- |
| `FOUND` | A new valid PDF was archived |
| `ALREADY_EXISTS` | A valid local PDF was reused |
| `NOT_PUBLISHED` | The candidate URL returned HTTP 404 |
| `HTTP_ERROR` | A network or non-success HTTP failure occurred |
| `VALIDATION_FAILED` | The response was not a valid PDF |
| `SKIPPED_WEEK` | A valid report already resolved that ISO week |

### Duplicate content

If different report dates unexpectedly produce the same SHA256, both dated reports remain archived. The collision is recorded in `discovery_checks.csv` and `logs/duplicate_sha256.log` for investigation.

## ♻️ Idempotency and safe reruns

Backfill and Sync are safe to rerun.

- Existing valid PDFs are reused.
- `reports.csv` never receives duplicate report-date rows.
- Raw PDFs are not overwritten unless `--force` is supplied.
- A stopped run can be resumed by running the same command again.
- Sync does not miss earlier transient failures after a newer report is archived.

## 🧪 Running the tests

The test suite lives beside the implementation under `scripts/tests/`:

```text
scripts/tests/
|-- __init__.py
|-- test_cli.py
`-- test_ingestion.py
```

- `test_cli.py` verifies the interactive operation menu, strict `YYYY-MM-DD` validation, Backfill's separate start/end prompts, Latest and Sync as-of prompts, and non-interactive explicit commands.
- `test_ingestion.py` verifies Friday-first weekly discovery, fallback to other weekdays, Backfill, Latest, multi-week Sync, local-file reuse, retries, PDF validation, idempotency, manifests, duplicate hashes, and recovery from earlier transient failures.

The tests create auto-cleaned temporary archives and inject mocked HTTP clients. They do not contact the live FactSet website or modify the real PDF archive.

```powershell
python -m unittest discover -s scripts/tests -v
```

## 🛠️ Troubleshooting

### Every candidate returns `HTTP_ERROR`

Confirm that the environment can access `https://advantage.factset.com`. Restricted or sandboxed environments may require network permission.

### A candidate returns HTTP 200 but is not archived

The response did not begin with `%PDF-` and was recorded as `VALIDATION_FAILED`. Review `manifest/discovery_checks.csv` for details.

### The manifest is locked

Close Excel or any other program that has `reports.csv` or `discovery_checks.csv` open, then rerun the same command. The archive operations are idempotent.

### Sync finds no new reports

Check the as-of date and `discovery_checks.csv`. Future dates or unpublished weeks normally produce `NOT_PUBLISHED`. A later Sync will retry dates after the newest archived report.
