# job_scraper design doc

## Problem

`scrape-targets.md` catalogs ~15+ candidate job sites for interim/zzp test
automation work in the NL market, with per-site access notes already
established by manual research: some are plain static HTML (easy), some
render listings client-side and need a real browser, two disallow automated
access via `robots.txt` (excluded permanently), and some are login-gated
(excluded until further notice). None of this is wired up to code yet.

The sibling project `resume-matcher` (`../resume-matcher/`) already scores
resume-to-job fit, but only against a handful of hand-written example job
files. It reads job postings as plain markdown text files matched by a glob
pattern (`--jobs "<pattern>"`) — no schema, no parsing, the whole file is
passed straight into an LLM prompt. Confirmed by reading
`resume-matcher/jobs/*.md`: every existing file follows the same shape —

```
# <Title>

- Source: <url>
- Listing ID: <id>
- Category: <...>
- ... (other metadata bullets, freely varying per posting)

## Description

<prose>

## Scrape note

<optional prose about what was/wasn't available>
```

This project's job is to produce that data automatically: scrape the
easy/static sites first, store results in SQLite (queryable, dedupeable,
tracks which listings are still live), and export markdown files in the
format above so `resume-matcher` can consume them with zero changes on its
side — just point `--jobs` at this project's output directory.

## Goals

- **Extendable**: adding a new site should mean writing one new adapter
  module and registering it — never touching shared pipeline/storage code.
- **Resilient to per-site heterogeneity**: static HTML, JS-rendered, and
  bot-protected sites all need different fetch strategies; the architecture
  must accommodate all three without forcing every adapter through the
  heaviest one.
- **Idempotent**: re-running a scrape should not create duplicate rows,
  should only rewrite a markdown file when its content actually changed, and
  should be able to tell "still live" apart from "no longer listed."
- **Testable without the network**: parser logic must be verifiable against
  saved HTML fixtures, not live sites (which change and go down).
- **Compatible, not coupled**: output must slot into `resume-matcher` via its
  existing `--jobs` glob flag. No shared code between the two repos.

## Non-goals (this phase)

- Browser-rendered sites (Tender-Land-Link, HeadFirst, Harvey Nash,
  overheidsopdrachten.nl, etc.) — deferred to a later epic once the static
  pipeline is proven.
- `sevenstars.nl` and `circle8.nl` — `robots.txt` disallows automated access;
  not implemented, period.
- Login-gated sources (mijn.freelance.nl full listings, Striive, esd.next) —
  only public, logged-out pages are in scope.
- Cross-repo code sharing with `resume-matcher` — integration is file-glob
  only.

## Architecture

### Fetch strategy per site

