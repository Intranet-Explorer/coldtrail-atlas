#!/usr/bin/env python3
"""NamUs ingestion -> canonical SQLite schema.

Pulls all three NamUs case modules (MissingPersons, UnidentifiedPersons,
UnclaimedPersons) via the public CaseSets API (no token required), stores
the untouched JSON in source_records, and maps key fields into cases.

Stdlib only. Resumable: already-fetched case ids are skipped.

Usage:
    python ingest_namus.py --limit 20            # smoke test, 20 new cases
    python ingest_namus.py                       # full run (~66k cases, hours)
    python ingest_namus.py --modules MissingPersons --delay 0.5
"""
import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DB_PATH, SCHEMA_PATH  # noqa: E402

API_BASE = "https://www.namus.gov/api/CaseSets/NamUs"
USER_AGENT = "missing-persons-research/0.1 (personal research project)"
SOURCE = "namus"

# module -> (case_type, date_event_kind)
MODULES = {
    "MissingPersons":      ("missing",      "last_seen"),
    "UnidentifiedPersons": ("unidentified", "found"),
    "UnclaimedPersons":    ("unclaimed",    "found"),
}

# The NamUs search API caps skip+take at 10,000 and offers no stable sort,
# so modules with >10k cases must be partitioned. Verified predicate fields:
#   MissingPersons      -> stateOfLastContact (max state = CA, 3,847 cases)
#   UnclaimedPersons    -> stateFound
#   UnidentifiedPersons -> no usable predicate found (state/date/status all
#                          rejected) -> full ID-range scan with 404-skip.
PARTITION_FIELD = {
    "MissingPersons": "stateOfLastContact",
    "UnclaimedPersons": "stateFound",
    "UnidentifiedPersons": None,
}

# Valid case IDs observed up to ~165k (ArtemisWatches index.json, Dec 2026:
# max_valid_id 165,418 MP / 165,394 UP). Scan a bit beyond that.
DEFAULT_UPPER_BOUND = 170_000


