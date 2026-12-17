# 🧭 Coldtrail Atlas

**An open-source atlas for missing & unidentified persons and unsolved homicides.**
A single dark-map interface over ~1.1M records from seven public sources, with
cross-source linking, related-filing detection, and a "connect the dots" lead
finder — all running locally on a SQLite database you rebuild yourself.

> Built out of respect for the people in these records. Every "match" this
> tool produces is a *hypothesis*, never a conclusion. See [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).

![screenshot placeholder — dark map with glowing case clusters]

## What it does

* **One map, seven sources** — NamUs (missing / unidentified / unclaimed),
  The Charley Project, Doe Network, Washington Post named homicide victims,
  and FBI/MAP homicide aggregates (1976–2025) — normalized into one schema,
  with the untouched raw case file kept for every record.
* **Cross-source linking** — the same person documented by Charley *and*
  NamUs is matched (name + state + sex + date) and shown as a chip in the
  case panel; anonymous MAP homicide records are cross-matched to NamUs
  unidentified-person cases (county + period + demographics) with a
  confidence score.
* **Related-filing series** — coroners sometimes catalogue one recovery as
  many filings (e.g. nine teeth from one beach = nine NamUs cases). These
  are clustered by location + narrative similarity and flagged, so a single
  tragedy doesn't masquerade as a serial pattern.
* **🧭 Lead finder** — open any case and it searches for *counterpart* cases:
  unidentified remains found near a missing person's last-seen location
  around the right time, or missing-person reports matching an anonymous
  find. Adjustable radius/date window; results drawn on the map.
* **🩺 Data health** — per-source record counts and freshness at a glance.
* **Timeline, county drill-downs, viewport GeoJSON export, national stats.**

## Quick start

```bash
git clone <this repo> && cd coldtrail-atlas
python3 bootstrap.py        # downloads ~1 GB of public data, builds SQLite (takes hours)
make serve                  # → http://localhost:8000
```

Requirements: **Python 3.9+ and nothing else.** No pip installs, no npm, no
build step — server and ingest scripts are pure standard library; the
frontend is a single HTML file with vendored Leaflet.

Already have the data elsewhere? Point at it instead of rebuilding:

```bash
MP_DATA_DIR=/path/to/data python3 server/serve_map.py
```

### Keeping data fresh

```bash
make refresh   # delta-syncs every source (resumable), re-links, re-clusters
```

## Repository layout

```
config.py            all data paths (env-overridable: MP_DATA_DIR, MP_DB_PATH)
server/serve_map.py  stdlib HTTP server + JSON API
web/index.html       the entire frontend (no bundler)
ingest/              one resumable script per source + derived-layer builders
sql/schema.sql       canonical schema
tools/               refresh.sh, export helpers
docs/                DATA_SOURCES · HOSTING · ARCHITECTURE
data/                git-ignored — your local database & caches
```

**The repo contains no data** — that's deliberate. Datasets are large,
licensing-sensitive, and go stale; `bootstrap.py` rebuilds everything from
the public sources listed in [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).

## Where it runs

Coldtrail Atlas is built to run **locally on a PC or Mac**: clone, run
`python3 bootstrap.py`, `make serve`, and open http://localhost:8000.
Nothing leaves your machine except map tiles and the case-file links you
open yourself. (Cloud/deployment notes can come later — the tool is designed
for personal, offline-first use.)

## Ethics & limitations

* NamUs publishes **city-level** geocodes; MAP homicides have **no** street
  addresses (county centroids only). The UI says so everywhere it matters.
* Cross-source matches are probabilistic aids for investigation — always
  verify against the original case file (linked from every panel).
* Ingest scripts are throttled and resumable; please keep it that way.

## License

Code: MIT (see [LICENSE](LICENSE)). Data: belongs to its publishers —
review each source's terms before republishing derived data.
