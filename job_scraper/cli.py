import argparse
import json
import sys
from datetime import datetime

import jobstore
from jobstore.files import prefetch

from job_scraper.core.db import JobRepository
from job_scraper.core.import_local import import_local
from job_scraper.core.rebuild import rebuild_site, NOT_REBUILDABLE
from job_scraper.core.screenshot_backfill import backfill_screenshots
from job_scraper.core.screenshot_prune import prune_small_screenshots
from job_scraper.core.screenshots import browser_available
from job_scraper.core.stale_sync import sync_stale_markers
from job_scraper.pipeline import check, run
from job_scraper.sites.registry import SITE_REGISTRY


def main() -> None:
    parser = argparse.ArgumentParser(description="Job scraper CLI")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    scrape_parser = subparsers.add_parser("scrape", help="Scrape jobs from sites")
    scrape_parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Site ID to scrape (repeatable, or use 'all')",
    )
    scrape_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Fetch the detail page of every listing, also those already stored "
        "(by default only new and reappeared ones)",
    )
    scrape_parser.add_argument(
        "--db",
        default=None,
        help="Path to database (default: scraper.db)",
    )
    scrape_parser.add_argument(
        "--jobs-dir",
        default=None,
        help="Path to jobs directory (default: jobs/)",
    )
    scrape_parser.add_argument(
        "--raw-dir",
        default=None,
        help="Path to raw fetched-page directory, one subfolder per site "
        "(default: raw/); pass --no-raw to skip raw storage entirely",
    )
    scrape_parser.add_argument(
        "--no-raw",
        action="store_true",
        help="Skip saving raw fetched pages (raw storage is on by default)",
    )
    scrape_parser.add_argument(
        "--ignore-robots",
        action="store_true",
        help="Bypass the robots.txt check (only use for sites you have "
        "explicit permission to scrape)",
    )
    scrape_parser.add_argument(
        "--screenshots-dir",
        default=None,
        help="Path to screenshots directory (default: screenshots/); pass "
        "--no-screenshots to skip screenshot capture entirely",
    )
    scrape_parser.add_argument(
        "--no-screenshots",
        action="store_true",
        help="Skip taking screenshots (screenshot capture is on by default)",
    )

    check_parser = subparsers.add_parser(
        "check", help="Check whether stored postings are still open; nothing new is scraped"
    )
    check_parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Site ID to check (repeatable, or use 'all'; default all)",
    )
    check_parser.add_argument("--db", default=None, help="Path to database (default: scraper.db)")
    check_parser.add_argument(
        "--jobs-dir", default=None, help="Path to jobs directory (default: jobs/)"
    )
    check_parser.add_argument(
        "--ignore-robots", action="store_true", help="Bypass the robots.txt check"
    )

    rebuild_parser = subparsers.add_parser("rebuild", help="Rebuild jobs from raw pages")
    rebuild_parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Site ID to rebuild (repeatable, or use 'all')",
    )
    rebuild_parser.add_argument(
        "--db",
        default=None,
        help="Path to database (default: scraper.db)",
    )
    rebuild_parser.add_argument(
        "--jobs-dir",
        default=None,
        help="Path to jobs directory (default: jobs/)",
    )
    rebuild_parser.add_argument(
        "--raw-dir",
        default=None,
        help="Path to raw fetched-page directory, one subfolder per site "
        "(default: raw/)",
    )

    screenshots_parser = subparsers.add_parser("screenshots", help="Backfill screenshots for existing jobs")
    screenshots_parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Site ID to capture screenshots for (repeatable, or use 'all')",
    )
    screenshots_parser.add_argument(
        "--missing-only",
        action="store_true",
        help="Skip jobs that already have a screenshot",
    )
    screenshots_parser.add_argument(
        "--jobs-dir",
        default=None,
        help="Path to jobs directory (default: jobs/)",
    )
    screenshots_parser.add_argument(
        "--screenshots-dir",
        default=None,
        help="Path to screenshots directory (default: screenshots/)",
    )
    screenshots_parser.add_argument(
        "--db",
        default=None,
        help="Path to SQLite database used to find stale postings (default: scraper.db)",
    )
    screenshots_parser.add_argument(
        "--include-stale",
        action="store_true",
        help="also try postings the scraper marked stale",
    )
    screenshots_parser.add_argument(
        "--prune-small",
        action="store_true",
        help="Remove PNGs shorter than --min-height",
    )
    screenshots_parser.add_argument(
        "--min-height",
        type=int,
        default=100,
        help="Minimum PNG height in pixels (default: 100)",
    )
    screenshots_parser.add_argument(
        "--move-to",
        default=None,
        help="folder PNGs are moved into (required unless --dry-run); files are never deleted",
    )
    screenshots_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count small PNGs without moving or editing markdown",
    )

    stale_sync_parser = subparsers.add_parser(
        "stale-sync", help="Backfill/repair Stale since bullets in markdown from the database"
    )
    stale_sync_parser.add_argument(
        "--db",
        default=None,
        help="Path to database (default: scraper.db)",
    )
    stale_sync_parser.add_argument(
        "--jobs-dir",
        default=None,
        help="Path to jobs directory (default: jobs/)",
    )

    import_parser = subparsers.add_parser(
        "import-local", help="Upload this machine's scraper data to the remote database"
    )
    import_parser.add_argument(
        "--from", dest="source", default=".",
        help="Folder holding scraper.db, jobs/, screenshots/ and raw/ (default: .)",
    )

    for sub in (scrape_parser, check_parser, rebuild_parser, screenshots_parser,
                stale_sync_parser, import_parser):
        sub.add_argument(
            "--database-url",
            default=None,
            help="Store everything in a remote database (postgresql://, libsql://); "
            f"default: ${jobstore.ENV_URL}",
        )

    subparsers.add_parser("list-sites", help="List all available sites")

    args = parser.parse_args()
    if args.command in ("scrape", "check", "rebuild", "screenshots", "stale-sync", "import-local"):
        resolve_storage(args)

    if args.command == "scrape":
        handle_scrape(args)
    elif args.command == "check":
        handle_check(args)
    elif args.command == "rebuild":
        handle_rebuild(args)
    elif args.command == "screenshots":
        handle_screenshots(args)
    elif args.command == "stale-sync":
        handle_stale_sync(args)
    elif args.command == "import-local":
        handle_import_local(args)
    elif args.command == "list-sites":
        handle_list_sites()
    else:
        parser.print_help()
        sys.exit(1)


