"""Download Hampalyzer Inhouse game metadata, scores, and rosters to SQLite."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections.abc import Iterator
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


LOGS_API = "https://app.hampalyzer.com/api/logs/{}"
SITE_ROOT = "https://app.hampalyzer.com/"
PAGE_SIZE = 20
DEFAULT_DATABASE = "hampalyzer.sqlite3"
USER_AGENT = "tfc-player-rankings log scraper"


def normalize_player_name(name: str) -> str:
    """Normalize whitespace/case for matching roster text to linked names."""
    return re.sub(r"\s+", " ", name).strip().casefold()


def fetch_json(url: str) -> Any:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch_page(page_number: int) -> list[dict[str, Any]]:
    """Fetch one page of log metadata from Hampalyzer's logs API."""
    url = LOGS_API.format(page_number)
    print(f"Fetching Hampalyzer logs page {page_number}: {url}...", file=sys.stderr, flush=True)
    payload = fetch_json(url)
    if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
        raise ValueError(f"Unexpected response for logs page {page_number}: expected a JSON list")
    return payload


def inhouse_game_pages() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Yield each page number and its metadata rows whose Server is Inhouse."""
    page_number = 1
    while True:
        rows = fetch_page(page_number)
        matches = [row for row in rows if row.get("server") == "Inhouse"]
        print(
            f"Page {page_number}: {len(rows)} games, {len(matches)} Inhouse matches.",
            file=sys.stderr,
            flush=True,
        )
        yield page_number, matches
        if len(rows) < PAGE_SIZE:
            return
        page_number += 1


def inhouse_games() -> Iterator[dict[str, Any]]:
    """Yield all metadata rows whose Server column is exactly Inhouse."""
    for _, matches in inhouse_game_pages():
        yield from matches


class _VisibleText(HTMLParser):
    """Collect visible page text with line boundaries around block elements."""

    _BLOCKS = {
        "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "h1",
        "h2", "h3", "h4", "h5", "h6", "li", "ol", "p", "section", "tr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.player_ids_by_name: dict[str, str] = {}
        self._ignored_depth = 0
        self._anchor_href: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth += 1
        elif not self._ignored_depth and tag == "a":
            attributes = dict(attrs)
            self._anchor_href = attributes.get("href")
            self._anchor_text = []
        elif not self._ignored_depth and tag in self._BLOCKS:
            self.parts.append("\n")
        elif not self._ignored_depth and tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1
        elif not self._ignored_depth and tag == "a":
            if self._anchor_href:
                href_path = urlsplit(self._anchor_href).path
                player_id = href_path.rsplit("/", 1)[-1]
                if re.fullmatch(r"p[^/]+\.html", player_id):
                    player_id = player_id[:-5]
                    name = re.sub(r"\s+", " ", "".join(self._anchor_text)).strip()
                    if name:
                        self.player_ids_by_name[normalize_player_name(name)] = player_id
            self._anchor_href = None
            self._anchor_text = []
        elif not self._ignored_depth and tag in self._BLOCKS:
            self.parts.append("\n")
        elif not self._ignored_depth and tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.parts.append(data)
            if self._anchor_href is not None:
                self._anchor_text.append(data)


def parse_match_details(
    html: str, parsedlog: str
) -> tuple[int, int, list[tuple[int, str, str]]]:
    """Extract Team A/B scores and player names from a parsed match page."""
    parser = _VisibleText()
    parser.feed(html)
    # Join adjacent text chunks without adding separators: HTMLParser can split
    # a single display name at entity boundaries (for example, the fish's
    # encoded '<' and '>'). Explicit newlines already mark block boundaries.
    raw_text = "".join(parser.parts)
    text = "\n".join(
        re.sub(r"[\t\f\v ]+", " ", line).strip()
        for line in raw_text.splitlines()
        if line.strip()
    )

    score_match = re.search(
        r"Final\s+score\s*:\s*(\d+)\s*[\u2012-\u2015\u2212-]\s*(\d+)",
        text,
        re.IGNORECASE,
    )
    team_a_match = re.search(r"\bTeam\s+A\s*[\u2012-\u2015\u2212-]\s*", text)
    team_b_match = re.search(r"\bTeam\s+B\s*[\u2012-\u2015\u2212-]\s*", text)

    if not score_match or not team_a_match or not team_b_match:
        raise ValueError(
            f"Could not find final score and both team rosters on parsed log {parsedlog}"
        )

    team_b_end = re.search(r"\bOffense\b", text[team_b_match.end():])
    if not team_b_end:
        raise ValueError(f"Could not find the end of the team roster summary on {parsedlog}")

    rosters = (
        (1, text[team_a_match.end():team_b_match.start()]),
        (2, text[team_b_match.end():team_b_match.end() + team_b_end.start()]),
    )
    players: list[tuple[int, str, str]] = []
    for team_number, roster_text in rosters:
        # Player links can be separated by commas or HTML line breaks/list items.
        names = [
            name.strip(" \t\r\n,|\u2022")
            for name in re.split(r"[,|\n]+", roster_text)
            if name.strip(" \t\r\n,|\u2022")
        ]
        if not names:
            raise ValueError(f"No players found for Team {team_number} on {parsedlog}")
        for name in names:
            # Keep the roster even when Hampalyzer has no matching player link
            # (for example, unusual ASCII-art names). The ID is blank in that
            # case and can be refreshed on a later scrape.
            player_id = parser.player_ids_by_name.get(normalize_player_name(name), "")
            players.append((team_number, name, player_id))

    return int(score_match.group(1)), int(score_match.group(2)), players


def fetch_match_details(parsedlog: str) -> tuple[int, int, list[tuple[int, str, str]]]:
    url = urljoin(SITE_ROOT, f"parsedlogs/{parsedlog}/")
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=30) as response:
        html = response.read().decode("utf-8", errors="replace")
    return parse_match_details(html, parsedlog)


def initialize_database(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS games (
            parsedlog TEXT PRIMARY KEY,
            match_date TEXT,
            parsed_date TEXT,
            map TEXT,
            server TEXT NOT NULL,
            num_players INTEGER,
            url TEXT NOT NULL,
            team1_score INTEGER NOT NULL,
            team2_score INTEGER NOT NULL,
            metadata_json TEXT NOT NULL,
            downloaded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS players (
            parsedlog TEXT NOT NULL REFERENCES games(parsedlog) ON DELETE CASCADE,
            team_number INTEGER NOT NULL CHECK (team_number IN (1, 2)),
            player_name TEXT NOT NULL,
            player_id TEXT NOT NULL,
            PRIMARY KEY (parsedlog, team_number, player_name)
        );

        CREATE INDEX IF NOT EXISTS players_by_name ON players(player_name);
        CREATE INDEX IF NOT EXISTS games_by_match_date ON games(match_date);
        """
    )
    player_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(players)")
    }
    if "player_id" not in player_columns:
        # Older databases gain an empty placeholder which is replaced when the
        # scraper refreshes that game's roster.
        connection.execute(
            "ALTER TABLE players ADD COLUMN player_id TEXT NOT NULL DEFAULT ''"
        )
    connection.commit()


