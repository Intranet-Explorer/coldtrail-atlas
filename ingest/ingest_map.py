#!/usr/bin/env python3
"""Ingest Murder Accountability Project (MAP) data into the canonical SQLite DB.

Sources (downloaded from murderdata.org/p/data-docs.html, cached in data/):
  map_shr.csv  - Supplementary Homicide Report, case-level, 1976-2025,
                 ~929k victim rows incl. MAP's FOIA-obtained records.
                 One row per victim; each becomes a `cases` row with
                 case_type='homicide' plus a 1:1 `homicide_details` row.
  map_ucr.csv  - FBI UCR annual homicide aggregates (agency x year) -> ucr_annual.

Notes:
  - MAP row IDs repeat for multi-victim incidents; we append an occurrence
    counter (MAP<id>-1, MAP<id>-2, ...) to make source_case_id unique.
    Deterministic for a fixed CSV version; re-running is idempotent
    (INSERT OR REPLACE).
  - The CSV files themselves are the raw archive (cached under data/), so we
    don't duplicate ~350MB of raw JSON into source_records.
  - Dates are year+month only -> stored as YYYY-MM-15 (mid-month convention).
  - No coordinates in the source; county_fips + msa are stored in
    homicide_details for the later geocoding phase.

Usage:
    python3 ingest_map.py                     # load both files (few minutes)
    python3 ingest_map.py --skip-ucr
"""
import argparse
import csv
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from ingest_namus import init_db, log

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

DATA = DATA_DIR
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1)}

CASE_COLS = ["case_type", "source_case_id", "first_name", "middle_name",
             "last_name", "sex", "ethnicity", "age_at_event", "height_inches",
             "weight_lbs", "hair_color", "eye_color", "date_event",
             "date_event_kind", "date_event_raw", "city", "county", "state",
             "zip", "lat", "lon", "location_text", "narrative", "agency",
             "is_resolved", "case_created", "case_modified", "profile_url"]

DETAIL_COLS = ["source_case_id", "incident_id", "victim_count", "offender_count",
               "situation", "weapon", "relationship", "circumstance",
               "subcircumstance", "victim_race", "victim_ethnic", "off_age",
               "off_sex", "off_race", "off_ethnic", "county_fips", "msa"]


