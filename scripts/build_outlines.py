"""Build the outlines that maps can show in place of tiles: countries, and the states and
provinces of STATES_OF (where Majakka can place cities). Public domain.

    python scripts/build_outlines.py <ne_50m_admin_0_countries_lakes.geojson> \
        <ne_50m_admin_1_states_provinces_lakes.geojson>

From https://www.naturalearthdata.com (GeoJSON at github.com/nvkelso/natural-earth-vector).
The result, web/static/map/outlines.json, is loaded by map.js. Only the shapes are kept,
simplified (Douglas-Peucker, TOLERANCE degrees) and rounded to two decimals, as the maps show
regions, not streets.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "src" / "majakka" / "web" / "static" / "map"
PLACES = 2
TOLERANCE = 0.07  # degrees, about 7 km: a few pixels at most, at the zoom levels outlines allow
STATES_OF = {"US", "CA"}  # ISO 3166 codes; the file stays below 512 KB


def _simplified(points: list[list[float]]) -> list[list[float]]:
    """Douglas-Peucker, without recursion: the points that stray more than TOLERANCE from the
    line between the ones kept."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        (x1, y1), (x2, y2) = points[first], points[last]
        dx, dy = x2 - x1, y2 - y1
        length = (dx * dx + dy * dy) ** 0.5
        far, at = 0.0, -1
        for n in range(first + 1, last):
            x, y = points[n]
            if length:
                d = abs(dy * x - dx * y + x2 * y1 - y2 * x1) / length
            else:
                d = ((x - x1) ** 2 + (y - y1) ** 2) ** 0.5
            if d > far:
                far, at = d, n
        if far > TOLERANCE:
            keep[at] = True
            stack += [(first, at), (at, last)]
    return [p for p, kept in zip(points, keep, strict=True) if kept]


def _ring(points: list[list[float]]) -> list[list[float]] | None:
    found: list[list[float]] = []
    for lon, lat, *_ in _simplified([[p[0], p[1]] for p in points]):
        p = [round(lon, PLACES), round(lat, PLACES)]
        if not found or p != found[-1]:
            found.append(p)
    return found if len(found) >= 4 else None


def _polygons(geometry: dict[str, Any]) -> list[list[list[list[float]]]]:
    shapes = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        shapes = [shapes]
    found = []
    for shape in shapes:
        rings = [r for r in (_ring(ring) for ring in shape) if r]
        if rings:
            found.append(rings)
    return found


def _features(path: Path, kind: str, of: set[str] | None = None) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    found = []
    for feature in data["features"]:
        if of is not None and feature["properties"].get("iso_a2") not in of:
            continue
        polygons = _polygons(feature["geometry"])
        if polygons:
            geometry = {"type": "MultiPolygon", "coordinates": polygons}
            found.append({"type": "Feature", "properties": {"k": kind}, "geometry": geometry})
    return found


def main() -> None:
    countries, states = (Path(p) for p in sys.argv[1:3])
    features = _features(countries, "country") + _features(states, "state", STATES_OF)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "outlines.json"
    data = {"type": "FeatureCollection", "features": features}
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{path.name}: {len(features)} shapes, {path.stat().st_size // 1024} KiB")


if __name__ == "__main__":
    main()
