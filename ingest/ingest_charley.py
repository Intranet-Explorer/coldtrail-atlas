#!/usr/bin/env python3
"""Charley Project ingestion -> canonical SQLite schema.

charleyproject.org: ~17k NAMED missing-person cases with photos, physical
descriptions and full narratives (volunteer-maintained, est. 2003).

Pipeline: WordPress sitemap -> case pages -> parse -> cases + source_records.
Geocoding: local GeoNames cities500 lookup on (city, state) — instant, no
rate limits, no network after the initial data files.

Resumable: existing source_case_ids are skipped; safe to interrupt/restart.
Polite: single-threaded with a delay between page fetches.

Usage:
    python3 ingest_charley.py --limit 10     # smoke test
    python3 ingest_charley.py                # full run (~17k pages, hours)
"""
import argparse
import csv
import html as htmlmod
import io
import json
import re
import sqlite3
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

DATA = DATA_DIR
UA = "missing-persons-research/0.1 (personal research project; contact via nightowlrecon-style outreach)"
BASE = "https://charleyproject.org"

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

def strip_tags(s):
    return htmlmod.unescape(re.sub(r"<[^>]+>", " ", s))

def clean_ws(s):
    return re.sub(r"\s+", " ", s).strip()

def get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")

# ---------------------------------------------------------------- geocoding
def load_city_index():
    """(city_lower, state) -> (lat, lon, pop); plus city_lower -> best pop entry."""
    by_state, by_city = {}, {}
    zp = DATA / "cities500.zip"
    with zipfile.ZipFile(str(zp)) as z:
        with z.open("cities500.txt") as f:
            text = io.TextIOWrapper(f, encoding="utf-8")
            for row in csv.reader(text, delimiter="\t"):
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

# ---------------------------------------------------------------- parsing
RE_H1 = re.compile(r'<h1[^>]*entry-title[^>]*>(.*?)</h1>', re.S)
RE_LI = re.compile(r"<li>\s*<strong>([^<]+)</strong>\s*(.*?)</li>", re.S)
RE_PHOTO = re.compile(r'<div id="photos">.*?</div>', re.S)
RE_IMG = re.compile(r'<img[^>]+src="([^"]+)"')
RE_H3 = re.compile(r"<h3[^>]*>(.*?)</h3>", re.S)

def section_text(page, heading):
    """Text between <h3>heading</h3> and the next <h3> (or section end)."""
    m = re.search(r"<h3[^>]*>\s*" + re.escape(heading) + r"\s*</h3>(.*?)(?=<h3|</section>)",
                  page, re.S)
    if not m:
        return ""
    paras = [clean_ws(strip_tags(p)) for p in re.findall(r"<p[^>]*>(.*?)</p>", m.group(1), re.S)]
    paras = [p for p in paras if p]
    return "\n\n".join(paras)

def parse_age(v):
    m = re.search(r"(\d{1,3})\s*years?", v)
    if m:
        n = int(m.group(1))
        return n if n < 120 else None
    return None

def parse_height_weight(v):
    h = w = None
    m = re.search(r"(\d)\s*['\u2019]\s*(\d{1,2})", v)
    if m:
        h = int(m.group(1)) * 12 + int(m.group(2))
    else:
        m = re.search(r"(\d)\s*(?:ft|feet)\s*(\d{1,2})", v, re.I)
        if m:
            h = int(m.group(1)) * 12 + int(m.group(2))
    m = re.search(r"(\d{2,3})\s*(?:pounds|lbs?)", v, re.I)
    if m:
        w = int(m.group(1))
    return h, w

def parse_date(v):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", v)
    if m:
        mo, d, y = (int(x) for x in m.groups())
        try:
            return datetime(y, mo, d).date().isoformat()
        except ValueError:
            return None
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s*(\d{4})", v)
    if m:
        months = ["January","February","March","April","May","June","July",
                  "August","September","October","November","December"]
        try:
            return datetime(int(m.group(3)), months.index(m.group(1)) + 1,
                            int(m.group(2))).date().isoformat()
        except ValueError:
            return None
    return None

