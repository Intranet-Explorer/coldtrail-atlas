# Architecture

```
ingest/*  ──►  data/missing_persons.db (SQLite, WAL)  ◄──  server/serve_map.py
                ▲                                            │
                │                                            ▼
          derived layers                              web/index.html
          match_namus.py                              (Leaflet + clustering,
          enrich_cases.py                              stdlib JSON API, no
          build_case_series.py                         build step, no npm)
```

* **schema.sql** — canonical `cases` table (one row per person/incident,
  normalized across sources) + `source_records` (untouched raw JSON) +
  link tables (`person_links`, `case_matches`, `case_series`).
* **config.py** — all paths; override with `MP_DATA_DIR` / `MP_DB_PATH`.
* **server/serve_map.py** — stdlib `ThreadingHTTPServer`; serves the UI and a
  JSON API (`/api/points`, `/api/case`, `/api/leads`, `/api/provenance`, …).
  Reads SQLite in WAL mode, so ingest and serving run concurrently.
* **web/index.html** — single-file frontend (no bundler). Layer definitions,
  popups, case panel, lead finder and data-health panel all live there.
* Every ingest step is **idempotent + resumable** (cursors in
  `ingest_cursors`, URL caches in `data/`), so `bootstrap.py` can be
  interrupted and re-run safely.