[Scrapling](https://github.com/D4Vinci/Scrapling) provides three fetcher
tiers that map directly onto the access notes already in `scrape-targets.md`:

| Strategy | Scrapling class | When |
|---|---|---|
| `STATIC` | `Fetcher` (plain HTTP + TLS impersonation) | Public static HTML — this phase's only sites |
| `STEALTH` | `StealthyFetcher` (anti-bot browser) | Sites with bot/Cloudflare protection — later epic |
| `DYNAMIC` | `DynamicFetcher` (full Playwright/Chromium) | Client-rendered listings (JS builds the DOM) — later epic |

Scrapling also has built-in `robots_txt_obey`, rate limiting (`AutoThrottle`),
retry logic, and CSS/XPath/adaptive selectors — this project uses those
rather than re-implementing them, except for a small standalone
`urllib.robotparser`-based pre-check (`core/robots.py`) so the pipeline can
skip a whole site cleanly (with a log line) before attempting any fetch,
independent of which Scrapling fetcher tier that site ends up using.

### Package layout

```
scraper/
  pyproject.toml
  job_scraper/
    cli.py
    pipeline.py
    core/
      models.py          # JobPosting, ListingStub
      db.py              # sqlite3 schema + JobRepository
      markdown_export.py # JobPosting -> resume-matcher-compatible .md
      filters.py         # cross-site dedup
      robots.py          # per-domain robots.txt pre-check
    sites/
      base.py            # SiteAdapter ABC + FetchStrategy enum
      registry.py         # SITE_REGISTRY: dict[str, type[SiteAdapter]]
      pro_act.py
      hero.py
      flexvalue.py
      freelance_nl.py
  tests/
    fixtures/<site>/*.html
    test_<site>.py
    test_markdown_export.py
    test_db.py
    test_filters.py
  jobs/          # generated, gitignored
  scraper.db     # generated, gitignored
```

### Data model (`core/models.py`)

```python
@dataclass
class ListingStub:
    """What's visible from a site's listing page, before opening the detail page."""
    listing_id: str
    detail_url: str
    title: str

@dataclass
class JobPosting:
    site_id: str
    listing_id: str
    source_url: str
    title: str
    client: str | None = None
    category: str | None = None
    level: str | None = None
    status: str | None = None
    location: str | None = None
    workplace: str | None = None  # Fully Remote / Hybrid / On-site
    city: str | None = None
    country: str | None = None    # ISO-2
    timezone: str | None = None   # e.g. "UTC+1", "UTC-2..UTC+4"
    hours: str | None = None
    rate: str | None = None
    duration: str | None = None
    posted_date: str | None = None
    experience: str | None = None
    skills: list[str] = field(default_factory=list)
    description: str = ""
    scrape_note: str | None = None
    extra_fields: dict[str, str] = field(default_factory=dict)
```

`extra_fields` is the extensibility escape hatch: a site with a quirky field
that doesn't deserve a first-class column yet (e.g. Pro-Act's "Views"/
"Responses" counters) still gets captured and rendered — nothing is silently
dropped just because a field isn't in the common schema.

### Storage (`core/db.py`)

Plain `sqlite3`, no ORM — matches `resume-matcher`'s existing `EmbeddingCache`
style in `job_matcher.py`.

```sql
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    site_id TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL,
    client TEXT, category TEXT, level TEXT, status TEXT,
    location TEXT, hours TEXT, rate TEXT, duration TEXT,
    posted_date TEXT, experience TEXT, skills TEXT,
    description TEXT, scrape_note TEXT,
    extra_fields TEXT,            -- JSON blob
    city TEXT, country TEXT, timezone TEXT,  -- derived, not in content_hash
    workplace TEXT,
    content_hash TEXT NOT NULL,   -- sha256 of the fields that affect the .md output
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    is_stale INTEGER NOT NULL DEFAULT 0,
    duplicate_of INTEGER REFERENCES jobs(id),
    UNIQUE(site_id, listing_id)
);
```

`JobRepository.upsert(posting) -> bool` returns whether the content actually
changed (new row or `content_hash` differs) — the pipeline only re-writes the
markdown file when this is true, so re-runs are cheap and don't touch git
history / mtimes for unchanged postings.

`JobRepository.mark_stale_not_seen_since(site_id, run_started_at)` flips
`is_stale=1` for any row of that site not touched in the current run — a
listing that's disappeared from the site rather than one that errored out
mid-scrape.

### Dedup (`core/filters.py`)

Per `scrape-targets.md`'s own cross-site finding ("the same requests are
posted on several bureaus... a scraper needs dedupe on title plus client plus
location"): normalize `(title, client, location)` and check against existing
rows before insert. On a match, set `duplicate_of` to the original row's id
rather than dropping the new one — provenance (which bureaus carry this
request) stays queryable, but only the canonical row gets exported to
markdown.

### No content filtering

The scraper stores every posting, whatever its field or contract type.
Requirements are applied by whatever reads the postings.

### Site adapter contract (`sites/base.py`)

```python
class FetchStrategy(Enum):
    STATIC = "static"
    STEALTH = "stealth"
    DYNAMIC = "dynamic"

class SiteAdapter(ABC):
    site_id: ClassVar[str]
    base_url: ClassVar[str]
    fetch_strategy: ClassVar[FetchStrategy] = FetchStrategy.STATIC
    disabled_reason: ClassVar[str | None] = None

    @abstractmethod
    def list_postings(self) -> Iterator[ListingStub]:
        """Crawl the site's listing page(s), yield one stub per posting."""

    @abstractmethod
    def parse_detail(self, stub: ListingStub, page) -> JobPosting:
        """Given the fetched detail page for a stub, build a JobPosting."""
```

