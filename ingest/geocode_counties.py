#!/usr/bin/env python3
"""Geocode MAP homicide cases to county centroids.

MAP's 'CNTYFIPS' column is actually 'County, ST' text (plus 'District of
Columbia'), not numeric FIPS. We join it against a public-domain county
centroid table (data/county_centroids.csv — JSON content: census county
names, 5-digit FIPS, centroid lat/lon) and:

  1. add homicide_details.fips5 (true 5-digit FIPS, joinable to boundary files)
  2. set cases.lat/lon to the county centroid for every homicide case

Idempotent; safe to re-run. Reports unmatched keys so aliases can be added.

Usage:
    python3 geocode_counties.py
"""
import json
import re
import sqlite3
import sys
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DATA_DIR, DB_PATH  # noqa: E402

from ingest_namus import init_db, log
from datetime import datetime, timezone

CENTROIDS = DATA_DIR / "county_centroids.csv"   # JSON despite the name

STATE_ABBR = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida",
    "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}


def norm_county(name):
    """Normalize county names: lowercase, drop parentheticals/apostrophes.
    NOTE: does NOT strip ' city' — that is only a lookup-side fallback
    (stripping it here would turn 'Carson City' into 'carson')."""
    n = name.lower().strip()
    n = re.sub(r"\s+\(.*\)$", "", n)        # drop parentheticals
    n = n.replace("'", "").replace("`", "")  # apostrophes
    n = re.sub(r"\s+", " ", n)
    return n


def nospace(name):
    return re.sub(r"\s+", "", name)


def load_centroids():
    """-> dict (norm_county, state_name) -> (fips5, lat, lon)"""
    with open(str(CENTROIDS), "r", encoding="utf-8") as f:
        raw = json.load(f)
    out = {}
    for r in raw:
        fips = str(r["FIPS"]).zfill(5)
        lat, lon = r.get("NORTHING"), r.get("EASTING")   # census naming quirk
        if lat is None or lon is None:
            continue
        name, state = norm_county(r["COUNTY_NAME"]), r["STATE_NAME"]
        val = (fips, float(lat), float(lon))
        out.setdefault((name, state), val)          # primary key
        out.setdefault((nospace(name), state), val)  # space-insensitive key
    return out


def resolve(centroids, key):
    """Lookup chain: exact -> space-insensitive -> strip trailing ' city'."""
    name, state = key
    hit = centroids.get((name, state))
    if hit:
        return hit
    hit = centroids.get((nospace(name), state))
    if hit:
        return hit
    if name.endswith(" city"):
        return centroids.get((name[:-5].strip(), state))
    return None


def parse_map_key(text):
    """'Los Angeles, CA' -> ('los angeles', 'California'); DC special-cased."""
    if not text:
        return None
    t = text.strip()
    if t.lower() == "district of columbia":
        return ("district of columbia", "District of Columbia")
    if "," not in t:
        return None
    name, abbr = t.rsplit(",", 1)
    state = STATE_ABBR.get(abbr.strip().upper())
    if not state:
        return None
    return (norm_county(name), state)


