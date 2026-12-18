# 🧭 Coldtrail Atlas

**An open-source atlas for missing & unidentified persons and unsolved homicides.**
A single dark-map interface over ~1.1M records from seven public sources, with
cross-source linking, related-filing detection, and a "connect the dots" lead
finder — all running locally on a SQLite database you rebuild yourself.

> Built out of respect for the people in these records. Every "match" this
> tool produces is a *hypothesis*, never a conclusion. See [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).

![Lead finder over a Philadelphia case: the person's photos above 54 nearby counterpart cases, each with its distance and date delta](docs/screenshots/hero-lead-finder.png)

*Open any case and the lead finder searches for counterpart cases nearby and
around its date. Hypotheses, never conclusions — the original case files are
one click away.*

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

## A guided tour

Every screenshot below is a live view of the app. One dataset layer at a
time, except the first.

**Everything on.** Seven sources, one map. Clusters are individual cases; the
red rings are county homicide aggregates sized by count. The amber note in the
panel means a layer hit the 3,000-per-viewport cap and wants you to zoom in.

![Seven sources on one dark map, colorful case clusters over red county homicide rings](docs/screenshots/overview.png)

**Missing persons alone.** Amber clusters over Chicago. Every bubble is a
report from NamUs or the Charley Project, and every panel links the raw case
file.

![Missing persons layer alone over Chicago, amber clusters only](docs/screenshots/layer-missing.png)

**Unidentified persons alone.** The purple layer over the Philadelphia-to-NYC
corridor. Doe Network files fold in here, each linked to its NamUs record when
one exists.

![Unidentified persons layer alone over the northeast corridor, purple clusters](docs/screenshots/layer-unidentified.png)

**Search.** Names, places, case numbers, and narrative text. The dropdown
shows which source each match came from before you open anything.

![Search dropdown with matches across the Charley Project and NamUs](docs/screenshots/search.png)

**A case panel.** Michael McCool, missing from Kensington, Philadelphia in
1978. The teal chip is his Charley Project record, matched across sources.
Below it: identity, last seen, circumstances, and links to the raw files.

![Case panel for a 1978 Philadelphia missing person with a cross-source link chip](docs/screenshots/case-panel.png)

**Unsolved homicides by county.** FBI/MAP aggregates, circle size proportional
to case count, with a year timeline to filter. Click a county for its
breakdown.

![Unsolved homicide county circles over Chicago with a year timeline](docs/screenshots/homicide-counties.png)

**Named victims, street level.** The Washington Post dataset goes down to
individual victims with arrest disposition. The popup shown is a public
record, and the lead finder works here too.

![Named homicide victim popup at street level in Chicago](docs/screenshots/named-victims.png)

**Data health.** Record counts and last-fetch time per source, so you know
what a refresh would update.

![Data health panel with per-source counts and freshness](docs/screenshots/data-health.png)

**The national picture.** Headline counts, unsolved-by-year, weapons
breakdown, and the states and counties carrying the most unsolved cases.

![National statistics modal with charts and tables](docs/screenshots/stats.png)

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
docs/                DATA_SOURCES · HOSTING · ARCHITECTURE · screenshots/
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
