PY ?= python3

.PHONY: help bootstrap refresh serve series enrich clean-data

help:  ## Show this help
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

bootstrap:  ## Download all public sources from scratch and build the database
	$(PY) bootstrap.py

refresh:  ## Delta-sync everything (fast) then re-run enrich + series
	bash tools/refresh.sh

serve:  ## Start the map server on http://localhost:8000
	$(PY) server/serve_map.py

series:  ## Rebuild related-filing (series) clustering only
	$(PY) ingest/build_case_series.py

enrich:  ## Re-run photo backfill + cross-source linking only
	$(PY) ingest/enrich_cases.py

clean-data:  ## DANGER: delete the local database and caches
	rm -rf data && echo "data/ removed — run 'make bootstrap' to rebuild"
