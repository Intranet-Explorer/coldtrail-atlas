# Data sources

All sources are public. This project stores raw case files untouched in
`source_records.raw_json` so every derived field can be re-verified.

| Layer | Source | Coverage | Access |
|---|---|---|---|
| Missing persons | [NamUs](https://www.namus.gov) (DOJ/NIJ) | ~27k open cases | Live API + weekly JSON dumps via [ArtemisWatches/Namus](https://github.com/ArtemisWatches/Namus) |
| Unidentified persons | NamUs UnidentifiedPersons | ~16k cases | Same as above |
| Unclaimed persons | NamUs UnclaimedPersons | ~24k cases | Same as above |
| Named missing (US) | [The Charley Project](https://charleyproject.org) | ~17k cases w/ photos | Public site; scraped politely with caching |
| Unidentified (US) | [Doe Network](https://www.doenetwork.org) | ~4.3k case files | Public site; includes DNA/dental evidence flags + NamUs cross-refs |
| Named homicide victims | [Washington Post](https://github.com/washingtonpost/data-homicides) | 52,179 victims, 50 cities, 2007–2017 | Public GitHub dataset |
| Homicides (aggregate) | [Murder Accountability Project](https://www.murderdata.org/p/data-docs.html) / FBI MAP | 929k records, 1976–2025 | Public downloads (manual step in bootstrap) |
| County homicide rates | FBI UCR (via MAP) | 1965–2025 | Bundled with MAP files |
| Basemap (dark) | Esri Dark Gray Canvas | world | Free with attribution (no API key) |

## Terms & ethics
* **Code** is MIT (see LICENSE). **Data** belongs to the publishers above —
  NamUs data is US-government public information; Charley Project, Doe
  Network and WaPo have their own terms. Review before republishing derived
  data.
* These are real people and real tragedies. Do not use this tool to harass,
  speculate publicly about, or dox individuals. Case "matches" are algorithmic
  hypotheses, never confirmations.
* Be a good citizen: the ingest scripts are deliberately slow (0.2–0.5 s
  delays) and resumable. Don't hammer the sources.

## Candidate sources not yet integrated
* **Canada's Missing** (canadasmissing.ca) — Canadian missing persons +
  unidentified remains, structured profiles similar to Charley/Doe.
* **NCMEC** missing & exploited children poster search (missingkids.org).
* **Amber Alerts** — active abduction alerts (public RSS + per-case endpoint);
  fits a time-sensitive "active alerts" overlay.
* **DoD DIC** (dic.us) — missing/unidentified service members (needs feasibility check).
* **State registries** — e.g. Florida FDLE, Texas DPS missing/unidentified pages.
* **FBI Crime Data Explorer (NIBRS)** — county-level counts to complement MAP.
