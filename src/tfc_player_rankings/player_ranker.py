"""Calculate and print team-based Elo ratings from the local Hampalyzer DB.

Only matches with exactly four distinct players on each team are rated. Each
player starts at 1500 Elo. Team strength is the average of its four player
ratings; a standard Elo expected score and K=32 update are applied after each
match, with the same adjustment given to every player on a team. Matches are
processed oldest first. An optional recent-games pass replays the newest
eligible matches after first seeding ratings from the complete history.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


DEFAULT_DATABASE = "hampalyzer.sqlite3"
INITIAL_ELO = 1500.0
K_FACTOR = 40.0
PLAYERS_PER_TEAM = 4
MIN_GAMES_FOR_DISPLAY = 15
PLAYER_NAMES_MAX_LENGTH = 40
MIN_SHARED_NAME_APPEARANCES = 7
DEDUPLICATION_NAME_BLACKLIST = {"lastpick", "player", "masz", "light", "janjan", "k", "c", "b", 'hello? proonz pls', "wifi gamer", 'hello? pig pls'}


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
    last_games: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Read eligible games, apply Elo updates, and return sorted player rows."""
    if last_games is not None and last_games < 1:
        raise ValueError("last_games must be a positive integer")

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
                    id_name_counts[identity][name] += 1

    # Merge accounts when both have used the same normalized name at least
    # three times. Union-find makes linked aliases transitive.
    parent = {identity: identity for identity in id_name_counts}

    def find(identity: str) -> str:
        while parent[identity] != identity:
            parent[identity] = parent[parent[identity]]
            identity = parent[identity]
        return identity

    def union(first: str, second: str) -> None:
        first_root = find(first)
        second_root = find(second)
        if first_root != second_root:
            parent[max(first_root, second_root)] = min(first_root, second_root)

    ids_by_shared_name: dict[str, list[str]] = defaultdict(list)
    if deduplicate_player_ids:
        for identity, counts in id_name_counts.items():
            for name, appearances in counts.items():
                if appearances >= MIN_SHARED_NAME_APPEARANCES:
                    normalized_name = " ".join(name.casefold().split())
                    if normalized_name in DEDUPLICATION_NAME_BLACKLIST:
                        continue
                    ids_by_shared_name[normalized_name].append(identity)
        for identities in ids_by_shared_name.values():
            first = identities[0]
            for identity in identities[1:]:
                union(first, identity)

    canonical_ids: dict[str, str] = {}
    components: dict[str, list[str]] = defaultdict(list)
    for identity in parent:
        components[find(identity)].append(identity)
    for identities in components.values():
        if len(identities) > 1:
            canonical = f"merged:{min(identities)}"
            canonical_ids.update({identity: canonical for identity in identities})

    def canonicalize(identity: str) -> str:
        return canonical_ids.get(identity, identity)

    ratings: dict[str, float] = defaultdict(lambda: INITIAL_ELO)
    name_counts: dict[str, Counter[str]] = defaultdict(Counter)
    games_played: dict[str, int] = defaultdict(int)
    recent_games_played: dict[str, int] = defaultdict(int)
    stats = {"games_total": len(games), "games_rated": 0, "games_skipped": 0}
    rated_games: list[tuple[list[tuple[str, str, str | None]],
                            list[tuple[str, str, str | None]], tuple[int, int]]] = []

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

        rated_games.append((one, two, game["scores"]))
        stats["games_rated"] += 1

    def apply_elo_update(
        one: list[tuple[str, str, str | None]],
        two: list[tuple[str, str, str | None]],
        scores: tuple[int, int],
    ) -> None:
        # Compare team averages so the rating remains on the same scale as an
        # individual Elo rating, regardless of the fixed four-player roster.
        rating_one = sum(ratings[player[0]] for player in one) / PLAYERS_PER_TEAM
        rating_two = sum(ratings[player[0]] for player in two) / PLAYERS_PER_TEAM

        # Elo converts the rating difference into Team 1's expected result:
        #   1 / (1 + 10 ** ((Team 2 rating - Team 1 rating) / 400))
        # Equal teams give 0.5. A 400-point advantage for Team 1 gives about
        # 0.909 expected score (often read as 10-to-1 odds when draws are absent);
        # a 400-point disadvantage gives about 0.091. The 400-point scale
        # controls how quickly expected score changes with Elo.
        expected_one = 1.0 / (1.0 + 10.0 ** ((rating_two - rating_one) / 400.0))

        score_one, score_two = scores
        # Results are win=1, loss=0, draw=0.5. The size of the score margin
        # does not affect the result value in this implementation.
        actual_one = 1.0 if score_one > score_two else 0.0 if score_one < score_two else 0.5

        # K controls the size of each update. Upsets cause a larger adjustment;
        # an expected win causes a smaller one. Team 2 gets the equal/opposite
        # change, and each teammate receives the same change so team-average
        # Elo shifts by `adjustment` while teammates' rating gaps are preserved.
        adjustment = K_FACTOR * (actual_one - expected_one)
        for key, _, _ in one:
            ratings[key] += adjustment
        for key, _, _ in two:
            ratings[key] -= adjustment

    # Seed the state with the complete history first.
    for one, two, scores in rated_games:
        apply_elo_update(one, two, scores)

    # Optional recent-form pass: replay the most recent eligible games from
    # the all-history seed. The slice retains oldest-to-newest order.
    replay_count = min(last_games, len(rated_games)) if last_games is not None else 0
    if replay_count:
        for one, two, scores in rated_games[-replay_count:]:
            apply_elo_update(one, two, scores)
            for key, _, _ in one + two:
                recent_games_played[key] += 1
    stats["games_replayed"] = replay_count

    stats["games_skipped"] += len(games) - len(candidates)

    # Resolve current account IDs/stat links across all games, not only rated 4v4s.
    ids_and_pages_by_player: dict[str, list[tuple[str, str]]] = defaultdict(list)
    seen_recent_ids: dict[str, set[str]] = defaultdict(set)
    for stored_player_id, game_url in recent_player_rows:
        player_id = _normalize_player_id(stored_player_id)
        if not game_url:
            continue
        if not player_id:
            continue
        canonical = canonicalize(f"id:{player_id}")
        if player_id not in seen_recent_ids[canonical]:
            seen_recent_ids[canonical].add(player_id)
            ids_and_pages_by_player[canonical].append(
                (player_id, f"{game_url.rstrip('/')}/{player_id}.html")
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
        ids_and_pages = ids_and_pages_by_player.get(key, [])
        ranking.append({
            "rank": 0,
            "player_ids": ", ".join(player_id for player_id, _ in ids_and_pages),
            "example_stat_pages": "; ".join(url for _, url in ids_and_pages),
            "player_name": display_name,
            "elo": rating,
            "games_played": games_played[key],
            "games_in_last_x": recent_games_played[key],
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
        help=(
            "merge IDs that share a name used at least seven times by each ID "
            "(default: true)"
        ),
    )
    parser.add_argument(
        "--last-games",
        type=int,
        metavar="X",
        help=(
            "after seeding Elo from all history, replay the most recent X eligible "
            "4v4 games in chronological order"
        ),
    )
    args = parser.parse_args()
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        ranking, stats = rank_database(
            database_path,
            deduplicate_player_ids=args.deduplicate_player_ids == "true",
            last_games=args.last_games,
        )
    except (sqlite3.Error, ValueError) as error:
        parser.error(f"Could not rank database {database_path}: {error}")

    print(
        f"Games: {stats['games_rated']} rated, "
        f"{stats['games_skipped']} skipped (not 4v4 after de-duplication), "
        f"{stats['games_total']} total. Elo starts at {INITIAL_ELO:.0f}; K={K_FACTOR:.0f}."
    )
    print(
        "Player ID de-duplication: "
        f"{'enabled' if args.deduplicate_player_ids == 'true' else 'disabled'}."
    )
    if args.last_games is not None:
        print(
            f"Recent-form pass: replayed the most recent {stats['games_replayed']} "
            "eligible 4v4 game(s) after the all-history seed."
        )
    if not ranking:
        print(
            "No players meet the minimum of "
            f"{MIN_GAMES_FOR_DISPLAY} games in eligible 4v4 matches."
        )
        return 0

    games_header = "Games recent/all-time" if args.last_games is not None else "Games"
    headers = ("Rank", "Elo", games_header, "Player ID", "Player names", "Example stat page")
    output_rows = [
        (
            str(player["rank"]),
            f"{player['elo']:.1f}",
            (
                f"{player['games_in_last_x']}/{player['games_played']}"
                if args.last_games is not None
                else str(player["games_played"])
            ),
            player["player_ids"] or "(no ID)",
            _truncate_player_names(player["player_name"]),
            player["example_stat_pages"] or "(unavailable)",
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
