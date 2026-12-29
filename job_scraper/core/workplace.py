import re

FULLY_REMOTE = "Fully Remote"
HYBRID = "Hybrid"
ON_SITE = "On-site"

# English and Dutch. "Thuiswerken" alone means working from home part of the week.
_HYBRID_RE = re.compile(
    r"\b(hybrid|hybride|(deels|gedeeltelijk)\s+(thuis|remote)\w*)\b", re.IGNORECASE)
_ON_SITE_RE = re.compile(r"\b(on[\s-]?site|op\s+locatie)\b", re.IGNORECASE)
_REMOTE_RE = re.compile(r"\b(remote|volledig\s+thuis\w*)\b", re.IGNORECASE)
_HOME_RE = re.compile(r"\bthuiswerk(en)?\b", re.IGNORECASE)


def classify_workplace(*texts: str | None) -> str | None:
    """Mutually-exclusive workplace classification from free text (a
    location string, a badge label, etc. — any number of signals, checked
    together). Priority order matters: hybrid and on-site are checked
    before a bare "remote" mention, so "Hybrid, remote-friendly 2 days/
    week" classifies as Hybrid, not Fully Remote — hybrid and fully-remote
    must stay mutually exclusive even when both words appear. Returns None
    (unknown) when no signal is found; that is distinct from On-site,
    which requires an explicit on-site/office signal rather than being the
    default absence of a remote signal."""
    combined = " ".join(t for t in texts if t)
    if not combined:
        return None
    if _HYBRID_RE.search(combined):
        return HYBRID
    if _ON_SITE_RE.search(combined):
        return ON_SITE
    if _REMOTE_RE.search(combined):
        return FULLY_REMOTE
    if _HOME_RE.search(combined):
        return HYBRID
    return None
