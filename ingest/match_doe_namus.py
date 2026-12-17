#!/usr/bin/env python3
"""Match anonymous Doe Network unidentified-person cases to NamUs UP cases.

Doe files that cite a NamUs number are linked at ingest time; this catches
the rest — the same person catalogued in two systems with no cross-reference
(e.g. UP921 / DOE2071UMND, both "found in landfill as garbage trucks
offloaded", Grand Forks ND, 2003-12-19).

Method: block on normalized state, then require event dates within 75 days
and (when geocoded) locations within ~250 mi; sex/age must be compatible.
Narrative token similarity boosts the score. Links scoring >= 75 are written
to person_links with a human-readable reason. Idempotent — safe to re-run.
"""
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import DB_PATH  # noqa: E402

DB = str(DB_PATH)

USPS_TO_STATE = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "District of Columbia",
}

STOP = set("""the a an of in on at by with and or for to is was were are be been
being have has had it its this that there their they he she his her as but from
up out off not no unknown found body male female decedent remains case""".split())


def norm_state(s):
    s = (s or "").strip()
    return USPS_TO_STATE.get(s.upper(), s)


def pdate(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (ValueError, TypeError):
        return None


def toks(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return {w for w in s.split() if len(w) > 2 and w not in STOP}


def jac(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def hav_mi(a, b, c, d):
    import math
    p1, p2 = math.radians(a), math.radians(c)
    dl = math.radians(d) - math.radians(b)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 3958.8 * 2 * math.asin(min(1.0, math.sqrt(h)))


def unknown(v):
    t = str(v or "").strip().lower()
    return (not t) or t.startswith(("unknown", "n/a", "none", "not "))


def main():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")

    def load(like):
        return [dict(r) for r in conn.execute(
            """SELECT source_case_id, date_event, sex, age_at_event, state,
                      county, lat, lon, narrative
               FROM cases WHERE case_type='unidentified'
                 AND source_case_id LIKE ?
                 AND date_event IS NOT NULL AND state IS NOT NULL""",
            (like,))]

    does, ups = load("DOE%"), load("UP%")
    up_by_state = {}
    for u in ups:
        up_by_state.setdefault(norm_state(u["state"]), []).append(u)
    for lst in up_by_state.values():
        lst.sort(key=lambda u: u["date_event"])

    existing = set()
    try:
        for a, b in conn.execute(
                "SELECT a_source_case_id, b_source_case_id FROM person_links"):
            existing.add(tuple(sorted((a, b))))
    except sqlite3.Error:
        pass

    up_toks = {u["source_case_id"]: toks(u["narrative"]) for u in ups}
    found = []
    for d in does:
        st = norm_state(d["state"])
        dd = pdate(d["date_event"])
        if not dd or st not in up_by_state:
            continue
        dtoks = toks(d["narrative"])
        for u in up_by_state[st]:
            ud = pdate(u["date_event"])
            if not ud:
                continue
            delta = abs((ud - dd).days)
            if delta > 75:
                continue
            key = tuple(sorted((d["source_case_id"], u["source_case_id"])))
            if key in existing:
                continue
            # sex compatibility
            if not unknown(d["sex"]) and not unknown(u["sex"]) \
                    and d["sex"].strip().upper() != u["sex"].strip().upper():
                continue
            # age compatibility
            age_ok, age_diff = True, None
            if d["age_at_event"] is not None and u["age_at_event"] is not None:
                age_diff = abs(d["age_at_event"] - u["age_at_event"])
                age_ok = age_diff <= 15
            if not age_ok:
                continue
            # distance gate (when both geocoded)
            dist = None
            if d["lat"] is not None and u["lat"] is not None:
                dist = hav_mi(d["lat"], d["lon"], u["lat"], u["lon"])
                if dist > 250:
                    continue
            # Narrative similarity is the ONLY reliable signal for anonymous
            # same-person matches — date/place alone over-link badly (a busy
            # state has many finds in any 75-day window). Require it.
            sim = jac(dtoks, up_toks.get(u["source_case_id"]))
            if sim < 0.12:
                continue
            score = 40.0 + 60.0 * sim
            score += 15.0 * max(0.0, 1.0 - delta / 75.0)
            if dist is not None:
                score += 10.0 * max(0.0, 1.0 - dist / 250.0)
            if not unknown(d["sex"]) and str(d["sex"]).strip().upper() == str(u["sex"]).strip().upper():
                score += 5.0
            if age_diff is not None and age_diff <= 8:
                score += 5.0
            if score >= 75:
                reasons = (f"same state; found {d['date_event']} vs {u['date_event']} "
                           f"({delta}d apart)"
                           + (f", ~{dist:.0f} mi" if dist is not None else "")
                           + (f"; sex {d['sex']}" if not unknown(d["sex"]) else "")
                           + (f"; narrative similarity {sim:.2f}" if sim > 0.05 else ""))
                found.append((score, key, reasons))
                existing.add(key)

    found.sort(reverse=True)
    n = 0
    for score, key, reasons in found:
        conn.execute("INSERT OR IGNORE INTO person_links VALUES (?,?,?,?)",
                     (key[0], key[1], int(round(score)), reasons))
        n += conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    print(f"doe candidates: {len(does)} | up candidates: {len(ups)}")
    print(f"new links written: {n} (threshold score >= 75)")
    for score, key, reasons in found[:12]:
        print(f"  {score:5.0f}  {key[0]} <-> {key[1]}  {reasons}")


if __name__ == "__main__":
    main()