`page` is whatever Scrapling's fetch call for that adapter's `fetch_strategy`
returns (a parseable response object with `.css()`/`.xpath()` etc.) — the
pipeline is responsible for calling the right Scrapling fetcher based on
`fetch_strategy` and handing the adapter only the parsed page, so adapters
never deal with fetch mechanics directly, only HTML → `JobPosting` mapping.

**Disabled sites** (2026-12): an adapter with `disabled_reason` is never
requested: `--site all` leaves it out (`registry.enabled_sites()`), and naming it
for a scrape, status check or screenshot run does nothing. Its stored postings
stay as they are, so they are no longer checked for expiry. `rebuild` and
screenshot pruning only touch stored files and still include it. Disabled now:
`ictergezocht`, which answers HTTP 403.

`sites/registry.py` is a plain explicit dict — no auto-discovery magic:

```python
from . import pro_act, hero, flexvalue, freelance_nl

SITE_REGISTRY: dict[str, type[SiteAdapter]] = {
    pro_act.ProActAdapter.site_id: pro_act.ProActAdapter,
    hero.HeroAdapter.site_id: hero.HeroAdapter,
    flexvalue.FlexValueAdapter.site_id: flexvalue.FlexValueAdapter,
    freelance_nl.FreelanceNlAdapter.site_id: freelance_nl.FreelanceNlAdapter,
}
```

### This phase's three adapters (all `FetchStrategy.STATIC`)

Per `scrape-targets.md` section 1, confirmed by live reconnaissance
(fixtures saved under `tests/fixtures/<site_id>/`):

- **Pro-Act** (`pro-act.nl/vacatures`) — 14 assignments, title + hours/week
  on the listing page; detail pages at `/vacatures/<slug>-<id>/`.
- **Hero** (`hero.eu/interim-opdrachten`) — 36 assignments; listing page has
  date/category/location/hours/work-mode; detail at
  `/interim-opdrachten/<slug>-<8hex>`.
- **FlexValue** (`aanvragen.flexvalue.nl/careers/6605`, a CATS ATS portal) —
  15 assignments with deadlines; detail at `/careers/6605/jobs/<id>-<slug>`.

**freelance.nl is excluded from this phase**, contrary to the original plan.
Reconnaissance found two independent blockers: (1) its `robots.txt`
explicitly disallows `/` for `User-agent: *`, whitelisting only specific
named bots (Googlebot, Bingbot, GPTBot, ClaudeBot, etc.) — not a generic
scraper's identity, so this project's own `robots_allowed()` check correctly
excludes it, same as `sevenstars.nl`/`circle8.nl`; (2) its listing/category
pages (`/opdrachten`, `/opdrachten/testen`) are a client-rendered Gatsby SPA
with zero job links in the raw HTML — not static, contrary to
`scrape-targets.md`'s assumption. Two useful findings preserved for a future,
explicitly-permissioned epic: its detail pages ARE static/clean and, in the
two samples checked, were NOT actually login-gated (full description text
was public) — and postings can be discovered without a browser via its
sitemap (`sitemaps/sitemap-projects.xml.gz`, served as plain XML, ~5205
entries). Not pursued further now; revisit only if explicit permission from
the site is obtained.

### Markdown export (`core/markdown_export.py`)

Filename: `{site_id}-{listing_id}-{slug(title)}.md` — matches the existing
examples exactly (`freelance-nl-1183973-test-automation-engineer.md`,
`freelapp-508877-tester-rvo.md`). Renders: `# {title}`, then one `- {Field}:
{value}` bullet per populated `JobPosting` field (skip `None`/empty, render
`extra_fields` the same way), then `## Description` with the prose, then
`## Scrape note` if `scrape_note` is set.

### Pipeline (`pipeline.py`)

```
for site in selected_sites:
    if not robots_allowed(site.base_url):
        log_skip(site); continue
    run_started_at = now()
    for stub in site.list_postings():
        page = fetch(site.fetch_strategy, stub.detail_url)
        posting = site.parse_detail(stub, page)
        posting = apply_dedup(posting, repo)
        changed = repo.upsert(posting, seen_at=run_started_at)
        if changed and posting.duplicate_of is None:
            markdown_export.write(posting, jobs_dir)
    repo.mark_stale_not_seen_since(site.site_id, run_started_at)
```

