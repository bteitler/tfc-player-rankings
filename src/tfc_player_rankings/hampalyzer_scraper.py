"""Print parsed Hampalyzer log links for games on the Inhouse server."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen


LOGS_API = "https://app.hampalyzer.com/api/logs/{}"
SITE_ROOT = "https://app.hampalyzer.com/"
PAGE_SIZE = 20


def fetch_page(page_number: int) -> list[dict[str, Any]]:
    """Fetch one page of log metadata from Hampalyzer's logs API."""
    url = LOGS_API.format(page_number)
    print(f"Fetching {url}", file=sys.stderr, flush=True)
    request = Request(
        url,
        headers={"User-Agent": "tfc-player-rankings log link scraper"},
    )
    with urlopen(request, timeout=30) as response:
        payload = json.load(response)

    if not isinstance(payload, list):
        raise ValueError(f"Unexpected response for page {page_number}: expected a JSON list")
    return payload


def inhouse_parsed_log_links() -> Iterator[str]:
    """Yield parsed-log URLs whose server column is exactly Inhouse."""
    page_number = 1

    while True:
        print(f"Fetching Hampalyzer logs page {page_number}...", file=sys.stderr, flush=True)
        rows = fetch_page(page_number)
        matches = 0
        for row in rows:
            if row.get("server") != "Inhouse":
                continue
            parsedlog = row.get("parsedlog")
            if isinstance(parsedlog, str) and parsedlog:
                matches += 1
                yield urljoin(SITE_ROOT, f"parsedlogs/{parsedlog}/")

        print(
            f"Page {page_number}: {len(rows)} games, {matches} Inhouse matches.",
            file=sys.stderr,
            flush=True,
        )

        if len(rows) < PAGE_SIZE:
            return
        page_number += 1


def main() -> int:
    try:
        found_link = False
        for link in inhouse_parsed_log_links():
            found_link = True
            print(link, flush=True)
        if not found_link:
            print("No Inhouse parsed logs found.", file=sys.stderr)
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        print(f"Failed to retrieve Hampalyzer logs: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
