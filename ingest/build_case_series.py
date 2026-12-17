#!/usr/bin/env python3
"""Cluster unidentified-person cases into 'series' — related filings about
the same find(s) at the same location (e.g. individual teeth catalogued
separately by a coroner). Method: within each county, Jaccard similarity of
stopword-stripped narrative word sets; union-find at threshold 0.45.

Writes: case_series(series_id, source_case_id), series_info(series_id, county,
n, first_date, last_date, sample).
"""
import re, sqlite3, sys, time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DB_PATH  # noqa: E402

DB = str(DB_PATH)
STOP = set("""the a an of in on at by with and or for to is was were are be been being
have has had it its this that there their they he she his her as but from up out off
than then when while during about after before between into through also which who
whom whose wasn weren isn aren don no nor so such can could would should will shall
may might must not only own same too very just here where why how all any both each
few more most other some such nor""".split())
NUM = re.compile(r'^\d+$|[0-9]')

def words(s):
    ws = re.sub(r'[^a-z\s]', ' ', (s or '').lower()).split()
    return {w for w in ws if w not in STOP and not NUM.match(w) and len(w) > 2}

def main():
    for attempt in range(30):
        try:
            db = sqlite3.connect(DB, timeout=60)
            db.execute("PRAGMA busy_timeout=60000")
            rows = db.execute("""
                SELECT source_case_id, county, date_event, narrative
                FROM cases WHERE case_type='unidentified'
                  AND narrative IS NOT NULL AND length(narrative) > 30
                  AND county IS NOT NULL AND county != ''""").fetchall()
            break
        except sqlite3.OperationalError:
            print('locked, retry', attempt); time.sleep(10)
    print(f'{len(rows)} unidentified cases with narratives')

    by_county = defaultdict(list)
    for sid, county, de, narr in rows:
        by_county[county].append((sid, de, words(narr)))

    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb: parent[ra] = rb

    # Global distinctiveness: a token is "rare" if only a handful of cases
    # NATIONWIDE use it (park names, street names, unusual details). Generic
    # body-description words ("skeletal", "desert", "remains") are common
    # everywhere and can never trigger a merge on their own.
    gdf = defaultdict(int)
    for members in by_county.values():
        for _, _, w in members:
            for t in w:
                gdf[t] += 1
    rare_global = {t for t, c in gdf.items() if 2 <= c <= 25}
    print(f'{len(rare_global)} globally-rare tokens (df 2-25 of {len(rows)} cases)')

    pairs = 0
    for county, members in by_county.items():
        n = len(members)
        if n < 2: continue
        if n > 2500:  # pathological county guard
            members = members[:2500]
        for i in range(n):
            sid_i, _, wi = members[i]
            ri = wi & rare_global
            if not ri: continue
            for j in range(i + 1, n):
                sid_j, _, wj = members[j]
                rj = wj & rare_global
                if not rj or not (ri & rj): continue
                jac = len(wi & wj) / len(wi | wj)
                pairs += 1
                if jac >= 0.5:
                    union(sid_i, sid_j)

    print(f'compared {pairs} rare-token within-county pairs')
    groups = defaultdict(list)
    for sid, _county, de, _narr in rows:
        if sid in parent:
            groups[find(sid)].append((sid, de))
    narr_by_sid = {sid: narr for sid, _, _, narr in rows}

    series = []
    info = []
    sid_counter = 0
    oversize = 0
    for root, members in groups.items():
        if len(members) < 2: continue
        if len(members) > 60:   # over-merge guard: not a real series
            oversize += 1
            continue
        sid_counter += 1
        dates = sorted(d for _, d in members if d)
        county = next((c for s, c, _, _ in rows if s == members[0][0]), '')
        sample = narr_by_sid.get(members[0][0], '')[:200]
        info.append((sid_counter, county, len(members),
                     dates[0] if dates else None, dates[-1] if dates else None, sample))
        for s, _ in members:
            series.append((sid_counter, s))

    for attempt in range(30):
        try:
            db.execute('DROP TABLE IF EXISTS case_series')
            db.execute('DROP TABLE IF EXISTS series_info')
            db.execute("""CREATE TABLE case_series (
                series_id INTEGER, source_case_id TEXT PRIMARY KEY)""")
            db.execute("""CREATE TABLE series_info (
                series_id INTEGER PRIMARY KEY, county TEXT, n INTEGER,
                first_date TEXT, last_date TEXT, sample TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_cs_series ON case_series(series_id)")
            db.executemany("INSERT INTO case_series VALUES (?,?)", series)
            db.executemany("INSERT INTO series_info VALUES (?,?,?,?,?,?)", info)
            db.commit()
            print(f'built {len(info)} series covering {len(series)} cases '
                  f'({oversize} oversized clusters discarded)')
            big = sorted(info, key=lambda r: -r[2])[:6]
            for b in big:
                print(f'  series {b[0]}: {b[2]} cases, {b[1]}, {b[3]}..{b[4]} | {b[5][:60]}')
            break
        except sqlite3.OperationalError:
            print('locked, retry', attempt); time.sleep(10)
    db.close()

if __name__ == '__main__':
    main()
