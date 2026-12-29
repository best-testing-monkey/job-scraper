"""City, country and timezone of a job location, from offline GeoNames data.

places.tsv.gz holds data from https://www.geonames.org (CC BY 4.0); rebuild it
with tools/build_places.py. Nothing here does a web request.

Timezones are standard (winter) UTC offsets, written "UTC+1" or
"UTC-2..UTC+4", several ranges separated by ", ".
"""
from __future__ import annotations

import gzip
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_DATA = Path(__file__).with_name("places.tsv.gz")

_COUNTRY_ALIASES = {
    "nederland": "NL", "the netherlands": "NL", "holland": "NL", "deutschland": "DE",
    "duitsland": "DE", "belgie": "BE", "belgique": "BE", "belgien": "BE", "frankrijk": "FR",
    "usa": "US", "u s": "US", "u s a": "US", "united states of america": "US",
    "uk": "GB", "u k": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "northern ireland": "GB", "spanje": "ES", "espana": "ES",
    "osterreich": "AT", "oostenrijk": "AT", "schweiz": "CH", "zwitserland": "CH",
    "polska": "PL", "polen": "PL", "italie": "IT", "italia": "IT", "czech republic": "CZ",
    "viet nam": "VN", "turkiye": "TR",
}
_PROVINCES = {
    "noord holland", "zuid holland", "north holland", "south holland", "noord brabant",
    "north brabant", "gelderland", "limburg", "friesland", "fryslan", "drenthe",
    "overijssel", "flevoland", "zeeland", "utrecht", "groningen", "randstad",
}
_REGIONS = {
    "europe": (0, 2), "europa": (0, 2), "eu": (0, 2), "european union": (0, 2),
    "eea": (0, 2), "emea": (0, 4), "dach": (1, 1), "benelux": (1, 1),
    "latin america": (-6, -3), "latam": (-6, -3), "south america": (-5, -3),
    "caribbean": (-5, -4), "north america": (-8, -4), "americas": (-8, -3),
    "asia": (5, 9), "asia pacific": (5, 12), "apac": (5, 12), "oceania": (8, 12),
    "middle east": (2, 4), "africa": (0, 3), "worldwide": (-12, 14),
    "anywhere": (-12, 14), "global": (-12, 14),
}
_ZONES = {
    "CET": 1, "CEST": 1, "EET": 2, "EEST": 2, "WET": 0, "GMT": 0, "UTC": 0, "BST": 0,
    "IST": 5.5, "EST": -5, "EDT": -5, "CST": -6, "CDT": -6, "MST": -7, "MDT": -7,
    "PST": -8, "PDT": -8,
}
_US_ZONES = {"ET": -5, "CT": -6, "MT": -7, "PT": -8}
_US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
    "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)

