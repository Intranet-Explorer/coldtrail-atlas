#!/usr/bin/env python3
"""Cross-match FBI/MAP homicide records against NamUs Unidentified Persons cases.

MAP (SHR) rows carry no names; NamUs UP rows carry no MAP IDs. But a UP case
whose recovery circumstances describe a homicide, found in the same county in
roughly the same period as a MAP record, with compatible sex/age/ethnicity,
is plausibly the *same victim* documented twice by two agencies.

Scoring (county match is mandatory -- too many same-state false positives):
    county exact ............ +40
    date proximity .......... +30 (<=3 mo)  +24 (<=6)  +15 (<=12)  +8 (<=24)
    sex match ............... +10
    age proximity ........... +10 (inside UP est range) / +5 (within +/-8 yr)
    ethnicity compatible .... +8 exact / +3 if UP says Uncertain/Multiple/Other
Keeps top 3 UP matches per MAP case; requires score >= 55.

Writes table: case_matches(map_source_case_id, up_source_case_id, score, reasons)
Usage: python3 match_namus.py
"""
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

DB = str(DB_PATH)

# --- homicide-ish keywords for UP recovery narratives -----------------------
KW = re.compile(
    r"homicid|murder|slain|shot|gunshot|gun shot|firearm|stab|strangl|"
    r"blunt force|bludgeon|beaten|asphyxiat|suffocat|drowned|neck|hanged|"
    r"assault|trauma|wounds|victim foul", re.I)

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

RACE_MAP = {  # normalize both sides to a common token
    "black": "black", "african american": "black", "african-american": "black",
    "white": "white", "caucasian": "white",
    "asian": "asian",
    "hispanic": "hispanic", "latino": "hispanic", "latina": "hispanic",
    "american indian or alaskan native": "native", "native": "native",
    "native hawaiian or pacific islander": "native",
}

def norm_race(s):
    if not s:
        return None
    s = s.lower().strip()
    for k, v in RACE_MAP.items():
        if s.startswith(k):
            return v
    return None

def norm_county(s):
    """'Autauga County' / 'St. Louis City' / "Autauga, AL" -> 'autauga'."""
    if not s:
        return None
    s = s.split(",")[0].lower()
    s = re.sub(r"\b(county|parish|city|municipality|borough)\b", "", s)
    s = re.sub(r"[^a-z0-9 ]", "", s)
    return s.strip() or None

def parse_date(s):
    if not s:
        return None
    try:
        y, m, d = s.split("-")
        return date(int(y), int(m), int(d or 1))
    except Exception:
        return None

def months_between(a, b):
    return abs((a.year - b.year) * 12 + (a.month - b.month))

