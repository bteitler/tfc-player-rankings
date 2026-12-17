"""Calculate and print team-based Elo ratings from the local Hampalyzer DB.

Only matches with exactly four distinct players on each team are rated. Each
player starts at 1500 Elo. Team strength is the average of its four player
ratings; a standard Elo expected score and K=32 update are applied after each
match, with the same adjustment given to every player on a team. Matches are
processed oldest first.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


DEFAULT_DATABASE = "hampalyzer.sqlite3"
INITIAL_ELO = 1500.0
K_FACTOR = 32.0
PLAYERS_PER_TEAM = 4
MIN_GAMES_FOR_DISPLAY = 15
PLAYER_NAMES_MAX_LENGTH = 40


def _player_key(player_id: str | None, player_name: str) -> str:
    if player_id:
        return f"id:{player_id}"
    return f"name:{player_name.casefold()}"


def _normalize_player_id(player_id: str | None) -> str | None:
    if player_id and player_id.lower().endswith(".html"):
        return player_id[:-5]
    return player_id


def rank_database(
    database_path: str | Path,
    deduplicate_player_ids: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Read eligible games, apply Elo updates, and return sorted player rows."""
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT g.parsedlog, g.match_date, g.team1_score, g.team2_score,
                      p.team_number, p.player_name, p.player_id
               FROM games AS g
               LEFT JOIN players AS p ON p.parsedlog = g.parsedlog
               ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                        g.match_date, g.parsedlog, p.team_number, p.player_name"""
        ).fetchall()
        recent_player_rows = connection.execute(
            """SELECT p.player_id, g.url
               FROM games AS g
               JOIN players AS p ON p.parsedlog = g.parsedlog
               WHERE p.player_id IS NOT NULL AND p.player_id != ''
               ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                        g.match_date DESC, g.parsedlog DESC"""
        ).fetchall()

    # Group the row-oriented database result into games.
    games: list[dict[str, Any]] = []
    current_game: dict[str, Any] | None = None
    for parsedlog, match_date, score_one, score_two, team_number, name, player_id in rows:
        if current_game is None or parsedlog != current_game["parsedlog"]:
            if current_game is not None:
                games.append(current_game)
            current_game = {
                "parsedlog": parsedlog,
                "match_date": match_date,
                "scores": (score_one, score_two),
                "teams": {1: [], 2: []},
            }
        if team_number in (1, 2) and name:
            player_id = _normalize_player_id(player_id)
            identity = _player_key(player_id, name)
            current_game["teams"][team_number].append((identity, name, player_id))
    if current_game is not None:
        games.append(current_game)

    # Select 4v4 matches and collect account usage/name history for alias detection.
    candidates: list[dict[str, Any]] = []
    id_games: dict[str, int] = defaultdict(int)
    id_name_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for game in games:
        teams: dict[int, list[tuple[str, str, str | None]]] = {1: [], 2: []}
        for team_number in (1, 2):
            seen: set[str] = set()
            for player in game["teams"][team_number]:
                if player[0] not in seen:
                    seen.add(player[0])
                    teams[team_number].append(player)
        if any(len(teams[number]) != PLAYERS_PER_TEAM for number in (1, 2)):
            continue
        game["teams"] = teams
        candidates.append(game)
        for team_number in (1, 2):
            for identity, name, _player_id in teams[team_number]:
                if identity.startswith("id:"):
                    id_games[identity] += 1
                    id_name_counts[identity][name] += 1

    # Only merge accounts with at least ten 4v4 appearances and matching most
    # common names. A deterministic display-name tie break is used.
    ids_by_common_name: dict[str, list[str]] = defaultdict(list)
    if deduplicate_player_ids:
        for identity, appearances in id_games.items():
            if appearances < 10:
                continue
            common_name = min(
                id_name_counts[identity],
                key=lambda name: (-id_name_counts[identity][name], name.casefold(), name),
            )
            ids_by_common_name[" ".join(common_name.casefold().split())].append(identity)

    canonical_ids: dict[str, str] = {}
    for common_name, identities in ids_by_common_name.items():
        if len(identities) > 1:
            canonical = f"merged:{common_name}"
            canonical_ids.update({identity: canonical for identity in identities})

    def canonicalize(identity: str) -> str:
        return canonical_ids.get(identity, identity)

    ratings: dict[str, float] = defaultdict(lambda: INITIAL_ELO)
    name_counts: dict[str, Counter[str]] = defaultdict(Counter)
    games_played: dict[str, int] = defaultdict(int)
    stats = {"games_total": len(games), "games_rated": 0, "games_skipped": 0}

    for game in candidates:
        teams: dict[int, list[tuple[str, str, str | None]]] = {1: [], 2: []}
        for team_number in (1, 2):
            seen: set[str] = set()
            for identity, name, player_id in game["teams"][team_number]:
                key = canonicalize(identity)
                if key not in seen:
                    seen.add(key)
                    teams[team_number].append((key, name, player_id))
        team_one_ids = {player[0] for player in teams[1]}
        team_two_ids = {player[0] for player in teams[2]}
        if (
            any(len(teams[number]) != PLAYERS_PER_TEAM for number in (1, 2))
            or team_one_ids.intersection(team_two_ids)
        ):
            stats["games_skipped"] += 1
            continue

        one, two = teams[1], teams[2]
        for team in (one, two):
            for key, name, _player_id in team:
                name_counts[key][name] += 1
                games_played[key] += 1

        rating_one = sum(ratings[player[0]] for player in one) / PLAYERS_PER_TEAM
        rating_two = sum(ratings[player[0]] for player in two) / PLAYERS_PER_TEAM
        expected_one = 1.0 / (1.0 + 10.0 ** ((rating_two - rating_one) / 400.0))
        score_one, score_two = game["scores"]
        actual_one = 1.0 if score_one > score_two else 0.0 if score_one < score_two else 0.5
        adjustment = K_FACTOR * (actual_one - expected_one)
        for key, _, _ in one:
            ratings[key] += adjustment
        for key, _, _ in two:
            ratings[key] -= adjustment
        stats["games_rated"] += 1

    stats["games_skipped"] += len(games) - len(candidates)

    # Resolve current account IDs/stat links across all games, not only rated 4v4s.
    latest_id_and_page: dict[str, tuple[str, str]] = {}
    for stored_player_id, game_url in recent_player_rows:
        player_id = _normalize_player_id(stored_player_id)
        if not game_url:
            continue
        if not player_id:
            continue
        canonical = canonicalize(f"id:{player_id}")
        if canonical not in latest_id_and_page:
            latest_id_and_page[canonical] = (
                player_id,
                f"{game_url.rstrip('/')}/{player_id}.html",
            )

    ranking = []
    for key, rating in ratings.items():
        if key not in name_counts:
            continue
        common_names = sorted(
            name_counts[key],
            key=lambda name: (-name_counts[key][name], name.casefold(), name),
        )[:3]
        display_name = common_names[0]
        if len(common_names) > 1:
            display_name += f" (aka {', '.join(common_names[1:])})"
        latest = latest_id_and_page.get(key)
        ranking.append({
            "rank": 0,
            "player_id": latest[0] if latest else None,
            "example_stat_page": latest[1] if latest else None,
            "player_name": display_name,
            "elo": rating,
            "games_played": games_played[key],
        })
    ranking.sort(key=lambda player: (-player["elo"], player["player_name"].casefold()))
    ranking = [
        player for player in ranking
        if player["games_played"] >= MIN_GAMES_FOR_DISPLAY
    ]

    previous_rating: float | None = None
    previous_rank = 0
    for index, player in enumerate(ranking, start=1):
        if previous_rating is None or abs(player["elo"] - previous_rating) > 1e-9:
            previous_rank = index
            previous_rating = player["elo"]
        player["rank"] = previous_rank

    return ranking, stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=DEFAULT_DATABASE,
        help=f"SQLite database path (default: {DEFAULT_DATABASE})",
    )
    parser.add_argument(
        "--deduplicate-player-ids",
        "--deduplicate",
        choices=("true", "false"),
        default="true",
        metavar="{true,false}",
        help="merge qualified player IDs with the same common name (default: true)",
    )
    args = parser.parse_args()
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        ranking, stats = rank_database(
            database_path,
            deduplicate_player_ids=args.deduplicate_player_ids == "true",
        )
    except sqlite3.Error as error:
        parser.error(f"Could not read database {database_path}: {error}")

    print(
        f"Games: {stats['games_rated']} rated, "
        f"{stats['games_skipped']} skipped (not 4v4 after de-duplication), "
        f"{stats['games_total']} total. Elo starts at {INITIAL_ELO:.0f}; K={K_FACTOR:.0f}."
    )
    print(
        "Player ID de-duplication: "
        f"{'enabled' if args.deduplicate_player_ids == 'true' else 'disabled'}."
    )
    if not ranking:
        print(
            "No players meet the minimum of "
            f"{MIN_GAMES_FOR_DISPLAY} games in eligible 4v4 matches."
        )
        return 0

    headers = ("Rank", "Elo", "Games", "Player ID", "Player names", "Example stat page")
    output_rows = [
        (
            str(player["rank"]),
            f"{player['elo']:.1f}",
            str(player["games_played"]),
            player["player_id"] or "(no ID)",
            _truncate_player_names(player["player_name"]),
            player["example_stat_page"] or "(unavailable)",
        )
        for player in ranking
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in output_rows))
        for index in range(len(headers))
    ]
    widths[4] = PLAYER_NAMES_MAX_LENGTH
    print()
    print(
        f"{headers[0]:>{widths[0]}}  {headers[1]:>{widths[1]}}  "
        f"{headers[2]:>{widths[2]}}  {headers[3]:<{widths[3]}}  "
        f"{headers[4]:<{widths[4]}}  {headers[5]}"
    )
    print("  ".join("-" * width for width in widths))
    for rank, elo, games, player_id, player_name, stat_page in output_rows:
        print(
            f"{rank:>{widths[0]}}  {elo:>{widths[1]}}  {games:>{widths[2]}}  "
            f"{player_id:<{widths[3]}}  {player_name:<{widths[4]}}  {stat_page}"
        )
    return 0


def _truncate_player_names(value: str) -> str:
    if len(value) <= PLAYER_NAMES_MAX_LENGTH:
        return value
    return value[:PLAYER_NAMES_MAX_LENGTH - 3].rstrip() + "..."


if __name__ == "__main__":
    raise SystemExit(main())