_LOCAL_DEFAULTS = {
    "db": ("--db", "scraper.db"),
    "jobs_dir": ("--jobs-dir", "jobs/"),
    "raw_dir": ("--raw-dir", "raw/"),
    "screenshots_dir": ("--screenshots-dir", "screenshots/"),
}


def resolve_storage(args: argparse.Namespace) -> None:
    """Fill in where to store things: local paths, or the remote database."""
    if args.database_url:
        jobstore.configure(args.database_url)
    url = jobstore.database_url()
    if url is None:
        if args.command == "import-local":
            print(f"Error: set --database-url or {jobstore.ENV_URL}", file=sys.stderr)
            sys.exit(1)
        for name, (_, default) in _LOCAL_DEFAULTS.items():
            if getattr(args, name, "") is None:
                setattr(args, name, default)
        return

    explicit = [flag for name, (flag, _) in _LOCAL_DEFAULTS.items() if getattr(args, name, None)]
    if explicit:
        print(
            f"Error: {', '.join(explicit)} cannot be used with a remote database",
            file=sys.stderr,
        )
        sys.exit(1)
    remote = {"db": url, "jobs_dir": "db://jobs", "raw_dir": "db://raw",
              "screenshots_dir": "db://screenshots"}
    for name, value in remote.items():
        if hasattr(args, name):
            setattr(args, name, value)
    if args.command != "import-local":
        import_local(url)  # first run only; a no-op afterwards


def handle_import_local(args: argparse.Namespace) -> None:
    import_local(jobstore.database_url(), args.source)
    print("import complete")


def handle_scrape(args: argparse.Namespace) -> None:
    if not args.sites:
        print("Error: --site is required (use --site all for all sites)", file=sys.stderr)
        sys.exit(1)

    site_ids: list[str] = []
    if args.sites == ["all"]:
        site_ids = sorted(SITE_REGISTRY.keys())
    else:
        site_ids = args.sites

    repo = JobRepository(args.db)
    raw_dir = None if args.no_raw else args.raw_dir
    screenshots_dir = None if args.no_screenshots else args.screenshots_dir
    printed: set[str] = set()

    def on_site_done(site_id: str, counters: dict) -> None:
        printed.add(site_id)
        print(f"{site_id}: {json.dumps(counters)}", flush=True)

    print(f"sites: {json.dumps(site_ids)}", flush=True)

    results = run(
        site_ids,
        repo,
        args.jobs_dir,
        ignore_robots=args.ignore_robots,
        raw_dir=raw_dir,
        screenshots_dir=screenshots_dir,
        on_site_done=on_site_done,
        refresh=args.refresh,
    )

    for site_id, counters in results.items():
        if site_id not in printed:
            print(f"{site_id}: {json.dumps(counters)}", flush=True)

    if any("error" in counters for counters in results.values()):
        sys.exit(1)


