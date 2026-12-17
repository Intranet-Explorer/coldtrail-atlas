#!/usr/bin/env python3
"""Load the ArtemisWatches/Namus community dumps into the canonical SQLite DB.

The repo https://github.com/ArtemisWatches/Namus publishes full NamUs
MissingPersons + UnidentifiedPersons snapshots (decade-organized JSON, raw API
payloads, refreshed daily via GitHub Actions). Downloading those files is far
faster than scraping ~43k cases individually.

Gap: UnclaimedPersons is NOT in the dumps -> use ingest_namus.py for that.

Stdlib only. Downloads are cached under data/dumps/.

Usage:
    python3 load_dumps.py            # download (if needed) + load
    python3 load_dumps.py --no-dl    # load from cached files only
"""
import argparse
import json
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DB_PATH  # noqa: E402

from ingest_namus import (COLUMNS, MODULES, SOURCE, flush_batch, init_db, log,
                          map_case)

REPO_RAW = "https://raw.githubusercontent.com/ArtemisWatches/Namus/master/data"
DUMP_DIR = Path(__file__).parent / "data" / "dumps"
USER_AGENT = "missing-persons-research/0.1"


def download(name, force=False):
    """Fetch one dump file into the cache; return local path."""
    DUMP_DIR.mkdir(parents=True, exist_ok=True)
    path = DUMP_DIR / name
    if path.exists() and not force:
        return path
    url = f"{REPO_RAW}/{name}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                data = r.read()
            tmp = path.with_suffix(".part")
            with open(str(tmp), "wb") as f:
                f.write(data)
            tmp.rename(path)
            print(f"  downloaded {name} ({len(data)/1e6:.1f} MB)")
            return path
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    return path


def module_for_filename(name):
    if name.startswith("missing_"):
        return "MissingPersons"
    if name.startswith("unidentified_"):
        return "UnidentifiedPersons"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--no-dl", action="store_true", help="use cached dumps only")
    ap.add_argument("--force-dl", action="store_true", help="re-download all files")
    args = ap.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(args.db)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # 1) file list from the repo index
    req = urllib.request.Request(f"{REPO_RAW}/index.json",
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        index = json.loads(r.read().decode())
    files = [f for f in index.get("files", []) if module_for_filename(f)]
    print(f"Index: {len(files)} dump files | repo generated_at "
          f"{index.get('generated_at', '?')}")
    for mod, info in index.items():
        if isinstance(info, dict) and "cases_fetched" in info:
            print(f"  {mod}: {info['cases_fetched']} cases, updated "
                  f"{info.get('last_update', '?')[:10]}")

    # 2) download (cached) + load each file
    total = skipped = 0
    t0 = time.time()
    for name in files:
        module = module_for_filename(name)
        case_type, date_kind = MODULES[module]
        path = None if args.no_dl and not (DUMP_DIR / name).exists() \
            else download(name, force=args.force_dl)
        if path is None or not path.exists():
            print(f"  !! missing cache for {name} (run without --no-dl)")
            continue
        with open(str(path), "r", encoding="utf-8") as f:
            payload = json.load(f)
        cases = payload.get("cases", [])
        rows, raws, now = [], [], datetime.now(timezone.utc).isoformat()
        for case in cases:
            sid = case.get("idFormatted")
            if not sid:
                skipped += 1
                continue
            row = map_case(module, case)
            rows.append(tuple(row[c] for c in COLUMNS))
            raws.append((SOURCE, module, sid,
                         json.dumps(case, separators=(",", ":")), now))
            if len(rows) >= 500:
                flush_batch(conn, rows, raws)
                rows, raws = [], []
        flush_batch(conn, rows, raws)
        total += len(cases)
        log(conn, run_id, module, "dump",
            f"{name}: {len(cases)} cases (repo generated_at "
            f"{payload.get('generated_at', '?')})")
        print(f"  {name}: {len(cases)} cases "
              f"[{total} loaded so far, {time.time()-t0:.0f}s]")

    # 3) summary
    print(f"\nLoaded/refreshed {total} cases from dumps in {time.time()-t0:.0f}s"
          + (f" (skipped {skipped} without idFormatted)" if skipped else ""))
    for q, label in [("SELECT case_type, COUNT(*) FROM cases GROUP BY case_type",
                      "cases by type"),
                     ("""SELECT case_type, SUM(lat IS NOT NULL), SUM(date_event IS NOT NULL)
                         FROM cases GROUP BY case_type""", "geo/date coverage")]:
        print(f"\n{label}:")
        for r_ in conn.execute(q):
            print(" ", r_)
    print(f"\nNOTE: UnclaimedPersons is not in the dumps — run "
          f"'python3 ingest_namus.py --modules UnclaimedPersons' to fill that gap.")


if __name__ == "__main__":
    main()
