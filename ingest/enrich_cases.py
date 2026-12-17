#!/usr/bin/env python3
"""Backfill has_photo / photo_count on cases from stored raw JSON, and
cross-link Charley Project cases to NamUs missing-person cases by
(normalized name + state + sex + date proximity).

Tables written:
  cases.has_photo, cases.photo_count
  person_links(a_source_case_id, b_source_case_id, score, reasons)

Idempotent: safe to re-run (re-ingest changes data).
"""
import json
import re
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DB_PATH  # noqa: E402

DB = str(DB_PATH)

def norm(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())

STATE_ABBR = {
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

def norm_state(s):
    if not s:
        return None
    s = s.strip()
    return STATE_ABBR.get(s.upper(), s)

def pdate(s):
    try:
        y, m, d = (s or "").split("-")
        return date(int(y), int(m), int(d or 1))
    except Exception:
        return None

def months(a, b):
    return abs((a.year - b.year) * 12 + (a.month - b.month))

def exec_retry(db, sql, rows, tries=40, wait=15, commit=True):
    import time
    for i in range(tries):
        try:
            db.executemany(sql, rows)
            if commit:
                db.commit()  # short transactions: never hold the write lock across batches
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == tries - 1:
                raise
            time.sleep(wait)

def ddl_retry(db, sql, tries=12, wait=10):
    import time
    for i in range(tries):
        try:
            db.execute(sql)
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == tries - 1:
                raise
            time.sleep(wait)


def main():
    db = sqlite3.connect(DB, timeout=120)
    db.execute("PRAGMA busy_timeout=60000")
    db.row_factory = sqlite3.Row
    cols = {c[1] for c in db.execute("PRAGMA table_info(cases)")}
    if "has_photo" not in cols:
        db.execute("ALTER TABLE cases ADD COLUMN has_photo INTEGER DEFAULT 0")
        db.execute("ALTER TABLE cases ADD COLUMN photo_count INTEGER DEFAULT 0")
        print("added has_photo / photo_count columns")

    # ---- 1. photos ----------------------------------------------------------
    # Read in chunks and CLOSE each read cursor before writing: an open
    # read transaction held across writes blocks WAL checkpoints and makes
    # every writer (including us) get persistent "database is locked".
    n_upd = 0
    last_id = ""
    while True:
        rows = db.execute(
            "SELECT source_case_id, source_module, raw_json FROM source_records "
            "WHERE source_case_id > ? ORDER BY source_case_id LIMIT 2000",
            (last_id,)).fetchall()  # fetchall => cursor closes when done
        if not rows:
            break
        last_id = rows[-1][0]
        batch = []
        for sid, mod, rj in rows:
            try:
                j = json.loads(rj)
            except Exception:
                continue
            if mod == "CharleyProject":
                n = len(j.get("photos") or [])
            else:
                n = sum(1 for i in (j.get("images") or []) if i.get("isPublic"))
            batch.append((n, 1 if n else 0, sid))
        if batch:
            exec_retry(db, "UPDATE cases SET photo_count=?, has_photo=? WHERE source_case_id=?", batch)
            n_upd += len(batch)
            if n_upd % 20000 < 2000:
                print(f"  ...{n_upd} updated", flush=True)
    print(f"photo backfill: {n_upd} cases updated", flush=True)

    # ---- 2. person links (Charley <-> NamUs missing) -------------------------
    rows = db.execute("""
        SELECT source_case_id, case_type, first_name, last_name, sex,
               date_event, state, city
        FROM cases WHERE case_type IN ('charley','missing')""").fetchall()
    by_name = defaultdict(list)
    for r in rows:
        by_name[(norm(r["first_name"]), norm(r["last_name"]))].append(r)

    links = []
    for key, group in by_name.items():
        if not key[0] or not key[1] or len(group) < 2:
            continue
        charleys = [r for r in group if r["case_type"] == "charley"]
        missings = [r for r in group if r["case_type"] == "missing"]
        if not charleys or not missings:
            continue
        for c in charleys:
            cd = pdate(c["date_event"])
            for m in missings:
                score, why = 0, []
                cs, ms = norm_state(c["state"]), norm_state(m["state"])
                if cs and ms and cs == ms:
                    score += 40; why.append("same state")
                elif cs and ms:
                    continue  # different states: not the same person
                if c["sex"] and m["sex"] and c["sex"] == m["sex"]:
                    score += 15; why.append("sex match")
                md = pdate(m["date_event"])
                if cd and md:
                    gap = months(cd, md)
                    if gap <= 24: score += 30; why.append(f"dates {gap} mo apart")
                    elif gap <= 60: score += 15; why.append(f"dates {gap} mo apart")
                if c["city"] and m["city"] and norm(c["city"]) == norm(m["city"]):
                    score += 15; why.append("same city")
                if score >= 55:
                    a, b = sorted([c["source_case_id"], m["source_case_id"]])
                    links.append((a, b, score, "; ".join(why)))
    # dedupe
    seen = set(); final = []
    for l in links:
        if l[:2] in seen: continue
        seen.add(l[:2]); final.append(l)
    db.commit()  # close the photo transaction before DDL
    ddl_retry(db, "DROP TABLE IF EXISTS person_links_new")
    ddl_retry(db, """CREATE TABLE person_links_new (
        a_source_case_id TEXT, b_source_case_id TEXT, score INTEGER, reasons TEXT,
        PRIMARY KEY (a_source_case_id, b_source_case_id))""")
    for i in range(0, len(final), 500):
        exec_retry(db, "INSERT INTO person_links_new VALUES (?,?,?,?)", final[i:i+500])
    ddl_retry(db, "DROP TABLE IF EXISTS person_links")
    ddl_retry(db, "ALTER TABLE person_links_new RENAME TO person_links")
    ddl_retry(db, "CREATE INDEX IF NOT EXISTS idx_links_a ON person_links(a_source_case_id)")
    print(f"person_links: {len(final)} links")
    for l in final[:6]:
        print("  ", l)
    db.commit()

if __name__ == "__main__":
    main()
