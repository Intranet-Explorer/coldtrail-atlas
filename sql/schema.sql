-- Canonical schema for the missing persons / unsolved cases aggregator
-- SQLite. Designed so every original source record is preserved untouched
-- in source_records.raw_json, while normalized fields live in cases.

PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS cases (
    case_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_type        TEXT NOT NULL,          -- missing | unidentified | unclaimed | homicide_unsolved
    source_case_id   TEXT NOT NULL UNIQUE,   -- e.g. 'MP2334', 'UP813'

    -- identity (null for unidentified/unclaimed)
    first_name       TEXT,
    middle_name      TEXT,
    last_name        TEXT,
    sex              TEXT,
    ethnicity        TEXT,
    age_at_event     INTEGER,
    height_inches    INTEGER,
    weight_lbs       INTEGER,
    hair_color       TEXT,
    eye_color        TEXT,

    -- event (date last seen / date found / date of death)
    date_event       TEXT,                   -- ISO date when parseable
    date_event_kind  TEXT,                   -- last_seen | found | death
    date_event_raw   TEXT,                   -- original string if not ISO

    -- location
    city             TEXT,
    county           TEXT,
    state            TEXT,
    zip              TEXT,
    lat              REAL,
    lon              REAL,
    location_text    TEXT,

    -- case metadata
    narrative        TEXT,                   -- circumstances text
    agency           TEXT,                   -- primary investigating agency
    is_resolved      INTEGER,                -- 0/1
    case_created     TEXT,
    case_modified    TEXT,
    profile_url      TEXT
);

CREATE INDEX IF NOT EXISTS idx_cases_state      ON cases(state);
CREATE INDEX IF NOT EXISTS idx_cases_date       ON cases(date_event);
CREATE INDEX IF NOT EXISTS idx_cases_geo        ON cases(lat, lon);
CREATE INDEX IF NOT EXISTS idx_cases_type       ON cases(case_type);
CREATE INDEX IF NOT EXISTS idx_cases_name       ON cases(last_name, first_name);

-- Untouched originals, one row per (source, source_case_id).
CREATE TABLE IF NOT EXISTS source_records (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source           TEXT NOT NULL,          -- namus | ncmec | charley | map | doenetwork | ...
    source_module    TEXT,                   -- e.g. MissingPersons
    source_case_id   TEXT NOT NULL,
    raw_json         TEXT NOT NULL,
    fetched_at       TEXT NOT NULL,
    UNIQUE(source, source_case_id)
);

CREATE INDEX IF NOT EXISTS idx_sr_source ON source_records(source);

-- Bookkeeping for ingestion runs / resume.
CREATE TABLE IF NOT EXISTS ingest_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           TEXT,
    module           TEXT,
    phase            TEXT,                   -- search | fetch | done | error | coverage
    message          TEXT,
    created_at       TEXT NOT NULL
);

-- Resumption cursor for ID-range scanning (used by UnidentifiedPersons,
-- which has no usable search predicate for partitioning).
CREATE TABLE IF NOT EXISTS ingest_cursors (
    module           TEXT PRIMARY KEY,
    last_id          INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT
);

-- Source-specific detail tables (keep `cases` generic).
-- 1:1 with homicide cases from MAP's Supplementary Homicide Report.
CREATE TABLE IF NOT EXISTS homicide_details (
    source_case_id   TEXT PRIMARY KEY,      -- matches cases.source_case_id (MAP....)
    incident_id      TEXT,                  -- original MAP row ID
    victim_count     INTEGER,
    offender_count   INTEGER,
    situation        TEXT,                  -- e.g. 'Single victim/unknown offender(s)'
    weapon           TEXT,
    relationship     TEXT,
    circumstance     TEXT,
    subcircumstance  TEXT,
    victim_race      TEXT,
    victim_ethnic    TEXT,
    off_age          INTEGER,
    off_sex          TEXT,
    off_race         TEXT,
    off_ethnic       TEXT,
    county_fips      TEXT,                  -- joinable to US county boundaries/centroids
    msa              TEXT                   -- metro area name, e.g. 'Montgomery, AL'
);

CREATE INDEX IF NOT EXISTS idx_hd_fips ON homicide_details(county_fips);

-- FBI Uniform Crime Report annual homicide aggregates (agency x year),
-- for context overlays (rates, clearance trends). Not person cases.
CREATE TABLE IF NOT EXISTS ucr_annual (
    ori              TEXT,
    agency_name      TEXT,
    year             INTEGER,
    murders          INTEGER,
    cleared          INTEGER,
    source           TEXT,
    state            TEXT,
    county           TEXT,
    agency           TEXT,
    UNIQUE(ori, year)
);

CREATE INDEX IF NOT EXISTS idx_ucr_year ON ucr_annual(year);
CREATE INDEX IF NOT EXISTS idx_ucr_state ON ucr_annual(state);

-- Later phases (dedup, geocoding) will add:
--   case_matches(case_id_a, case_id_b, confidence, method)
--   geocode_cache(query, lat, lon, fetched_at)