def clean_age(v):
    """SHR uses 999/99/88-style missing codes; anything >=100 is unknown."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 100 else None


def clean_text(v):
    """Normalize 'Unknown or not reported' etc. to None for cases fields."""
    if not v:
        return None
    v = v.strip()
    if not v or v.lower().startswith("unknown") or v.lower().startswith("not reported"):
        return None
    return v


def clean_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def ingest_shr(conn, path, run_id):
    csv.field_size_limit(sys.maxsize)
    occ = defaultdict(int)
    n = cases = solved = bad = 0
    batch_c, batch_d = [], []
    now = datetime.now(timezone.utc).isoformat()

    with open(str(path), "r", encoding="utf-8", errors="replace") as f:
        rdr = csv.DictReader(f)
        for row in rdr:
            n += 1
            rid = row.get("ID") or ""
            if not rid:
                bad += 1
                continue
            occ[rid] += 1
            sid = f"MAP{rid}-{occ[rid]}"

            year = clean_int(row.get("Year"))
            month = MONTHS.get((row.get("Month") or "").strip())
            if year and month:
                date_event = f"{year}-{month:02d}-15"
                date_raw = f"{row['Month'].strip()} {year}"
            else:
                date_event = date_raw = None

            is_solved = 1 if (row.get("Solved") == "Yes") else 0
            solved += is_solved

            case_row = [
                "homicide", sid, None, None, None,
                clean_text(row.get("VicSex")),          # sex
                clean_text(row.get("VicRace")),         # ethnicity (race field)
                clean_age(row.get("VicAge")),
                None, None, None, None,
                date_event, "death" if date_event else None, date_raw,
                None,                                   # city (agency is county-level)
                None,                                   # county (name not in file; FIPS in details)
                clean_text(row.get("State")),
                None, None, None, None, None,
                clean_text(row.get("Agency")),          # agency
                is_solved, now, now, None,
            ]
            detail_row = [
                sid, rid,
                clean_int(row.get("VicCount")), clean_int(row.get("OffCount")),
                row.get("Situation") or None, row.get("Weapon") or None,
                row.get("Relationship") or None, row.get("Circumstance") or None,
                row.get("Subcircum") or None,
                row.get("VicRace") or None, row.get("VicEthnic") or None,
                clean_age(row.get("OffAge")),
                clean_text(row.get("OffSex")), clean_text(row.get("OffRace")),
                clean_text(row.get("OffEthnic")),
                row.get("CNTYFIPS") or None, row.get("MSA") or None,
            ]
            batch_c.append(tuple(case_row))
            batch_d.append(tuple(detail_row))
            if len(batch_c) >= 5000:
                flush(conn, batch_c, batch_d)
                batch_c, batch_d = [], []
            if n % 100_000 == 0:
                print(f"  SHR: {n} rows ({cases} cases, {solved} solved)", flush=True)
    flush(conn, batch_c, batch_d)
    cases = n - bad
    log(conn, run_id, "MAP/SHR", "done", f"rows={n} cases={cases} solved={solved}")
    print(f"  SHR done: {cases} homicide cases ({solved} solved / {cases - solved} unsolved)")
    return cases


def flush(conn, cases, details):
    if cases:
        conn.executemany(
            f"INSERT OR REPLACE INTO cases ({','.join(CASE_COLS)}) "
            f"VALUES ({','.join('?' * len(CASE_COLS))})", cases)
    if details:
        conn.executemany(
            f"INSERT OR REPLACE INTO homicide_details ({','.join(DETAIL_COLS)}) "
            f"VALUES ({','.join('?' * len(DETAIL_COLS))})", details)
    conn.commit()


def ingest_ucr(conn, path, run_id):
    n = 0
    batch = []
    with open(str(path), "r", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            ori, year = row.get("ORI"), clean_int(row.get("YEAR"))
            if not ori or not year:
                continue
            batch.append((ori, row.get("Name"), year,
                          clean_int(row.get("MRD")), clean_int(row.get("CLR")),
                          row.get("Source"), row.get("State"),
                          row.get("County"), row.get("Agency")))
            n += 1
            if len(batch) >= 5000:
                conn.executemany(
                    "INSERT OR REPLACE INTO ucr_annual(ori, agency_name, year, murders, "
                    "cleared, source, state, county, agency) VALUES (?,?,?,?,?,?,?,?,?)",
                    batch)
                batch = []
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO ucr_annual(ori, agency_name, year, murders, "
            "cleared, source, state, county, agency) VALUES (?,?,?,?,?,?,?,?,?)", batch)
    conn.commit()
    log(conn, run_id, "MAP/UCR", "done", f"rows={n}")
    print(f"  UCR done: {n} agency-year rows")
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--shr", default=str(DATA / "map_shr.csv"))
    ap.add_argument("--ucr", default=str(DATA / "map_ucr.csv"))
    ap.add_argument("--skip-ucr", action="store_true")
    args = ap.parse_args()

    for p in [args.shr] + ([] if args.skip_ucr else [args.ucr]):
        if not Path(p).exists():
            sys.exit(f"Missing {p} — download from https://www.murderdata.org/p/data-docs.html")

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(f"MAP ingestion run {run_id} -> {args.db}")

    ingest_shr(conn, args.shr, run_id)
    if not args.skip_ucr:
        ingest_ucr(conn, args.ucr, run_id)

    print("\n=== summary ===")
    for r in conn.execute("""
            SELECT is_resolved, COUNT(*) FROM cases
            WHERE case_type='homicide' GROUP BY is_resolved"""):
        print(f"  homicide solved={r[0]!s:>5}: {r[1]}")
    r = conn.execute("SELECT MIN(year), MAX(year), SUM(murders) FROM ucr_annual").fetchone()
    print(f"  ucr_annual: years {r[0]}-{r[1]}, total murders reported {r[2]}")
    r = conn.execute("SELECT COUNT(*) FROM cases").fetchone()
    print(f"  DB total cases: {r[0]}")


if __name__ == "__main__":
    main()
