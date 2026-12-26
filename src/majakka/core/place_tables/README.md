# Place tables

The tables that `core/geodata.py` uses to put a host's location on a map, offline. Built by
`scripts/build_geodata.py`; rebuild them with it rather than editing them.

| File | What | Source | License |
|---|---|---|---|
| `places.tsv.gz` | US cities, towns, villages and census-designated places: name, state, latitude, longitude | [US Census Bureau Gazetteer files](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html), places, 2024 | Public domain |
| `airports.tsv.gz` | Airports by IATA code, and large and medium ones by ICAO code: code, latitude, longitude, name | [OurAirports](https://ourairports.com/data/) | Public domain |

Coordinates are rounded to three decimals, about 100 m.
