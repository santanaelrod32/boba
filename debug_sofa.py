"""Show search results and save a screenshot using the monitor's Chromium profile."""
import argparse
import time
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

from monitor import load_config
from sports import (DEFAULT_VISIBLE_PROFILE, SOFA_PAGE_TIMEOUT_MS, SOFA_SEARCH_SECONDS, SofaBrowserError,
                    fill_sofa_search, launch_context, open_sofa_home, wait_for_sofa_results)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Stop the monitor first to release its browser profile.")
    parser.add_argument("query", help="For example: South Korea Kazakhstan")
    parser.add_argument("--profile", help="Dedicated profile directory (overrides chrome_profile_path in config.toml)")
    args = parser.parse_args()
    profile = args.profile if args.profile is not None else load_config(required=False).get("chrome_profile_path")
    screenshot = Path("debug_search.png")
    print(f'Query: "{args.query}" (visible Chromium)', flush=True)
    print(f"Profile: {DEFAULT_VISIBLE_PROFILE if profile is None else profile}", flush=True)
    with sync_playwright() as p:
        try:
            ctx = launch_context(p, headless=False, profile_path=profile)
        except (Error, SofaBrowserError) as exc:
            print(f"Could not launch Chromium: {exc}")
            return 1
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(SOFA_PAGE_TIMEOUT_MS)
            deadline = time.monotonic() + SOFA_SEARCH_SECONDS
            try:
                print("Opening SofaScore homepage once.")
                open_sofa_home(page, deadline)
                box, before = fill_sofa_search(page, args.query, deadline=deadline, show_browser=True, trace=print)
                print("Waiting for search dropdown (left open for the screenshot).")
                _, results = wait_for_sofa_results(page, box, before, deadline=deadline)
                print(f"Dropdown results: {len(results)}")
                for idx, (label, href, date_hints) in enumerate(results, 1):
                    print(f"[{idx}] {href}\n{label or '(unlabeled)'}")
                    if date_hints:
                        print(f"  Date metadata: {', '.join(date_hints)}")
                return 0
            except (Error, SofaBrowserError, TimeoutError) as exc:
                print(f"Search stopped: {(str(exc) or type(exc).__name__).splitlines()[0]}")
                print("Dropdown results: unavailable (search did not complete)")
                return 1
            finally:
                print(f'Page: "{page.title()}" — {page.url}')
                page.screenshot(path=screenshot, timeout=SOFA_PAGE_TIMEOUT_MS)
                print(f"Screenshot: {screenshot}")
        finally:
            ctx.close()


if __name__ == "__main__":
    raise SystemExit(main())