_ZONE_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(_ZONES) + r")(?![A-Za-z])"
    r"(?:\s*([+-])\s*(\d{1,2})(?![\d:]))?"
    r"(?:\s*\(?\s*(?:\+/-|\+-|±)\s*(\d{1,2})(?:\s*(?:hours?|hrs?|h))?\s*\)?)?"
)
_OFFSET = r"UTC[+-]\d{1,2}(?::\d\d)?"
_RANGE = rf"{_OFFSET}(?:\.\.{_OFFSET})?"
_FORMATTED_RE = re.compile(rf"{_RANGE}(?:, {_RANGE})*")  # format_ranges()
_NOISE_RE = re.compile(
    r"\b(fully|full|100%|remote|hybride?|on[\s-]?site|op locatie|thuiswerken|thuiswerk|"
    r"area|region|regio|omgeving|province|provincie|metropolitan|metro|anywhere in|"
    r"time ?zones?|only|based|office|and surroundings)\b:?",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(r"[,/|;()\[\]+]|\s[-–]\s|\s(?:and|or|en|of)\s|&|\b\d{4} ?[A-Z]{2}\b")


@dataclass(frozen=True)
class City:
    name: str
    country: str
    lat: float
    lon: float
    zone: str
    population: int


@dataclass(frozen=True)
class Place:
    city: str | None = None
    country: str | None = None  # ISO-2
    lat: float | None = None
    lon: float | None = None
    timezone: str | None = None


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@lru_cache(maxsize=1)
def _data():
    """(cities by name, country code by name, neighbours, offsets by country)."""
    cities: dict[str, list[tuple[bool, City]]] = {}
    countries = dict(_COUNTRY_ALIASES)
    neighbours: dict[str, set[str]] = {}
    zones: dict[str, set[str]] = {}
    for line in gzip.decompress(_DATA.read_bytes()).decode().split("\n"):
        parts = line.split("\t")
        if line.startswith("@"):
            code = parts[0][1:]
            countries[_norm(parts[1])] = code
            neighbours[code] = set(filter(None, parts[2].split(",")))
            continue
        name, code, lat, lon, zone, population, others = parts
        city = City(name, code, float(lat), float(lon), zone, int(population))
        zones.setdefault(code, set()).add(zone)
        main = _norm(name)
        cities.setdefault(main, []).append((True, city))
        for other in {_norm(n) for n in others.split("|") if n} - {main, ""}:
            cities.setdefault(other, []).append((False, city))
    offsets = {}
    for code, names in zones.items():
        values = [o for o in map(_offset, names) if o is not None]
        if values:
            offsets[code] = (min(values), max(values))
    return cities, countries, neighbours, offsets


@lru_cache(maxsize=None)
def _offset(zone: str) -> float | None:
    """The standard UTC offset in hours of an IANA zone."""
    try:
        info = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return min(
        datetime(2026, month, 15, tzinfo=info).utcoffset().total_seconds() / 3600
        for month in (1, 7)
    )


def neighbours(country: str) -> set[str]:
    return _data()[2].get(country, set())


def format_offset(hours: float) -> str:
    minutes = round(abs(hours) * 60)
    rest = f":{minutes % 60:02d}" if minutes % 60 else ""
    return f"UTC{'-' if hours < 0 else '+'}{minutes // 60}{rest}"


def format_ranges(ranges) -> str | None:
    merged: list[list[float]] = []
    for low, high in sorted(ranges):
        if merged and low <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return ", ".join(
        format_offset(a) if a == b else f"{format_offset(a)}..{format_offset(b)}"
        for a, b in merged
    ) or None


def parse_ranges(text: str | None) -> list[tuple[float, float]]:
    """The (low, high) offsets of a format_ranges() string."""
    result = []
    for part in (text or "").split(","):
        values = [
            (-1 if sign == "-" else 1) * (int(hours) + int(minutes or 0) / 60)
            for sign, hours, minutes in re.findall(r"UTC([+-])(\d{1,2})(?::(\d\d))?", part)
        ]
        if values:
            result.append((values[0], values[-1]))
    return result


def stated_ranges(text: str | None) -> tuple[list[tuple[float, float]], str]:
    """The timezones a text names, and the text without them."""
    text = text or ""
    ranges = []

    def named(match):
        zone, sign, hours, spread = match.groups()
        base = _ZONES[zone]
        if hours:
            base += int(hours) * (-1 if sign == "-" else 1)
        spread = int(spread or 0)
        ranges.append((base - spread, base + spread))
        return " "

    text = _ZONE_RE.sub(named, text)
    # "PT, MT, CT, ET": only as a list, alone they are country or state codes.
    us = re.findall(r"(?<![A-Za-z])(ET|CT|MT|PT)(?![A-Za-z])", text)
    if len(set(us)) >= 2:
        ranges.append((min(_US_ZONES[z] for z in us), max(_US_ZONES[z] for z in us)))
        text = re.sub(r"(?<![A-Za-z])(ET|CT|MT|PT)(?![A-Za-z])", " ", text)
    return ranges, text


def _best(candidates, stated: set[str]) -> City | None:
    if stated:
        candidates = [c for c in candidates if c[1].country in stated]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda c: (c[0] and c[1].country == "NL", c[0], c[1].population),
    )[1]


