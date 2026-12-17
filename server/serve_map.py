#!/usr/bin/env python3
"""Map server for the Coldtrail Atlas — missing persons & unsolved cases.

Stdlib only. Serves the web UI (web/index.html) plus a JSON API over SQLite.
All data locations come from config.py (env-overridable via MP_DATA_DIR /
MP_DB_PATH), so the repo stays free of data.

  GET /                     -> the Leaflet map UI
  GET /api/summary          -> counts per layer
  GET /api/points?layer=X&west=&south=&east=&north=&limit=N
                            -> GeoJSON points in viewport bbox
  GET /api/agg?layer=X      -> counts grouped by state
  GET /api/leads?case=ID&r=MI&w=DAYS
                            -> plausible nearby/contemporaneous counterpart
                               cases ("connect the dots" lead finder)
  GET /api/provenance       -> per-source record counts + freshness

Usage:
    python3 server/serve_map.py [--port 8000] [--db path/to/missing_persons.db]
Then open http://localhost:8000
"""
import argparse
import json
import math
import re
import sqlite3
import sys
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config

HERE = Path(__file__).resolve().parents[1]   # repo root
DB_DEFAULT = str(config.DB_PATH)
USER_AGENT = "coldtrail-atlas/1.0 (open-source research project)"
def _read_html():
    p = config.WEB_DIR / "index.html"
    if not p.exists():
        return "<h1>web/index.html missing</h1>"
    with open(str(p), "r", encoding="utf-8") as f:   # plain open: pathlib shim issue in this env
        return f.read()


def get_html():
    """Read index.html fresh per request so frontend edits never need a restart."""
    try:
        return _read_html()
    except Exception:
        return "<h1>index.html unreadable</h1>"

# layer key -> (SQL predicate, label)
LAYERS = {
    "missing":           ("case_type='missing'", "Missing persons (NamUs)"),
    "unidentified":      ("case_type='unidentified'", "Unidentified persons (NamUs)"),
    "unclaimed":         ("case_type='unclaimed'", "Unclaimed persons (NamUs)"),
    "homicide_unsolved": ("case_type='homicide' AND is_resolved=0", "Unsolved homicides (MAP)"),
    "homicide_all":      ("case_type='homicide'", "All homicides (MAP)"),
    "homicide_named":    ("case_type='homicide_named'", "Named homicide victims (WaPo)"),
    "charley":           ("case_type='charley'", "Missing persons (Charley Project)"),
}

POINT_SQL = """
SELECT c.source_case_id, c.case_type, c.is_resolved,
       c.first_name, c.last_name, c.sex, c.age_at_event, c.ethnicity,
       c.height_inches, c.weight_lbs, c.hair_color, c.eye_color,
       c.date_event, c.date_event_kind, c.city, c.county, c.state,
       c.location_text, substr(c.narrative, 1, 600) AS narrative,
       c.lat, c.lon, c.agency, c.profile_url,
       c.has_photo, c.photo_count,
       d.weapon, d.relationship, d.county_fips AS county_label, d.msa,
       d.situation, d.off_sex, d.off_age, d.off_race,
       cs.n AS coord_share,
       ser.series_id, si.n AS series_n, si.county AS series_county,
       si.first_date AS series_first, si.last_date AS series_last
FROM cases c
LEFT JOIN homicide_details d ON d.source_case_id = c.source_case_id
LEFT JOIN coord_shares cs ON cs.lat = round(c.lat, 6) AND cs.lon = round(c.lon, 6)
LEFT JOIN case_series ser ON ser.source_case_id = c.source_case_id
LEFT JOIN series_info si ON si.series_id = ser.series_id
WHERE {pred}
  AND c.lat IS NOT NULL
  AND c.lat BETWEEN ? AND ? AND c.lon BETWEEN ? AND ?
ORDER BY c.date_event DESC
LIMIT ?
"""


def year_filter(qs):
    """Optional (from, to) year bounds for timeline filtering."""
    try:
        yf = int((qs.get("year_from") or ["0"])[0])
        yt = int((qs.get("year_to") or ["9999"])[0])
        if yf <= 0 and yt >= 9999:
            return None, None
        return (str(yf) if yf > 0 else "0000"), str(yt)
    except ValueError:
        return None, None


