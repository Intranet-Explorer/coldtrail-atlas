#!/usr/bin/env bash
# Delta refresh: pull only what's new from each source, then rebuild
# derived layers (cross-links, series). Safe to run repeatedly; every
# ingest script is idempotent and resumable. Logs land in data/.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data
LOG=data/refresh-$(date +%Y%m%d-%H%M%S).log
echo "refresh log: $LOG"

run() { echo "== $*" | tee -a "$LOG"; "$@" >> "$LOG" 2>&1; }

run python3 ingest/ingest_namus.py --workers 4 --delay 0.2   # NamUs API delta (resumable)
run python3 ingest/ingest_charley.py                          # Charley Project delta
run python3 ingest/ingest_doe.py --delay 0.3                  # Doe Network delta
run python3 ingest/enrich_cases.py                            # photos + cross-links
run python3 ingest/build_case_series.py                       # related-filing series
echo "refresh complete, log at $LOG"