def handle_check(args: argparse.Namespace) -> None:
    site_ids = args.sites
    if not site_ids or site_ids == ["all"]:
        site_ids = sorted(SITE_REGISTRY.keys())

    def on_site_done(site_id: str, counters: dict) -> None:
        print(f"{site_id}: {json.dumps(counters)}", flush=True)

    print(f"sites: {json.dumps(site_ids)}", flush=True)
    results = check(
        site_ids,
        JobRepository(args.db),
        args.jobs_dir,
        ignore_robots=args.ignore_robots,
        on_site_done=on_site_done,
    )
    if any("error" in counters for counters in results.values()):
        sys.exit(1)


def handle_rebuild(args: argparse.Namespace) -> None:
    if not args.sites:
        print("Error: --site is required (use --site all for all sites)", file=sys.stderr)
        sys.exit(1)

    site_ids: list[str] = []
    if args.sites == ["all"]:
        site_ids = sorted(SITE_REGISTRY.keys())
    else:
        site_ids = args.sites

    repo = JobRepository(args.db)

    for site_id in site_ids:
        if site_id in NOT_REBUILDABLE:
            if args.sites == ["all"]:
                print(f"Skipping {site_id}: {NOT_REBUILDABLE[site_id]}", file=sys.stderr)
            else:
                print(f"Error: {site_id} cannot be rebuilt from raw: {NOT_REBUILDABLE[site_id]}", file=sys.stderr)
                sys.exit(1)
            continue

        counters = rebuild_site(site_id, repo, args.jobs_dir, args.raw_dir)
        print(f"{site_id}: {json.dumps(counters)}")


def handle_screenshots(args: argparse.Namespace) -> None:
    if args.prune_small:
        if jobstore.is_remote():
            if args.move_to:
                print("Error: --move-to cannot be used with a remote database", file=sys.stderr)
                sys.exit(1)
            args.move_to = "db://screenshots_pruned"

        if not args.dry_run and not args.move_to:
            print("Error: --move-to is required unless --dry-run", file=sys.stderr)
            sys.exit(1)

        sites_list = None
        if args.sites:
            if args.sites == ["all"]:
                sites_list = sorted(SITE_REGISTRY.keys())
            else:
                sites_list = args.sites

        counters = prune_small_screenshots(
            args.screenshots_dir,
            args.jobs_dir,
            min_height=args.min_height,
            sites=sites_list,
            move_to=args.move_to,
            dry_run=args.dry_run,
        )
        print(json.dumps(counters))
        return

    if not browser_available():
        print('No Playwright Chromium found; see README "Screenshots (browser requirements)"', file=sys.stderr)
        sys.exit(1)

    if not args.sites:
        print("Error: --site is required (use --site all for all sites)", file=sys.stderr)
        sys.exit(1)

    site_ids: list[str] = []
    if args.sites == ["all"]:
        site_ids = sorted(SITE_REGISTRY.keys())
    else:
        site_ids = args.sites

    for site_id in site_ids:
        try:
            counters = backfill_screenshots(
                site_id,
                args.jobs_dir,
                args.screenshots_dir,
                missing_only=args.missing_only,
                db_path=args.db,
                include_stale=args.include_stale,
            )
            print(f"{site_id}: {json.dumps(counters)}")
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)


def handle_stale_sync(args: argparse.Namespace) -> None:
    repo = JobRepository(args.db)
    if repo.remote:
        prefetch("jobs")
    today = datetime.now().date().isoformat()
    counters = sync_stale_markers(repo, args.jobs_dir, today)
    print(json.dumps(counters))


def handle_list_sites() -> None:
    for site_id in sorted(SITE_REGISTRY.keys()):
        print(site_id)


if __name__ == "__main__":
    main()
