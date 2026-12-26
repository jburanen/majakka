"""Build the tables that place a host's location on a map, from public-domain sources.

    python scripts/build_geodata.py <2024_Gaz_place_national.txt> <airports.csv>

- Places: the US Census Bureau's Gazetteer file of places (cities, towns, villages, CDPs).
  https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
- Airports: OurAirports. https://ourairports.com/data/

Both are in the public domain. The result goes to src/majakka/core/place_tables/, which
core/geodata.py reads.
"""

from __future__ import annotations

import csv
import gzip
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "majakka" / "core" / "place_tables"
# The kind of place after its name, in lower case, as "Abbeville city" or "Abanda CDP".
_KIND = re.compile(r"(?:\s+(?:[a-z][\w'.-]*|CDP|\(balance\)))+$")
AIRPORT_TYPES = {"large_airport", "medium_airport", "small_airport"}


def place_name(name: str) -> str:
    return _KIND.sub("", name).strip()


def build_places(source: Path) -> list[str]:
    best: dict[tuple[str, str], tuple[bool, bool, float, str]] = {}
    with source.open(encoding="utf-8") as f:
        rows = csv.reader(f, delimiter="\t")
        header = [h.strip() for h in next(rows)]
        col = {h: n for n, h in enumerate(header)}
        for row in rows:
            state = row[col["USPS"]].strip()
            name = place_name(row[col["NAME"]])
            if not name:
                continue
            lat, lon = float(row[col["INTPTLAT"]]), float(row[col["INTPTLONG"]].strip())
            incorporated = row[col["FUNCSTAT"]] == "A"
            land = float(row[col["ALAND"]])
            # Also known by a shorter name, which a place that has it as its own keeps:
            # "Nashville-Davidson", "Louisville/Jefferson County", "Urban Honolulu", "Boise City".
            names = {name: False}
            for sep in ("-", "/"):
                if sep in name:
                    names.setdefault(name.split(sep)[0].strip(), True)
            for prefix in ("Urban ",):
                if name.startswith(prefix):
                    names.setdefault(name.removeprefix(prefix), True)
            if name.endswith(" City"):
                names.setdefault(name.removesuffix(" City"), True)
            for n, alias in names.items():
                rank = (not alias, incorporated, land)
                line = f"{n}\t{state}\t{lat:.3f}\t{lon:.3f}"
                key = (n.lower(), state)
                if key not in best or rank > best[key][:3]:
                    best[key] = (*rank, line)
    return sorted(v[3] for v in best.values())


def build_airports(source: Path) -> list[str]:
    found: dict[str, str] = {}
    with source.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["type"] not in AIRPORT_TYPES:
                continue
            lat, lon = float(row["latitude_deg"]), float(row["longitude_deg"])
            name = " ".join(row["name"].split()).replace("\t", " ")
            line = f"\t{lat:.3f}\t{lon:.3f}\t{name}"
            iata = row["iata_code"].strip().upper()
            if re.fullmatch(r"[A-Z]{3}", iata):
                found.setdefault(iata, iata + line)
            icao = (row["icao_code"] or row["gps_code"]).strip().upper()
            if row["type"] != "small_airport" and re.fullmatch(r"[A-Z]{4}", icao):
                found.setdefault(icao, icao + line)
    return sorted(found.values())


def write(name: str, lines: list[str]) -> None:
    path = OUT / name
    with gzip.open(path, "wt", encoding="utf-8", newline="\n", compresslevel=9) as f:
        f.write("\n".join(lines) + "\n")
    print(f"{path.name}: {len(lines)} rows, {path.stat().st_size // 1024} KiB")


def main() -> None:
    places, airports = (Path(p) for p in sys.argv[1:3])
    OUT.mkdir(parents=True, exist_ok=True)
    write("places.tsv.gz", build_places(places))
    write("airports.tsv.gz", build_airports(airports))


if __name__ == "__main__":
    main()
