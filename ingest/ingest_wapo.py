#!/usr/bin/env python3
"""Ingest Washington Post city homicide data (52,179 named victims, 50 cities,
2007-2017) into cases as case_type='homicide_named'.

The WaPo dataset is the best source of *named* homicide victims with precise
coordinates: victim first/last name, age, race, sex, city, lat/lon, and
disposition (arrest status). Source: github.com/washingtonpost/data-homicides

Idempotent (INSERT OR IGNORE on source_case_id = uid).
"""
import csv
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

DB = str(DB_PATH)
CSV = str(DATA_DIR / "wapo_homicides.csv")

STATE_FULL = {
    "AL":"Alabama","AK":"Alaska","AZ":"Arizona","AR":"Arkansas","CA":"California",
    "CO":"Colorado","CT":"Connecticut","DE":"Delaware","DC":"District of Columbia",
    "FL":"Florida","GA":"Georgia","HI":"Hawaii","ID":"Idaho","IL":"Illinois",
    "IN":"Indiana","IA":"Iowa","KS":"Kansas","KY":"Kentucky","LA":"Louisiana",
    "ME":"Maine","MD":"Maryland","MA":"Massachusetts","MI":"Michigan","MN":"Minnesota",
    "MS":"Mississippi","MO":"Missouri","MT":"Montana","NE":"Nebraska","NV":"Nevada",
    "NH":"New Hampshire","NJ":"New Jersey","NM":"New Mexico","NY":"New York",
    "NC":"North Carolina","ND":"North Dakota","OH":"Ohio","OK":"Oklahoma",
    "OR":"Oregon","PA":"Pennsylvania","RI":"Rhode Island","SC":"South Carolina",
    "SD":"South Dakota","TN":"Tennessee","TX":"Texas","UT":"Utah","VT":"Vermont",
    "VA":"Virginia","WA":"Washington","WV":"West Virginia","WI":"Wisconsin",
    "WY":"Wyoming"}

def clean(s):
    return (s or "").replace("\x90", "'").replace("\x92", "'").strip()

def title(s):
    return clean(s).title()

CASE_SQL = """
    INSERT OR IGNORE INTO cases (
        case_type, source_case_id, first_name, middle_name, last_name,
        sex, ethnicity, age_at_event, height_inches, weight_lbs,
        hair_color, eye_color, date_event, date_event_kind, date_event_raw,
        city, county, state, zip, location_text, narrative, agency,
        is_resolved, lat, lon, profile_url, case_created, case_modified)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""

REC_SQL = """
    INSERT OR REPLACE INTO source_records (source, source_module,
        source_case_id, raw_json, fetched_at)
    VALUES (?,?,?,?,?)"""

def exec_retry(fn, tries=12, wait=10):
    for i in range(tries):
        try:
            fn()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == tries - 1:
                raise
            time.sleep(wait)

def flush(db, batch, rec_batch):
    def do():
        db.executemany(CASE_SQL, batch)
        db.executemany(REC_SQL, rec_batch)
        db.commit()
    exec_retry(do)

def main():
    db = sqlite3.connect(DB, timeout=120)
    db.row_factory = sqlite3.Row
    done = {r[0] for r in db.execute(
        "SELECT source_case_id FROM cases WHERE case_type='homicide_named'")}
    print(f"already ingested: {len(done)}", flush=True)

    with open(CSV, encoding="cp1252", errors="replace") as f:
        rows = list(csv.DictReader(f))
    print(f"csv rows: {len(rows)}", flush=True)

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    n = 0
    batch = []
    rec_batch = []
    for r in rows:
        uid = r["uid"].strip()
        if not uid or uid in done:
            continue
        d = r["reported_date"].strip()
        date_event = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else None
        try:
            lat = float(r["lat"])
            lon = float(r["lon"])
        except ValueError:
            lat = None
            lon = None
        disp = clean(r["disposition"])
        city = clean(r["city"]) or None
        st = clean(r["state"]) or None
        record = {k: clean(v) for k, v in r.items()}
        batch.append((
            "homicide_named",
            uid,
            title(r["victim_first"]) or None,
            None,
            title(r["victim_last"]) or None,
            clean(r["victim_sex"]) or None,
            clean(r["victim_race"]) or None,
            int(r["victim_age"]) if r["victim_age"].strip().isdigit() else None,
            None,
            None,
            None,
            None,
            date_event,
            "death",
            r["reported_date"],
            city,
            None,
            STATE_FULL.get(st, st),
            None,
            (city + ", " + st) if city and st else (city or st),
            None,
            None,
            1 if disp == "Closed by arrest" else 0,
            lat,
            lon,
            None,
            now,
            now,
        ))
        rec_batch.append(("wapo", "WaPoHomicides", uid, json.dumps(record), now))
        n += 1
        if len(batch) >= 500:
            flush(db, batch, rec_batch)
            batch = []
            rec_batch = []
            print(f"  {n} ingested", flush=True)
    if batch:
        flush(db, batch, rec_batch)
    db.commit()
    print(f"DONE: {n} new named-homicide records", flush=True)

if __name__ == "__main__":
    main()
