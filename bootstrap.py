#!/usr/bin/env python3
"""One-command data bootstrap for Coldtrail Atlas.

Builds data/missing_persons.db from scratch, or resumes an interrupted
run. Every ingest step is idempotent and cursor-based. The repository itself
contains no data; this script fetches everything from public sources.

Usage:
    python3 bootstrap.py               # run every step in order
    python3 bootstrap.py --only dumps,namus,match,enrich,series
    python3 bootstrap.py --skip doe    # skip a step

Steps that need a manual download print the exact URL and stop cleanly.
"""
import argparse
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config

PY = sys.executable
INGEST = config.ROOT / "ingest"

MANUAL = {
    "map": ("FBI/MAP homicide files (map_shr.csv, map_ucr.csv)",
            "https://www.murderdata.org/p/data-docs.html",
            "Download the SHR + UCR CSVs and place them in data/ as map_shr.csv / map_ucr.csv"),
    "geocode": ("Optional geocoding helpers (cities500.zip, county_centroids.csv)",
                "https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-populated-places/",
                "Place cities500.zip (Natural Earth) and county_centroids.csv in data/"),
}

def run(script, *args):
    cmd = [PY, str(INGEST / script), *args]
    print("\n\u2500\u2500 " + " ".join(cmd), flush=True)
    r = subprocess.run(cmd)
    if r.returncode != 0:
        sys.exit(f"step failed ({script}); fix it and re-run bootstrap.py, it picks up where it left off")

def have(name):
    return (config.DATA_DIR / name).exists()

STEPS = {
    # 1. Bulk NamUs dumps (weekly JSON snapshots, ~fast baseline)
    "dumps":   lambda: run("load_dumps.py"),
    # 2. NamUs live API delta (anything newer than the dumps)
    "namus":   lambda: run("ingest_namus.py", "--workers", "4", "--delay", "0.2"),
    # 3. Charley Project (scraped, resumable URL cache)
    "charley": lambda: run("ingest_charley.py"),
    # 4. Doe Network (resumable; needs cities500.zip for geocoding)
    "doe":     lambda: run("ingest_doe.py", "--delay", "0.3"),
    # 5. Washington Post named homicides (needs processed CSV in data/)
    "wapo":    lambda: _wapo(),
    # 6. FBI MAP / UCR homicides (manual download, see MANUAL['map'])
    "map":     lambda: _manual("map", ["map_shr.csv"], lambda: run("ingest_map.py")),
    # 7-9. Derived layers
    "match":   lambda: run("match_namus.py"),
    "enrich":  lambda: run("enrich_cases.py"),
    "series":  lambda: run("build_case_series.py"),
}
ORDER = ["dumps", "namus", "charley", "doe", "wapo", "map", "match", "enrich", "series"]

def _manual(key, need, then):
    missing = [n for n in need if not have(n)]
    if missing:
        label, url, how = MANUAL[key]
        print(f"\n\u26a0 {label}\n  missing: {', '.join(missing)}\n  from: {url}\n  {how}")
        return
    then()

def _wapo():
    if have("wapo_homicides.csv"):
        return run("ingest_wapo.py")
    print("\n\u26a0 Washington Post homicide CSV missing (data/wapo_homicides.csv).")
    print("  Raw source: https://github.com/washingtonpost/data-homicides")
    print("  Expected columns: uid,reported_date,victim_last,victim_first,victim_race,")
    print("                    victim_age,victim_sex,city,state,lat,lon,disposition")
    print("  Place the file in data/ and re-run: python3 bootstrap.py --only wapo")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated step list (default: all)")
    ap.add_argument("--skip", default="", help="comma-separated steps to skip")
    a = ap.parse_args()
    steps = a.only.split(",") if a.only else ORDER
    skip = set(filter(None, a.skip.split(",")))
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Coldtrail Atlas bootstrap\n  data dir: {config.DATA_DIR}\n  steps: {', '.join(steps)}")
    for s in steps:
        if s in skip:
            print(f"\n\u2500\u2500 skip {s}")
            continue
        if s not in STEPS:
            sys.exit(f"unknown step '{s}', choose from {ORDER}")
        STEPS[s]()
    print("\n\u2705 bootstrap complete. Start the map with: make serve")

if __name__ == "__main__":
    main()