**Known listings** (2026-12): the detail page is fetched only for new listings
and for stale ones that reappear. Other known listings only get `last_seen_at`
updated. The `known` counter reports how many; `scrape --refresh` fetches
everything. So edits to a posting are not noticed. `scrape` first prints `sites: [...]`, which `job-hunter` uses
to show the progress of a fetch.

**Expired postings** (2026-12): after a site's listing, `run_site` fetches the
`source_url` of each open row whose `checked_at` (else `first_seen_at`) is 24
hours old, with `check_posting`, which answers gone, live or unknown. Gone rows
get `expired_at`/`expired_reason` and an `- Expired:` markdown line.
`expired_selectors` on an adapter names the element of a notice served with 200;
matching elements rather than words keeps a description that says "expired"
open. Working Nomads also needs this while resolving a new listing's human URL.
If at least 10 and more than half of a site's pages are missing or redirect,
none of those is believed. `recheck_expiry = False` (HeadFirst) marks a
`source_url` that is not the posting's own page.

**Rate limits** (2026-12): every page request goes through `core/throttle.py`
(screenshot navigations are paced and watched). A 429
raises `RateLimited`, a `BaseException` so no adapter swallows it, and ends that
site's run before anything is marked stale. Pause and pace live in
`site_limits`. `check` runs only the recheck, under the same limits.

### CLI (`cli.py`)

```
python -m job_scraper scrape --site <site-id>|all [--dry-run]
python -m job_scraper list-sites
python -m job_scraper export --site <site-id>|all   # re-render markdown from DB without re-scraping
```

### Testing strategy

All adapter/parser tests run against saved HTML fixtures
(`tests/fixtures/<site>/*.html`) — never live network. This makes acceptance
criteria mechanical and checkable without flakiness: "given this fixture,
`parse_detail` returns a `JobPosting` with `title == "..."`, `client ==
"..."`, etc." `core/db.py`, `core/markdown_export.py`, and `core/filters.py`
each get direct unit tests independent of any adapter.

### Dependencies

`scrapling[fetchers]` (this phase only needs the plain `Fetcher`; `scrapling
install` for browser binaries is deferred to the later browser-based epic),
stdlib `sqlite3` / `urllib.robotparser` / `hashlib`, `pytest`. Managed via
`uv` + `pyproject.toml`.

## Integration with resume-matcher

No code coupling. `resume-matcher/job_matcher.py` already accepts arbitrary
glob patterns for `--jobs`; pointing it at this project's output is a
one-flag change:

```bash
cd ../resume-matcher
python job_matcher.py --resumes "resumes/*.md" --jobs "../scraper/jobs/*.md" --mode embed
```

## Future epics (not this phase)

- **Epic 2 — browser-based sites**: Tender-Link, HeadFirst, Harvey Nash,
  overheidsopdrachten.nl, etc., using `FetchStrategy.STEALTH`/`DYNAMIC`
  adapters. Same `SiteAdapter` contract, no changes to core pipeline/storage.
- **Epic 3 — scheduling**: recurring scrape runs (cron/schedule skill),
  reusing the idempotent upsert + staleness tracking already built in.

## Remote database (optional)

`jobstore/` is shared by the scraper, matcher and web app. It is used only when
`JOBHUNTER_DATABASE_URL` is set (or `--database-url` given).

- Backends: Postgres (`psycopg`), libSQL over its HTTP pipeline protocol
  (standard library; oversized reads are paged), and `sqlite:///` for tests.
- `files(kind, name, content, mtime_ns, stale_since)` holds what are files
  locally: `jobs`, `screenshots`, `raw` (gzipped), `resumes`.
- `jobstore.path()` returns a `pathlib.Path` or, for `db://<kind>/<name>`, an
  object with the same methods. Use it wherever a listing path is opened.
- `jobs`, `resumes`, `matches` and `embedding_sections` are ordinary tables.
- Importers read local data only, and record per host what they uploaded.