def save_game(
    connection: sqlite3.Connection,
    metadata: dict[str, Any],
    score1: int,
    score2: int,
    players: list[tuple[int, str, str]],
) -> None:
    parsedlog = metadata.get("parsedlog")
    if not isinstance(parsedlog, str) or not parsedlog:
        raise ValueError("Logs API row is missing parsedlog")
    url = urljoin(SITE_ROOT, f"parsedlogs/{parsedlog}/")
    downloaded_at = datetime.now(timezone.utc).isoformat()

    with connection:
        connection.execute(
            """INSERT INTO games (
                parsedlog, match_date, parsed_date, map, server, num_players, url,
                team1_score, team2_score, metadata_json, downloaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(parsedlog) DO UPDATE SET
                match_date = excluded.match_date,
                parsed_date = excluded.parsed_date,
                map = excluded.map,
                server = excluded.server,
                num_players = excluded.num_players,
                url = excluded.url,
                team1_score = excluded.team1_score,
                team2_score = excluded.team2_score,
                metadata_json = excluded.metadata_json,
                downloaded_at = excluded.downloaded_at""",
            (
                parsedlog,
                metadata.get("date_match"),
                metadata.get("date_parsed"),
                metadata.get("map"),
                metadata.get("server"),
                metadata.get("num_players"),
                url,
                score1,
                score2,
                json.dumps(metadata, ensure_ascii=False, sort_keys=True),
                downloaded_at,
            ),
        )
        connection.execute("DELETE FROM players WHERE parsedlog = ?", (parsedlog,))
        connection.executemany(
            """INSERT INTO players
               (parsedlog, team_number, player_name, player_id)
               VALUES (?, ?, ?, ?)""",
            [(parsedlog, team_number, name, player_id)
             for team_number, name, player_id in players],
        )


