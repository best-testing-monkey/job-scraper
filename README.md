# job-scraper

An extendable scraper for Dutch interim and ZZP job sites. Scrapes listings into SQLite for deduplication and queryability, then exports postings as Markdown files compatible with `resume-matcher` for scoring and analysis. Built around `SiteAdapter`, a simple interface that decouples site-specific parsing from the shared pipeline, storage, and export layers. Storage is local by default and can optionally be a [remote database](#remote-database-optional).

## Usage

List all registered sites:

```bash
uv run python -m job_scraper list-sites
```

Scrape all supported sites and export to markdown:

```bash
uv run python -m job_scraper scrape --site all
```

Scrape a single site:

```bash
uv run python -m job_scraper scrape --site pro_act
```

Rebuild markdown from raw pages:

```bash
uv run python -m job_scraper rebuild --site all
```

Note: `working_nomads`, `tender_link` and `stone_interim` cannot be rebuilt, nor can `remoteok` and `arbeitnow` (re-scrape instead, as they cache data during `list_postings`).

Backfill screenshots for existing jobs:

```bash
uv run python -m job_scraper screenshots --site all
uv run python -m job_scraper screenshots --site pro_act --missing-only
```

Screenshots are taken at scrape time by default; this command back-fills existing jobs (`--missing-only` skips ones that already have a PNG).

Repair or backfill stale markers from the database:

```bash
uv run python -m job_scraper stale-sync
```

**Known listings are not fetched again.** `scrape` fetches the detail page only
for new listings and for stale ones that reappear; others just get their
`last_seen_at` updated. The `known` counter reports how many. The price: edits to
a posting are not noticed. `scrape --refresh` fetches everything.

**New postings per run.** A run fetches at most 300 postings per site that are
not stored yet; the rest are counted as `deferred` and picked up by later runs.
Every posting is stored, whatever its contract type.

**Too many requests.** A site that answers 429 is left alone for 15 minutes,
or longer if it says so (`Retry-After`) or does it again within two days (up to a
day). From then on it gets at most 12 requests a minute, halved with every
further 429, down to 2. This is kept in the `site_limits` table, so later runs
obey it; delete the site's row to lift it.

**Status check only.** `uv run python -m job_scraper check [--site <id>]` does
the recheck below without looking for new listings.

**Expired postings.** A site can keep listing a posting that is over, so `scrape`
also fetches the page of every open stored posting of the site that it last
fetched 24 hours or more ago. A posting is marked expired (`- Expired: date
(reason)` in its markdown) when the page answers 404 or 410, redirects to a
listing page, or shows the site's expiry notice. A timeout, block, bot challenge
or server error changes nothing. The first run after a long pause checks every
stored posting, one by one, so it takes much longer. Expiry notices are known for
`working_nomads` (and the "job not found" heading of `sevenstars`); other sites
are only caught by a missing page or a redirect.

**Stale postings.** The markdown bullet `- Stale since: YYYY-MM-DD` is written by `scrape` when a posting disappears and removed when it returns. `stale-sync` repairs/backfills it from `scraper.db`; stale rows without a date are dated with the day the command runs. The app hides a stale posting 3 days after that date.

## Currently supported sites

- `sltn` — SLTN (sltn.catsone.nl/careers/6575, a CATS portal) — all postings
  are on one page, newest first; no client or rate
- `remoteok` — Remote OK (remoteok.com, via its JSON API); the feed holds only the
  newest 100, so postings are removed by the recheck, not by going stale; all count
  as remote; link back to Remote OK when showing them
- `arbeitnow` — Arbeitnow (arbeitnow.com, via its JSON API; link back required);
  no screenshots or daily recheck; rate limited, so a run with 300 new postings
  takes about 30 minutes
- `divetro` — DiVetro (divetro.nl, via its WordPress API); client assignments and
  DiVetro's own vacancies; no client or rate; own vacancies have no location,
  hours or workplace
- `itaq` — ItaQ (leveranciersportaal.itaq.nl, via its public JSON API); newest
  first; the client name is only visible after login
- `testdevjobs` — TestDevJobs (testdevjobs.com, testing jobs); no screenshots or
  daily recheck (removed postings go stale); workplace only when marked remote
- `pro_act` — Pro-Act IT (pro-act.nl/vacatures)
- `hero` — Hero Interim (hero.eu/interim-opdrachten)
- `flexvalue` — FlexValue (aanvragen.flexvalue.nl/careers); job URLs point at the public careers-portal ad page; the apply form lives under `/apply`
- `synprofs` — Synprofs (synprofs.nl, via its vacancy sitemap)
- `stone_interim` — Stone Interim (stone-interimvast.nl, via its sitemap and JSON API)
- `tender_link` — Tender-Link (tender-link.nl, via its JSON API)
- `harveynash` — Harvey Nash (harveynash.nl, via its sitemap)
- `headfirst` — HeadFirst (headfirst.nl) — see its own ticket for scope
  limits: only a partial set of postings, no full description
- `sevenstars` — Sevenstars (sevenstars.nl/opdrachten, paginated)
- `circle8` — Circle8 (circle8.nl/opdrachten)
- `iamexpat` — IamExpat (iamexpat.nl/career/jobs-netherlands, paginated)
- `djinni` — Djinni (djinni.co/jobs, QA keyword filter, paginated)
- `arc_dev` — Arc.dev (arc.dev/remote-jobs/qa-engineer) — no pagination
  exists in static HTML (confirmed: no next-page link/param anywhere); this
  filter typically has exactly one real posting
- `freelancer_com` — Freelancer.com (freelancer.com/jobs/software-testing,
  paginated)
- `guru` — Guru (guru.com/d/jobs) — STEALTH required: guru.com is currently
  blocked site-wide by Incapsula bot-protection for plain HTTP (verified:
  HTTP 403 on every path, including robots.txt)
- `planet_interim` — Planet Interim (planetinterim.nl/vind-interim-opdrachten)
  — client name and job description require Planet Interim
  membership/login; not scraped
- `ictergezocht` — ICTergezocht (ictergezocht.nl/ict-vacatures) —
  pagination is non-functional (all pages return page-1 content); page 1
  only. **Disabled:** the site refuses scrapers (HTTP 403), so it is not
  requested at all
- `wearedevelopers` — WeAreDevelopers (wearedevelopers.com/jobs, QA filter)
  — page 1 only; pagination is a Hotwire/Turbo "Load more" mechanism not
  yet supported
- `working_nomads` — Working Nomads (workingnomads.com, via its JSON API)
- `freelancermap` — freelancermap (freelancermap.de/projekte, Playwright
  keyword filter) — page 1 only; the `?pagenr=N` query param does not
  paginate on freelancermap (confirmed dead param, real pagination is
  click/XHR-only); ~22 results total for this search

Of these, `sevenstars`, `iamexpat`, `djinni`, `freelancer_com`, and `guru`
paginate their listing pages by following next-page links; every other
adapter either fetches exactly one listing URL or (for `working_nomads`)
gets the full list back from a single API call. A future site with genuine
multi-page listings would need pagination handling added to its own
adapter.

## Location, timezone and remote work

Besides the site's own `Location` text, each posting gets `City`, `Country`
(ISO code), `Timezone` (standard UTC offsets) and, where the site says so,
`Workplace` (`Fully Remote`, `Hybrid` or `On-site`). A field that cannot be told
is left out. A timezone named in the posting's location wins over the city's.
The lookup is offline (`jobstore/jobstore/places.py`), with data from
[GeoNames](https://www.geonames.org) (CC BY 4.0).

Postings already stored keep their old file; `scrape --refresh` rewrites them.

## Screenshots (browser requirements)

Playwright 1.63 expects Chromium revision 1243, whose executable is `/home/baz/.cache/ms-playwright/chromium-1243/chrome-linux64/chrome`, and that file exists.

Patchright 1.63 resolves the same executable, `/home/baz/.cache/ms-playwright/chromium-1243/chrome-linux64/chrome`, and that file exists.

Scrapling's `StealthyFetcher` launches patchright Chromium (not Camoufox) via `patchright.sync_api`, so it shares the `~/.cache/ms-playwright` install; the screenshot feature needs a second browser download: no.

If a browser is missing, run `uv run playwright install chromium` (warning: `~/.cache/*` physically lands on the crowded `/media/baz/MonkeyWorks` drive and the download is hundreds of MB).

Stealth-strategy sites are captured inside the scraper's own StealthyFetcher browser (same configuration as `fetch_page`), via its `page_action`. The scraper does not try to solve or bypass challenges beyond what its own fetch does: a challenge, CAPTCHA or login wall is reported as skipped/failed.

ictergezocht: disabled (see the site list), so no screenshots are taken. The scraper never bypasses bot walls.

## robots.txt

Every scrape checks `robots.txt` before touching a site, and skips it if
disallowed. Pass `--ignore-robots` to bypass this — only for sites you have
explicit permission to scrape; it does not by itself add support for a new
site (an adapter still has to exist for it).

## Integration with resume-matcher

Point the sibling `resume-matcher` project at the exported job files:

```bash
cd ../resume-matcher
python job_matcher.py --resumes "resumes/*.md" --jobs "../scraper/jobs/*.md" --mode embed
```

All exported markdown follows the format expected by `resume-matcher`, so no additional preprocessing is needed. With a [remote database](#remote-database-optional) the matcher reads the listings from it instead of from `jobs/`.

## Remote database (optional)

By default everything stays in local files. Set a database URL and the scraper,
`resume-matcher` and the `job-hunter` web app share one database instead:

```bash
export JOBHUNTER_DATABASE_URL=postgresql://user:password@host/dbname
# or SQLite over the network (libSQL / Turso):
export JOBHUNTER_DATABASE_URL=libsql://name-org.turso.io
export JOBHUNTER_DATABASE_TOKEN=...
uv run python -m job_scraper scrape --site all
```

`--database-url` does the same for one command, but shows the password in the
process list. `--db`, `--jobs-dir`, `--raw-dir`, `--screenshots-dir` and
`--move-to` are rejected while a database is configured.

In remote mode listings, screenshots and raw pages are written to the database
only. The first command uploads the local `scraper.db`, `jobs/`, `screenshots/`
and `raw/` of the current folder; local files are only read. To import another
folder: `uv run python -m job_scraper import-local --from <folder>`.

Raw pages are large (several hundred MB locally, about 280 MB in Postgres for
900 listings including everything else). Check your hosting plan.

The storage code is the `jobstore/` package in this repository. Its tests run on
SQLite, and also on real servers when `TEST_POSTGRES_URL` / `TEST_LIBSQL_URL`
are set. **Those databases are wiped.**

```bash
uv run pytest jobstore/tests tests
```
