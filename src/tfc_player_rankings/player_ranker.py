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


def _player_key(player_id: str | None, player_name: str) -> str:
    if player_id:
        return f"id:{player_id}"
    return f"name:{player_name.casefold()}"


def rank_database(database_path: str | Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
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

    ratings: dict[str, float] = defaultdict(lambda: INITIAL_ELO)
    display_ids: dict[str, str | None] = {}
    name_counts: dict[str, Counter[str]] = defaultdict(Counter)
    games_played: dict[str, int] = defaultdict(int)
    stats = {"games_total": 0, "games_rated": 0, "games_skipped": 0}

    current_id: str | None = None
    current_scores: tuple[int, int] | None = None
    teams: dict[int, list[tuple[str, str, str | None]]] = {1: [], 2: []}

    def apply_current_game() -> None:
        if current_id is None or current_scores is None:
            return
        stats["games_total"] += 1

        # Count unique identities, so duplicate display rows cannot inflate a roster.
        team_players: dict[int, list[tuple[str, str, str | None]]] = {1: [], 2: []}
        for team_number in (1, 2):
            seen: set[str] = set()
            for player in teams[team_number]:
                key = player[0]
                if key not in seen:
                    seen.add(key)
                    team_players[team_number].append(player)

        if any(len(team_players[number]) != PLAYERS_PER_TEAM for number in (1, 2)):
            stats["games_skipped"] += 1
            return

        one, two = team_players[1], team_players[2]
        for key, name, player_id in one + two:
            display_ids[key] = player_id
            name_counts[key][name] += 1
            games_played[key] += 1

        rating_one = sum(ratings[player[0]] for player in one) / PLAYERS_PER_TEAM
        rating_two = sum(ratings[player[0]] for player in two) / PLAYERS_PER_TEAM
        expected_one = 1.0 / (1.0 + 10.0 ** ((rating_two - rating_one) / 400.0))
        score_one, score_two = current_scores
        actual_one = 1.0 if score_one > score_two else 0.0 if score_one < score_two else 0.5
        adjustment = K_FACTOR * (actual_one - expected_one)

        for key, _, _ in one:
            ratings[key] += adjustment
        for key, _, _ in two:
            ratings[key] -= adjustment
        stats["games_rated"] += 1

    for parsedlog, _match_date, score_one, score_two, team_number, name, player_id in rows:
        if parsedlog != current_id:
            apply_current_game()
            current_id = parsedlog
            current_scores = (score_one, score_two)
            teams = {1: [], 2: []}

        if team_number in (1, 2) and name:
            normalized_id = player_id if player_id else None
            key = _player_key(normalized_id, name)
            teams[team_number].append((key, name, normalized_id))
    apply_current_game()

    ranking = [
        {
            "rank": 0,
            "player_id": display_ids.get(key),
            "player_name": min(
                name_counts[key],
                key=lambda name: (-name_counts[key][name], name.casefold(), name),
            ),
            "elo": rating,
            "games_played": games_played[key],
        }
        for key, rating in ratings.items()
        if key in name_counts
    ]
    ranking.sort(key=lambda player: (-player["elo"], player["player_name"].casefold()))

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
    args = parser.parse_args()
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        ranking, stats = rank_database(database_path)
    except sqlite3.Error as error:
        parser.error(f"Could not read database {database_path}: {error}")

    print(
        f"Games: {stats['games_rated']} rated, "
        f"{stats['games_skipped']} skipped (not 4v4), "
        f"{stats['games_total']} total. Elo starts at {INITIAL_ELO:.0f}; K={K_FACTOR:.0f}."
    )
    if not ranking:
        print("No players found in eligible 4v4 games.")
        return 0

    print("\nRank  Elo     Games  Player ID       Player")
    print("----  ------  -----  --------------  ------")
    for player in ranking:
        player_id = player["player_id"] or "(no ID)"
        print(
            f"{player['rank']:>4}  {player['elo']:>6.1f}  "
            f"{player['games_played']:>5}  "
            f"{player_id:<14}  {player['player_name']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