def main() -> int:
    arg_parser = argparse.ArgumentParser(description=__doc__)
    arg_parser.add_argument(
        "--db",
        default=DEFAULT_DATABASE,
        help=f"SQLite database path (default: {DEFAULT_DATABASE})",
    )
    arg_parser.add_argument(
        "--stop-after-existing-pages",
        action="store_true",
        help=(
            "stop after 3 consecutive pages each contain Inhouse games and every "
            "such game is already in the database"
        ),
    )
    args = arg_parser.parse_args()

    processed = 0
    failed = 0
    attempted = 0
    skipped = 0
    total_seen = 0
    consecutive_existing_pages = 0
    crawl_error: Exception | None = None
    try:
        with sqlite3.connect(args.db) as connection:
            initialize_database(connection)
            saved_parsedlogs = {
                row[0] for row in connection.execute("SELECT parsedlog FROM games")
            }
            for page_number, page_games in inhouse_game_pages():
                total_seen += len(page_games)
                all_existing = bool(page_games) and all(
                    isinstance(row.get("parsedlog"), str)
                    and row["parsedlog"] in saved_parsedlogs
                    for row in page_games
                )
                if all_existing:
                    consecutive_existing_pages += 1
                else:
                    consecutive_existing_pages = 0

                for metadata in page_games:
                    parsedlog = metadata.get("parsedlog")
                    if isinstance(parsedlog, str) and parsedlog in saved_parsedlogs:
                        skipped += 1
                        print(
                            f"Already in database; skipping parsed log {parsedlog}.",
                            file=sys.stderr,
                            flush=True,
                        )
                        continue

                    attempted += 1
                    try:
                        if not isinstance(parsedlog, str) or not parsedlog:
                            raise ValueError("Logs API row is missing parsedlog")
                        url = urljoin(SITE_ROOT, f"parsedlogs/{parsedlog}/")
                        print(f"Fetching match details: {url}", file=sys.stderr, flush=True)
                        score1, score2, players = fetch_match_details(parsedlog)
                        save_game(connection, metadata, score1, score2, players)
                        saved_parsedlogs.add(parsedlog)
                        processed += 1
                        print(url, flush=True)
                        print(
                            f"Saved {parsedlog}: Team 1 {score1}, Team 2 {score2}; "
                            f"{sum(team == 1 for team, _, _ in players)} vs "
                            f"{sum(team == 2 for team, _, _ in players)} players; "
                            f"{sum(not player_id for _, _, player_id in players)} missing player IDs.",
                            file=sys.stderr,
                            flush=True,
                        )
                    except Exception as error:
                        failed += 1
                        print(
                            f"Skipping Inhouse log {parsedlog or '<missing parsedlog>'}: {error}",
                            file=sys.stderr,
                            flush=True,
                        )

                if args.stop_after_existing_pages and consecutive_existing_pages >= 3:
                    print(
                        f"Stopping after 3 consecutive pages with only already stored Inhouse games (through page {page_number}).",
                        file=sys.stderr,
                        flush=True,
                    )
                    break
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError, sqlite3.Error) as error:
        crawl_error = error

    failure_percent = (failed / attempted * 100) if attempted else 0.0
    print(
        f"Scrape summary: found {total_seen} Inhouse games; "
        f"saved {processed}, skipped {skipped} already stored; "
        f"failures {failed}/{attempted} ({failure_percent:.1f}%). Database: {args.db}.",
        file=sys.stderr,
    )
    if crawl_error is not None:
        print(f"Scrape stopped before all pages were fetched: {crawl_error}", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
