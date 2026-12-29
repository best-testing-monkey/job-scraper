"""Fill in a posting's city, country and timezone."""
from jobstore import places

from job_scraper.core.models import JobPosting


def add_location(posting: JobPosting) -> JobPosting:
    """Derive what the location text says. A country or timezone the adapter
    already set wins; its country also picks between cities of one name."""
    country = posting.country and places.locate(posting.country).country
    text = posting.location
    if country and text:
        text = f"{text}, {country}"
    place = places.locate(text or country, stated_timezone=posting.timezone)
    posting.city = posting.city or place.city
    posting.country = country or place.country
    posting.timezone = place.timezone
    return posting
