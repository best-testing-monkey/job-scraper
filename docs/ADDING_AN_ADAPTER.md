# Adding a site adapter

The default instructions for adding a site. A per-site ticket only adds what is
specific to that site (URLs, selectors, fixtures, expected values).
General rules (`uv`, code style, commits) are in
`docs/tickets/APPENDIX-A-standards.md`; where the two differ, this file wins.

## 1. Check the site first

Do this before writing code, and record the result in the ticket.

| Check | Accept | Reject or park |
|---|---|---|
| `robots.txt` | Listing path **and** detail paths allowed for `*` | Disallowed, unless the site gave written permission |
| Terms of use and disclaimer | No ban on automated access, or on copying, storing or linking | Any of these is banned |
| Access | Listings visible logged out | Login, paywall or invite needed for the listings |
| Bot protection | None, or the page loads in the stealth browser | A CAPTCHA or challenge that needs solving by hand |
| Content | Real postings with their own URL | Profile marketplace, procurement register, app-only links |
| Relevance | Job or assignment postings, of any field or contract type | No postings |
| Completeness | Note whether the listing has all open postings or only the latest few | |
| Overlap | Adds postings the existing sites lack | Only reposts another source |

- Read `robots.txt` yourself: Python's `robotparser`, which the pipeline uses,
  ignores `*` wildcards in paths.
- The pipeline's own `robots.txt` check only tests `base_url`, and allows the
  site when `robots.txt` cannot be fetched. It does not replace this check.
- Never use `--ignore-robots` to make a new adapter work.
- A partly gated site is fine if the public part is useful. Leave gated fields
  `None` or empty and explain in `scrape_note`.

The outcome is **build**, **park** (say what would change it) or **reject**
(say why). Rejections go in `scrape-targets.md`.

## 2. Choose the source

Take the first that exists:

1. Public API or feed (JSON, RSS)
2. Sitemap
3. Data embedded in the page (JSON-LD, a script tag)
4. Static HTML
5. Stealth browser (`FetchStrategy.STEALTH`)

`FetchStrategy.DYNAMIC` is not implemented.

## 3. Write the adapter

Create `job_scraper/sites/<site_id>.py` with one `SiteAdapter` subclass.
Examples: `pro_act.py` (static HTML), `sevenstars.py` (stealth, pagination),
`working_nomads.py` (JSON feed).

### Fetching

- Fetch only through `fetch_page`, so rate limiting applies. If you need POST,
  wrap the call in `throttle.request`.
- Do not catch `BaseException`: `RateLimited` must reach the pipeline.
- Do not add retries or sleeps.

### `list_postings()`

- Yields a `ListingStub(listing_id, detail_url, title)` per posting.
- `listing_id` is the site's own ID: the same on every run and safe in a
  filename.
- `detail_url` is absolute.
- Follow all pages and stop on an empty page or a missing next link. If
  pagination cannot work, say so in `scrape_note` and the README.
- Yield newest first. Ask for that order in the request (a sort parameter) or
  through the page's sort option when the site has one. A run fetches at most
  300 new postings per site (`MAX_NEW_PER_RUN`), so the order decides which
  ones arrive first. If the site cannot sort, say so in the README.
- Take every posting: all fields and contract types. Do not add a testing or
  contract filter to the listing URL.

### `parse_detail(stub, page)`

- `page` is bytes.
- Fill every `JobPosting` field the site really offers. Use `None` when it does
  not; never guess. Site-specific fields go in `extra_fields`.
- `source_url` is the page a person reads: not an API, apply or redirect URL.
- `description` is Markdown via `html_to_markdown`, without forms, menus or
  related postings. Leave out the recruiter's sign-off and contact details.
- Values must be stable between runs. A "3 days ago" text changes the content
  hash every time.

### Workplace

Set `workplace` with `classify_workplace()`.

- It reads English and the common Dutch terms. "Thuiswerken" alone is hybrid.
  Translate German terms first.
