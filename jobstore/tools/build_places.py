"""Rebuild jobstore/places.tsv.gz from GeoNames data.

    uv run --with geonamescache python tools/build_places.py

The data is from GeoNames (https://www.geonames.org), licensed CC BY 4.0.
Kept: every place of 500+ people in NL, BE and DE (with its other Latin-script
names), and places of 15000+ people elsewhere (main name only).
"""
import gzip
import re
from pathlib import Path

import geonamescache

NEAR = {"NL", "BE", "DE"}
LATIN = re.compile(r"[A-Za-zÀ-ÿ' .\-]{3,}")


def main() -> None:
    cache = geonamescache.GeonamesCache(min_city_population=500)
    lines = [
        f"@{code}\t{c['name']}\t{c['neighbours']}"
        for code, c in sorted(cache.get_countries().items())
    ]
    for city in sorted(cache.get_cities().values(), key=lambda c: c["geonameid"]):
        code = city["countrycode"]
        if code not in NEAR and city["population"] < 15000:
            continue
        others = [n for n in city["alternatenames"] if LATIN.fullmatch(n)] if code in NEAR else []
        lines.append("\t".join((
            city["name"], code, f"{city['latitude']:.3f}", f"{city['longitude']:.3f}",
            city["timezone"], str(city["population"]), "|".join(others),
        )))
    target = Path(__file__).parents[1] / "jobstore" / "places.tsv.gz"
    target.write_bytes(gzip.compress("\n".join(lines).encode(), 9, mtime=0))
    print(f"{len(lines)} lines, {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