def parse_case(url, page):
    """Return (case_row_dict, source_record_dict) or None if unparseable."""
    m = RE_H1.search(page)
    if not m:
        return None
    name = clean_ws(strip_tags(m.group(1)))
    slug = url.rstrip("/").split("/case/")[-1]

    details = {}
    for label, val in RE_LI.findall(page):
        details[clean_ws(strip_tags(label)).rstrip(":")] = clean_ws(strip_tags(val))

    missing_since = details.get("Missing Since", "")
    missing_from = details.get("Missing From", "")
    city = state = None
    if missing_from:
        parts = [p.strip() for p in missing_from.split(",") if p.strip()]
        if parts:
            city = parts[0]
            if len(parts) > 1:
                state = STATE_ABBREV.get(parts[-1].lower(), parts[-1])
    # some pages put state on its own line inside the same <li>
    if not state and missing_from:
        toks = clean_ws(missing_from).split()
        if len(toks) >= 2 and toks[-1].lower() in STATE_ABBREV:
            state = STATE_ABBREV[toks[-1].lower()]
            city = clean_ws(missing_from)[: -len(toks[-1])].strip().rstrip(",")

    hw = parse_height_weight(details.get("Height and Weight", ""))
    narrative = section_text(page, "Details of Disappearance")
    agency = section_text(page, "Investigating Agency")
    photo_block = RE_PHOTO.search(page)
    photos = [p if p.startswith("https") else "https:" + p if p.startswith("//")
              else p.replace("http://", "https://")
              for p in RE_IMG.findall(photo_block.group(0))] if photo_block else []

    case = {
        "case_type": "charley",
        "source_case_id": slug,
        "first_name": name.split()[0] if name else None,
        "middle_name": " ".join(name.split()[1:-1]) or None,
        "last_name": name.split()[-1] if len(name.split()) > 1 else None,
        "sex": details.get("Sex"),
        "ethnicity": details.get("Race"),
        "age_at_event": parse_age(details.get("Age", "")),
        "height_inches": hw[0], "weight_lbs": hw[1],
        "date_event": parse_date(missing_since),
        "date_event_kind": "last_seen",
        "date_event_raw": missing_since or None,
        "city": city, "state": state,
        "narrative": (narrative or None),
        "agency": (agency or None),
        "is_resolved": 0,
        "profile_url": url,
    }
    record = {
        "charley": True, "url": url, "name": name, "slug": slug,
        "details": details, "narrative": narrative or None,
        "agency": agency or None, "photos": photos,
        "classification": details.get("Classification"),
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return case, record

# ---------------------------------------------------------------- sitemap
def fetch_urls():
    cache = str(DATA / "charley_urls.txt")
    try:
        with open(cache, "r", encoding="utf-8") as f:   # plain open: pathlib shim issue
            cached = [u for u in f.read().splitlines() if u.strip()]
        if cached:
            return cached
    except OSError:
        pass
    idx = get(BASE + "/wp-sitemap.xml")
    sitemaps = re.findall(r"<loc>([^<]+wp-sitemap-posts-case-\d+\.xml)</loc>", idx)
    urls = []
    for sm in sitemaps:
        body = get(sm)
        urls += re.findall(r"<loc>(https://charleyproject\.org/case/[^<]+)</loc>", body)
        time.sleep(0.5)
    urls = sorted(set(urls))
    with open(cache, "w", encoding="utf-8") as f:
        f.write("\n".join(urls))
    return urls

# ---------------------------------------------------------------- main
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
    args = ap.parse_args()

    urls = fetch_urls()
    print(f"sitemap: {len(urls)} case URLs", flush=True)

    by_state, by_city = load_city_index()
    print(f"geocoder: {len(by_state)} (city,state) pairs", flush=True)

    conn = sqlite3.connect(args.db, timeout=30)
    done = {r[0] for r in conn.execute(
        "SELECT source_case_id FROM cases WHERE case_type='charley'")}
    print(f"already ingested: {len(done)}", flush=True)

    inserted = geocoded = failed = 0
    t0 = time.time()
    for i, url in enumerate(urls):
        slug = url.rstrip("/").split("/case/")[-1]
        if slug in done:
            continue
        if args.limit and inserted >= args.limit:
            break
        try:
            page = get(url)
            parsed = parse_case(url, page)
        except Exception as e:
            failed += 1
            print(f"  fetch/parse fail {slug}: {e}", flush=True)
            time.sleep(args.delay)
            continue
        if not parsed:
            failed += 1
            continue
        case, record = parsed
        # geocode city+state locally
        lat = lon = None
        key = (case["city"].lower(), case["state"]) if case["city"] and case["state"] else None
        if key and key in by_state:
            lat, lon, _ = by_state[key]
        elif case["city"] and case["city"].lower() in by_city:
            lat, lon, _, _ = by_city[case["city"].lower()]
        if lat is not None:
            geocoded += 1
        case["lat"], case["lon"] = lat, lon
        case["location_text"] = ", ".join(x for x in (case["city"], case["state"]) if x) or None

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            "INSERT OR IGNORE INTO cases (" + ",".join(CASE_COLS) + ") "
            "VALUES (" + ",".join("?" * len(CASE_COLS)) + ")",
            [case.get(c) for c in CASE_COLS])
        conn.execute(
            "INSERT OR REPLACE INTO source_records (source, source_module,"
            " source_case_id, raw_json, fetched_at) VALUES (?,?,?,?,?)",
            ("charley", "CharleyProject", slug, json.dumps(record), now))
        inserted += 1
        if inserted % 5 == 0:
            conn.commit()   # frequent commits: keep the write-lock window short
        if inserted % 50 == 0:
            conn.commit()
            rate = inserted / max(time.time() - t0, 1)
            print(f"  {inserted} ingested, {geocoded} geocoded, {failed} failed "
                  f"({rate:.1f}/s, ETA {(len(urls)-len(done)-inserted)/max(rate,.01)/60:.0f} min)",
                  flush=True)
        time.sleep(args.delay)
    conn.commit()
    conn.close()
    print(f"DONE: {inserted} new cases ({geocoded} geocoded, {failed} failed)", flush=True)

if __name__ == "__main__":
    main()
