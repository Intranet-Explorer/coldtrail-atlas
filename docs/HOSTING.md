# Hosting options

## Can this run on Azure Static Web Apps?
**Not directly.** Static Web Apps serve static files and (optionally) Azure
Functions — there is no long-running Python process and no SQLite file.
The current architecture (stdlib HTTP server + SQLite) needs a real host.

### Option A — App Service / Container Apps (recommended, zero code changes)
The server is dependency-free Python 3.9+:
1. Containerize: `FROM python:3.12-slim` + `COPY` the repo + `CMD ["python","server/serve_map.py","--port","80"]`
   (set `MP_DATA_DIR` to a mounted volume or bake a pre-built DB into the image).
2. Deploy to Azure Container Apps (~$8–15/mo at minimal scale) or App Service.
3. Refresh data periodically with `tools/refresh.sh` (cron / Logic App / GH Action).

### Option B — truly static export (Static Web Apps / GitHub Pages)
Pre-bake the database into static artifacts and switch the UI to read them:
* county homicide aggregates → one small GeoJSON
* person layers → server-side grid aggregation (e.g. ~0.5° cells per zoom band)
  instead of raw points, plus a capped "newest N" point set
* `tools/export_static.py` (planned) would emit `static-data/*.geojson`;
  the frontend needs a fetch-layer switch (`/api/*` → file URLs).
Trade-off: no live search/lead-finder against full records; everything is
precomputed at export time.

### Option C — anything with a small VM
`git clone && make bootstrap && make serve` — works on any $5/mo VPS behind
caddy/nginx. Put it behind basic auth: this is grim data about real people.