class Handler(BaseHTTPRequestHandler):
    db_path = DB_DEFAULT

    def log_message(self, fmt, *args):  # log API requests to stderr (-> serve_map.log)
        try:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))
        except Exception:
            pass

    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj), "application/json")

    STATIC_TYPES = {".js": "text/javascript", ".css": "text/css",
                    ".png": "image/png", ".html": "text/html",
                    ".svg": "image/svg+xml", ".json": "application/json",
                    ".woff2": "font/woff2", ".ico": "image/x-icon"}

    def _static(self, rel):
        """Serve a file from web/static/ (path-traversal safe)."""
        root = (config.WEB_DIR / "static").resolve()
        target = (root / rel.lstrip("/")).resolve()
        if not str(target).startswith(str(root)) or not target.is_file():
            return self._send(404, "not found", "text/plain")
        ctype = self.STATIC_TYPES.get(target.suffix, "application/octet-stream")
        with open(str(target), "rb") as f:
            self._send(200, f.read(), f"{ctype}; charset=utf-8"
                       if ctype.startswith("text/") else ctype)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._send(200, get_html(), "text/html; charset=utf-8")
            elif parsed.path.startswith("/static/"):
                self._static(parsed.path[len("/static/"):])
            elif parsed.path == "/api/summary":
                self._summary()
            elif parsed.path == "/api/points":
                self._points(qs)
            elif parsed.path == "/api/agg":
                self._agg(qs)
            elif parsed.path == "/api/counties":
                self._counties(qs)
            elif parsed.path == "/api/county-stats":
                self._county_stats(qs)
            elif parsed.path == "/api/case":
                self._case(qs)
            elif parsed.path == "/api/search":
                self._search(qs)
            elif parsed.path == "/api/stats":
                self._stats()
            elif parsed.path == "/api/namus-image":
                self._namus_image(qs)
            elif parsed.path == "/api/charley-image":
                self._charley_image(qs)
            elif parsed.path == "/api/doe-image":
                self._charley_image(qs)   # same proxy logic; Doe records store images[].url
            elif parsed.path == "/api/nearby":
                self._nearby(qs)
            elif parsed.path == "/api/leads":
                self._leads(qs)
            elif parsed.path == "/api/provenance":
                self._provenance()
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # never kill the server on a bad query
            self._json({"error": str(e)}, 500)

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _summary(self):
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT case_type, is_resolved, COUNT(*) n,
                       SUM(lat IS NOT NULL) geo
                FROM cases GROUP BY case_type, is_resolved""").fetchall()
            try:
                n_matches = conn.execute(
                    "SELECT COUNT(DISTINCT map_source_case_id) FROM case_matches"
                ).fetchone()[0]
            except sqlite3.Error:
                n_matches = 0
            try:
                n_links = conn.execute(
                    "SELECT COUNT(DISTINCT a_source_case_id) FROM person_links"
                ).fetchone()[0]
            except sqlite3.Error:
                n_links = 0
        out = {k: 0 for k in LAYERS}
        for r in rows:
            if r["case_type"] == "missing":
                out["missing"] += r["n"]
            elif r["case_type"] == "unidentified":
                out["unidentified"] += r["n"]
            elif r["case_type"] == "unclaimed":
                out["unclaimed"] += r["n"]
            elif r["case_type"] == "charley":
                out["charley"] += r["n"]
            elif r["case_type"] == "homicide":
                out["homicide_all"] += r["n"]
                if not r["is_resolved"]:
                    out["homicide_unsolved"] += r["n"]
            elif r["case_type"] == "homicide_named":
                out["homicide_named"] += r["n"]
        out["matches"] = n_matches
        out["links"] = n_links
        self._json({"layers": out, "labels": {k: v[1] for k, v in LAYERS.items()}})

    def _points(self, qs):
        layer = (qs.get("layer") or ["missing"])[0]
        if layer not in LAYERS:
            return self._json({"error": f"unknown layer {layer}"}, 400)
        try:
            west, south = float(qs.get("west", ["-180"])[0]), float(qs.get("south", ["-90"])[0])
            east, north = float(qs.get("east", ["180"])[0]), float(qs.get("north", ["90"])[0])
            limit = min(int(qs.get("limit", ["3000"])[0]), 5000)
        except ValueError:
            return self._json({"error": "bad bbox/limit"}, 400)
        pred = LAYERS[layer][0]
        county = (qs.get("county") or [None])[0]
        params = []
        if county:
            pred += " AND d.county_fips = ?"
            params.append(county)
        yf, yt = year_filter(qs)
        if yf:
            pred += " AND c.date_event >= ? AND c.date_event <= ?"
            params += [yf + "-01-01", yt + "-12-31"]
        params += [south, north, west, east, limit]
        with self._conn() as conn:
            rows = conn.execute(POINT_SQL.format(pred=pred), params).fetchall()
        features = []
        for r in rows:
            name = " ".join(x for x in (r["first_name"], r["last_name"]) if x) or None
            props = {k: r[k] for k in r.keys() if r[k] is not None and k not in
                     ("first_name", "last_name")}
            if name:
                props["name"] = name
            features.append({
                "type": "Feature",
                "geometry": {"type": "Point",
                             "coordinates": [r["lon"], r["lat"]]},
                "properties": props,
            })
        # Collapse same-person duplicates inside the viewport (e.g. one
        # individual catalogued as both a NamUs UP case and a Doe Network
        # file): secondaries get dup_of=<primary>, primaries carry dupes=[...].
        ids = [f["properties"].get("source_case_id") for f in features]
        ids = [i for i in ids if i]
        byid = {f["properties"].get("source_case_id"): f for f in features}
        if len(ids) > 1:
            pairs = []
            try:
                with self._conn() as conn:
                    ph = ",".join("?" * len(ids))
                    pairs = conn.execute(
                        "SELECT a_source_case_id a, b_source_case_id b"
                        " FROM person_links WHERE score >= 70"
                        f" AND (a_source_case_id IN ({ph})"
                        f" OR b_source_case_id IN ({ph}))",
                        ids + ids).fetchall()
            except sqlite3.Error:
                pass
            if pairs:
                parent = {i: i for i in ids}

                def find(x):
                    while parent[x] != x:
                        parent[x] = parent[parent[x]]
                        x = parent[x]
                    return x

                for p in pairs:
                    a, b = p["a"], p["b"]
                    if a in parent and b in parent:
                        ra, rb = find(a), find(b)
                        if ra != rb:
                            parent[rb] = ra
                groups = {}
                for i in ids:
                    groups.setdefault(find(i), []).append(i)
                for members in groups.values():
                    if len(members) < 2:
                        continue

                    def prio(i):
                        pr = byid[i]["properties"]
                        return (0 if pr.get("has_photo") else 1,
                                0 if i.startswith(("UP", "MP", "UCP")) else 1, i)

                    members.sort(key=prio)
                    byid[members[0]]["properties"]["dupes"] = members[1:]
                    for m in members[1:]:
                        byid[m]["properties"]["dup_of"] = members[0]
        self._json({"type": "FeatureCollection",
                    "layer": layer, "count": len(features),
                    "truncated": len(features) >= limit,
                    "features": features})

    def _counties(self, qs):
        """County-level aggregation for homicide layers (source data has no
        street addresses, so individual points would all stack on centroids)."""
        layer = (qs.get("layer") or ["homicide_unsolved"])[0]
        if layer not in LAYERS:
            return self._json({"error": f"unknown layer {layer}"}, 400)
        pred = LAYERS[layer][0]
        try:
            west, south = float(qs.get("west", ["-180"])[0]), float(qs.get("south", ["-90"])[0])
            east, north = float(qs.get("east", ["180"])[0]), float(qs.get("north", ["90"])[0])
        except ValueError:
            return self._json({"error": "bad bbox"}, 400)
        yf, yt = year_filter(qs)
        params = []
        if yf:
            # date filter is part of {pred}, so its params come before bbox params
            pred += " AND c.date_event >= ? AND c.date_event <= ?"
            params += [yf + "-01-01", yt + "-12-31"]
        params += [south, north, west, east]
        with self._conn() as conn:
            rows = conn.execute(f"""
                SELECT d.county_fips AS county, COUNT(*) AS n,
                       SUM(c.is_resolved) AS solved,
                       MIN(c.date_event) AS first_date,
                       MAX(c.date_event) AS last_date,
                       AVG(c.lat) AS lat, AVG(c.lon) AS lon
                FROM cases c
                JOIN homicide_details d ON d.source_case_id = c.source_case_id
                WHERE {pred}
                  AND c.lat IS NOT NULL
                  AND c.lat BETWEEN ? AND ? AND c.lon BETWEEN ? AND ?
                  AND d.county_fips IS NOT NULL AND d.county_fips != ''
                GROUP BY d.county_fips
                ORDER BY n DESC LIMIT 3000""",
                tuple(params)).fetchall()
        feats = [{"county": r["county"], "count": r["n"],
                  "solved": r["solved"], "unsolved": r["n"] - r["solved"],
                  "first_date": r["first_date"], "last_date": r["last_date"],
                  "lat": round(r["lat"], 5), "lon": round(r["lon"], 5)}
                 for r in rows]
        self._json({"type": "FeatureCollection", "layer": layer,
                    "count": len(feats), "counties": feats})

    def _county_stats(self, qs):
        """Analytic breakdown for one county on a homicide layer:
        clearance rate, weapon/relationship/offender distributions, age."""
        layer = (qs.get("layer") or ["homicide_unsolved"])[0]
        if layer not in LAYERS:
            return self._json({"error": f"unknown layer {layer}"}, 400)
        county = (qs.get("county") or [""])[0]
        if not county:
            return self._json({"error": "missing county"}, 400)
        pred = LAYERS[layer][0]
        yf, yt = year_filter(qs)
        # param order must match clause order: date filter lives inside
        # {pred} (before the county condition), so its params come first.
        params = []
        if yf:
            pred += " AND c.date_event >= ? AND c.date_event <= ?"
            params += [yf + "-01-01", yt + "-12-31"]
        params.append(county)
        with self._conn() as conn:
            rows = conn.execute(f"""
                SELECT c.date_event, c.sex, c.age_at_event, c.ethnicity,
                       c.is_resolved, c.agency, d.weapon, d.relationship,
                       d.situation, d.off_sex
                FROM cases c
                JOIN homicide_details d ON d.source_case_id = c.source_case_id
                WHERE {pred} AND d.county_fips = ?""", params).fetchall()
            # FBI UCR annual murders + clearances for this county (1965-2025)
            ucr = conn.execute("""
                SELECT year, SUM(murders) murders, SUM(cleared) cleared
                FROM ucr_annual WHERE county = ?
                GROUP BY year ORDER BY year""", (county,)).fetchall()
        from collections import Counter
        ages = sorted(r["age_at_event"] for r in rows if r["age_at_event"] is not None)
        years = Counter((r["date_event"] or "")[:4] for r in rows if r["date_event"])
        def top(counter, n=6):
            return counter.most_common(n)
        solved = sum(1 for r in rows if r["is_resolved"])
        out = {
            "county": county, "layer": layer, "total": len(rows),
            "solved": solved, "unsolved": len(rows) - solved,
            "median_age": ages[len(ages) // 2] if ages else None,
            "years": top(years, 5),
            "weapons": top(Counter(r["weapon"] for r in rows if r["weapon"])),
            "relationships": top(Counter(r["relationship"] for r in rows
                                         if r["relationship"]
                                         and r["relationship"] != "Relationship not determined")),
            "victim_sex": top(Counter(r["sex"] for r in rows if r["sex"])),
            "offender_sex": top(Counter(r["off_sex"] for r in rows
                                        if r["off_sex"] and r["off_sex"] != "Not reported")),
            "situations": top(Counter(r["situation"] for r in rows if r["situation"])),
            "agencies": top(Counter(r["agency"] for r in rows if r["agency"]), 5),
            "ucr": [{"y": r["year"], "murders": r["murders"], "cleared": r["cleared"]}
                    for r in ucr],
            "ucr_clearance": (round(100 * sum(r["cleared"] or 0 for r in ucr)
                                    / max(sum(r["murders"] or 0 for r in ucr), 1), 1)
                              if ucr else None),
        }
        self._json(out)

    def _case(self, qs):
        """Full record for one case: mapped DB row + homicide details +
        the untouched NamUs JSON from source_records."""
        cid = (qs.get("id") or [""])[0]
        if not cid or len(cid) > 32:
            return self._json({"error": "bad id"}, 400)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM cases WHERE source_case_id = ?", (cid,)).fetchone()
            if not row:
                return self._json({"error": "case not found"}, 404)
            share = None
            if row["lat"] is not None:
                try:
                    share = conn.execute(
                        "SELECT n FROM coord_shares WHERE lat = round(?, 6) AND lon = round(?, 6)",
                        (row["lat"], row["lon"])).fetchone()
                    share = share[0] if share else None
                except sqlite3.Error:
                    share = None
            hd = conn.execute(
                "SELECT * FROM homicide_details WHERE source_case_id = ?",
                (cid,)).fetchone()
            sr = conn.execute(
                "SELECT raw_json FROM source_records WHERE source_case_id = ?",
                (cid,)).fetchone()
        case = {k: row[k] for k in row.keys()}
        case["coord_share"] = share
        homicide = {k: hd[k] for k in hd.keys()} if hd else None
        raw = None
        if sr and sr["raw_json"]:
            try:
                raw = json.loads(sr["raw_json"])
            except json.JSONDecodeError:
                raw = None
        # possible NamUs matches for this MAP record (see match_namus.py)
        matches = []
        # same person documented in another source (Charley <-> NamUs)
        links = []
        with self._conn() as conn:
            for m in conn.execute("""
                    SELECT m.up_source_case_id, m.score, m.reasons,
                           u.date_event, u.county, u.state, u.sex,
                           u.age_at_event, substr(u.narrative,1,300) AS narrative,
                           u.profile_url
                    FROM case_matches m
                    JOIN cases u ON u.source_case_id = m.up_source_case_id
                    WHERE m.map_source_case_id = ?
                    ORDER BY m.score DESC""", (cid,)):
                matches.append(dict(m))
            for l in conn.execute("""
                    SELECT l.score, l.reasons,
                           CASE WHEN l.a_source_case_id = ?
                                THEN l.b_source_case_id ELSE l.a_source_case_id END AS other_id
                    FROM person_links l
                    WHERE l.a_source_case_id = ? OR l.b_source_case_id = ?
                    ORDER BY l.score DESC""", (cid, cid, cid)):
                o = l["other_id"]
                orow = conn.execute(
                    "SELECT case_type, first_name, last_name, date_event, city, state, "
                    "profile_url, has_photo FROM cases WHERE source_case_id = ?",
                    (o,)).fetchone()
                links.append({"other_id": o, "score": l["score"], "reasons": l["reasons"],
                              "other": dict(orow) if orow else None})
        dupes = []
        try:
            with self._conn() as conn:
                for d in conn.execute("""
                        SELECT d.score, d.reasons,
                               CASE WHEN d.a_source_case_id = ?
                                    THEN d.b_source_case_id ELSE d.a_source_case_id END AS other_id
                        FROM dupe_candidates d
                        WHERE d.a_source_case_id = ? OR d.b_source_case_id = ?
                        ORDER BY d.score DESC""", (cid, cid, cid)):
                    o = d["other_id"]
                    orow = conn.execute(
                        "SELECT case_type, first_name, last_name, date_event, city, state "
                        "FROM cases WHERE source_case_id = ?", (o,)).fetchone()
                    dupes.append({"other_id": o, "score": d["score"], "reasons": d["reasons"],
                                  "other": dict(orow) if orow else None})
        except sqlite3.Error:
            pass
        series = None
        try:
            with self._conn() as conn:
                srow = conn.execute(
                    "SELECT series_id FROM case_series WHERE source_case_id = ?",
                    (cid,)).fetchone()
                if srow:
                    si = conn.execute(
                        "SELECT county, n, first_date, last_date FROM series_info "
                        "WHERE series_id = ?", (srow[0],)).fetchone()
                    members = conn.execute(
                        """SELECT cs.source_case_id, c.date_event, c.case_created
                           FROM case_series cs
                           JOIN cases c ON c.source_case_id = cs.source_case_id
                           WHERE cs.series_id = ? ORDER BY c.date_event""",
                        (srow[0],)).fetchall()
                    series = {
                        "id": srow[0],
                        "county": si[0] if si else None,
                        "n": si[1] if si else len(members),
                        "first_date": si[2] if si else None,
                        "last_date": si[3] if si else None,
                        "members": [{"id": m[0], "date": m[1],
                                      "created": (m[2] or "")[:10]} for m in members],
                    }
        except sqlite3.Error:
            series = None
        self._json({"case": case, "homicide": homicide, "raw": raw, "dupes": dupes,
                    "matches": matches, "links": links, "series": series})

    def _namus_image(self, qs):
        """Proxy a NamUs case thumbnail so the browser never has to talk
        to namus.gov directly (their edge blocks some browser requests)."""
        cid = (qs.get("id") or [""])[0]
        prefix = ("UCP" if cid.startswith("UCP")
                  else "MP" if cid.startswith("MP")
                  else "UP" if cid.startswith("UP") else None)
        if not prefix:
            return self._json({"error": "bad id"}, 400)
        mod = {"MP": "MissingPersons", "UP": "UnidentifiedPersons",
               "UCP": "UnclaimedPersons"}[prefix]
        num = cid[len(prefix):]
        img = re.sub(r"[^0-9]", "", (qs.get("img") or [""])[0]) or "Default"
        url = (f"https://www.namus.gov/api/CaseSets/NamUs/{mod}"
               f"/Cases/{num}/Images/{img}/Thumbnail")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                data, ctype = r.read(), r.headers.get("Content-Type", "image/jpeg")
            self._send(200, data, ctype)
        except Exception:
            self._send(404, b"", "image/jpeg")

    def _search(self, qs):
        """Name + free-text search. Matches names, and — for cases without
        names — narratives, cities, counties and address areas (e.g. searching
        'hika bay' finds the Manitowoc teeth filings)."""
        q = (qs.get("q") or [""])[0].strip()
        if len(q) < 2:
            return self._json({"results": []})
        like = "%" + q + "%"
        name_pred = """(first_name LIKE ? OR last_name LIKE ?
                       OR middle_name LIKE ?
                       OR (first_name || ' ' || last_name) LIKE ?
                       OR (first_name || ' ' || COALESCE(middle_name || ' ', '') || last_name) LIKE ?)"""
        with self._conn() as conn:
            rows = conn.execute(f"""
                SELECT source_case_id, case_type, first_name, last_name, sex,
                       age_at_event, date_event, city, county, state, lat, lon,
                       {name_pred} AS name_match
                FROM cases
                WHERE case_type IN ('missing','unidentified','unclaimed','charley','homicide_named')
                  AND ({name_pred}
                       OR narrative LIKE ? OR city LIKE ? OR county LIKE ?
                       OR location_text LIKE ?)
                ORDER BY name_match DESC, date_event DESC LIMIT 25""",
                (like,) * 5 + (like,) * 5 + (like,) * 4).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["match"] = "name" if d.pop("name_match") else "text"
            results.append(d)
        self._json({"results": results})

    # -- Lead Finder -------------------------------------------------------
    # "Connect the dots" hypotheses: given an anchor case, find plausible
    # counterpart cases discovered/last-seen near it and around the same time.
    _LEAD_TARGETS = {
        "missing":        ("case_type IN ('unidentified','unclaimed')",
                           "unidentified remains found nearby around the same time"),
        "charley":        ("case_type IN ('unidentified','unclaimed')",
                           "unidentified remains found nearby around the same time"),
        "unidentified":   ("case_type IN ('missing','charley')",
                           "person reported missing nearby around the time this case was found"),
        "unclaimed":      ("case_type IN ('missing','charley')",
                           "person reported missing nearby around the time this case was found"),
        "homicide":       ("case_type IN ('missing','charley')",
                           "person reported missing nearby around the date of death"),
        "homicide_named": ("case_type IN ('missing','charley')",
                           "person reported missing nearby around the date of death"),
    }

    def _leads(self, qs):
        cid = (qs.get("case") or [""])[0].strip()
        try:
            radius = min(max(float((qs.get("r") or ["150"])[0]), 1.0), 500.0)
        except ValueError:
            radius = 150.0
        try:
            window = min(max(int(float((qs.get("w") or ["365"])[0])), 1), 3650)
        except ValueError:
            window = 365
        if not cid:
            return self._json({"error": "case parameter required"}, 400)
        with self._conn() as conn:
            ref = conn.execute("""
                SELECT source_case_id, case_type, is_resolved,
                       first_name, last_name, date_event, date_event_kind,
                       lat, lon, city, state, profile_url
                FROM cases WHERE source_case_id=?""", (cid,)).fetchone()
            if not ref:
                return self._json({"error": "case not found"}, 404)
            targets = self._LEAD_TARGETS.get(ref["case_type"])
            base = {"ref": dict(ref), "radius_mi": radius, "window_days": window}
            if not targets or ref["lat"] is None or not ref["date_event"]:
                return self._json(dict(base, candidates=[],
                    note="needs a dated, geocoded anchor case"))
            pred, why = targets
            dlat = radius / 69.0
            dlon = radius / max(69.0 * math.cos(math.radians(ref["lat"])), 1e-6)
            rows = conn.execute(f"""
                SELECT source_case_id, case_type, first_name, last_name,
                       date_event, lat, lon, city, state, profile_url, is_resolved
                FROM cases
                WHERE {pred}
                  AND lat IS NOT NULL AND lon IS NOT NULL
                  AND date_event IS NOT NULL
                  AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?
                  AND date_event >= date(?, '-{window} days')
                  AND date_event <= date(?, '+{window} days')
                LIMIT 3000""",
                (ref["lat"] - dlat, ref["lat"] + dlat,
                 ref["lon"] - dlon, ref["lon"] + dlon,
                 ref["date_event"], ref["date_event"])).fetchall()

        def hav_mi(a, b, c, d):
            """Great-circle distance in miles between (a,b) and (c,d)."""
            p1, p2 = math.radians(a), math.radians(c)
            dl = math.radians(d) - math.radians(b)
            h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
            return 3958.8 * 2 * math.asin(min(1.0, math.sqrt(h)))

        from datetime import date as _date
        try:
            rd = _date.fromisoformat(ref["date_event"][:10])
        except ValueError:
            return self._json(dict(base, candidates=[], note="anchor date unparseable"))
        out = []
        for r in rows:
            try:
                dd = abs((_date.fromisoformat(r["date_event"][:10]) - rd).days)
            except ValueError:
                continue
            dist = hav_mi(ref["lat"], ref["lon"], r["lat"], r["lon"])
            out.append(dict(r, distance_mi=round(dist, 1),
                            date_delta_days=dd, why=why))
        out.sort(key=lambda c: c["distance_mi"] + c["date_delta_days"] / 10.0)
        self._json(dict(base, count=len(out), candidates=out[:150]))

    # -- Provenance ---------------------------------------------------------
    _prov_cache = None  # (timestamp, payload)

    def _provenance(self):
        """Per-source record counts + freshness, for the data-health panel."""
        import os, time
        now = time.time()
        if Handler._prov_cache and now - Handler._prov_cache[0] < 300:
            return self._json(Handler._prov_cache[1])
        with self._conn() as conn:
            srcs = {r["source"]: {"records": r["n"], "last_fetched": r["last"]}
                    for r in conn.execute(
                        "SELECT source, COUNT(*) n, MAX(fetched_at) last "
                        "FROM source_records GROUP BY source")}
            types = {r["case_type"]: r["n"] for r in conn.execute(
                "SELECT case_type, COUNT(*) n FROM cases GROUP BY case_type")}
            extras = {}
            for tbl in ("person_links", "case_matches", "case_series", "series_info"):
                try:
                    extras[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                except sqlite3.Error:
                    extras[tbl] = 0
            last_mod = conn.execute(
                "SELECT MAX(case_modified) FROM cases").fetchone()[0]
        db_size = 0
        try:
            db_size = os.path.getsize(str(config.DB_PATH))
        except OSError:
            pass
        payload = {"sources": srcs, "case_types": types, **extras,
                   "last_modified": last_mod, "db_bytes": db_size,
                   "generated": now}
        Handler._prov_cache = (now, payload)
        self._json(payload)

    _stats_cache = None  # (timestamp, payload)

    def _stats(self):
        """National dashboard aggregates, recomputed at most every 10 min."""
        import time
        now = time.time()
        if Handler._stats_cache and now - Handler._stats_cache[0] < 600:
            return self._json(Handler._stats_cache[1])
        with self._conn() as conn:
            def one(sql, *p):
                return conn.execute(sql, p).fetchone()[0]
            layers = {
                "missing": one("SELECT COUNT(*) FROM cases WHERE case_type='missing'"),
                "charley": one("SELECT COUNT(*) FROM cases WHERE case_type='charley'"),
                "unidentified": one("SELECT COUNT(*) FROM cases WHERE case_type='unidentified'"),
                "unclaimed": one("SELECT COUNT(*) FROM cases WHERE case_type='unclaimed'"),
                "homicide_all": one("SELECT COUNT(*) FROM cases WHERE case_type='homicide'"),
                "homicide_unsolved": one("SELECT COUNT(*) FROM cases WHERE case_type='homicide' AND is_resolved=0"),
                "homicide_named": one("SELECT COUNT(*) FROM cases WHERE case_type='homicide_named'"),
                "homicide_named_unsolved": one("SELECT COUNT(*) FROM cases WHERE case_type='homicide_named' AND is_resolved=0"),
                "matches": one("SELECT COUNT(*) FROM case_matches"),
                "matched_map": one("SELECT COUNT(DISTINCT map_source_case_id) FROM case_matches"),
            }
            years = conn.execute("""
                SELECT substr(date_event,1,4) y, COUNT(*) n,
                       SUM(is_resolved=0) unsolved
                FROM cases WHERE case_type='homicide'
                  AND date_event >= '1976' GROUP BY y ORDER BY y""").fetchall()
            weapons = conn.execute("""
                SELECT d.weapon w, COUNT(*) n FROM cases c
                JOIN homicide_details d ON d.source_case_id=c.source_case_id
                WHERE c.case_type='homicide' AND c.is_resolved=0
                GROUP BY d.weapon ORDER BY n DESC LIMIT 6""").fetchall()
            states = conn.execute("""
                SELECT state, COUNT(*) n, SUM(is_resolved=0) unsolved
                FROM cases WHERE case_type='homicide' AND state IS NOT NULL
                GROUP BY state""").fetchall()
            counties = conn.execute("""
                SELECT d.county_fips county, COUNT(*) n,
                       SUM(c.is_resolved=0) unsolved
                FROM cases c JOIN homicide_details d
                  ON d.source_case_id=c.source_case_id
                WHERE c.case_type='homicide' AND c.is_resolved=0
                GROUP BY d.county_fips ORDER BY n DESC LIMIT 10""").fetchall()
            median_age = conn.execute("""
                SELECT AVG(age_at_event) FROM cases
                WHERE case_type='homicide' AND is_resolved=0
                  AND age_at_event BETWEEN 0 AND 100""").fetchone()[0]
            oldest = conn.execute("""
                SELECT c.source_case_id, c.date_event, d.county_fips AS county,
                       c.state, c.sex, c.age_at_event
                FROM cases c JOIN homicide_details d
                  ON d.source_case_id = c.source_case_id
                WHERE c.case_type='homicide' AND c.is_resolved=0
                ORDER BY c.date_event ASC LIMIT 5""").fetchall()
            old30 = conn.execute("""
                SELECT COUNT(*) FROM cases
                WHERE case_type='homicide' AND is_resolved=0
                  AND date_event < date('now','-30 years')""").fetchone()[0]
            layers["unsolved_30plus"] = old30
            try:
                layers["links"] = one("SELECT COUNT(*) FROM person_links")
            except sqlite3.Error:
                layers["links"] = 0
            try:
                layers["dupes"] = one("SELECT COUNT(*) FROM dupe_candidates")
            except sqlite3.Error:
                layers["dupes"] = 0
            sex = conn.execute("""
                SELECT sex, COUNT(*) n FROM cases
                WHERE case_type='homicide' AND is_resolved=0 AND sex IS NOT NULL
                GROUP BY sex""").fetchall()
            sources = {
                "namus": one("SELECT COUNT(*) FROM cases WHERE source_case_id LIKE 'MP%'"
                             " OR source_case_id LIKE 'UP%' OR source_case_id LIKE 'UCP%'"),
                "charley": layers["charley"],
                "doe_network": one("SELECT COUNT(*) FROM cases WHERE source_case_id LIKE 'DOE%'"),
                "washington_post": layers["homicide_named"],
                "fbi_map": layers["homicide_all"],
            }
            # Doe Network evidence availability (parsed from stored case files)
            doe_ev = {"n": 0, "dna": 0, "dental": 0, "prints": 0, "photos": 0, "xref": 0}
            def _has(v):
                t = str(v or "").strip().lower()
                return bool(t) and not t.startswith(("unknown", "n/a", "none", "not available"))
            for (rj,) in conn.execute(
                    "SELECT raw_json FROM source_records WHERE source='doenetwork'"):
                try:
                    j = json.loads(rj)
                except Exception:
                    continue
                doe_ev["n"] += 1
                f = j.get("fields") or {}
                if _has(f.get("dna")): doe_ev["dna"] += 1
                if _has(f.get("dentals")): doe_ev["dental"] += 1
                if _has(f.get("fingerprints")): doe_ev["prints"] += 1
                if j.get("images"): doe_ev["photos"] += 1
                if j.get("namus_case_number"): doe_ev["xref"] += 1
        top_states = sorted(states, key=lambda r: -(r["unsolved"] or 0))[:12]
        payload = {
            "layers": layers,
            "years": [{"y": r["y"], "n": r["n"], "unsolved": r["unsolved"]}
                      for r in years],
            "weapons": [{"w": r["w"], "n": r["n"]} for r in weapons],
            "top_states": [{"state": r["state"], "n": r["n"],
                            "unsolved": r["unsolved"],
                            "clearance": round(100 * (r["n"] - (r["unsolved"] or 0)) / max(r["n"], 1), 1)}
                           for r in top_states],
            "top_counties": [{"county": r["county"], "unsolved": r["unsolved"]}
                             for r in counties],
            "median_age": round(median_age, 1) if median_age else None,
            "sex": [{"sex": r["sex"], "n": r["n"]} for r in sex],
            "oldest_unsolved": [
                {"id": r["source_case_id"], "date": r["date_event"],
                 "county": r["county"], "state": r["state"],
                 "sex": r["sex"], "age": r["age_at_event"]}
                for r in oldest],
            "unsolved_30plus": old30,
            "sources": sources,
            "doe_evidence": doe_ev,
        }
        Handler._stats_cache = (now, payload)
        self._json(payload)

    def _nearby(self, qs):
        """Cases near a given case (haversine-ish via bbox + distance calc)."""
        import math
        cid = (qs.get("id") or [""])[0]
        try:
            radius_km = min(float((qs.get("radius") or ["50"])[0]), 500)
        except ValueError:
            radius_km = 50
        with self._conn() as conn:
            base = conn.execute(
                "SELECT lat, lon, source_case_id FROM cases "
                "WHERE source_case_id = ?", (cid,)).fetchone()
            if not base or base["lat"] is None:
                return self._json({"nearby": []})
            lat0, lon0 = base["lat"], base["lon"]
            dlat = radius_km / 111.0
            dlon = radius_km / (111.0 * max(math.cos(math.radians(lat0)), 0.01))
            rows = conn.execute("""
                SELECT source_case_id, case_type, first_name, last_name,
                       date_event, city, state, lat, lon, is_resolved
                FROM cases
                WHERE source_case_id != ? AND lat IS NOT NULL
                  AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?
                LIMIT 4000""", (cid, lat0 - dlat, lat0 + dlat,
                                lon0 - dlon, lon0 + dlon)).fetchall()
        out = []
        for r in rows:
            dx = (r["lat"] - lat0) * 111.0
            dy = (r["lon"] - lon0) * 111.0 * math.cos(math.radians(lat0))
            dist = math.hypot(dx, dy)
            if dist <= radius_km:
                d = dict(r)
                d["distance_km"] = round(dist, 1)
                out.append(d)
        out.sort(key=lambda d: d["distance_km"])
        self._json({"nearby": out[:15], "radius_km": radius_km})

    _charley_photo_cache = {}  # slug -> (url, data, ctype)

    def _charley_image(self, qs):
        """Proxy a Charley Project case photo (hotlinking is blocked)."""
        cid = (qs.get("id") or [""])[0]
        if not cid or len(cid) > 64:
            return self._send(404, b"", "image/jpeg")
        idx = 0
        try:
            idx = max(0, int((qs.get("i") or ["0"])[0]))
        except ValueError:
            pass
        cached = Handler._charley_photo_cache.get((cid, idx))
        if cached:
            return self._send(200, cached[1], cached[2])
        try:
            with self._conn() as conn:
                r = conn.execute(
                    "SELECT raw_json FROM source_records WHERE source_case_id = ?",
                    (cid,)).fetchone()
            if not r:
                return self._send(404, b"", "image/jpeg")
            rec = json.loads(r["raw_json"])
            photos = rec.get("photos") or [
                im.get("url") for im in (rec.get("images") or [])
                if isinstance(im, dict) and im.get("url")]
            if idx >= len(photos):
                return self._send(404, b"", "image/jpeg")
            req = urllib.request.Request(photos[idx], headers={
                "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36")})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data, ctype = resp.read(), resp.headers.get("Content-Type", "image/jpeg")
            Handler._charley_photo_cache[(cid, idx)] = (photos[idx], data, ctype)
            self._send(200, data, ctype)
        except Exception:
            self._send(404, b"", "image/jpeg")

    def _agg(self, qs):
        layer = (qs.get("layer") or ["missing"])[0]
        if layer not in LAYERS:
            return self._json({"error": f"unknown layer {layer}"}, 400)
        pred = LAYERS[layer][0]
        with self._conn() as conn:
            rows = conn.execute(f"""
                SELECT COALESCE(state,'(unknown)') st, COUNT(*) n
                FROM cases WHERE {pred} AND lat IS NOT NULL
                GROUP BY st ORDER BY n DESC""").fetchall()
        self._json({"layer": layer, "by_state": [dict(r) for r in rows]})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="0.0.0.0",
                    help="bind address; 0.0.0.0 so other devices/LAN can connect")
    ap.add_argument("--db", default=DB_DEFAULT)
    args = ap.parse_args()
    Handler.db_path = args.db
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Map server on http://{args.host}:{args.port}  (db: {args.db})")
    print("Also try http://localhost:%d — or the machine's LAN IP from another device." % args.port)
    print("Ctrl-C to stop.")
    srv.serve_forever()


if __name__ == "__main__":
    main()
