#!/usr/bin/env python3
"""Doe Network ingestion -> canonical SQLite schema.

doenetwork.org: ~4.3k UNIDENTIFIED-person case files (John/Jane Does, US),
volunteer-maintained, with discovery circumstances, estimates, photos and —
crucially — direct cross-reference fields (namus_case_number, ncic, ncmec).

Scope decision: we ingest only the Unidentified Persons section. Doe
Network's Missing Persons section mirrors NamUs (their site literally runs a
"namus-import"), so ingesting it would double-count people we already have.

Pipeline: enumerated index IDs (data/doe_uid_ids.txt) -> JSON API
(cases/software/php/database.php?id=...&fields=true / &images=true) ->
cases + source_records + case_matches (Doe -> NamUs UP links, score 100).

Geocoding: local GeoNames cities500 lookup on (city, state).
Resumable: existing DOE* source_case_ids are skipped.
Polite: single-threaded, ~1s between cases (2 requests each).

Usage:
    python3 ingest_doe.py --limit 5     # smoke test
    python3 ingest_doe.py               # full run (~4.3k cases, ~2h)
"""
import argparse
import csv
import html as htmlmod
import io
import json
import re
import sqlite3
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

DATA = DATA_DIR
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
API = "https://www.doenetwork.org/cases/software/php/database.php"

STATE_ABBREV = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE",
    "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "district of columbia": "DC",
}
MONTHS = ["January","February","March","April","May","June","July",
          "August","September","October","November","December"]

def strip_tags(s):
    return htmlmod.unescape(re.sub(r"<[^>]+>", " ", s or ""))

def clean_ws(s):
    return re.sub(r"\s+", " ", s).strip()

def get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=40) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    import gzip as gz
                    data = gz.decompress(data)
                return json.loads(data)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None          # genuinely missing case
            last = e
        except Exception as e:
            last = e
        time.sleep(3 * (i + 1))
    raise last

def load_city_index():
    by_state, by_city = {}, {}
    with zipfile.ZipFile(str(DATA / "cities500.zip")) as z:
        with z.open("cities500.txt") as f:
            for row in csv.reader(io.TextIOWrapper(f, encoding="utf-8"), delimiter="\t"):
                if len(row) < 13 or row[8] != "US":
                    continue
                name, lat, lon, st = row[1], row[4], row[5], row[10]
                try:
                    pop = int(row[12] or 0)
                except ValueError:
                    pop = 0
                key = (name.lower(), st)
                if key not in by_state or pop > by_state[key][2]:
                    by_state[key] = (float(lat), float(lon), pop)
                if name.lower() not in by_city or pop > by_city[name.lower()][2]:
                    by_city[name.lower()] = (float(lat), float(lon), pop, st)
    return by_state, by_city

def parse_age_range(v):
    """'22-28 years old' / 'about 20' / '15-19' -> midpoint int or None."""
    if not v:
        return None
    nums = [int(n) for n in re.findall(r"\d{1,3}", str(v))]
    nums = [n for n in nums if n <= 110]
    if not nums:
        return None
    return round(sum(nums) / len(nums)) if len(nums) > 1 else nums[0]

def parse_height(v):
    """'5\'11\" to 6\'0\"' / "5'11" -> average inches or None."""
    if not v:
        return None
    vals = [int(a) * 12 + int(b) for a, b in re.findall(r"(\d)[\'’](\d{1,2})", str(v))]
    if not vals:
        vals = [int(a) * 12 for a in re.findall(r"(\d+)\s*(?:ft|feet)", str(v), re.I)]
    return round(sum(vals) / len(vals)) if vals else None

def parse_weight(v):
    if v is None:
        return None
    m = re.search(r"(\d{2,3})", str(v))
    if m:
        w = int(m.group(1))
        return w if 20 <= w <= 800 else None
    return None

def parse_date(v):
    if not v:
        return None
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s*(\d{4})", str(v))
    if m:
        try:
            return datetime(int(m.group(3)), MONTHS.index(m.group(1)) + 1,
                            int(m.group(2))).date().isoformat()
        except ValueError:
            pass
    m = re.search(r"\b(\d{4})\b", str(v))   # e.g. "1980-1981" -> use first year
    if m:
        return f"{m.group(1)}-01-01"
    return None

