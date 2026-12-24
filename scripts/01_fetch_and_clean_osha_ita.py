#!/usr/bin/env python3
"""
Deterministic OSHA ITA Scraper, SHA-256 Logger & DuckDB HNC Cleaning Pipeline
=============================================================================
Scrapes current Form 300A Summary Data (CY 2016-2025) and Form 300/301 Case
Detail Data (CY 2023-2025) plus official agency PDF dictionaries directly from
https://www.osha.gov/itadata, logs cryptographic SHA-256 checksums, enforces
Hard Negative Constraints HNC-01 through HNC-08 inside DuckDB, and exports
verified empirical summary priors to data/processed/.

All output manifests and tables use portable relative paths (zero local user
paths, emails, or secrets).

Usage:
    python scripts/01_fetch_and_clean_osha_ita.py
    python scripts/01_fetch_and_clean_osha_ita.py --force-download
"""
from __future__ import annotations

import argparse
import codecs
import csv
import datetime as dt
import hashlib
import json
import re
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import duckdb
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DOWNLOADS_DIR = RAW_DIR / "downloads"
EXTRACTED_DIR = RAW_DIR / "extracted"
DOCS_DIR = RAW_DIR / "docs"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
PARQUET_DIR = RAW_DIR / "parquet"
LEGACY_RAW_DUCKDB = RAW_DIR / "osha_ita.duckdb"
WORK_DUCKDB_PATH = Path(tempfile.gettempdir()) / "osha_ita_sprint1_work.duckdb"

OSHA_ITADATA_URL = "https://www.osha.gov/itadata"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

EXPECTED_300A_YEARS = set(range(2016, 2026))
EXPECTED_CASE_YEARS = {2023, 2024, 2025}

DOC_PDF_TARGETS = {
    "summary_data_dictionary.pdf",
    "case_detail_data_dictionary_2026.pdf",
    "ita_data_users_guide.pdf",
    "comparisonbetweenoshaita_data_and_bls_soii_estimates.pdf",
}

# HNC-07: Permanently redacted Form 301 columns that must never appear in public ITA CSVs
REDACTED_FORM301_COLUMNS = {
    "age",
    "date_of_birth",
    "dob",
    "sex",
    "gender",
    "date_hired",
    "hire_date",
    "er_visit",
    "treated_in_er",
    "inpatient_hospitalization",
    "hospitalized_overnight",
}

# HNC-06: 29 Federal OSHA Private-Sector States + DC (includes CT, IL, ME, NJ, NY
# whose State Plans cover public-sector employees ONLY, leaving private industry under
# Federal OSHA). Excludes the 21 private-sector State-Plan states + PR.
FEDERAL_OSHA_PRIVATE_STATES = (
    "AL", "AR", "CO", "CT", "DE", "FL", "GA", "ID", "IL", "KS",
    "LA", "MA", "ME", "MO", "MS", "MT", "ND", "NE", "NH", "NJ",
    "NY", "OH", "OK", "PA", "RI", "SD", "TX", "WI", "WV", "DC",
)

# Active mandatory state occupational heat-standard states (for Hypothesis H5)
STATE_HEAT_STANDARD_ALL = ("CA", "CO", "MD", "MN", "OR", "WA")
STATE_HEAT_STANDARD_INDOOR = ("CA", "MD", "MN", "OR")

SUMMARY_300A_CANONICAL_COLS = [
    "id",
    "establishment_name",
    "establishment_id",
    "ein",
    "company_name",
    "street_address",
    "city",
    "state",
    "zip_code",
    "naics_code",
    "naics_year",
    "industry_description",
    "establishment_type",
    "size",
    "annual_average_employees",
    "total_hours_worked",
    "no_injuries_illnesses",
    "total_deaths",
    "total_dafw_cases",
    "total_djtr_cases",
    "total_other_cases",
    "total_dafw_days",
    "total_djtr_days",
    "total_injuries",
    "total_skin_disorders",
    "total_respiratory_conditions",
    "total_poisonings",
    "total_hearing_loss",
    "total_other_illnesses",
    "created_timestamp",
    "change_reason",
    "year_filing_for",
]

CASE_DETAIL_CANONICAL_COLS = [
    "id",
    "establishment_id",
    "establishment_name",
    "ein",
    "company_name",
    "street_address",
    "city",
    "state",
    "zip_code",
    "naics_code",
    "naics_year",
    "industry_description",
    "establishment_type",
    "size",
    "annual_average_employees",
    "total_hours_worked",
    "case_number",
    "date_of_incident",
    "incident_outcome",
    "dafw_num_away",
    "djtr_num_tr",
    "type_of_incident",
    "time_started_work",
    "time_of_incident",
    "time_unknown",
    "date_of_death",
    "created_timestamp",
    "year_of_filing",
    "job_description",
    "soc_code",
    "soc_description",
    "soc_reviewed",
    "soc_probability",
    "unexpected_naics_soc_combo",
    "new_incident_location",
    "new_incident_description",
    "new_nar_before_incident",
    "new_nar_what_happened",
    "new_nar_injury_illness",
    "new_nar_object_substance",
    "nature_code_pred",
    "nature_title_pred",
    "part_code_pred",
    "part_title_pred",
    "event_code_pred",
    "event_title_pred",
    "source_code_pred",
    "source_title_pred",
    "sec_source_code_pred",
    "sec_source_title_pred",
]


def rel_posix(path: Path) -> str:
    """Return a portable POSIX relative path under PROJECT_ROOT."""
    return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()


def make_http_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_archive_year(label: str, filename: str) -> int | None:
    m_label = re.search(r"\b(20[12]\d)\b", label)
    if m_label:
        return int(m_label.group(1))
    before_through = re.split(r"through", filename, flags=re.IGNORECASE)[0]
    m_fn = re.search(r"(20[12]\d)", before_through)
    if m_fn:
        return int(m_fn.group(1))
    return None


