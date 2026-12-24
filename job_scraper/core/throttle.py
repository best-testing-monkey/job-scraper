"""Back off from a site that answers 429 Too Many Requests.

Such a site is left alone for a while (15 minutes, or longer if it asks or does
it again), and from then on gets at most a number of requests per minute, halved
each time. Both are kept in the jobs database, so later runs obey them."""

import contextlib
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

FIRST_PER_MINUTE = 12
MIN_PER_MINUTE = 2
FIRST_PAUSE = 15 * 60
MAX_PAUSE = 24 * 3600
# A 429 this soon after the previous one doubles the pause.
REPEAT_WITHIN = timedelta(hours=48)


class RateLimited(BaseException):
    """The site may not be asked now. A BaseException, so that no adapter's
    error handling swallows it and goes on asking."""

    def __init__(self, until: str | None) -> None:
        self.until = until
        super().__init__(f"rate limited until {until}")


def _retry_after(headers, now: datetime) -> int:
    value = next((v for k, v in (headers or {}).items() if k.lower() == "retry-after"), None)
    if not value:
        return 0
    try:
        return int(value)
    except ValueError:
        try:
            return int(parsedate_to_datetime(value).timestamp() - now.timestamp())
        except (TypeError, ValueError):
            return 0


class SiteLimit:
    def __init__(self, repo, site_id: str, now=datetime.now,
                 clock=time.monotonic, sleep=time.sleep) -> None:
        self.repo, self.site_id = repo, site_id
        self._now, self._clock, self._sleep = now, clock, sleep
        self._last: float | None = None
        self.per_minute, self._paused_until, self._pause, self._last_429 = repo.site_limit(site_id)

    def paused_until(self) -> str | None:
        if self._paused_until and self._paused_until > self._now().isoformat():
            return self._paused_until
        return None

    def before(self) -> None:
        """Call before each request: refuses while paused, else keeps the pace."""
        if self.paused_until():
            raise RateLimited(self._paused_until)
        if self.per_minute and self._last is not None:
            wait = self._last + 60 / self.per_minute - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def after(self, response) -> None:
        if getattr(response, "status", None) != 429:
            return
        now = self._now()
        recent = self._last_429 and now - datetime.fromisoformat(self._last_429) < REPEAT_WITHIN
        pause = (self._pause or FIRST_PAUSE) * 2 if recent else FIRST_PAUSE
        pause = min(max(pause, _retry_after(getattr(response, "headers", None), now)), MAX_PAUSE)
        self.per_minute = (
            max(self.per_minute // 2, MIN_PER_MINUTE) if self.per_minute else FIRST_PER_MINUTE
        )
        self._pause = pause
        self._last_429 = now.isoformat()
        self._paused_until = (now + timedelta(seconds=pause)).isoformat()
        self.repo.set_site_limit(
            self.site_id, self.per_minute, self._paused_until, pause, self._last_429
        )
        raise RateLimited(self._paused_until)


_current: SiteLimit | None = None


@contextlib.contextmanager
def limited(limit: SiteLimit):
    """Requests made inside count against this site's limit."""
    global _current
    previous, _current = _current, limit
    try:
        yield limit
    finally:
        _current = previous


def before() -> None:
    if _current is not None:
        _current.before()


def after(response) -> None:
    """A 429 page is never handed on to be read as a listing."""
    if _current is not None:
        _current.after(response)
    elif getattr(response, "status", None) == 429:
        raise RateLimited(None)


def request(send):
    before()
    response = send()
    after(response)
    return response