def _classify(segment: str, cities, countries):
    """("country", code) | ("region", name) | ("province", None) |
    ("city", [candidates]) | None for one comma-separated part."""
    name = _norm(segment)
    if name.startswith("the ") and name not in cities:
        name = name[4:]
    if not name:
        return None
    if name in countries:
        return "country", countries[name]
    if name in _REGIONS:
        return "region", name
    if name in _PROVINCES and name not in ("utrecht", "groningen"):
        return "province", None
    if name in cities:
        return "city", cities[name]
    # "Apeldoorn Gelderland": drop a trailing province or country.
    words = name.split()
    for cut in range(len(words) - 1, 0, -1):
        head, tail = " ".join(words[:cut]), " ".join(words[cut:])
        if head in cities and (tail in _PROVINCES or tail in countries):
            return "city", cities[head]
    return None


@lru_cache(maxsize=4096)
def locate(location: str | None, workplace: str | None = None,
           stated_timezone: str | None = None) -> Place:
    """What a location text says. Every field is None when unknown. City and
    country are None for a list of countries or a region; the timezone then
    covers all of them. A stated timezone wins over the place's own."""
    cities, countries, _, offsets = _data()
    if _FORMATTED_RE.fullmatch(stated_timezone or ""):
        stated = parse_ranges(stated_timezone)
    else:
        stated = stated_ranges(stated_timezone)[0]
    in_text, text = stated_ranges(location)
    stated = stated or in_text

    found_countries: list[str] = []
    regions: list[str] = []
    candidates: list[list] = []
    province = False
    worldwide = bool(re.search(r"\banywhere\b|\bworldwide\b", location or "", re.IGNORECASE))
    segments = [s.strip() for s in _SPLIT_RE.split(_NOISE_RE.sub(" ", text)) if s.strip()]
    for segment in segments:
        code = segment.upper() if re.fullmatch(r"[A-Z]{2}", segment) else None
        if code and len(segments) > 1 and code in _US_STATES and code != "NL" and candidates \
                and any(c.country == "US" for _, c in candidates[-1]):
            found_countries.append("US")  # "San Francisco, CA"
            continue
        if code == "NL" or (code and code in offsets and code not in _US_STATES):
            found_countries.append(code)
            continue
        if code and code in offsets and candidates \
                and any(c.country == code for _, c in candidates[-1]):
            found_countries.append(code)  # "Berlin, DE"
            continue
        if code and len(segments) == 1 and code in offsets:
            found_countries.append(code)
            continue
        kind = _classify(segment, cities, countries)
        if kind is None:
            continue
        if kind[0] == "country":
            found_countries.append(kind[1])
        elif kind[0] == "region":
            regions.append(kind[1])
        elif kind[0] == "province":
            province = True
        else:
            candidates.append(kind[1])

    unique = list(dict.fromkeys(found_countries))
    if regions or len(unique) > 1:
        ranges = [_REGIONS[r] for r in regions] + [offsets[c] for c in unique if c in offsets]
        return Place(timezone=format_ranges(stated or ranges))

    wanted = set(unique) or ({"NL"} if province else set())
    city = next(filter(None, (_best(c, wanted) for c in candidates)), None)
    if city:
        offset = _offset(city.zone)
        own = [(offset, offset)] if offset is not None else []
        return Place(city.name, city.country, city.lat, city.lon,
                     format_ranges(stated or own))
    country = unique[0] if unique else ("NL" if province else None)
    ranges = [offsets[country]] if country in offsets else []
    if worldwide and not country:
        ranges = [_REGIONS["worldwide"]]
    return Place(country=country, timezone=format_ranges(stated or ranges))
