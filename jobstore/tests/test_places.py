import pytest

from jobstore import places


@pytest.mark.parametrize("text, city, country, timezone", [
    ("Amsterdam", "Amsterdam", "NL", "UTC+1"),
    ("'s-Gravenhage", "The Hague", "NL", "UTC+1"),
    ("Den Haag, zuid-holland", "The Hague", "NL", "UTC+1"),
    ("Cuijk", "Cuijk", "NL", "UTC+1"),
    ("Apeldoorn Gelderland", "Apeldoorn", "NL", "UTC+1"),
    ("Utrecht (hybride)", "Utrecht", "NL", "UTC+1"),
    ("Zuid-Holland", None, "NL", "UTC+1"),
    ("Quintax 7334 DS Apeldoorn", "Apeldoorn", "NL", "UTC+1"),
    ("San Francisco, CA", "San Francisco", "US", "UTC-8"),
    ("Berlin, DE", "Berlin", "DE", "UTC+1"),
    ("Pune, Maharashtra, IN", "Pune", "IN", "UTC+5:30"),
    ("Japan - Remote", None, "JP", "UTC+9"),
    ("USA", None, "US", "UTC-10..UTC-5"),
    ("Time zone: CET (+/- 3 hours)", None, None, "UTC-2..UTC+4"),
    ("Europe", None, None, "UTC+0..UTC+2"),
    ("Europe, Latin America, Canada", None, None, "UTC-8..UTC-3, UTC+0..UTC+2"),
    ("Anywhere in PT, MT, CT, ET in the United States", None, None, "UTC-8..UTC-5"),
    ("Worldwide", None, None, "UTC-12..UTC+14"),
    ("Hybride", None, None, None),
    ("Remote", None, None, None),
    ("", None, None, None),
    (None, None, None, None),
])
def test_locate(text, city, country, timezone):
    place = places.locate(text)
    assert (place.city, place.country, place.timezone) == (city, country, timezone)


def test_stated_timezone_wins():
    assert places.locate("Amsterdam", stated_timezone="EET").timezone == "UTC+2"
    assert places.locate("Amsterdam", stated_timezone="UTC-2..UTC+4").timezone == "UTC-2..UTC+4"


def test_ranges_round_trip():
    text = "UTC-8..UTC-3:30, UTC+0..UTC+2"
    assert places.format_ranges(places.parse_ranges(text)) == text