def main():
    db = sqlite3.connect(DB, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")

    # ---- 1. candidate UP cases (homicide-keyword narratives) ---------------
    cands = []
    rows = db.execute("""
        SELECT sr.source_case_id, sr.raw_json
        FROM source_records sr
        WHERE sr.source_module='UnidentifiedPersons'""").fetchall()
    for sid, rj in rows:
        try:
            j = json.loads(rj)
        except Exception:
            continue
        circ = j.get("circumstances") or {}
        narr = circ.get("circumstancesOfRecovery") or ""
        if not narr or not KW.search(narr):
            continue
        addr = circ.get("address") or {}
        st = (addr.get("state") or {}).get("name")
        county = norm_county(((addr.get("county") or {}).get("displayName"))
                             or ((addr.get("county") or {}).get("name")))
        if not st or not county:
            continue
        sd = j.get("subjectDescription") or {}
        sex = (sd.get("sex") or {}).get("name")
        age_from = sd.get("estimatedAgeFrom")
        age_to = sd.get("estimatedAgeTo")
        race = norm_race((sd.get("primaryEthnicity") or {}).get("name"))
        race_raw = (sd.get("primaryEthnicity") or {}).get("name") or ""
        geo = circ.get("publicGeolocation") or {}
        coords = geo.get("coordinates") or {}
        cands.append({
            "id": sid, "num": sid[2:], "state": st, "county": county,
            "found": parse_date(circ.get("dateFound")),
            "sex": sex, "age_from": age_from, "age_to": age_to,
            "race": race, "race_raw": race_raw,
            "lat": coords.get("lat"), "lon": coords.get("lon"),
            "narr": narr[:240],
        })
    print(f"UP candidates with homicide-keyword narratives: {len(cands)}")

    # ---- 2. index MAP homicide records by (state, county) ------------------
    map_rows = db.execute("""
        SELECT c.source_case_id, c.date_event, c.sex, c.age_at_event,
               c.ethnicity, c.state, d.county_fips
        FROM cases c
        JOIN homicide_details d ON d.source_case_id = c.source_case_id
        WHERE c.case_type='homicide' AND c.is_resolved=0""").fetchall()
    print(f"MAP unsolved homicide records: {len(map_rows)}")
    idx = defaultdict(list)
    for r in map_rows:
        # county_fips here holds 'Name, ST'
        parts = (r["county_fips"] or "").split(",")
        st_abbr = parts[-1].strip() if len(parts) == 2 else None
        st = STATE_ABBR.get(st_abbr or "", r["state"])
        county = norm_county(parts[0])
        if not st or not county:
            continue
        idx[(st, county)].append(r)
    print(f"MAP indexed county buckets: {len(idx)}")

    # ---- 3. score matches --------------------------------------------------
    matches = []           # (map_sid, up_sid, score, reasons)
    per_up = defaultdict(int)
    per_map = defaultdict(int)
    for cd in cands:
        bucket = idx.get((cd["state"], cd["county"]))
        if not bucket:
            continue
        race_ambig = cd["race_raw"].lower().startswith(("uncertain", "multiple", "other"))
        for r in bucket:
            if per_map[r["source_case_id"]] >= 3 or per_up[cd["id"]] >= 3:
                continue
            score, why = 40, ["same county"]
            if cd["found"] and r["date_event"]:
                md = parse_date(r["date_event"])
                if md:
                    gap = months_between(cd["found"], md)
                    if gap <= 3: score += 30; why.append(f"dates {gap} mo apart")
                    elif gap <= 6: score += 24; why.append(f"dates {gap} mo apart")
                    elif gap <= 12: score += 15; why.append(f"dates {gap} mo apart")
                    elif gap <= 24: score += 8; why.append(f"dates {gap} mo apart")
                    else: continue   # >2 yr apart is not the same event
            if cd["sex"] and r["sex"] and cd["sex"] == r["sex"]:
                score += 10; why.append("sex match")
            age = r["age_at_event"]
            af, at = cd["age_from"], cd["age_to"]
            if age is not None and af is not None and at is not None:
                if af - 8 <= age <= at + 8:
                    if af <= age <= at:
                        score += 10; why.append(f"age {age} inside est {af}-{at}")
                    else:
                        score += 5; why.append(f"age {age} near est {af}-{at}")
            mr = norm_race(r["ethnicity"])
            if mr and cd["race"]:
                if mr == cd["race"]:
                    score += 8; why.append("ethnicity match")
                elif race_ambig or not mr or not cd["race"]:
                    score += 3
            if score < 55:
                continue
            matches.append((r["source_case_id"], cd["id"], score, "; ".join(why)))
            per_map[r["source_case_id"]] += 1
            per_up[cd["id"]] += 1

    # keep best 3 per MAP case
    matches.sort(key=lambda m: (-m[2], m[0]))
    final, seen = [], defaultdict(int)
    for m in matches:
        if seen[m[0]] >= 3:
            continue
        seen[m[0]] += 1
        final.append(m)

    # ---- 4. store ----------------------------------------------------------
    db.execute("DROP TABLE IF EXISTS case_matches")
    db.execute("""CREATE TABLE case_matches (
        map_source_case_id TEXT, up_source_case_id TEXT,
        score INTEGER, reasons TEXT,
        PRIMARY KEY (map_source_case_id, up_source_case_id))""")
    db.executemany("INSERT INTO case_matches VALUES (?,?,?,?)", final)
    db.commit()
    n_map = len({m[0] for m in final})
    n_up = len({m[1] for m in final})
    print(f"stored {len(final)} matches covering {n_map} MAP records and {n_up} UP cases")
    for m in final[:10]:
        print("  ", m)

if __name__ == "__main__":
    main()