- Use a structured signal (location, badge, JSON-LD). Avoid searching the whole
  description: "not a remote position" would count as remote.
- No signal means `None`. Only a remote-only site may default to
  `"Fully Remote"`.
- Check real pages for every place the site states it, not just the first.

### City, country, timezone

Put the place in `location`; the pipeline derives `city`, `country` and
`timezone` from it (`core/location.py`, `jobstore/places.py`). Set `country` in
the adapter only when the site states it apart from the location text, and
`timezone` only when it states one apart from it.

### Class settings

| Setting | Set it when |
|---|---|
| `raw_format = "json"` | The detail page is JSON |
| `listing_paths` | A removed posting redirects to a listing page |
| `gone_markers` | A removed posting answers 200 with a "not found" title |
| `expired_selectors` | An expired posting shows a notice element |
| `expiry_of()` | The adapter itself fetches the page that shows the notice |
| `partial_listing = True` | The listing shows only the latest postings |
| `recheck_expiry = False` | `source_url` is not the posting's own page, or a complete listing is too large to recheck daily |
| `screenshot_selector` | Exactly one element around the description, or `None` with a reason. Always `None` on very large boards (more than 1,000 open postings) |
| `screenshot_hide_selectors` | Cookie banners, forms or share bars cover it |
| `screenshot_pre_actions` | A button must be clicked to show the text |
| `screenshot_skip_selectors` | Some pages are gates or teasers |

Try a removed or expired posting to find the values for the first four.

### Rebuild

`rebuild` re-parses saved raw pages. If `parse_detail` needs data that only
`list_postings` had (a cache, as with feeds), add the site to
`NOT_REBUILDABLE` in `job_scraper/core/rebuild.py`.

## 4. Register

- Import it and add it to `SITE_REGISTRY` in `job_scraper/sites/registry.py`.
- README: add it under "Currently supported sites", with its limits.
- A site that starts refusing scrapers is not removed: set `disabled_reason` on
  its adapter, with a comment saying why. Do not work around the block.

## 5. Test

Tests never touch the network (`--disable-socket` is on).

Save real pages in `tests/fixtures/<site_id>/`: `listing.*` and at least one
`detail_<listing_id>.*`. Remove personal contact details and session tokens.

`tests/test_<site_id>.py` covers:

- class attributes
- `list_postings()`, including where pagination stops
- `parse_detail()`, with exact expected values
- `workplace`, including a page with no signal if there is one
- `source_url` and `detail_url` are human-readable pages
- the screenshot selector matches exactly one element
- the removed or expired settings, if set

In `tests/test_integration.py`, add a `FixtureAware<Site>Adapter`, and add the
site to the fake registry, `fixture_fetch_page`, `ALL_SITE_IDS` and
`_ALL_SITE_MODULES`.

```bash
uv run pytest jobstore/tests tests -q
```

## 6. Check it live

Passing fixture tests is not enough. Use throwaway paths:

```bash
d=$(mktemp -d)
uv run python -m job_scraper scrape --site <site_id> \
  --db $d/scraper.db --jobs-dir $d/jobs --raw-dir $d/raw --screenshots-dir $d/shots
```

Make sure `JOBHUNTER_DATABASE_URL` is not set, then check:

- [ ] No errors; `seen` matches what the site shows
- [ ] `deferred` and `duplicates` are explainable
- [ ] The first postings are the newest ones on the site
- [ ] Three postings match their web pages, field by field
- [ ] Their screenshots show the description and nothing over it
- [ ] A second run reports them as `known` and writes only new or `deferred` ones
- [ ] `check --site <site_id>` (same `--db` and `--jobs-dir`) expires no open posting

## Done

- [ ] Site check recorded
- [ ] Adapter, registry, README, tests and fixtures in place
- [ ] Full test suite passes
- [ ] Live check done, with counts in the report
- [ ] One commit, only the files for this site

When several adapters are built in parallel, each agent writes only its adapter,
test and fixtures. Registry, README, integration test and `rebuild.py` are wired
in one step afterwards.