def nominatim_fallback(conn, unmatched):
    """Geocode leftover keys via Nominatim; cache results. Returns still-unmatched."""
    cache_path = DATA_DIR / "geocode_cache.json"
    try:
        with open(str(cache_path), "r", encoding="utf-8") as f:
            cache = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        cache = {}
    import time as _time
    import urllib.parse
    import urllib.request

    # (re)query cache misses only
    remaining = []
    for text, cnt in unmatched:
        if text in cache and cache[text][1] is not None:
            continue
        remaining.append((text, cnt))
    for i, (text, cnt) in enumerate(remaining):
        q = text.replace(" city,", ",") + ", USA"
        url = ("https://nominatim.openstreetmap.org/search?"
               + urllib.parse.urlencode({"q": q, "format": "json", "limit": 1}))
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read().decode())
            if res:
                cache[text] = [None, float(res[0]["lat"]), float(res[0]["lon"])]
                print(f"  nominatim: {text!r} -> {res[0]['lat']}, {res[0]['lon']} "
                      f"({res[0].get('display_name', '')[:60]})")
            else:
                cache[text] = [None, None, None]
                print(f"  nominatim: {text!r} -> no result")
        except Exception as e:
            print(f"  nominatim failed for {text!r}: {e}")
        _time.sleep(1.2)
    with open(str(cache_path), "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=1)

    # fold cache hits back into 'unmatched' as resolved via a side channel:
    # main() handles applying them (fips5 stays NULL).
    nom_hits = {t: (c, cache[t][1], cache[t][2])
                for t, c in unmatched
                if t in cache and cache[t][1] is not None}
    nom_miss = [(t, c) for t, c in unmatched if t not in nom_hits]
    main._nom_hits = nom_hits
    return nom_miss


USER_AGENT = "missing-persons-research/0.1 (county geocoding; 1 req/1.2s)"


def main():
    conn = init_db(str(DB_PATH))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # migration: fips5 column
    cols = {r[1] for r in conn.execute("PRAGMA table_info(homicide_details)")}
    if "fips5" not in cols:
        conn.execute("ALTER TABLE homicide_details ADD COLUMN fips5 TEXT")
        conn.commit()
        print("added homicide_details.fips5")

    centroids = load_centroids()
    print(f"centroid table: {len(centroids)} counties")

    # distinct MAP keys -> resolution
    rows = conn.execute("""
        SELECT county_fips, COUNT(*) FROM homicide_details
        WHERE county_fips IS NOT NULL AND county_fips != ''
        GROUP BY county_fips""").fetchall()
    print(f"distinct MAP county keys: {len(rows)}")

    resolved, unmatched = {}, []
    for text, cnt in rows:
        key = parse_map_key(text)
        hit = resolve(centroids, key) if key else None
        if hit:
            resolved[text] = (cnt,) + hit
        else:
            unmatched.append((text, cnt))

    # Nominatim fallback for counties genuinely absent from the centroid
    # table (e.g. Plymouth MA, Clifton Forge VA). Cached; 1.2s spacing.
    if unmatched:
        unmatched = nominatim_fallback(conn, unmatched)

    # apply nominatim-derived coordinates (fips5 unavailable for these)
    for text, (cnt, lat, lon) in getattr(main, "_nom_hits", {}).items():
        conn.execute("UPDATE cases SET lat=?, lon=? "
                     "WHERE case_type='homicide' AND source_case_id IN "
                     "(SELECT source_case_id FROM homicide_details WHERE county_fips=?)",
                     (lat, lon, text))
        conn.commit()
        resolved[text] = (cnt, None, lat, lon)

    matched_rows = sum(v[0] for v in resolved.values())
    total_rows = sum(c for _, c in rows)
    print(f"matched: {matched_rows}/{total_rows} rows "
          f"({100*matched_rows/total_rows:.2f}%), {len(resolved)} keys")
    if unmatched:
        um = sum(c for _, c in unmatched)
        print(f"STILL UNMATCHED: {len(unmatched)} keys, {um} rows:")
        for text, cnt in sorted(unmatched, key=lambda x: -x[1])[:15]:
            print(f"   {text!r}: {cnt}")

    # apply updates (set-based, one pair of UPDATEs per distinct key)
    now = datetime.now(timezone.utc).isoformat()
    n_cases = 0
    for text, (cnt, fips, lat, lon) in resolved.items():
        if fips:
            conn.execute("UPDATE homicide_details SET fips5=? WHERE county_fips=?",
                         (fips, text))
        cur = conn.execute("""
            UPDATE cases SET lat=?, lon=?
            WHERE case_type='homicide' AND source_case_id IN (
                SELECT source_case_id FROM homicide_details WHERE county_fips=?)""",
                           (lat, lon, text))
        n_cases += cur.rowcount
        conn.commit()
    log(conn, run_id, "geocode", "done",
        f"matched_rows={matched_rows}/{total_rows} cases_updated={n_cases}")

    # summary
    r = conn.execute("""
        SELECT COUNT(*), SUM(lat IS NOT NULL) FROM cases
        WHERE case_type='homicide'""").fetchone()
    print(f"\nhomicide cases: {r[0]}, now with coordinates: {r[1]} "
          f"({100*r[1]/r[0]:.2f}%)")
    r = conn.execute("SELECT COUNT(*) FROM homicide_details WHERE fips5 IS NOT NULL").fetchone()
    print(f"homicide_details with true FIPS: {r[0]}")
    print("\nsample (top counties by unsolved homicides):")
    for row in conn.execute("""
            SELECT c.state, COUNT(*) unsolved, ROUND(AVG(c.lat),3) lat, ROUND(AVG(c.lon),3) lon
            FROM cases c WHERE c.case_type='homicide' AND c.is_resolved=0
            GROUP BY c.state ORDER BY unsolved DESC LIMIT 5"""):
        print("  ", row)


if __name__ == "__main__":
    main()