def scrape_osha_itadata_links(session: requests.Session) -> list[dict[str, Any]]:
    """Dynamically scrape current .zip/.csv data archives and official PDF guides from osha.gov/itadata."""
    resp = session.get(OSHA_ITADATA_URL, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    assets: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href:
            continue
        full_url = urljoin(OSHA_ITADATA_URL, href)
        parsed = urlparse(full_url)
        ext = Path(parsed.path).suffix.lower()
        if ext not in {".zip", ".csv", ".pdf"}:
            continue
        if full_url in seen_urls:
            continue

        label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        raw_filename = unquote(Path(parsed.path).name)
        lower_label = label.lower()
        lower_fn = raw_filename.lower()

        family: str | None = None
        archive_year: int | None = None

        if ext in {".zip", ".csv"}:
            if "case detail" in lower_label or "case_detail" in lower_fn:
                family = "case_detail"
                archive_year = parse_archive_year(label, raw_filename)
            elif (
                "summary data" in lower_label
                or "300a_summary" in lower_fn
                or re.search(r"ita[\s_-]*data[\s_-]*cy", lower_fn)
            ):
                family = "summary_300a"
                archive_year = parse_archive_year(label, raw_filename)
        elif ext == ".pdf" and lower_fn in DOC_PDF_TARGETS:
            family = "documentation"

        if family is None:
            continue

        seen_urls.add(full_url)
        assets.append(
            {
                "family": family,
                "archive_year": archive_year,
                "label": label,
                "url": full_url,
                "filename": raw_filename,
                "ext": ext,
            }
        )

    found_300a = {a["archive_year"] for a in assets if a["family"] == "summary_300a"}
    found_case = {a["archive_year"] for a in assets if a["family"] == "case_detail"}
    missing_300a = sorted(EXPECTED_300A_YEARS - found_300a)
    missing_case = sorted(EXPECTED_CASE_YEARS - found_case)

    if missing_300a or missing_case:
        raise RuntimeError(
            f"Scrape validation failed on {OSHA_ITADATA_URL}: "
            f"missing_300a={missing_300a}, missing_case={missing_case}"
        )

    assets.sort(key=lambda x: (x["family"], -(x["archive_year"] or 0), x["filename"]))
    return assets


def inspect_utf8_and_count_lines(csv_path: Path) -> tuple[bool, bool, int]:
    """Single-pass streaming check for leading UTF-8 BOM, strict UTF-8 validity, and newline count."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    has_bom = False
    valid_utf8 = True
    newline_count = 0
    first_chunk = True

    with csv_path.open("rb") as f:
        while True:
            chunk = f.read(16 * 1024 * 1024)
            if not chunk:
                break
            if first_chunk:
                first_chunk = False
                if chunk.startswith(b"\xef\xbb\xbf"):
                    has_bom = True
                    chunk = chunk[3:]
            newline_count += chunk.count(b"\n")
            if valid_utf8:
                try:
                    decoder.decode(chunk, final=False)
                except UnicodeDecodeError:
                    valid_utf8 = False
        if valid_utf8:
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                valid_utf8 = False

    return has_bom, valid_utf8, newline_count


def transcode_csv_to_clean_utf8(src_path: Path, dst_path: Path) -> int:
    """Line-by-line UTF-8 sanitizer with cp1252 fallback and BOM stripping; preserves every physical line."""
    lines_written = 0
    with src_path.open("rb") as fin, dst_path.open("wb") as fout:
        for idx, raw_line in enumerate(fin):
            if idx == 0 and raw_line.startswith(b"\xef\xbb\xbf"):
                raw_line = raw_line[3:]
            try:
                raw_line.decode("utf-8")
                fout.write(raw_line)
            except UnicodeDecodeError:
                decoded = raw_line.decode("cp1252", errors="replace")
                fout.write(decoded.encode("utf-8"))
            lines_written += 1
    return lines_written


def process_single_asset(asset: dict[str, Any], force_download: bool) -> dict[str, Any]:
    session = make_http_session()
    family = asset["family"]
    year = asset["archive_year"]
    url = asset["url"]
    safe_dl_name = re.sub(r"[^A-Za-z0-9._-]+", "_", asset["filename"])

    target_dir = DOCS_DIR if family == "documentation" else DOWNLOADS_DIR
    dl_path = target_dir / safe_dl_name

    # HEAD check for Content-Length & Last-Modified
    remote_size: int | None = None
    last_modified: str | None = None
    etag: str | None = None
    try:
        hresp = session.head(url, timeout=20, allow_redirects=True)
        if hresp.ok:
            cl = hresp.headers.get("Content-Length")
            if cl and cl.isdigit():
                remote_size = int(cl)
            last_modified = hresp.headers.get("Last-Modified")
            etag = hresp.headers.get("ETag")
    except Exception:
        pass

    reused_download = False
    if (
        not force_download
        and dl_path.exists()
        and dl_path.stat().st_size > 0
        and (remote_size is None or dl_path.stat().st_size == remote_size)
    ):
        reused_download = True
        raw_sha256 = sha256_file(dl_path)
        raw_bytes = dl_path.stat().st_size
    else:
        part_path = dl_path.with_suffix(dl_path.suffix + ".part")
        h = hashlib.sha256()
        raw_bytes = 0
        with session.get(url, stream=True, timeout=(20, 180)) as resp:
            resp.raise_for_status()
            last_modified = last_modified or resp.headers.get("Last-Modified")
            etag = etag or resp.headers.get("ETag")
            with part_path.open("wb") as fout:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        fout.write(chunk)
                        h.update(chunk)
                        raw_bytes += len(chunk)
        part_path.replace(dl_path)
        raw_sha256 = h.hexdigest()

    record: dict[str, Any] = {
        "family": family,
        "archive_year": year,
        "label": asset["label"],
        "url": url,
        "download_relpath": rel_posix(dl_path),
        "raw_bytes": raw_bytes,
        "raw_sha256": raw_sha256,
        "reused_download": reused_download,
        "last_modified": last_modified,
        "etag": etag,
        "downloaded_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }

    if family == "documentation":
        return record

    # Extract CSV if zip, else reference direct CSV
    if asset["ext"] == ".zip":
        with zipfile.ZipFile(dl_path, "r") as zf:
            csv_members = [
                info
                for info in zf.infolist()
                if not info.is_dir()
                and info.filename.lower().endswith(".csv")
                and "__macosx" not in info.filename.lower()
            ]
            if not csv_members:
                raise RuntimeError(f"No CSV member found inside ZIP archive: {dl_path.name}")
            member = max(csv_members, key=lambda x: x.file_size)
            extracted_name = f"{family}_{year}__{re.sub(r'[^A-Za-z0-9._-]+', '_', Path(member.filename).name)}"
            extracted_csv = EXTRACTED_DIR / extracted_name
            if not (extracted_csv.exists() and extracted_csv.stat().st_size == member.file_size):
                part_csv = extracted_csv.with_suffix(".csv.part")
                with zf.open(member, "r") as zsrc, part_csv.open("wb") as fdst:
                    while True:
                        buf = zsrc.read(4 * 1024 * 1024)
                        if not buf:
                            break
                        fdst.write(buf)
                part_csv.replace(extracted_csv)
            extracted_csv_sha256 = sha256_file(extracted_csv)
            extracted_csv_bytes = extracted_csv.stat().st_size
            zip_entry_name = member.filename
    else:
        extracted_csv = dl_path
        extracted_csv_sha256 = raw_sha256
        extracted_csv_bytes = raw_bytes
        zip_entry_name = dl_path.name

    has_bom, valid_utf8, physical_newlines = inspect_utf8_and_count_lines(extracted_csv)
    sanitized_utf8 = False
    if has_bom or not valid_utf8:
        clean_csv = EXTRACTED_DIR / f"{family}_{year}__clean.utf8.csv"
        transcode_csv_to_clean_utf8(extracted_csv, clean_csv)
        duckdb_csv = clean_csv
        sanitized_utf8 = True
    else:
        duckdb_csv = extracted_csv

    record.update(
        {
            "zip_entry_name": zip_entry_name,
            "extracted_csv_relpath": rel_posix(extracted_csv),
            "extracted_csv_bytes": extracted_csv_bytes,
            "extracted_csv_sha256": extracted_csv_sha256,
            "duckdb_csv_relpath": rel_posix(duckdb_csv),
            "had_utf8_bom": has_bom,
            "raw_valid_utf8": valid_utf8,
            "sanitized_utf8_copy": sanitized_utf8,
            "physical_newline_count": physical_newlines,
        }
    )
    return record


def download_and_extract_assets(
    assets: list[dict[str, Any]],
    force_download: bool = False,
    max_workers: int = 4,
) -> list[dict[str, Any]]:
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACTED_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(process_single_asset, a, force_download): a for a in assets}
        for fut in as_completed(futs):
            rec = fut.result()
            print(
                f"  [OK] {rec['family']:13s} | CY={str(rec['archive_year'] or '-'):4s} | "
                f"{rec['raw_bytes']/1048576:6.2f} MB | sha256={rec['raw_sha256'][:12]}... | "
                f"reused={rec['reused_download']}"
            )
            results.append(rec)

    results.sort(key=lambda x: (x["family"], -(x["archive_year"] or 0), x["download_relpath"]))

    manifest_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_hub_url": OSHA_ITADATA_URL,
        "asset_count": len(results),
        "assets": results,
    }
    (PROCESSED_DIR / "osha_ita_download_manifest.json").write_text(
        json.dumps(manifest_payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    csv_fields = [
        "family",
        "archive_year",
        "label",
        "url",
        "download_relpath",
        "raw_bytes",
        "raw_sha256",
        "extracted_csv_relpath",
        "extracted_csv_bytes",
        "extracted_csv_sha256",
        "had_utf8_bom",
        "raw_valid_utf8",
        "sanitized_utf8_copy",
        "physical_newline_count",
        "last_modified",
        "downloaded_at_utc",
    ]
    with (PROCESSED_DIR / "osha_ita_checksums_sha256.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            writer.writerow(r)

    return results


def normalize_header(raw_col: str, family: str) -> str:
    col = raw_col.lstrip("\ufeff").strip().lower()
    if col == "size*":
        col = "size"
    col = re.sub(r"^(soc_(?:code|description|probability)|unexpected_naics_soc_combo)1$", r"\1", col)
    col = re.sub(r"^(new_[a-z_]+)2$", r"\1", col)
    col = re.sub(r"^([a-z_]+_pred)3$", r"\1", col)
    if col == "date_submitted":
        col = "created_timestamp"
    if family == "case_detail" and col == "year_filing_for":
        col = "year_of_filing"
    return col


def sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def stage_raw_tables_duckdb(con: duckdb.DuckDBPyConnection, manifest: list[dict[str, Any]]) -> dict[str, Any]:
    """Load all 10 Form 300A CSVs and 3 Case Detail CSVs into canonical DuckDB raw tables."""
    schema_audit: dict[str, Any] = {"summary_300a": {}, "case_detail": {}}

    # 1. Stage Form 300A (CY 2016-2025)
    summary_assets = [a for a in manifest if a["family"] == "summary_300a"]
    con.execute("DROP TABLE IF EXISTS summary_300a_raw;")
    for idx, asset in enumerate(summary_assets):
        csv_abs = PROJECT_ROOT / asset["duckdb_csv_relpath"]
        p_sql = sql_str(csv_abs.as_posix())
        read_opts = (
            f"delim=',', all_varchar=true, header=true, quote='\"', escape='\"', "
            f"strict_mode=false, null_padding=true, ignore_errors=true, parallel=false, max_line_size=10485760"
        )
        desc = con.execute(
            f"DESCRIBE SELECT * FROM read_csv({p_sql}, {read_opts});"
        ).fetchall()
        raw_cols = [row[0] for row in desc]
        norm_map: dict[str, str] = {}
        for rc in raw_cols:
            nc = normalize_header(rc, "summary_300a")
            if nc not in norm_map:
                norm_map[nc] = rc

        projections = []
        for canonical in SUMMARY_300A_CANONICAL_COLS:
            if canonical in norm_map:
                projections.append(f"src.{sql_ident(norm_map[canonical])} AS {sql_ident(canonical)}")
            elif canonical == "naics_year":
                projections.append("'2012' AS \"naics_year\"")
            else:
                projections.append(f"CAST(NULL AS VARCHAR) AS {sql_ident(canonical)}")
        projections.append(f"{int(asset['archive_year'])} AS source_year")
        projections.append(f"{sql_str(Path(asset['extracted_csv_relpath']).name)} AS source_file")

        select_sql = (
            f"SELECT {', '.join(projections)} "
            f"FROM read_csv({p_sql}, {read_opts}) AS src"
        )
        if idx == 0:
            con.execute(f"CREATE TABLE summary_300a_raw AS {select_sql};")
        else:
            con.execute(f"INSERT INTO summary_300a_raw {select_sql};")

        cnt = con.execute(
            "SELECT COUNT(*) FROM summary_300a_raw WHERE source_year = ?;", [int(asset["archive_year"])]
        ).fetchall()[0][0]
        schema_audit["summary_300a"][str(asset["archive_year"])] = {
            "raw_column_count": len(raw_cols),
            "loaded_rows": int(cnt),
            "has_naics_year_native": "naics_year" in norm_map,
            "used_date_submitted_alias": any(c.strip().lower() == "date_submitted" for c in raw_cols),
        }
        print(f"  [300A STAGED] CY {asset['archive_year']}: {cnt:,} rows ({len(raw_cols)} cols)")
        if cnt < 100_000:
            raise RuntimeError(
                f"Unexpectedly low Form 300A row count for CY {asset['archive_year']}: {cnt:,} (< 100,000)."
            )

    # 2. Stage Form 300/301 Case Detail (CY 2023-2025)
    case_assets = [a for a in manifest if a["family"] == "case_detail"]
    con.execute("DROP TABLE IF EXISTS case_detail_raw;")
    for idx, asset in enumerate(case_assets):
        csv_abs = PROJECT_ROOT / asset["duckdb_csv_relpath"]
        p_sql = sql_str(csv_abs.as_posix())
        read_opts = (
            f"delim=',', all_varchar=true, header=true, quote='\"', escape='\"', "
            f"strict_mode=false, null_padding=true, ignore_errors=true, parallel=false, max_line_size=10485760"
        )
        desc = con.execute(
            f"DESCRIBE SELECT * FROM read_csv({p_sql}, {read_opts});"
        ).fetchall()
        raw_cols = [row[0] for row in desc]

        # HNC-07 hard programmatic assertion against withheld Form 301 PII/clinical columns
        raw_lower = {c.lstrip("\ufeff").strip().lower() for c in raw_cols}
        forbidden_hits = sorted(raw_lower & REDACTED_FORM301_COLUMNS)
        if forbidden_hits:
            raise RuntimeError(f"HNC-07 violation: unexpected redacted columns present: {forbidden_hits}")

        norm_map = {}
        for rc in raw_cols:
            nc = normalize_header(rc, "case_detail")
            if nc not in norm_map:
                norm_map[nc] = rc

        has_oiics_pred = "nature_code_pred" in norm_map and "event_code_pred" in norm_map
        projections = []
        for canonical in CASE_DETAIL_CANONICAL_COLS:
            if canonical in norm_map:
                projections.append(f"src.{sql_ident(norm_map[canonical])} AS {sql_ident(canonical)}")
            else:
                projections.append(f"CAST(NULL AS VARCHAR) AS {sql_ident(canonical)}")
        projections.append(f"{int(asset['archive_year'])} AS source_year")
        projections.append(f"{sql_str(Path(asset['extracted_csv_relpath']).name)} AS source_file")
        projections.append(f"{'TRUE' if has_oiics_pred else 'FALSE'} AS has_oiics_pred")

        select_sql = (
            f"SELECT {', '.join(projections)} "
            f"FROM read_csv({p_sql}, {read_opts}) AS src"
        )
        if idx == 0:
            con.execute(f"CREATE TABLE case_detail_raw AS {select_sql};")
        else:
            con.execute(f"INSERT INTO case_detail_raw {select_sql};")

        cnt = con.execute(
            "SELECT COUNT(*) FROM case_detail_raw WHERE source_year = ?;", [int(asset["archive_year"])]
        ).fetchall()[0][0]
        schema_audit["case_detail"][str(asset["archive_year"])] = {
            "raw_column_count": len(raw_cols),
            "loaded_rows": int(cnt),
            "has_oiics_pred": has_oiics_pred,
            "has_unexpected_naics_soc_combo": "unexpected_naics_soc_combo" in norm_map,
            "has_soc_reviewed": "soc_reviewed" in norm_map,
            "used_year_filing_for_alias": any(c.strip().lower() == "year_filing_for" for c in raw_cols),
        }
        print(
            f"  [CASE STAGED] CY {asset['archive_year']}: {cnt:,} rows ({len(raw_cols)} cols, "
            f"oiics_pred={has_oiics_pred})"
        )

    return schema_audit


def apply_hnc_cleaning_duckdb(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Enforce HNC-01 through HNC-08 deterministically inside DuckDB."""
    # Helper macros for safe numeric, date, and shift-timestamp parsing
    con.execute(
        """
        CREATE OR REPLACE MACRO safe_bigint(x) AS
            CAST(ROUND(TRY_CAST(REPLACE(TRIM(COALESCE(x, '')), ',', '') AS DOUBLE)) AS BIGINT);

        CREATE OR REPLACE MACRO safe_double(x) AS
            TRY_CAST(REPLACE(TRIM(COALESCE(x, '')), ',', '') AS DOUBLE);

        CREATE OR REPLACE MACRO parse_incident_date(d) AS
            COALESCE(
                TRY_STRPTIME(TRIM(d), '%m/%d/%Y')::DATE,
                TRY_STRPTIME(TRIM(d), '%d%b%Y')::DATE,
                TRY_STRPTIME(TRIM(d), '%Y-%m-%d')::DATE,
                TRY_STRPTIME(TRIM(d), '%m-%d-%Y')::DATE,
                TRY_STRPTIME(TRIM(d), '%Y/%m/%d')::DATE,
                TRY_STRPTIME(TRIM(d), '%d-%b-%Y')::DATE,
                TRY_STRPTIME(TRIM(d), '%m/%d/%y')::DATE
            );

        CREATE OR REPLACE MACRO parse_time_minutes(t) AS
            CASE
                WHEN t IS NULL OR TRIM(t) = '' THEN NULL
                WHEN REGEXP_MATCHES(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])(:[0-5][0-9](\\.[0-9]+)?)?$') THEN
                    CASE
                        WHEN TRY_CAST(REGEXP_EXTRACT(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])', 1) AS INTEGER) = 24
                             AND TRY_CAST(REGEXP_EXTRACT(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])', 2) AS INTEGER) = 0
                        THEN 0
                        WHEN TRY_CAST(REGEXP_EXTRACT(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])', 1) AS INTEGER) <= 23
                        THEN TRY_CAST(REGEXP_EXTRACT(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])', 1) AS INTEGER) * 60
                           + TRY_CAST(REGEXP_EXTRACT(TRIM(t), '^([0-1]?[0-9]|2[0-4]):([0-5][0-9])', 2) AS INTEGER)
                        ELSE NULL
                    END
                WHEN REGEXP_MATCHES(UPPER(TRIM(t)), '^(0?[1-9]|1[0-2]):([0-5][0-9])(:[0-5][0-9](\\.[0-9]+)?)?\\s*([AP]M)$') THEN
                    (TRY_CAST(REGEXP_EXTRACT(UPPER(TRIM(t)), '^(0?[1-9]|1[0-2]):([0-5][0-9])', 1) AS INTEGER) % 12) * 60
                    + TRY_CAST(REGEXP_EXTRACT(UPPER(TRIM(t)), '^(0?[1-9]|1[0-2]):([0-5][0-9])', 2) AS INTEGER)
                    + CASE WHEN UPPER(TRIM(t)) LIKE '%PM' THEN 720 ELSE 0 END
                WHEN REGEXP_MATCHES(TRIM(t), '^([0-1][0-9]|2[0-3])([0-5][0-9])$') THEN
                    TRY_CAST(SUBSTR(TRIM(t), 1, 2) AS INTEGER) * 60
                    + TRY_CAST(SUBSTR(TRIM(t), 3, 2) AS INTEGER)
                ELSE NULL
            END;
        """
    )

    fed_states_sql = ", ".join(sql_str(s) for s in FEDERAL_OSHA_PRIVATE_STATES)
    heat_all_sql = ", ".join(sql_str(s) for s in STATE_HEAT_STANDARD_ALL)
    heat_indoor_sql = ", ".join(sql_str(s) for s in STATE_HEAT_STANDARD_INDOOR)

    # 1. Typed + Deduplicated Form 300A (pre-filter) with HNC-03 composite key & HNC-06 flags
    con.execute(
        f"""
        CREATE OR REPLACE TABLE summary_300a_typed AS
        WITH base AS (
            SELECT
                safe_bigint(id) AS id,
                safe_bigint(establishment_id) AS establishment_id,
                COALESCE(
                    CASE WHEN safe_bigint(year_filing_for) BETWEEN 2016 AND 2025
                         THEN CAST(safe_bigint(year_filing_for) AS INTEGER)
                         ELSE NULL END,
                    source_year
                ) AS filing_year,
                source_year,
                source_file,
                TRIM(establishment_name) AS establishment_name,
                TRIM(company_name) AS company_name,
                TRIM(ein) AS ein_raw,
                CASE
                    WHEN LENGTH(REGEXP_REPLACE(TRIM(COALESCE(ein, '')), '[^0-9]', '', 'g')) BETWEEN 7 AND 9
                         AND REGEXP_REPLACE(REGEXP_REPLACE(TRIM(COALESCE(ein, '')), '[^0-9]', '', 'g'), '0', '', 'g') <> ''
                    THEN LPAD(REGEXP_REPLACE(TRIM(COALESCE(ein, '')), '[^0-9]', '', 'g'), 9, '0')
                    ELSE NULL
                END AS ein_clean,
                TRIM(street_address) AS street_address,
                REGEXP_REPLACE(
                    REGEXP_REPLACE(UPPER(TRIM(COALESCE(street_address, ''))), '[^A-Z0-9 ]', '', 'g'),
                    '\\s+', ' ', 'g'
                ) AS normalized_street_address,
                TRIM(city) AS city,
                UPPER(TRIM(state)) AS state,
                TRIM(zip_code) AS zip_code_raw,
                CASE
                    WHEN LENGTH(REGEXP_REPLACE(TRIM(COALESCE(zip_code, '')), '[^0-9]', '', 'g')) >= 5
                    THEN SUBSTR(REGEXP_REPLACE(TRIM(COALESCE(zip_code, '')), '[^0-9]', '', 'g'), 1, 5)
                    WHEN LENGTH(REGEXP_REPLACE(TRIM(COALESCE(zip_code, '')), '[^0-9]', '', 'g')) = 4
                    THEN LPAD(REGEXP_REPLACE(TRIM(COALESCE(zip_code, '')), '[^0-9]', '', 'g'), 5, '0')
                    ELSE NULL
                END AS zip5,
                TRIM(naics_code) AS naics_code_raw,
                REGEXP_REPLACE(TRIM(COALESCE(naics_code, '')), '[^0-9]', '', 'g') AS naics_clean,
                CAST(safe_bigint(naics_year) AS INTEGER) AS naics_year,
                TRIM(industry_description) AS industry_description,
                CAST(safe_bigint(establishment_type) AS INTEGER) AS establishment_type,
                CAST(safe_bigint(size) AS INTEGER) AS size,
                safe_bigint(annual_average_employees) AS annual_average_employees,
                safe_bigint(total_hours_worked) AS total_hours_worked,
                CAST(safe_bigint(no_injuries_illnesses) AS INTEGER) AS no_injuries_illnesses,
                COALESCE(safe_bigint(total_deaths), 0) AS total_deaths,
                COALESCE(safe_bigint(total_dafw_cases), 0) AS total_dafw_cases,
                COALESCE(safe_bigint(total_djtr_cases), 0) AS total_djtr_cases,
                COALESCE(safe_bigint(total_other_cases), 0) AS total_other_cases,
                COALESCE(safe_bigint(total_dafw_days), 0) AS total_dafw_days,
                COALESCE(safe_bigint(total_djtr_days), 0) AS total_djtr_days,
                COALESCE(safe_bigint(total_injuries), 0) AS total_injuries,
                COALESCE(safe_bigint(total_skin_disorders), 0) AS total_skin_disorders,
                COALESCE(safe_bigint(total_respiratory_conditions), 0) AS total_respiratory_conditions,
                COALESCE(safe_bigint(total_poisonings), 0) AS total_poisonings,
                COALESCE(safe_bigint(total_hearing_loss), 0) AS total_hearing_loss,
                COALESCE(safe_bigint(total_other_illnesses), 0) AS total_other_illnesses,
                TRIM(created_timestamp) AS created_timestamp,
                TRIM(change_reason) AS change_reason
            FROM summary_300a_raw
        ),
        dedup AS (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY COALESCE(CAST(establishment_id AS VARCHAR), 'ID_' || COALESCE(CAST(id AS VARCHAR), '')),
                                 filing_year
                    ORDER BY created_timestamp DESC NULLS LAST, id DESC NULLS LAST
                ) AS rn
            FROM base
            WHERE filing_year BETWEEN 2016 AND 2025
        )
        SELECT
            id,
            establishment_id,
            filing_year,
            source_year,
            source_file,
            establishment_name,
            company_name,
            ein_raw,
            ein_clean,
            street_address,
            normalized_street_address,
            city,
            state,
            zip_code_raw,
            zip5,
            naics_code_raw,
            naics_clean,
            SUBSTR(naics_clean, 1, 2) AS naics2,
            SUBSTR(naics_clean, 1, 3) AS naics3,
            SUBSTR(naics_clean, 1, 4) AS naics4,
            CASE WHEN LENGTH(naics_clean) >= 6 THEN SUBSTR(naics_clean, 1, 6) ELSE naics_clean END AS naics6,
            CASE
                WHEN SUBSTR(naics_clean, 1, 2) IN ('31', '32', '33') THEN 'Manufacturing (NAICS 31-33)'
                WHEN SUBSTR(naics_clean, 1, 3) = '493' THEN 'Warehousing & Storage (NAICS 493)'
                WHEN SUBSTR(naics_clean, 1, 3) = '238' THEN 'Specialty Trade Contractors (NAICS 238)'
                ELSE 'Other Private Sectors'
            END AS sector_group,
            (SUBSTR(naics_clean, 1, 6) = '493110') AS is_naics_493110,
            naics_year,
            industry_description,
            establishment_type,
            size,
            annual_average_employees,
            total_hours_worked,
            CASE
                WHEN annual_average_employees > 0 AND total_hours_worked IS NOT NULL
                THEN CAST(total_hours_worked AS DOUBLE) / CAST(annual_average_employees AS DOUBLE)
                ELSE NULL
            END AS hours_per_worker,
            no_injuries_illnesses,
            GREATEST(total_deaths, 0) AS total_deaths,
            GREATEST(total_dafw_cases, 0) AS total_dafw_cases,
            GREATEST(total_djtr_cases, 0) AS total_djtr_cases,
            GREATEST(total_other_cases, 0) AS total_other_cases,
            GREATEST(total_deaths, 0) + GREATEST(total_dafw_cases, 0) + GREATEST(total_djtr_cases, 0) + GREATEST(total_other_cases, 0) AS total_recordable_cases,
            GREATEST(total_dafw_cases, 0) + GREATEST(total_djtr_cases, 0) AS total_dart_cases,
            GREATEST(total_dafw_days, 0) AS total_dafw_days,
            GREATEST(total_djtr_days, 0) AS total_djtr_days,
            GREATEST(total_injuries, 0) AS total_injuries,
            GREATEST(total_skin_disorders, 0) AS total_skin_disorders,
            GREATEST(total_respiratory_conditions, 0) AS total_respiratory_conditions,
            GREATEST(total_poisonings, 0) AS total_poisonings,
            GREATEST(total_hearing_loss, 0) AS total_hearing_loss,
            GREATEST(total_other_illnesses, 0) AS total_other_illnesses,
            MD5(
                COALESCE(ein_clean, UPPER(TRIM(COALESCE(company_name, '')))) || '|' ||
                COALESCE(normalized_street_address, '') || '|' ||
                COALESCE(zip5, '') || '|' ||
                COALESCE(SUBSTR(naics_clean, 1, 4), '')
            ) AS composite_facility_key,
            (state IN ({fed_states_sql})) AS is_federal_osha_state,
            (state IN ({heat_all_sql})) AS has_state_heat_standard,
            (state IN ({heat_indoor_sql})) AS has_indoor_heat_standard,
            created_timestamp,
            change_reason
        FROM dedup
        WHERE rn = 1;
        """
    )

    # Check if establishment_type is populated across all years
    estab_type_by_yr = con.execute(
        """
        SELECT filing_year,
               COUNT(*) AS n_total,
               SUM(CASE WHEN establishment_type = 1 THEN 1 ELSE 0 END) AS n_private,
               SUM(CASE WHEN establishment_type IS NULL THEN 1 ELSE 0 END) AS n_null_type
        FROM summary_300a_typed
        GROUP BY filing_year
        ORDER BY filing_year;
        """
    ).fetchall()
    null_estab_years = [int(r[0]) for r in estab_type_by_yr if r[2] == 0 and r[3] > 0]

    # 2. Clean Form 300A applying HNC-03, HNC-04, HNC-05, HNC-06
    # Note: where establishment_type is populated (all modern archives), enforce establishment_type = 1 strictly.
    estab_filter_clause = (
        "(establishment_type = 1 OR (filing_year IN ("
        + ", ".join(str(y) for y in null_estab_years)
        + ") AND establishment_type IS NULL))"
        if null_estab_years
        else "establishment_type = 1"
    )

    con.execute(
        f"""
        CREATE OR REPLACE TABLE summary_300a_clean AS
        WITH scoped AS (
            SELECT
                *,
                (total_hours_worked = 2000 * annual_average_employees) AS is_exact_2000h,
                (hours_per_worker >= 500.0 AND hours_per_worker <= 4500.0) AS passes_500h_sensitivity,
                LN(CAST(total_hours_worked AS DOUBLE)) AS ln_hours_offset
            FROM summary_300a_typed
            WHERE {estab_filter_clause}
              AND annual_average_employees >= 20
              AND total_hours_worked > 0
              AND hours_per_worker BETWEEN 200.0 AND 4500.0
        ),
        naics_iqr AS (
            SELECT
                naics6,
                filing_year,
                QUANTILE_CONT(hours_per_worker, 0.25) AS q25_hpw,
                QUANTILE_CONT(hours_per_worker, 0.75) AS q75_hpw
            FROM scoped
            WHERE naics6 IS NOT NULL AND naics6 <> ''
            GROUP BY naics6, filing_year
        ),
        sector_p99 AS (
            SELECT
                sector_group,
                filing_year,
                QUANTILE_CONT(CAST(total_dafw_cases AS DOUBLE), 0.99) AS p99_dafw_cases,
                QUANTILE_CONT(CAST(total_djtr_cases AS DOUBLE), 0.99) AS p99_djtr_cases,
                QUANTILE_CONT(CAST(total_dafw_days AS DOUBLE), 0.99) AS p99_dafw_days,
                QUANTILE_CONT(CAST(total_djtr_days AS DOUBLE), 0.99) AS p99_djtr_days
            FROM scoped
            GROUP BY sector_group, filing_year
        ),
        ein_counts AS (
            SELECT
                ein_clean,
                filing_year,
                COUNT(DISTINCT composite_facility_key) AS ein_plant_count
            FROM scoped
            WHERE ein_clean IS NOT NULL
            GROUP BY ein_clean, filing_year
        )
        SELECT
            s.*,
            COALESCE(e.ein_plant_count, 1) AS ein_plant_count,
            (COALESCE(e.ein_plant_count, 1) >= 5) AS is_multi_plant_ein_5plus,
            CASE
                WHEN q.q25_hpw IS NOT NULL AND q.q75_hpw IS NOT NULL
                THEN (
                    s.hours_per_worker < (q.q25_hpw - 2.5 * (q.q75_hpw - q.q25_hpw))
                    OR s.hours_per_worker > (q.q75_hpw + 2.5 * (q.q75_hpw - q.q25_hpw))
                )
                ELSE FALSE
            END AS is_naics6_iqr_outlier,
            LEAST(CAST(s.total_dafw_cases AS DOUBLE), COALESCE(p.p99_dafw_cases, CAST(s.total_dafw_cases AS DOUBLE))) AS total_dafw_cases_w99,
            LEAST(CAST(s.total_djtr_cases AS DOUBLE), COALESCE(p.p99_djtr_cases, CAST(s.total_djtr_cases AS DOUBLE))) AS total_djtr_cases_w99,
            LEAST(CAST(s.total_dafw_days AS DOUBLE), COALESCE(p.p99_dafw_days, CAST(s.total_dafw_days AS DOUBLE))) AS total_dafw_days_w99,
            LEAST(CAST(s.total_djtr_days AS DOUBLE), COALESCE(p.p99_djtr_days, CAST(s.total_djtr_days AS DOUBLE))) AS total_djtr_days_w99
        FROM scoped s
        LEFT JOIN naics_iqr q
          ON s.naics6 = q.naics6 AND s.filing_year = q.filing_year
        LEFT JOIN sector_p99 p
          ON s.sector_group = p.sector_group AND s.filing_year = p.filing_year
        LEFT JOIN ein_counts e
          ON s.ein_clean = e.ein_clean AND s.filing_year = e.filing_year;
        """
    )

    # 3. Clean Case Detail (CY 2023-2025) enforcing HNC-02, HNC-07, HNC-08 + OIICS + timestamps
    con.execute(
        """
        CREATE OR REPLACE TABLE case_detail_clean AS
        WITH base AS (
            SELECT
                safe_bigint(id) AS id,
                safe_bigint(establishment_id) AS establishment_id,
                COALESCE(
                    CASE WHEN safe_bigint(year_of_filing) BETWEEN 2023 AND 2025
                         THEN CAST(safe_bigint(year_of_filing) AS INTEGER)
                         ELSE NULL END,
                    source_year
                ) AS filing_year,
                source_year,
                has_oiics_pred,
                TRIM(case_number) AS case_number,
                parse_incident_date(date_of_incident) AS incident_date,
                CAST(safe_bigint(incident_outcome) AS INTEGER) AS incident_outcome,
                GREATEST(COALESCE(safe_bigint(dafw_num_away), 0), 0) AS dafw_num_away,
                GREATEST(COALESCE(safe_bigint(djtr_num_tr), 0), 0) AS djtr_num_tr,
                CAST(safe_bigint(type_of_incident) AS INTEGER) AS type_of_incident,
                TRIM(time_started_work) AS time_started_work_raw,
                TRIM(time_of_incident) AS time_of_incident_raw,
                COALESCE(CAST(safe_bigint(time_unknown) AS INTEGER), 0) AS time_unknown,
                parse_time_minutes(time_started_work) AS start_minutes,
                parse_time_minutes(time_of_incident) AS incident_minutes,
                TRIM(soc_code) AS soc_code_raw,
                CASE
                    WHEN TRIM(COALESCE(soc_code, '')) IN ('', '9999', '99-9999', '99-9999.00', '999999')
                    THEN NULL
                    ELSE TRIM(soc_code)
                END AS soc_code_clean,
                TRIM(soc_description) AS soc_description,
                safe_double(soc_probability) AS soc_probability,
                UPPER(TRIM(COALESCE(unexpected_naics_soc_combo, ''))) AS unexpected_naics_soc_combo,
                TRIM(nature_code_pred) AS nature_code_pred,
                TRIM(nature_title_pred) AS nature_title_pred,
                TRIM(part_code_pred) AS part_code_pred,
                TRIM(part_title_pred) AS part_title_pred,
                TRIM(event_code_pred) AS event_code_pred,
                TRIM(event_title_pred) AS event_title_pred,
                TRIM(source_code_pred) AS source_code_pred,
                TRIM(source_title_pred) AS source_title_pred,
                TRIM(sec_source_code_pred) AS sec_source_code_pred,
                TRIM(sec_source_title_pred) AS sec_source_title_pred,
                TRIM(created_timestamp) AS created_timestamp
            FROM case_detail_raw
        ),
        dedup AS (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY COALESCE(CAST(id AS VARCHAR),
                                          CAST(establishment_id AS VARCHAR) || '|' || COALESCE(case_number, '')),
                                 filing_year
                    ORDER BY created_timestamp DESC NULLS LAST
                ) AS rn
            FROM base
            WHERE filing_year BETWEEN 2023 AND 2025
        )
        SELECT
            id,
            establishment_id,
            filing_year,
            has_oiics_pred,
            case_number,
            incident_date,
            EXTRACT(MONTH FROM incident_date) AS incident_month,
            incident_outcome,
            dafw_num_away,
            djtr_num_tr,
            (dafw_num_away >= 180) AS is_dafw_180_cap,
            (djtr_num_tr >= 180) AS is_djtr_180_cap,
            type_of_incident,
            time_unknown,
            start_minutes,
            incident_minutes,
            CASE
                WHEN time_unknown = 0 AND start_minutes IS NOT NULL AND incident_minutes IS NOT NULL
                THEN CAST(((incident_minutes - start_minutes) + 1440) % 1440 AS DOUBLE) / 60.0
                ELSE NULL
            END AS raw_elapsed_shift_hours,
            CASE
                WHEN time_unknown = 0
                     AND start_minutes IS NOT NULL
                     AND incident_minutes IS NOT NULL
                     AND (CAST(((incident_minutes - start_minutes) + 1440) % 1440 AS DOUBLE) / 60.0) BETWEEN 0.0 AND 16.0
                THEN CAST(((incident_minutes - start_minutes) + 1440) % 1440 AS DOUBLE) / 60.0
                ELSE NULL
            END AS elapsed_shift_hours,
            CASE
                WHEN time_unknown = 0
                     AND start_minutes IS NOT NULL
                     AND incident_minutes IS NOT NULL
                     AND (CAST(((incident_minutes - start_minutes) + 1440) % 1440 AS DOUBLE) / 60.0) BETWEEN 8.5 AND 16.0
                THEN TRUE
                ELSE FALSE
            END AS is_shift_tail_8p5h,
            CASE
                WHEN time_unknown = 0 AND incident_minutes BETWEEN 780 AND 1140 THEN TRUE
                ELSE FALSE
            END AS is_afternoon_13_19,
            soc_code_raw,
            soc_code_clean,
            (TRIM(COALESCE(soc_code_raw, '')) IN ('9999', '99-9999', '99-9999.00', '999999')) AS is_soc_9999,
            soc_probability,
            unexpected_naics_soc_combo,
            (
                soc_code_clean IS NOT NULL
                AND COALESCE(soc_probability, 0.0) >= 0.85
                AND COALESCE(NULLIF(unexpected_naics_soc_combo, ''), 'N') = 'N'
            ) AS is_high_conf_soc,
            nature_code_pred,
            nature_title_pred,
            CASE
                WHEN NOT has_oiics_pred OR (COALESCE(nature_code_pred, '') = '' AND COALESCE(nature_title_pred, '') = '')
                THEN 'No_OIICS_Pred'
                WHEN REGEXP_MATCHES(
                    LOWER(COALESCE(nature_title_pred, '')),
                    '(fracture|amputat|avulsion|enucleat|lacerat|cut,|cuts,|puncture|open wound|severe wound|internal injur|burn|scald|intracranial|concussion|brain|spinal cord|bones, nerves|crush|electrocution|asphyxi|gunshot)'
                )
                     OR (filing_year = 2023 AND LEFT(TRIM(COALESCE(nature_code_pred, '')), 2) IN ('11', '13', '15', '16'))
                     OR (filing_year = 2024 AND LEFT(TRIM(COALESCE(nature_code_pred, '')), 2) IN ('11', '12', '15'))
                THEN 'Acute_High_Energy_Trauma'
                WHEN REGEXP_MATCHES(
                    LOWER(COALESCE(nature_title_pred, '')),
                    '(sprain|strain|tear|soreness|pain|hurt|carpal tunnel|tendonitis|tendinitis|bursitis|epicondylitis|dorsopath|hernia|musculoskeletal|connective tissue|pinched nerve|disc|soft tissue|repetitive|muscles, tendons)'
                )
                     OR (filing_year = 2023 AND LEFT(TRIM(COALESCE(nature_code_pred, '')), 2) IN ('12', '27'))
                     OR (filing_year = 2024 AND LEFT(TRIM(COALESCE(nature_code_pred, '')), 2) IN ('14', '27'))
                THEN 'MSD_Sprain_Strain_Connective'
                ELSE 'Other_or_Unclassified_Nature'
            END AS nature_bucket,
            event_code_pred,
            event_title_pred,
            CASE
                WHEN NOT has_oiics_pred OR (COALESCE(event_code_pred, '') = '' AND COALESCE(event_title_pred, '') = '')
                THEN 'No_OIICS_Pred'
                WHEN REGEXP_MATCHES(
                    LOWER(COALESCE(event_title_pred, '')),
                    '(overexertion|bodily reaction|repetitive motion|lifting|lowering|pushing|pulling|carrying|bending|twisting|reaching|kneeling|crawling|standing|sitting)'
                )
                     OR LEFT(TRIM(COALESCE(event_code_pred, '')), 1) = '7'
                THEN 'Overexertion_Repetitive_BodilyReaction'
                WHEN REGEXP_MATCHES(
                    LOWER(COALESCE(event_title_pred, '')),
                    '(contact with|struck|caught in|compressed|crushed|fall|slip|trip|transportation|roadway|pedestrian|vehicle|forklift|collision|fire|explosion|violence|assault|animal)'
                )
                     OR LEFT(TRIM(COALESCE(event_code_pred, '')), 1) IN ('1', '2', '3', '4', '6')
                THEN 'Acute_Contact_Falls_Transport'
                ELSE 'Other_or_Unclassified_Event'
            END AS event_bucket,
            part_code_pred,
            part_title_pred,
            source_code_pred,
            source_title_pred
        FROM dedup
        WHERE rn = 1;
        """
    )

    # 4. HNC-01 & HNC-02: LEFT JOIN anchored strictly on clean Form 300A (100+ employee scope)
    con.execute(
        """
        CREATE OR REPLACE TABLE case_detail_estab_agg AS
        SELECT
            establishment_id,
            filing_year,
            COUNT(*) AS linked_case_rows,
            SUM(CASE WHEN incident_outcome = 1 THEN 1 ELSE 0 END) AS cd_deaths,
            SUM(CASE WHEN incident_outcome = 2 THEN 1 ELSE 0 END) AS cd_dafw_cases,
            SUM(CASE WHEN incident_outcome = 3 THEN 1 ELSE 0 END) AS cd_djtr_cases,
            SUM(CASE WHEN incident_outcome = 4 THEN 1 ELSE 0 END) AS cd_other_cases,
            SUM(CASE WHEN incident_outcome IN (1, 2) AND dafw_num_away >= 14 THEN 1 ELSE 0 END) AS cd_severe_dafw_14d,
            SUM(CASE WHEN incident_outcome IN (1, 2) AND dafw_num_away >= 21 THEN 1 ELSE 0 END) AS cd_severe_dafw_21d,
            SUM(CASE WHEN incident_outcome = 2 AND dafw_num_away >= 7 THEN 1 ELSE 0 END) AS cd_dafw_7d,
            SUM(CASE WHEN is_dafw_180_cap THEN 1 ELSE 0 END) AS cd_dafw_180_cap_cases,
            SUM(CASE WHEN is_djtr_180_cap THEN 1 ELSE 0 END) AS cd_djtr_180_cap_cases,
            SUM(CASE WHEN elapsed_shift_hours IS NOT NULL THEN 1 ELSE 0 END) AS cd_valid_shift_ts_cases,
            SUM(CASE WHEN is_shift_tail_8p5h THEN 1 ELSE 0 END) AS cd_shift_tail_8p5h_cases,
            SUM(CASE WHEN is_shift_tail_8p5h AND incident_outcome IN (1, 2) AND dafw_num_away >= 14 THEN 1 ELSE 0 END) AS cd_shift_tail_severe_14d,
            SUM(CASE WHEN is_soc_9999 THEN 1 ELSE 0 END) AS cd_soc_9999_cases,
            SUM(CASE WHEN is_high_conf_soc THEN 1 ELSE 0 END) AS cd_high_conf_soc_cases,
            SUM(CASE WHEN nature_bucket = 'MSD_Sprain_Strain_Connective' AND incident_outcome = 2 THEN 1 ELSE 0 END) AS cd_msd_dafw,
            SUM(CASE WHEN nature_bucket = 'MSD_Sprain_Strain_Connective' AND incident_outcome = 3 THEN 1 ELSE 0 END) AS cd_msd_djtr,
            SUM(CASE WHEN nature_bucket = 'MSD_Sprain_Strain_Connective' AND incident_outcome = 3 THEN djtr_num_tr ELSE 0 END) AS cd_msd_djtr_days,
            SUM(CASE WHEN nature_bucket = 'Acute_High_Energy_Trauma' AND incident_outcome = 2 THEN 1 ELSE 0 END) AS cd_acute_dafw,
            SUM(CASE WHEN nature_bucket = 'Acute_High_Energy_Trauma' AND incident_outcome = 3 THEN 1 ELSE 0 END) AS cd_acute_djtr,
            SUM(CASE WHEN event_bucket = 'Overexertion_Repetitive_BodilyReaction' THEN 1 ELSE 0 END) AS cd_overexertion_cases,
            SUM(CASE WHEN event_bucket = 'Acute_Contact_Falls_Transport' THEN 1 ELSE 0 END) AS cd_acute_contact_cases,
            SUM(CASE WHEN incident_month IN (7, 8) THEN 1 ELSE 0 END) AS cd_jul_aug_cases,
            SUM(CASE WHEN incident_month IN (7, 8) AND is_afternoon_13_19 THEN 1 ELSE 0 END) AS cd_jul_aug_afternoon_cases,
            SUM(CASE WHEN incident_month IN (7, 8) AND incident_outcome = 2 AND dafw_num_away >= 7 THEN 1 ELSE 0 END) AS cd_jul_aug_dafw_7d,
            SUM(CASE WHEN incident_month IN (4, 5, 10) THEN 1 ELSE 0 END) AS cd_temperate_cases,
            SUM(CASE WHEN incident_month IN (4, 5, 10) AND is_afternoon_13_19 THEN 1 ELSE 0 END) AS cd_temperate_afternoon_cases,
            SUM(CASE WHEN incident_month IN (4, 5, 10) AND incident_outcome = 2 AND dafw_num_away >= 7 THEN 1 ELSE 0 END) AS cd_temperate_dafw_7d
        FROM case_detail_clean
        WHERE establishment_id IS NOT NULL
        GROUP BY establishment_id, filing_year;

        CREATE OR REPLACE TABLE estab_300a_case_left_joined_2023_2025 AS
        SELECT
            s.*,
            COALESCE(c.linked_case_rows, 0) AS linked_case_rows,
            (c.establishment_id IS NOT NULL) AS has_case_detail_match,
            COALESCE(c.cd_deaths, 0) AS cd_deaths,
            COALESCE(c.cd_dafw_cases, 0) AS cd_dafw_cases,
            COALESCE(c.cd_djtr_cases, 0) AS cd_djtr_cases,
            COALESCE(c.cd_other_cases, 0) AS cd_other_cases,
            COALESCE(c.cd_severe_dafw_14d, 0) AS cd_severe_dafw_14d,
            COALESCE(c.cd_severe_dafw_21d, 0) AS cd_severe_dafw_21d,
            COALESCE(c.cd_dafw_7d, 0) AS cd_dafw_7d,
            COALESCE(c.cd_dafw_180_cap_cases, 0) AS cd_dafw_180_cap_cases,
            COALESCE(c.cd_djtr_180_cap_cases, 0) AS cd_djtr_180_cap_cases,
            COALESCE(c.cd_valid_shift_ts_cases, 0) AS cd_valid_shift_ts_cases,
            COALESCE(c.cd_shift_tail_8p5h_cases, 0) AS cd_shift_tail_8p5h_cases,
            COALESCE(c.cd_shift_tail_severe_14d, 0) AS cd_shift_tail_severe_14d,
            COALESCE(c.cd_soc_9999_cases, 0) AS cd_soc_9999_cases,
            COALESCE(c.cd_high_conf_soc_cases, 0) AS cd_high_conf_soc_cases,
            COALESCE(c.cd_msd_dafw, 0) AS cd_msd_dafw,
            COALESCE(c.cd_msd_djtr, 0) AS cd_msd_djtr,
            COALESCE(c.cd_msd_djtr_days, 0) AS cd_msd_djtr_days,
            COALESCE(c.cd_acute_dafw, 0) AS cd_acute_dafw,
            COALESCE(c.cd_acute_djtr, 0) AS cd_acute_djtr,
            COALESCE(c.cd_overexertion_cases, 0) AS cd_overexertion_cases,
            COALESCE(c.cd_acute_contact_cases, 0) AS cd_acute_contact_cases,
            COALESCE(c.cd_jul_aug_cases, 0) AS cd_jul_aug_cases,
            COALESCE(c.cd_jul_aug_afternoon_cases, 0) AS cd_jul_aug_afternoon_cases,
            COALESCE(c.cd_jul_aug_dafw_7d, 0) AS cd_jul_aug_dafw_7d,
            COALESCE(c.cd_temperate_cases, 0) AS cd_temperate_cases,
            COALESCE(c.cd_temperate_afternoon_cases, 0) AS cd_temperate_afternoon_cases,
            COALESCE(c.cd_temperate_dafw_7d, 0) AS cd_temperate_dafw_7d
        FROM summary_300a_clean s
        LEFT JOIN case_detail_estab_agg c
          ON s.establishment_id = c.establishment_id
         AND s.filing_year = c.filing_year
        WHERE s.filing_year BETWEEN 2023 AND 2025
          AND (s.size IN (22, 3) OR s.annual_average_employees >= 100);
        """
    )

    # Programmatic HNC sanity assertions
    min_hpw, max_hpw = con.execute(
        "SELECT MIN(hours_per_worker), MAX(hours_per_worker) FROM summary_300a_clean;"
    ).fetchall()[0]
    assert min_hpw >= 200.0 and max_hpw <= 4500.0, f"HNC-05 failed: hpw range [{min_hpw}, {max_hpw}]"

    soc_9999_remaining = con.execute(
        "SELECT COUNT(*) FROM case_detail_clean WHERE soc_code_clean IN ('9999', '99-9999', '99-9999.00');"
    ).fetchall()[0][0]
    assert soc_9999_remaining == 0, f"HNC-08 failed: {soc_9999_remaining} unrecoded 9999 SOC codes"

    left_join_zero_inj = con.execute(
        "SELECT COUNT(*) FROM estab_300a_case_left_joined_2023_2025 WHERE no_injuries_illnesses = 2;"
    ).fetchall()[0][0]
    assert left_join_zero_inj > 0, "HNC-01 failed: zero-injury 100+ plants were not preserved!"

    # HNC-02 assertion: total hours on LEFT JOIN table equals deduplicated 300A 100+ hours identically
    hrs_300a, hrs_joined = con.execute(
        """
        SELECT
            (SELECT SUM(total_hours_worked) FROM summary_300a_clean
             WHERE filing_year BETWEEN 2023 AND 2025 AND (size IN (22, 3) OR annual_average_employees >= 100)),
            (SELECT SUM(total_hours_worked) FROM estab_300a_case_left_joined_2023_2025);
        """
    ).fetchall()[0]
    assert hrs_300a == hrs_joined, f"HNC-02 failed: 300A hours {hrs_300a} != joined hours {hrs_joined}"

    return {
        "null_estab_type_years": null_estab_years,
        "hnc05_min_hpw": round(float(min_hpw), 4),
        "hnc05_max_hpw": round(float(max_hpw), 4),
        "hnc08_unrecoded_9999_count": int(soc_9999_remaining),
        "hnc01_zero_injury_100plus_preserved": int(left_join_zero_inj),
        "hnc02_hours_match_exact": bool(hrs_300a == hrs_joined),
        "hnc07_redacted_columns_found": 0,
    }


def export_query_to_csv(con: duckdb.DuckDBPyConnection, sql: str, out_csv: Path) -> int:
    cur = con.cursor()
    try:
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
    finally:
        cur.close()
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(cols)
        writer.writerows(rows)
    return len(rows)


def export_empirical_priors(
    con: duckdb.DuckDBPyConnection,
    schema_audit: dict[str, Any],
    hnc_checks: dict[str, Any],
) -> dict[str, Any]:
    """Export all verified empirical summary prior CSVs and consolidated JSON digest."""
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    exported_files: dict[str, int] = {}

    # 1. HNC Cleaning Audit Waterfall (CY 2016-2025 + ALL)
    exported_files["hnc_cleaning_audit_waterfall.csv"] = export_query_to_csv(
        con,
        """
        WITH raw_yr AS (
            SELECT source_year AS filing_year, COUNT(*) AS raw_rows
            FROM summary_300a_raw
            GROUP BY source_year
        ),
        typed_yr AS (
            SELECT
                filing_year,
                COUNT(*) AS dedup_rows,
                SUM(CASE WHEN establishment_type = 1 THEN 1 ELSE 0 END) AS private_estab_type_1,
                SUM(CASE WHEN establishment_type IS NULL THEN 1 ELSE 0 END) AS null_estab_type_rows,
                SUM(CASE WHEN establishment_type IN (2, 3) THEN 1 ELSE 0 END) AS govt_estab_rows,
                SUM(CASE WHEN establishment_type = 1 AND annual_average_employees >= 20 THEN 1 ELSE 0 END) AS private_emp_gte_20,
                SUM(CASE WHEN establishment_type = 1 AND annual_average_employees >= 20
                              AND (total_hours_worked IS NULL OR total_hours_worked <= 0) THEN 1 ELSE 0 END) AS drop_nonpositive_hours,
                SUM(CASE WHEN establishment_type = 1 AND annual_average_employees >= 20
                              AND total_hours_worked > 0 AND hours_per_worker < 200.0 THEN 1 ELSE 0 END) AS drop_lt_200h,
                SUM(CASE WHEN establishment_type = 1 AND annual_average_employees >= 20
                              AND total_hours_worked > 0 AND hours_per_worker > 4500.0 THEN 1 ELSE 0 END) AS drop_gt_4500h
            FROM summary_300a_typed
            GROUP BY filing_year
        ),
        clean_yr AS (
            SELECT
                filing_year,
                COUNT(*) AS clean_200_4500_rows,
                SUM(CASE WHEN passes_500h_sensitivity THEN 1 ELSE 0 END) AS sensitivity_500_4500_rows,
                SUM(CASE WHEN is_exact_2000h THEN 1 ELSE 0 END) AS exact_2000h_flagged_rows,
                SUM(CASE WHEN is_naics6_iqr_outlier THEN 1 ELSE 0 END) AS naics6_iqr_outlier_rows,
                SUM(CASE WHEN no_injuries_illnesses = 2 THEN 1 ELSE 0 END) AS zero_injury_rows,
                SUM(CASE WHEN is_federal_osha_state THEN 1 ELSE 0 END) AS federal_osha_state_rows
            FROM summary_300a_clean
            GROUP BY filing_year
        ),
        per_year AS (
            SELECT
                CAST(t.filing_year AS VARCHAR) AS filing_year,
                COALESCE(r.raw_rows, 0) AS raw_rows,
                t.dedup_rows,
                t.private_estab_type_1,
                t.null_estab_type_rows,
                t.govt_estab_rows,
                t.private_emp_gte_20,
                t.drop_nonpositive_hours,
                t.drop_lt_200h,
                t.drop_gt_4500h,
                COALESCE(c.clean_200_4500_rows, 0) AS clean_200_4500_rows,
                COALESCE(c.sensitivity_500_4500_rows, 0) AS sensitivity_500_4500_rows,
                COALESCE(c.exact_2000h_flagged_rows, 0) AS exact_2000h_flagged_rows,
                ROUND(100.0 * COALESCE(c.exact_2000h_flagged_rows, 0) / NULLIF(c.clean_200_4500_rows, 0), 2) AS exact_2000h_pct,
                COALESCE(c.naics6_iqr_outlier_rows, 0) AS naics6_iqr_outlier_rows,
                COALESCE(c.zero_injury_rows, 0) AS zero_injury_rows,
                COALESCE(c.federal_osha_state_rows, 0) AS federal_osha_state_rows
            FROM typed_yr t
            LEFT JOIN raw_yr r ON t.filing_year = r.filing_year
            LEFT JOIN clean_yr c ON t.filing_year = c.filing_year
        )
        SELECT * FROM per_year
        UNION ALL
        SELECT
            'ALL_2016_2025' AS filing_year,
            SUM(raw_rows),
            SUM(dedup_rows),
            SUM(private_estab_type_1),
            SUM(null_estab_type_rows),
            SUM(govt_estab_rows),
            SUM(private_emp_gte_20),
            SUM(drop_nonpositive_hours),
            SUM(drop_lt_200h),
            SUM(drop_gt_4500h),
            SUM(clean_200_4500_rows),
            SUM(sensitivity_500_4500_rows),
            SUM(exact_2000h_flagged_rows),
            ROUND(100.0 * SUM(exact_2000h_flagged_rows) / NULLIF(SUM(clean_200_4500_rows), 0), 2),
            SUM(naics6_iqr_outlier_rows),
            SUM(zero_injury_rows),
            SUM(federal_osha_state_rows)
        FROM per_year
        ORDER BY filing_year;
        """,
        PROCESSED_DIR / "hnc_cleaning_audit_waterfall.csv",
    )

    # 2. OIICS Classification Crosswalk (CY 2023 vs CY 2024 auditability)
    exported_files["oiics_classification_crosswalk.csv"] = export_query_to_csv(
        con,
        """
        WITH nat AS (
            SELECT
                'Nature' AS oiics_dimension,
                COALESCE(nature_code_pred, '') AS code_pred,
                COALESCE(nature_title_pred, '') AS title_pred,
                nature_bucket AS assigned_bucket,
                SUM(CASE WHEN filing_year = 2023 THEN 1 ELSE 0 END) AS n_2023,
                SUM(CASE WHEN filing_year = 2024 THEN 1 ELSE 0 END) AS n_2024,
                COUNT(*) AS n_total
            FROM case_detail_clean
            WHERE has_oiics_pred
            GROUP BY nature_code_pred, nature_title_pred, nature_bucket
        ),
        evt AS (
            SELECT
                'Event' AS oiics_dimension,
                COALESCE(event_code_pred, '') AS code_pred,
                COALESCE(event_title_pred, '') AS title_pred,
                event_bucket AS assigned_bucket,
                SUM(CASE WHEN filing_year = 2023 THEN 1 ELSE 0 END) AS n_2023,
                SUM(CASE WHEN filing_year = 2024 THEN 1 ELSE 0 END) AS n_2024,
                COUNT(*) AS n_total
            FROM case_detail_clean
            WHERE has_oiics_pred
            GROUP BY event_code_pred, event_title_pred, event_bucket
        )
        SELECT * FROM nat
        UNION ALL
        SELECT * FROM evt
        ORDER BY oiics_dimension, n_total DESC;
        """,
        PROCESSED_DIR / "oiics_classification_crosswalk.csv",
    )

    # 3. Sector-Year Empirical Priors (Form 300A, CY 2016-2025, hours-weighted per HNC-04)
    exported_files["sector_year_empirical_priors_300a.csv"] = export_query_to_csv(
        con,
        """
        WITH expanded AS (
            SELECT sector_group AS sector_label, * FROM summary_300a_clean
            UNION ALL
            SELECT 'General Warehousing (NAICS 493110)' AS sector_label, *
            FROM summary_300a_clean
            WHERE is_naics_493110
        )
        SELECT
            sector_label,
            filing_year,
            COUNT(*) AS n_establishments,
            ROUND(100.0 * SUM(CASE WHEN no_injuries_illnesses = 2 THEN 1 ELSE 0 END) / COUNT(*), 2) AS zero_injury_pct,
            SUM(annual_average_employees) AS total_employees,
            SUM(total_hours_worked) AS total_hours_worked,
            SUM(total_deaths) AS total_deaths,
            SUM(total_dafw_cases) AS total_dafw_cases,
            SUM(total_djtr_cases) AS total_djtr_cases,
            SUM(total_other_cases) AS total_other_cases,
            SUM(total_dafw_days) AS total_dafw_days,
            SUM(total_djtr_days) AS total_djtr_days,
            ROUND(SUM(total_recordable_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS trir_hw,
            ROUND(SUM(total_dart_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dart_hw,
            ROUND(SUM(total_dafw_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dafw_rate_hw,
            ROUND(SUM(total_djtr_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS djtr_rate_hw,
            ROUND(100.0 * SUM(total_djtr_cases) / NULLIF(SUM(total_dafw_cases) + SUM(total_djtr_cases), 0), 2) AS djtr_share_of_dart_pct,
            ROUND(CAST(SUM(total_dafw_days) AS DOUBLE) / NULLIF(SUM(total_dafw_cases), 0), 2) AS mean_dafw_days_per_case,
            ROUND(CAST(SUM(total_djtr_days) AS DOUBLE) / NULLIF(SUM(total_djtr_cases), 0), 2) AS mean_djtr_days_per_case,
            ROUND(100.0 * SUM(CASE WHEN is_exact_2000h THEN 1 ELSE 0 END) / COUNT(*), 2) AS exact_2000h_pct,
            ROUND(QUANTILE_CONT(hours_per_worker, 0.50), 1) AS median_hpw,
            ROUND(QUANTILE_CONT(hours_per_worker, 0.75) - QUANTILE_CONT(hours_per_worker, 0.25), 1) AS iqr_hpw,
            ROUND(100.0 * SUM(CASE WHEN is_multi_plant_ein_5plus THEN 1 ELSE 0 END) / COUNT(*), 2) AS multi_plant_ein_5plus_pct
        FROM expanded
        GROUP BY sector_label, filing_year
        ORDER BY sector_label, filing_year;
        """,
        PROCESSED_DIR / "sector_year_empirical_priors_300a.csv",
    )

    # 4. Overtime Band Priors (H2 preview, all clean vs excluding exact 2000h default)
    exported_files["overtime_band_priors_300a.csv"] = export_query_to_csv(
        con,
        """
        WITH target AS (
            SELECT
                CASE
                    WHEN is_naics_493110 THEN 'General Warehousing (NAICS 493110)'
                    WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'Manufacturing (NAICS 31-33)'
                    WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'Specialty Trade Contractors (NAICS 238)'
                    ELSE NULL
                END AS target_sector,
                CASE
                    WHEN hours_per_worker < 500.0 THEN '01_[200,500)'
                    WHEN hours_per_worker < 1800.0 THEN '02_[500,1800)'
                    WHEN hours_per_worker < 2000.0 THEN '03_[1800,2000)'
                    WHEN is_exact_2000h THEN '04_Exact_2000h_Default'
                    WHEN hours_per_worker < 2250.0 THEN '05_(2000,2250)'
                    WHEN hours_per_worker < 2500.0 THEN '06_[2250,2500)'
                    ELSE '07_[2500,4500]'
                END AS hpw_band,
                *
            FROM summary_300a_clean
        )
        SELECT
            target_sector,
            hpw_band,
            COUNT(*) AS n_plant_years,
            SUM(annual_average_employees) AS total_employees,
            SUM(total_hours_worked) AS total_hours_worked,
            ROUND(QUANTILE_CONT(hours_per_worker, 0.50), 1) AS median_hpw,
            ROUND(SUM(total_recordable_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS trir_hw,
            ROUND(SUM(total_dart_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dart_hw,
            ROUND(SUM(total_dafw_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dafw_rate_hw,
            ROUND(SUM(total_djtr_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS djtr_rate_hw,
            ROUND(SUM(total_dafw_days) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 2) AS dafw_days_per_200k,
            ROUND(CAST(SUM(total_dafw_days) AS DOUBLE) / NULLIF(SUM(total_dafw_cases), 0), 2) AS mean_dafw_days_per_case,
            ROUND(100.0 * SUM(total_djtr_cases) / NULLIF(SUM(total_dart_cases), 0), 2) AS djtr_share_of_dart_pct
        FROM target
        WHERE target_sector IS NOT NULL
        GROUP BY target_sector, hpw_band
        ORDER BY target_sector, hpw_band;
        """,
        PROCESSED_DIR / "overtime_band_priors_300a.csv",
    )

    # 5. Scale x Multi-Plant EIN Priors (H1 & H3 preview, Form 300A CY 2016-2025)
    exported_files["scale_and_ein_priors_300a.csv"] = export_query_to_csv(
        con,
        """
        WITH target AS (
            SELECT
                CASE
                    WHEN is_naics_493110 THEN 'General Warehousing (NAICS 493110)'
                    WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'Manufacturing (NAICS 31-33)'
                    WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'Specialty Trade Contractors (NAICS 238)'
                    ELSE NULL
                END AS target_sector,
                CASE
                    WHEN annual_average_employees < 100 THEN '1_20_to_99'
                    WHEN annual_average_employees < 250 THEN '2_100_to_249'
                    WHEN annual_average_employees < 500 THEN '3_250_to_499'
                    WHEN annual_average_employees < 1000 THEN '4_500_to_999'
                    ELSE '5_1000_plus'
                END AS emp_scale_band,
                CASE
                    WHEN ein_plant_count = 1 THEN '1_Single_Plant'
                    WHEN ein_plant_count BETWEEN 2 AND 4 THEN '2_Small_Multi_2_4'
                    WHEN ein_plant_count BETWEEN 5 AND 19 THEN '3_Mid_Multi_5_19'
                    ELSE '4_Large_Multi_20plus'
                END AS ein_network_tier,
                *
            FROM summary_300a_clean
        )
        SELECT
            target_sector,
            emp_scale_band,
            ein_network_tier,
            COUNT(*) AS n_plant_years,
            SUM(total_hours_worked) AS total_hours_worked,
            ROUND(SUM(total_recordable_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS trir_hw,
            ROUND(SUM(total_dart_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dart_hw,
            ROUND(SUM(total_dafw_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dafw_rate_hw,
            ROUND(SUM(total_djtr_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS djtr_rate_hw,
            ROUND(100.0 * SUM(total_djtr_cases) / NULLIF(SUM(total_dart_cases), 0), 2) AS djtr_share_of_dart_pct,
            ROUND(CAST(SUM(total_djtr_days) AS DOUBLE) / NULLIF(SUM(total_djtr_cases), 0), 2) AS mean_djtr_days_per_case
        FROM target
        WHERE target_sector IS NOT NULL
        GROUP BY target_sector, emp_scale_band, ein_network_tier
        ORDER BY target_sector, emp_scale_band, ein_network_tier;
        """,
        PROCESSED_DIR / "scale_and_ein_priors_300a.csv",
    )

    # 6. Case Detail LEFT JOIN & Mechanism Priors (CY 2023-2025, HNC-01/HNC-08 + H1/H2/H3/H5)
    exported_files["case_detail_join_and_mechanism_priors_2023_2025.csv"] = export_query_to_csv(
        con,
        """
        WITH scoped AS (
            SELECT
                CASE
                    WHEN is_naics_493110 THEN 'General Warehousing (NAICS 493110)'
                    WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 'Manufacturing (NAICS 31-33)'
                    WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 'Specialty Trade Contractors (NAICS 238)'
                    ELSE 'Other Private Sectors'
                END AS target_sector,
                *
            FROM estab_300a_case_left_joined_2023_2025
        )
        SELECT
            target_sector,
            filing_year,
            COUNT(*) AS n_100plus_300a_plants,
            SUM(CASE WHEN no_injuries_illnesses = 2 THEN 1 ELSE 0 END) AS zero_injury_plants_preserved_hnc01,
            ROUND(100.0 * SUM(CASE WHEN no_injuries_illnesses = 2 THEN 1 ELSE 0 END) / COUNT(*), 2) AS zero_injury_pct_hnc01,
            SUM(CASE WHEN has_case_detail_match THEN 1 ELSE 0 END) AS plants_with_case_detail_rows,
            SUM(total_hours_worked) AS total_hours_300a_hnc02,
            SUM(linked_case_rows) AS total_linked_cases,
            SUM(cd_soc_9999_cases) AS soc_9999_cases_hnc08,
            ROUND(100.0 * SUM(cd_soc_9999_cases) / NULLIF(SUM(linked_case_rows), 0), 2) AS soc_9999_pct_hnc08,
            ROUND(100.0 * SUM(cd_high_conf_soc_cases) / NULLIF(SUM(linked_case_rows), 0), 2) AS high_conf_soc_pct_hnc08,
            ROUND(100.0 * SUM(cd_dafw_180_cap_cases) / NULLIF(SUM(cd_dafw_cases), 0), 2) AS dafw_180d_cap_pct,
            ROUND(100.0 * SUM(cd_djtr_180_cap_cases) / NULLIF(SUM(cd_djtr_cases), 0), 2) AS djtr_180d_cap_pct,
            SUM(cd_valid_shift_ts_cases) AS valid_shift_ts_cases,
            ROUND(100.0 * SUM(cd_shift_tail_8p5h_cases) / NULLIF(SUM(cd_valid_shift_ts_cases), 0), 2) AS shift_tail_8p5h_pct,
            ROUND(100.0 * SUM(cd_shift_tail_severe_14d) / NULLIF(SUM(cd_shift_tail_8p5h_cases), 0), 2) AS shift_tail_severe_14d_share_pct,
            ROUND(100.0 * SUM(cd_msd_djtr) / NULLIF(SUM(cd_msd_dafw) + SUM(cd_msd_djtr), 0), 2) AS msd_djtr_share_pct_h1,
            ROUND(100.0 * SUM(cd_acute_djtr) / NULLIF(SUM(cd_acute_dafw) + SUM(cd_acute_djtr), 0), 2) AS acute_djtr_share_pct_h1,
            ROUND(SUM(cd_overexertion_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS overexertion_rate_hw_h3,
            ROUND(SUM(cd_acute_contact_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS acute_contact_rate_hw_h3,
            ROUND(CAST(SUM(cd_jul_aug_cases) AS DOUBLE) / NULLIF(SUM(cd_temperate_cases), 0), 3) AS jul_aug_to_temperate_ratio_h5,
            ROUND(100.0 * SUM(cd_jul_aug_afternoon_cases) / NULLIF(SUM(cd_jul_aug_cases), 0), 2) AS jul_aug_afternoon_pct_h5
        FROM scoped
        GROUP BY target_sector, filing_year
        ORDER BY target_sector, filing_year;
        """,
        PROCESSED_DIR / "case_detail_join_and_mechanism_priors_2023_2025.csv",
    )

    # 7. NAICS 238 Longitudinal Pyramid Truncation Priors (HNC-03 composite key, H4 preview)
    exported_files["naics238_pyramid_truncation_priors.csv"] = export_query_to_csv(
        con,
        """
        WITH n238_panel AS (
            SELECT
                composite_facility_key,
                filing_year,
                SUM(annual_average_employees) AS emp,
                SUM(total_hours_worked) AS hrs,
                SUM(total_deaths) AS deaths,
                SUM(total_dafw_cases) AS dafw_cases,
                SUM(total_djtr_cases) AS djtr_cases,
                SUM(total_other_cases) AS other_cases,
                SUM(total_dafw_days) AS dafw_days
            FROM summary_300a_clean
            WHERE sector_group = 'Specialty Trade Contractors (NAICS 238)'
            GROUP BY composite_facility_key, filing_year
        ),
        paired AS (
            SELECT
                t.filing_year AS year_t,
                t1.filing_year AS year_t1,
                CASE
                    WHEN t.dafw_cases = 0 AND t.djtr_cases = 0 AND t.other_cases = 0 THEN '1_Zero_Injury_t'
                    WHEN t.dafw_cases >= 1 AND t.other_cases = 0 THEN '2_Truncated_ZeroColJ_DAFW_t'
                    WHEN t.dafw_cases >= 1 AND t.other_cases >= 1 THEN '3_NonTruncated_ColJ_and_DAFW_t'
                    ELSE '4_Other_NonDAFW_Injuries_t'
                END AS pyramid_group_t,
                t.hrs AS hrs_t,
                t1.hrs AS hrs_t1,
                (t.dafw_cases + t.djtr_cases) * 200000.0 / NULLIF(t.hrs, 0) AS dart_t,
                t1.dafw_cases AS dafw_cases_t1,
                t1.dafw_days AS dafw_days_t1,
                t1.deaths AS deaths_t1,
                (t.dafw_cases >= 1 AND (CAST(t.dafw_days AS DOUBLE) / NULLIF(t.dafw_cases, 0)) >= 14.0) AS severe_dafw_t
            FROM n238_panel t
            INNER JOIN n238_panel t1
              ON t.composite_facility_key = t1.composite_facility_key
             AND t1.filing_year = t.filing_year + 1
        )
        SELECT
            CASE WHEN year_t >= 2021 THEN 'Recent_2021_2024_to_2025' ELSE 'Earlier_2016_2020_to_2021' END AS panel_window,
            pyramid_group_t,
            COUNT(*) AS n_linked_plant_pairs,
            SUM(hrs_t1) AS total_hours_t1,
            ROUND(AVG(dart_t), 3) AS mean_dart_t,
            ROUND(SUM(dafw_cases_t1) * 200000.0 / NULLIF(SUM(hrs_t1), 0), 3) AS dafw_rate_hw_t1,
            ROUND(SUM(dafw_days_t1) * 200000.0 / NULLIF(SUM(hrs_t1), 0), 2) AS dafw_days_per_200k_t1,
            ROUND(CAST(SUM(dafw_days_t1) AS DOUBLE) / NULLIF(SUM(dafw_cases_t1), 0), 2) AS mean_dafw_days_per_case_t1,
            SUM(deaths_t1) AS total_deaths_t1,
            ROUND(SUM(deaths_t1) * 200000000.0 / NULLIF(SUM(hrs_t1), 0), 3) AS deaths_per_100k_fte_t1
        FROM paired
        GROUP BY panel_window, pyramid_group_t
        ORDER BY panel_window, pyramid_group_t;
        """,
        PROCESSED_DIR / "naics238_pyramid_truncation_priors.csv",
    )

    # 8. Consolidated Sprint 1 Summary JSON
    totals_300a = con.execute(
        """
        SELECT
            COUNT(*) AS clean_plant_years_2016_2025,
            SUM(CASE WHEN filing_year BETWEEN 2023 AND 2025 THEN 1 ELSE 0 END) AS clean_plant_years_2023_2025,
            COUNT(DISTINCT composite_facility_key) AS unique_composite_facilities_hnc03,
            SUM(CASE WHEN is_exact_2000h THEN 1 ELSE 0 END) AS exact_2000h_rows,
            SUM(CASE WHEN passes_500h_sensitivity THEN 1 ELSE 0 END) AS sensitivity_500h_rows,
            SUM(CASE WHEN is_federal_osha_state THEN 1 ELSE 0 END) AS federal_osha_state_rows,
            SUM(CASE WHEN sector_group = 'Manufacturing (NAICS 31-33)' THEN 1 ELSE 0 END) AS n_mfg_31_33,
            SUM(CASE WHEN sector_group = 'Warehousing & Storage (NAICS 493)' THEN 1 ELSE 0 END) AS n_wh_493,
            SUM(CASE WHEN is_naics_493110 THEN 1 ELSE 0 END) AS n_wh_493110,
            SUM(CASE WHEN sector_group = 'Specialty Trade Contractors (NAICS 238)' THEN 1 ELSE 0 END) AS n_trades_238
        FROM summary_300a_clean;
        """
    ).fetchall()[0]

    totals_case = con.execute(
        """
        SELECT
            COUNT(*) AS clean_cases_2023_2025,
            SUM(CASE WHEN has_oiics_pred THEN 1 ELSE 0 END) AS cases_with_oiics_pred_2023_2024,
            SUM(CASE WHEN is_soc_9999 THEN 1 ELSE 0 END) AS soc_9999_cases,
            SUM(CASE WHEN is_high_conf_soc THEN 1 ELSE 0 END) AS high_conf_soc_cases,
            SUM(CASE WHEN time_unknown = 0 THEN 1 ELSE 0 END) AS time_known_cases,
            SUM(CASE WHEN elapsed_shift_hours IS NOT NULL THEN 1 ELSE 0 END) AS valid_elapsed_shift_cases,
            SUM(CASE WHEN is_dafw_180_cap THEN 1 ELSE 0 END) AS dafw_180d_cap_cases,
            SUM(CASE WHEN is_djtr_180_cap THEN 1 ELSE 0 END) AS djtr_180d_cap_cases
        FROM case_detail_clean;
        """
    ).fetchall()[0]

    join_summary = con.execute(
        """
        SELECT
            COUNT(*) AS total_100plus_300a_plant_years_2023_2025,
            SUM(CASE WHEN no_injuries_illnesses = 2 THEN 1 ELSE 0 END) AS zero_injury_100plus_plants,
            SUM(CASE WHEN has_case_detail_match THEN 1 ELSE 0 END) AS matched_case_detail_plants,
            SUM(linked_case_rows) AS total_linked_case_rows
        FROM estab_300a_case_left_joined_2023_2025;
        """
    ).fetchall()[0]

    sector_2023_2025_rates = con.execute(
        """
        WITH exp AS (
            SELECT sector_group AS lbl, * FROM summary_300a_clean WHERE filing_year BETWEEN 2023 AND 2025
            UNION ALL
            SELECT 'General Warehousing (NAICS 493110)' AS lbl, * FROM summary_300a_clean
            WHERE filing_year BETWEEN 2023 AND 2025 AND is_naics_493110
        )
        SELECT
            lbl,
            COUNT(*) AS n_plant_years,
            ROUND(SUM(total_recordable_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS trir_hw,
            ROUND(SUM(total_dart_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dart_hw,
            ROUND(SUM(total_dafw_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS dafw_hw,
            ROUND(SUM(total_djtr_cases) * 200000.0 / NULLIF(SUM(total_hours_worked), 0), 3) AS djtr_hw,
            ROUND(100.0 * SUM(total_djtr_cases) / NULLIF(SUM(total_dart_cases), 0), 2) AS djtr_share_pct
        FROM exp
        GROUP BY lbl
        ORDER BY lbl;
        """
    ).fetchall()

    summary_payload = {
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_hub_url": OSHA_ITADATA_URL,
        "schema_audit": schema_audit,
        "hnc_verification_gates": hnc_checks,
        "form_300a_clean_totals": {
            "clean_plant_years_2016_2025": int(totals_300a[0]),
            "clean_plant_years_2023_2025": int(totals_300a[1]),
            "unique_composite_facilities_hnc03": int(totals_300a[2]),
            "exact_2000h_rows": int(totals_300a[3]),
            "exact_2000h_pct": round(100.0 * totals_300a[3] / max(totals_300a[0], 1), 2),
            "sensitivity_500h_rows": int(totals_300a[4]),
            "federal_osha_state_rows": int(totals_300a[5]),
            "federal_osha_state_pct": round(100.0 * totals_300a[5] / max(totals_300a[0], 1), 2),
            "n_mfg_31_33": int(totals_300a[6]),
            "n_wh_493": int(totals_300a[7]),
            "n_wh_493110": int(totals_300a[8]),
            "n_trades_238": int(totals_300a[9]),
        },
        "case_detail_clean_totals_2023_2025": {
            "clean_cases_2023_2025": int(totals_case[0]),
            "cases_with_oiics_pred_2023_2024": int(totals_case[1]),
            "soc_9999_cases": int(totals_case[2]),
            "soc_9999_pct": round(100.0 * totals_case[2] / max(totals_case[0], 1), 2),
            "high_conf_soc_cases": int(totals_case[3]),
            "high_conf_soc_pct": round(100.0 * totals_case[3] / max(totals_case[0], 1), 2),
            "time_known_cases": int(totals_case[4]),
            "valid_elapsed_shift_cases": int(totals_case[5]),
            "valid_elapsed_shift_pct_of_time_known": round(
                100.0 * totals_case[5] / max(totals_case[4], 1), 2
            ),
            "dafw_180d_cap_cases": int(totals_case[6]),
            "djtr_180d_cap_cases": int(totals_case[7]),
        },
        "left_join_100plus_hnc01_summary_2023_2025": {
            "total_100plus_300a_plant_years": int(join_summary[0]),
            "zero_injury_100plus_plants_preserved": int(join_summary[1]),
            "zero_injury_100plus_pct": round(100.0 * join_summary[1] / max(join_summary[0], 1), 2),
            "matched_case_detail_plants": int(join_summary[2]),
            "total_linked_case_rows": int(join_summary[3]),
        },
        "sector_pooled_rates_2023_2025": [
            {
                "sector": r[0],
                "n_plant_years": int(r[1]),
                "trir_hw": float(r[2]),
                "dart_hw": float(r[3]),
                "dafw_hw": float(r[4]),
                "djtr_hw": float(r[5]),
                "djtr_share_of_dart_pct": float(r[6]),
            }
            for r in sector_2023_2025_rates
        ],
        "exported_csv_row_counts": exported_files,
    }

    (PROCESSED_DIR / "sprint1_empirical_priors_summary.json").write_text(
        json.dumps(summary_payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary_payload


def export_clean_parquet_snapshots(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    """Export ZSTD-compressed clean tables for lock-free :memory: reads in Sprint 2."""
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    tables = [
        "summary_300a_clean",
        "case_detail_clean",
        "estab_300a_case_left_joined_2023_2025",
    ]
    meta: dict[str, dict[str, Any]] = {}
    for tbl in tables:
        out_path = PARQUET_DIR / f"{tbl}.parquet"
        for attempt in range(3):
            try:
                if out_path.exists():
                    out_path.unlink()
                break
            except PermissionError:
                time.sleep(1.0)
        con.execute(
            f"COPY {tbl} TO {sql_str(out_path.as_posix())} (FORMAT PARQUET, COMPRESSION ZSTD);"
        )
        n_rows = con.execute(f"SELECT COUNT(*) FROM {tbl};").fetchall()[0][0]
        meta[tbl] = {
            "relpath": rel_posix(out_path),
            "rows": int(n_rows),
            "size_mb": round(out_path.stat().st_size / 1048576.0, 2),
        }
        print(f"  [PARQUET] {tbl}: {n_rows:,} rows -> {rel_posix(out_path)} ({meta[tbl]['size_mb']:.2f} MB)")
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scrape OSHA ITA CY 2016-2025 archives, log SHA-256, enforce HNC-01..08 in DuckDB, and export priors."
    )
    parser.add_argument("--force-download", action="store_true", help="Re-download files even if already present.")
    parser.add_argument("--workers", type=int, default=4, help="Parallel download worker count (default: 4).")
    args = parser.parse_args()

    print(f"[1/5] Scraping live download links from {OSHA_ITADATA_URL} ...")
    session = make_http_session()
    assets = scrape_osha_itadata_links(session)
    print(f"      Discovered {len(assets)} assets (10 Form 300A + 3 Case Detail + {sum(a['family']=='documentation' for a in assets)} PDF docs).")

    print(f"[2/5] Downloading, verifying SHA-256 checksums, and extracting CSVs ({args.workers} workers) ...")
    manifest = download_and_extract_assets(assets, force_download=args.force_download, max_workers=args.workers)

    # Best-effort cleanup of any legacy raw .duckdb and previous %TEMP% scratch database
    for p in (
        LEGACY_RAW_DUCKDB,
        LEGACY_RAW_DUCKDB.with_suffix(".duckdb.wal"),
        WORK_DUCKDB_PATH,
        WORK_DUCKDB_PATH.with_suffix(".duckdb.wal"),
    ):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass

    print("[3/5] Staging raw tables and enforcing HNC-01..HNC-08 in DuckDB (<temp>/osha_ita_sprint1_work.duckdb) ...")
    con = duckdb.connect(str(WORK_DUCKDB_PATH))
    try:
        con.execute("PRAGMA threads=8;")
        schema_audit = stage_raw_tables_duckdb(con, manifest)
        hnc_checks = apply_hnc_cleaning_duckdb(con)

        print("[4/5] Exporting verified empirical summary priors to data/processed/ ...")
        summary = export_empirical_priors(con, schema_audit, hnc_checks)

        print("[5/5] Exporting ZSTD Parquet snapshots to data/raw/parquet/ ...")
        parquet_meta = export_clean_parquet_snapshots(con)
        summary["clean_parquet_snapshots"] = parquet_meta
        (PROCESSED_DIR / "sprint1_empirical_priors_summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    finally:
        con.close()
        for p in (WORK_DUCKDB_PATH, WORK_DUCKDB_PATH.with_suffix(".duckdb.wal")):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    print("\n=== SPRINT 1 INGESTION & HNC VERIFICATION COMPLETE ===")
    print(json.dumps(summary["form_300a_clean_totals"], indent=2))
    print(json.dumps(summary["case_detail_clean_totals_2023_2025"], indent=2))
    print(json.dumps(summary["left_join_100plus_hnc01_summary_2023_2025"], indent=2))
    print(json.dumps(summary["hnc_verification_gates"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