def http_json(url, body=None, retries=5, timeout=60):
    """GET (or POST if body given) with exponential backoff. Returns None on 404."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data:
        headers["Content-Type"] = "application/json"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None  # case removed from NamUs
            if attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt == retries - 1:
                raise
        time.sleep(min(2 ** attempt, 60))
    return None


def get_nested(d, *keys, default=None):
    """Safe nested dict access: get_nested(case, 'sighting', 'address', 'city')."""
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return cur if cur is not None else default


def to_iso_date(value):
    """Normalize '2001-03-02T00:00:00' or '2001-03-02' -> '2001-03-02'."""
    if not value or not isinstance(value, str):
        return None
    return value[:10] if len(value) >= 10 else None


def map_case(module, case):
    """Map a NamUs case payload to canonical fields. Raw JSON is always kept."""
    case_type, date_kind = MODULES[module]
    ident = case.get("subjectIdentification") or {}
    desc = case.get("subjectDescription") or {}
    phys = case.get("physicalDescription") or {}
    circ = case.get("circumstances") or {}

    # Location/geo differ by module: MP uses 'sighting', UP/UPC use 'circumstances'
    loc_src = case.get("sighting") or circ
    address = (loc_src or {}).get("address") or {}
    geo = get_nested(loc_src, "publicGeolocation", "coordinates") or {}
    lat, lon = geo.get("lat"), geo.get("lon")

    # Narrative differs by module
    narrative = (circ.get("circumstancesOfDisappearance")
                 or circ.get("circumstancesOfRecovery")
                 or circ.get("circumstancesOfDeath"))

    # Date differs by module: MP sighting.date | UP dateFound | UPC dateBodyFound
    date_raw = (loc_src.get("date") or circ.get("dateFound")
                or circ.get("dateBodyFound") or circ.get("dateOfDeath"))

    hair = get_nested(phys, "hairColor", "name")
    eye = (get_nested(phys, "leftEyeColor", "name")
           or get_nested(phys, "rightEyeColor", "name"))

    return {
        "case_type": case_type,
        "source_case_id": case.get("idFormatted"),
        "first_name": ident.get("firstName"),
        "middle_name": ident.get("middleName"),
        "last_name": ident.get("lastName"),
        "sex": get_nested(desc, "sex", "name"),
        "ethnicity": get_nested(desc, "primaryEthnicity", "name"),
        "age_at_event": (ident.get("computedMissingMinAge")
                         if ident.get("computedMissingMinAge") is not None
                         else ident.get("currentMinAge")),
        "height_inches": desc.get("heightFrom"),
        "weight_lbs": desc.get("weightFrom"),
        "hair_color": hair,
        "eye_color": eye,
        "date_event": to_iso_date(date_raw),
        "date_event_kind": date_kind if date_raw else None,
        "date_event_raw": date_raw if not to_iso_date(date_raw) else None,
        "city": address.get("city"),
        "county": get_nested(address, "county", "name"),
        "state": get_nested(address, "state", "name"),
        "zip": address.get("zipCode"),
        "lat": lat,
        "lon": lon,
        "location_text": get_nested(loc_src, "publicGeolocation", "formattedAddress"),
        "narrative": narrative,
        "agency": get_nested(case, "primaryInvestigatingAgency", "name"),
        "is_resolved": 1 if case.get("caseIsResolved") else 0,
        "case_created": case.get("createdDateTime"),
        "case_modified": case.get("modifiedDateTime"),
        "profile_url": f"https://www.namus.gov/{module}/Case#/{case.get('id')}",
    }


COLUMNS = ["case_type", "source_case_id", "first_name", "middle_name", "last_name",
           "sex", "ethnicity", "age_at_event", "height_inches", "weight_lbs",
           "hair_color", "eye_color", "date_event", "date_event_kind", "date_event_raw",
           "city", "county", "state", "zip", "lat", "lon", "location_text",
           "narrative", "agency", "is_resolved", "case_created", "case_modified",
           "profile_url"]


def init_db(db_path):
    conn = sqlite3.connect(db_path, timeout=30)  # tolerate concurrent writers (WAL)
    schema_path = SCHEMA_PATH
    with open(str(schema_path), "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    return conn


def known_numeric_ids(conn, module):
    """Numeric parts of already-stored case ids ('MP2334' -> 2334) for pre-filtering."""
    nums = set()
    for (sid,) in conn.execute(
            "SELECT source_case_id FROM source_records WHERE source=? AND source_module=?",
            (SOURCE, module)):
        digits = re.sub(r"\D", "", sid or "")
        if digits:
            nums.add(int(digits))
    return nums


def get_cursor(conn, module):
    row = conn.execute(
        "SELECT last_id FROM ingest_cursors WHERE module=?", (module,)).fetchone()
    return row[0] if row else 0


def set_cursor(conn, module, last_id):
    conn.execute(
        "INSERT INTO ingest_cursors(module, last_id, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(module) DO UPDATE SET last_id=excluded.last_id, "
        "updated_at=excluded.updated_at",
        (module, last_id, datetime.now(timezone.utc).isoformat()))
    conn.commit()


class BatchStore:
    """Buffers mapped case rows + raw JSON, flushing to SQLite in batches."""

    def __init__(self, conn, module):
        self.conn, self.module = conn, module
        self.cases, self.raws = [], []
        self.dropped = 0

    def add(self, case):
        sid = case.get("idFormatted")
        if not sid:
            self.dropped += 1
            return False
        row = map_case(self.module, case)
        self.cases.append(tuple(row[c] for c in COLUMNS))
        self.raws.append((SOURCE, self.module, sid,
                          json.dumps(case, separators=(",", ":")),
                          datetime.now(timezone.utc).isoformat()))
        if len(self.cases) >= 50:
            self.flush()
        return True

    def flush(self):
        flush_batch(self.conn, self.cases, self.raws)
        self.cases, self.raws = [], []


def fetch_case(module, num_id, delay=0.0, retries=3):
    if delay:
        time.sleep(delay)
    return http_json(f"{API_BASE}/{module}/Cases/{num_id}", retries=retries)


def log(conn, run_id, module, phase, message):
    conn.execute(
        "INSERT INTO ingest_log(run_id, module, phase, message, created_at) VALUES (?,?,?,?,?)",
        (run_id, module, phase, message[:500],
         datetime.now(timezone.utc).isoformat()))
    conn.commit()


def ingest_state_partitioned(conn, module, run_id, delay, limit, workers=1):
    """List case ids per state (each state < 10k window), then fetch each case."""
    field = PARTITION_FIELD[module]
    have = known_numeric_ids(conn, module)
    print(f"[{module}] {len(have)} known; partitioning by '{field}'")
    store = BatchStore(conn, module)
    total_new = covered = 0

    probe = http_json(f"{API_BASE}/{module}/Search",
                      {"take": 1, "projections": ["namus2Number"]})
    grand_total = (probe or {}).get("count", "?")

    states = [s["name"] for s in http_json(f"{API_BASE}/States")]
    for state in states:
        if limit and total_new >= limit:
            print(f"[{module}] reached --limit {limit}, stopping")
            break
        res = http_json(f"{API_BASE}/{module}/Search",
                        {"take": 10000, "projections": ["namus2Number"],
                         "predicates": [{"field": field, "operator": "IsIn",
                                         "values": [state]}]})
        time.sleep(delay)
        if not res:
            continue
        count = res.get("count", 0)
        covered += count
        if count > 10000:
            msg = f"{state}: {count} cases exceed the 10k window; only first 10k fetched"
            print(f"  !! {msg}")
            log(conn, run_id, module, "error", msg)
        ids = [c["namus2Number"] for c in res.get("results", [])]
        pending = [i for i in ids if i not in have]
        if limit:
            pending = pending[:max(0, limit - total_new)]
        # fetch pending cases concurrently (per-worker delay paces each thread)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futures = {ex.submit(fetch_case, module, i, delay): i
                       for i in pending}
            for fut in as_completed(futures):
                num_id = futures[fut]
                try:
                    case = fut.result()
                except Exception:
                    case = None
                if case is None:
                    continue
                have.add(num_id)
                if store.add(case):
                    total_new += 1
        store.flush()
        print(f"  {state}: {count} cases, {len(pending)} to fetch "
              f"(total new: {total_new})", flush=True)

    store.flush()
    log(conn, run_id, module, "done", f"new={total_new} covered={covered}/{grand_total}")
    if limit == 0 and isinstance(grand_total, int) and covered < grand_total:
        msg = (f"state partitions cover {covered}/{grand_total}; "
               f"{grand_total - covered} cases lack a '{field}' value")
        print(f"  NOTE: {msg}")
        log(conn, run_id, module, "coverage", msg)
    print(f"[{module}] DONE — {total_new} new cases")
    return total_new


def ingest_id_scan(conn, module, run_id, delay, limit, upper_bound, workers):
    """Scan every integer id 1..upper_bound; 404 means 'no such case'.
    Resumable via ingest_cursors; already-known ids are never re-fetched."""
    have = known_numeric_ids(conn, module)
    start = get_cursor(conn, module) + 1
    print(f"[{module}] {len(have)} known; scanning ids {start}..{upper_bound} "
          f"with {workers} workers")
    store = BatchStore(conn, module)
    total_new = scanned = gone = 0
    step = workers * 4

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for lo in range(start, upper_bound + 1, step):
            if limit and total_new >= limit:
                print(f"[{module}] reached --limit {limit}, stopping")
                break
            hi = min(lo + step, upper_bound + 1)
            ids = [i for i in range(lo, hi) if i not in have]
            futures = {ex.submit(fetch_case, module, i, delay): i for i in ids}
            found = {}
            for fut in as_completed(futures):
                num_id = futures[fut]
                try:
                    case = fut.result()
                except Exception:
                    case = None
                if case is None:
                    gone += 1
                else:
                    found[num_id] = case
            for num_id in sorted(found):
                have.add(num_id)
                if store.add(found[num_id]):
                    total_new += 1
            store.flush()
            scanned += hi - lo
            set_cursor(conn, module, hi - 1)
            if scanned % 2000 < step:
                print(f"  scanned {scanned}/{upper_bound - start + 1} ids | "
                      f"{total_new} new | {gone} empty", flush=True)

    store.flush()
    cur = get_cursor(conn, module)
    log(conn, run_id, module, "done", f"new={total_new} scan_cursor={cur}")
    print(f"[{module}] DONE — {total_new} new cases (cursor at {cur})")
    return total_new


def ingest_module(conn, module, run_id, args):
    if PARTITION_FIELD.get(module):
        return ingest_state_partitioned(conn, module, run_id, args.delay,
                                        args.limit, args.workers)
    return ingest_id_scan(conn, module, run_id, args.delay, args.limit,
                          args.upper_bound, args.workers)


def flush_batch(conn, cases, raws):
    if cases:
        conn.executemany(
            f"INSERT OR REPLACE INTO cases ({','.join(COLUMNS)}) "
            f"VALUES ({','.join('?' * len(COLUMNS))})", cases)
    if raws:
        conn.executemany(
            "INSERT OR REPLACE INTO source_records(source, source_module, source_case_id, raw_json, fetched_at) "
            "VALUES (?,?,?,?,?)", raws)
    conn.commit()


def main():
    ap = argparse.ArgumentParser(description="Ingest NamUs into the canonical SQLite DB")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--modules", nargs="*", default=list(MODULES),
                    choices=list(MODULES))
    ap.add_argument("--limit", type=int, default=0, help="max NEW cases per module (0 = all)")
    ap.add_argument("--delay", type=float, default=0.25,
                    help="per-request delay in seconds, per worker thread")
    ap.add_argument("--workers", type=int, default=4,
                    help="concurrent fetch threads (ID-scan mode)")
    ap.add_argument("--upper-bound", type=int, default=DEFAULT_UPPER_BOUND,
                    help="max case id to scan (ID-scan mode)")
    args = ap.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(f"Run {run_id} -> {args.db}")

    total = 0
    for module in args.modules:
        try:
            total += ingest_module(conn, module, run_id, args)
        except KeyboardInterrupt:
            print("\nInterrupted — progress is saved, rerun to resume.")
            break
        except Exception as e:
            log(conn, run_id, module, "error", str(e))
            print(f"[{module}] ERROR: {e}", file=sys.stderr)

    n = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    print(f"\nDatabase now holds {n} cases in {args.db}")


if __name__ == "__main__":
    main()
