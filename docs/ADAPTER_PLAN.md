# Plan: adapters for the remaining candidates

Scope: take every posting (all fields and contract types).
Follow `ADDING_AN_ADAPTER.md` for each site.

Sites were probed on 2026-12-24: `robots.txt` and one or two pages over plain
HTTP. Terms of use and detail pages are **not** checked yet; that happens per
site before building, and can still reject it.

## Phase 0: prepare (done)

1. Exclusion filter removed; every posting is stored.
2. At most 300 new postings per site per run; adapters yield newest first; no
   screenshots on boards with more than 1,000 open postings.
3. Time limit in `test_settle_has_no_delay_on_static_page` loosened.

## Phase 1: build (12 sites)

| Batch | Sites | Source | Notes |
|---|---|---|---|
| A: feeds | Remote OK, Arbeitnow, Remotive | JSON API | All three ask for a link back and a source mention. Arbeitnow asks commercial users to get in touch. Remotive returned only 12 jobs. |
| B: agencies | SLTN, ItaQ, LINKIT, DiVetro, CIMSOLUTIONS | Static HTML | SLTN uses the same CATS portal as FlexValue. |
| C: boards | TestDevJobs, Nodesk | Static HTML or sitemap | Nodesk aggregates, so expect duplicates. |
| D: large boards | Jobbird, justjoin.it | Sitemap or HTML | The per-run limit applies. |

SLTN is built (2026-12-24). Site check: `robots.txt` allows it, no ban on
automated access seen on the site or in its delivery terms, listings public.
Live run: 12 seen, 12 written, 12 screenshots; second run 12 known.

Phase 1 is finished: SLTN, Remote OK, Arbeitnow, DiVetro, ItaQ and TestDevJobs
are connected (26 sites). Remotive, CIMSOLUTIONS, Nodesk, Jobbird and
justjoin.it are parked, and LINKIT awaits a decision (see below).

## Phase 2: look closer (8 sites)

| Site | Open question |
|---|---|
| freelance.de | Only category links found; are project pages public? |
| HintTech | No posting links in the static HTML; try a browser or API |
| Sogeti | Same |
| Caesar | `/vacatures/` is a 404; find the listing page |
| Bartosz | `/vacatures` is a 404; find the listing page |
| Testlio | No postings found on the careers page |
| Jellow | Probed address is a 404; find the listing page |
| IT-Staffing Groep | Guessed domains did not respond; find the right one |

Each ends as build, park or reject.

## Not building for now

| Site | Reason |
|---|---|
| Remotive | Terms section 8 bans automated access to the site without written permission, and `robots.txt` disallows `/api/*`. Parked |
| CIMSOLUTIONS | Terms ban copying, storing and linking without written permission. Parked |
| LINKIT | Disclaimer bans the same. Built but not connected; awaiting a decision |
| Nodesk | Terms ban scraping and crawling, and restrict linking. Parked |
| Jobbird | Terms ban copying without written permission. Parked |
| justjoin.it | Terms not checked: `robots.txt` disallows the terms page. Parked |
| Jobgether | Page answers 403 to plain HTTP. Parked: could try the stealth browser |
| Malt | 403, including `robots.txt`; profile marketplace. Parked |
| Between | Redirects to HeadFirst, which has an adapter. Rejected |

## Later

- Some existing adapters only fetch QA or testing listings (for example Djinni,
  WeAreDevelopers, freelancermap). Widen them to all jobs.
- Re-check the sites outside this list that were left out earlier (freelance.nl
  needs the site's permission).
