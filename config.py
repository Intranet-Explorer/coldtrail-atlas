"""Central configuration for the Coldtrail Atlas project.

Every script (server + ingest tools) resolves its data through this module,
which keeps code and data fully separated:

  * The repository holds only code, docs and the web UI.
  * All bulky, frequently-changing data lives in DATA_DIR (default: ./data),
    which is git-ignored and rebuilt from scratch with `make bootstrap`.

Override locations with environment variables:

  MP_DATA_DIR   directory holding missing_persons.db + source caches   (./data)
  MP_DB_PATH    explicit path to the SQLite database                   ($DATA_DIR/missing_persons.db)
  MP_HOST / MP_PORT   bind address for the map server                  (127.0.0.1 / 8000)
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

#: Directory that holds the database and all downloadable source caches.
DATA_DIR = Path(os.environ.get("MP_DATA_DIR", str(ROOT / "data")))

#: The SQLite database itself.
DB_PATH = Path(os.environ.get("MP_DB_PATH", str(DATA_DIR / "missing_persons.db")))

#: Web UI (index.html + vendored leaflet).
WEB_DIR = ROOT / "web"

#: Canonical database schema.
SCHEMA_PATH = ROOT / "sql" / "schema.sql"

HOST = os.environ.get("MP_HOST", "127.0.0.1")
PORT = int(os.environ.get("MP_PORT", "8000"))

# Convenience: make sure the data directory exists before any writer runs.
DATA_DIR.mkdir(parents=True, exist_ok=True)