def parse_location(v, id_state=None):
    """'Santa Clarita, Los Angeles County, California' -> city, county, state."""
    city = county = state = None
    if v:
        parts = [p.strip() for p in str(v).split(",") if p.strip()]
        if parts:
            last = parts[-1]
            if last.lower() in STATE_ABBREV:
                state = STATE_ABBREV[last.lower()]
                parts = parts[:-1]
        for p in parts:
            if p.lower().endswith("county") and county is None:
                county = p
            elif city is None:
                city = p
    if not state and id_state:
        state = id_state.upper()
    return city, county, state

def parse_case(doe_id, fields, images):
    idu = doe_id.upper()
    sid = "DOE" + idu
    # state hint from the ID itself: <num><um|uf><st>
    m = re.search(r"([a-z]{2})$", doe_id.lower())
    id_state = m.group(1) if m else None

    city, county, state = parse_location(fields.get("location_of_discovery"), id_state)
    sex = (fields.get("sex") or "").strip().title()
    if sex not in ("Male", "Female"):
        sex = None

    disc = clean_ws(strip_tags(fields.get("circumstances_of_discovery") or ""))
    marks = clean_ws(strip_tags(fields.get("distinguishing_marks_and_features") or ""))
    cloth = clean_ws(strip_tags(fields.get("clothing") or ""))
    items = clean_ws(strip_tags(fields.get("additional_personal_items") or ""))
    narr_parts = []
    if disc and disc.lower() != "unknown":
        narr_parts.append(disc)
    if marks and marks.lower() != "unknown":
        narr_parts.append("Distinguishing marks: " + marks)
    if cloth and cloth.lower() != "unknown":
        narr_parts.append("Clothing: " + cloth)
    if items and items.lower() != "unknown":
        narr_parts.append("Items: " + items)
    narrative = "\n\n".join(narr_parts) or None

    identified = str(fields.get("is_identified") or "").strip().lower() in ("1", "yes", "true", "y")
    if not identified and str(fields.get("identified_closed_solved") or "").strip():
        identified = True

    photos = []
    for im in images or []:
        src = None
        m = re.search(r'src="([^"]+)"', im.get("img_reference") or "")
        if m:
            src = m.group(1)
        if not src:
            src = f"https://www.doenetwork.org/cases/images/{idu}.jpg"
        photos.append({"isPublic": True, "url": src})   # NamUs-shaped for enrich compat

    case = {
        "case_type": "unidentified",
        "source_case_id": sid,
        "first_name": None, "middle_name": None, "last_name": None,
        "sex": sex,
        "ethnicity": clean_ws(strip_tags(fields.get("minimized_race") or fields.get("race") or "")) or None,
        "age_at_event": parse_age_range(fields.get("estimated_age")),
        "height_inches": parse_height(fields.get("height")),
        "weight_lbs": parse_weight(fields.get("weight")),
        "hair_color": clean_ws(strip_tags(fields.get("hair_color") or "")) or None,
        "eye_color": clean_ws(strip_tags(fields.get("eye_color") or "")) or None,
        "date_event": parse_date(fields.get("date_of_discovery")),
        "date_event_kind": "found",
        "date_event_raw": clean_ws(fields.get("date_of_discovery") or "") or None,
        "city": city, "county": county, "state": state, "zip": None,
        "lat": None, "lon": None, "location_text": None,
        "narrative": narrative,
        "agency": None,
        "is_resolved": 1 if identified else 0,
        "case_created": None,
        "case_modified": None,
        "profile_url": f"https://www.doenetwork.org/cases/software/main.html?id={doe_id.lower()}",
    }
    record = {
        "doenetwork": True, "id": idu, "url": case["profile_url"],
        "fields": fields,
        "images": photos,
        "namus_case_number": fields.get("namus_case_number") or None,
        "ncic_case_number": fields.get("ncic_case_number") or None,
        "ncmec_case_number": fields.get("ncmec_case_number") or None,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return case, record

CASE_COLS = ["case_type", "source_case_id", "first_name", "middle_name",
             "last_name", "sex", "ethnicity", "age_at_event", "height_inches",
             "weight_lbs", "hair_color", "eye_color", "date_event",
             "date_event_kind", "date_event_raw", "city", "county", "state",
             "zip", "lat", "lon", "location_text", "narrative", "agency",
             "is_resolved", "case_created", "case_modified", "profile_url"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--ids", default=str(DATA / "doe_uid_ids.txt"))
    args = ap.parse_args()

    with open(args.ids) as f:
        ids = [x.strip() for x in f if x.strip()]
    print(f"{len(ids)} Doe Network UID ids", flush=True)

    by_state, by_city = load_city_index()
    print(f"geocoder: {len(by_state)} (city,state) pairs", flush=True)

    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    done = {r[0] for r in conn.execute(
        "SELECT source_case_id FROM cases WHERE source_case_id LIKE 'DOE%'")}
    up_exists = {r[0] for r in conn.execute(
        "SELECT source_case_id FROM cases WHERE source_case_id LIKE 'UP%'")}
    print(f"already ingested: {len(done)}", flush=True)

    inserted = geocoded = linked = failed = 0
    t0 = time.time()
    for doe_id in ids:
        sid = "DOE" + doe_id.upper()
        if sid in done:
            continue
        if args.limit and inserted >= args.limit:
            break
        try:
            fields = get_json(f"{API}?id={doe_id}&fields=true")
            if fields is None:
                failed += 1
                print(f"  404 {doe_id}", flush=True)
                time.sleep(args.delay)
                continue
            time.sleep(args.delay)
            try:
                images = get_json(f"{API}?id={doe_id}&images=true") or []
            except Exception:
                images = []
        except Exception as e:
            failed += 1
            print(f"  fetch fail {doe_id}: {e}", flush=True)
            time.sleep(args.delay)
            continue

        case, record = parse_case(doe_id, fields, images)

        # geocode locally
        key = (case["city"].lower(), case["state"]) if case["city"] and case["state"] else None
        lat = lon = None
        if key and key in by_state:
            lat, lon, _ = by_state[key]
        elif case["city"] and case["city"].lower() in by_city:
            lat, lon, _, _ = by_city[case["city"].lower()]
        if lat is not None:
            geocoded += 1
        case["lat"], case["lon"] = lat, lon
        case["location_text"] = ", ".join(x for x in (case["city"], case["county"], case["state"]) if x) or None

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for attempt in range(20):
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR IGNORE INTO cases (" + ",".join(CASE_COLS) + ") "
                    "VALUES (" + ",".join("?" * len(CASE_COLS)) + ")",
                    [case.get(c) for c in CASE_COLS])
                conn.execute(
                    "INSERT OR REPLACE INTO source_records (source, source_module,"
                    " source_case_id, raw_json, fetched_at) VALUES (?,?,?,?,?)",
                    ("doenetwork", "DoeNetwork", sid, json.dumps(record), now))
                nn = record.get("namus_case_number")
                if nn:
                    up = "UP" + re.sub(r"[^0-9]", "", str(nn))
                    if up in up_exists:
                        conn.execute("INSERT OR IGNORE INTO case_matches "
                                     "(map_source_case_id, up_source_case_id, score, reasons) "
                                     "VALUES (?,?,?,?)",
                                     (sid, up, 100, "Doe Network case file cross-reference"))
                        linked += 1
                conn.commit()
                break
            except sqlite3.OperationalError as e:
                conn.rollback()
                if "locked" not in str(e):
                    raise
                time.sleep(5)
        else:
            failed += 1
            print(f"  write fail {doe_id} (locked)", flush=True)
            continue

        inserted += 1
        if inserted % 50 == 0:
            rate = inserted / max(time.time() - t0, 1)
            print(f"  {inserted} ingested, {geocoded} geocoded, {linked} namUs-linked, "
                  f"{failed} failed ({rate:.1f}/s, "
                  f"ETA {(len(ids)-len(done)-inserted)/max(rate,.01)/60:.0f} min)", flush=True)
        time.sleep(args.delay)
    conn.commit()
    conn.close()
    print(f"DONE: {inserted} new cases ({geocoded} geocoded, {linked} linked, {failed} failed)", flush=True)

if __name__ == "__main__":
    main()
