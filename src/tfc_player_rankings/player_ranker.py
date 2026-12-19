"""Calculate and print Elo or TrueSkill ratings from the local Hampalyzer DB.

Only matches with exactly four distinct players on each team are rated. Elo is
the default: each player starts at 1500, and each team is rated by its average
player rating. TrueSkill uses team matches and ranks players by the conservative
skill estimate mu - 3*sigma. Matches are processed oldest first. An optional
recent-games pass replays the newest eligible matches after seeding ratings
from the complete history.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections import Counter, defaultdict
from statistics import NormalDist
from pathlib import Path
from typing import Any
from urllib.parse import quote


DEFAULT_DATABASE = "hampalyzer.sqlite3"
HAMPALYZER_ROOT = "https://app.hampalyzer.com/"
INITIAL_ELO = 1500.0
K_FACTOR = 40.0
PLAYERS_PER_TEAM = 4
MIN_GAMES_FOR_DISPLAY = 15
PLAYER_NAMES_MAX_LENGTH = 40
MIN_SHARED_NAME_APPEARANCES = 7
DEDUPLICATION_ID_BLACKLIST = {"p6160555", "p12381931", "p31979521", "p1064801"}
DEDUPLICATION_NAME_BLACKLIST = {"lastpick", "player", "masz", "light", "janjan", "k", "c", "b", 'hello? proonz pls', "wifi gamer", 'hello? pig pls'}
# Add pairs of normalized player IDs here to print head-to-head reports.

PLAYER_DOUG_ID = "p5622"
PLAYER_KIX_ID = "p11788346"
VERSUS_PLAYER_ID_PAIRS: list[tuple[str, str]] = [(PLAYER_DOUG_ID, PLAYER_KIX_ID)]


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
    rating_system: str = "elo",
) -> tuple[
    list[dict[str, Any]],
    dict[str, int],
    dict[tuple[str, str], list[dict[str, Any]]],
    dict[tuple[str, str], tuple[tuple[str, str], tuple[str, str]]],
    dict[tuple[str, str], Counter[str]],
    list[dict[str, Any]],
]:
    """Read eligible games, apply the selected rating updates, and sort players."""
    if last_games is not None and last_games < 1:
        raise ValueError("last_games must be a positive integer")
    if rating_system not in {"elo", "trueskill"}:
        raise ValueError("rating_system must be 'elo' or 'trueskill'")
    rating_env = None
    if rating_system == "trueskill":
        try:
            import trueskill
        except ImportError as error:
            raise ValueError(
                "TrueSkill support is not installed; reinstall the project dependencies"
            ) from error
        rating_env = trueskill.TrueSkill(draw_probability=0.10)

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT g.parsedlog, g.match_date, g.team1_score, g.team2_score, g.server,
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
    for parsedlog, match_date, score_one, score_two, server, team_number, name, player_id in rows:
        if current_game is None or parsedlog != current_game["parsedlog"]:
            if current_game is not None:
                games.append(current_game)
            current_game = {
                "parsedlog": parsedlog,
                "match_date": match_date,
                "scores": (score_one, score_two),
                "server": server,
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
    # MIN_SHARED_NAME_APPEARANCES times. Union-find makes linked aliases transitive.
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
        blocked_player_ids = {player_id.casefold() for player_id in DEDUPLICATION_ID_BLACKLIST}
        for identity, counts in id_name_counts.items():
            player_id = identity.removeprefix("id:").casefold()
            if player_id in blocked_player_ids:
                # Keep these accounts as independent ranking identities, even
                # when they share a frequently used name with another account.
                continue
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

    if rating_system == "elo":
        ratings: dict[str, Any] = defaultdict(lambda: INITIAL_ELO)
    else:
        assert rating_env is not None
        ratings = defaultdict(rating_env.create_rating)

    def rating_value(key: str) -> float:
        rating = ratings[key]
        if rating_system == "elo":
            return float(rating)
        # TrueSkill uncertainty-aware conservative skill estimate.
        return float(rating.mu - 3.0 * rating.sigma)

    name_counts: dict[str, Counter[str]] = defaultdict(Counter)
    games_played: dict[str, int] = defaultdict(int)
    recent_games_played: dict[str, int] = defaultdict(int)
    stats = {"games_total": len(games), "games_rated": 0, "games_skipped": 0}
    rated_games: list[dict[str, Any]] = []
    inhouse_reports: list[dict[str, Any]] = []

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

        rated_games.append({
            "one": one,
            "two": two,
            "scores": game["scores"],
            "parsedlog": game["parsedlog"],
            "match_date": game["match_date"],
            "server": game["server"],
        })
        stats["games_rated"] += 1

    versus_pairs = [
        (
            (first_id, second_id),
            canonicalize(f"id:{_normalize_player_id(first_id) or first_id}"),
            canonicalize(f"id:{_normalize_player_id(second_id) or second_id}"),
        )
        for first_id, second_id in VERSUS_PLAYER_ID_PAIRS
    ]
    versus_reports: dict[tuple[str, str], list[dict[str, Any]]] = {
        pair: [] for pair, _, _ in versus_pairs
    }
    versus_outcomes: dict[tuple[str, str], Counter[str]] = {
        pair: Counter() for pair, _, _ in versus_pairs
    }
    versus_labels: dict[tuple[str, str], tuple[tuple[str, str], tuple[str, str]]] = {}
    for pair, first_key, second_key in versus_pairs:
        first_name = _most_common_name(name_counts.get(first_key, Counter())) or pair[0]
        second_name = _most_common_name(name_counts.get(second_key, Counter())) or pair[1]
        first_id = _normalize_player_id(pair[0]) or pair[0]
        second_id = _normalize_player_id(pair[1]) or pair[1]
        versus_labels[pair] = ((first_name, first_id), (second_name, second_id))

    def apply_rating_update(
        one: list[tuple[str, str, str | None]],
        two: list[tuple[str, str, str | None]],
        scores: tuple[int, int],
        game: dict[str, Any],
        collect_versus_report: bool,
    ) -> None:
        score_one, score_two = scores
        before_one = {player[0]: rating_value(player[0]) for player in one}
        before_two = {player[0]: rating_value(player[0]) for player in two}

        if rating_system == "elo":
            probability_one = 1.0 / (
                1.0 + 10.0 ** (
                    (sum(ratings[player[0]] for player in two) / PLAYERS_PER_TEAM
                     - sum(ratings[player[0]] for player in one) / PLAYERS_PER_TEAM) / 400.0
                )
            )
        else:
            assert rating_env is not None
            mean_difference = sum(ratings[player[0]].mu for player in one) - sum(
                ratings[player[0]].mu for player in two
            )
            variance = sum(ratings[player[0]].sigma ** 2 for player in one + two)
            variance += 2 * PLAYERS_PER_TEAM * rating_env.beta ** 2
            probability_one = NormalDist().cdf(mean_difference / variance ** 0.5)

        if rating_system == "elo":
            # Compare team averages so the rating remains on the same scale as
            # an individual Elo rating, regardless of the four-player roster.
            rating_one = sum(ratings[player[0]] for player in one) / PLAYERS_PER_TEAM
            rating_two = sum(ratings[player[0]] for player in two) / PLAYERS_PER_TEAM

            # The expected score is 1 / (1 + 10 ** ((R2 - R1) / 400)).
            # Equal teams give 0.5; 400 points of advantage gives about 0.909.
            expected_one = 1.0 / (1.0 + 10.0 ** ((rating_two - rating_one) / 400.0))
            actual_one = (
                1.0 if score_one > score_two
                else 0.0 if score_one < score_two
                else 0.5
            )
            adjustment = K_FACTOR * (actual_one - expected_one)
            for key, _, _ in one:
                ratings[key] += adjustment
            for key, _, _ in two:
                ratings[key] -= adjustment
        else:
            assert rating_env is not None
            if score_one > score_two:
                ranks = [0, 1]
            elif score_one < score_two:
                ranks = [1, 0]
            else:
                ranks = [0, 0]
            new_team_ratings = rating_env.rate(
                [
                    [ratings[player[0]] for player in one],
                    [ratings[player[0]] for player in two],
                ],
                ranks=ranks,
            )
            for player, new_rating in zip(one, new_team_ratings[0]):
                ratings[player[0]] = new_rating
            for player, new_rating in zip(two, new_team_ratings[1]):
                ratings[player[0]] = new_rating

        if game.get("server") == "Inhouse" and not any(
            report["parsedlog"] == game["parsedlog"] for report in inhouse_reports
        ):
            inhouse_reports.append({
                "parsedlog": game["parsedlog"],
                "url": f"{HAMPALYZER_ROOT}parsedlogs/{quote(game['parsedlog'], safe='-')}/",
                "match_date": game["match_date"],
                "scores": scores,
                "team1_before": before_one,
                "team2_before": before_two,
                "team1_after": {player[0]: rating_value(player[0]) for player in one},
                "team2_after": {player[0]: rating_value(player[0]) for player in two},
                "team1_players": one,
                "team2_players": two,
                "team1_rating_total_before": sum(before_one.values()),
                "team2_rating_total_before": sum(before_two.values()),
                "team1_rating_total_after": sum(rating_value(player[0]) for player in one),
                "team2_rating_total_after": sum(rating_value(player[0]) for player in two),
                "team1_win_probability": probability_one,
                "team2_win_probability": 1.0 - probability_one,
            })

        if not collect_versus_report:
            return

        team_one_keys = set(before_one)
        team_two_keys = set(before_two)
        for pair, first_key, second_key in versus_pairs:
            if first_key in team_one_keys and second_key in team_two_keys:
                first_player_team = 1
            elif first_key in team_two_keys and second_key in team_one_keys:
                first_player_team = 2
            else:
                continue

            outcomes = versus_outcomes[pair]
            outcomes["matches"] += 1
            if score_one == score_two:
                outcomes["draws"] += 1
            elif (score_one > score_two) == (first_player_team == 1):
                outcomes["first_wins"] += 1
            else:
                outcomes["first_losses"] += 1

            report = {
                "parsedlog": game["parsedlog"],
                "url": f"{HAMPALYZER_ROOT}parsedlogs/{quote(game['parsedlog'], safe='-')}/",
                "match_date": game["match_date"],
                "scores": scores,
                "team1_before": before_one,
                "team2_before": before_two,
                "team1_after": {player[0]: rating_value(player[0]) for player in one},
                "team2_after": {player[0]: rating_value(player[0]) for player in two},
                "team1_players": one,
                "team2_players": two,
                "team1_rating_total_before": sum(before_one.values()),
                "team2_rating_total_before": sum(before_two.values()),
                "team1_rating_total_after": sum(rating_value(player[0]) for player in one),
                "team2_rating_total_after": sum(rating_value(player[0]) for player in two),
            }
            reports = versus_reports[pair]
            reports.append(report)
            if len(reports) > 20:
                del reports[0]

    # Seed the state with the complete history first.
    for game in rated_games:
        apply_rating_update(game["one"], game["two"], game["scores"], game, last_games is None)

    # Optional recent-form pass: replay the most recent eligible games from
    # the all-history seed. The slice retains oldest-to-newest order.
    replay_count = min(last_games, len(rated_games)) if last_games is not None else 0
    if replay_count:
        # In recent mode, reports reflect the second pass, not the seed pass.
        versus_reports = {pair: [] for pair, _, _ in versus_pairs}
        versus_outcomes = {pair: Counter() for pair, _, _ in versus_pairs}
        for game in rated_games[-replay_count:]:
            apply_rating_update(game["one"], game["two"], game["scores"], game, True)
            for key, _, _ in game["one"] + game["two"]:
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
    for key in ratings:
        if key not in name_counts:
            continue
        displayed_rating = rating_value(key)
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
            "rating": displayed_rating,
            "games_played": games_played[key],
            "games_in_last_x": recent_games_played[key],
        })
    ranking.sort(key=lambda player: (-player["rating"], player["player_name"].casefold()))
    ranking = [
        player for player in ranking
        if player["games_played"] >= MIN_GAMES_FOR_DISPLAY
    ]

    previous_rating: float | None = None
    previous_rank = 0
    for index, player in enumerate(ranking, start=1):
        if previous_rating is None or abs(player["rating"] - previous_rating) > 1e-9:
            previous_rank = index
            previous_rating = player["rating"]
        player["rank"] = previous_rank

    return ranking, stats, versus_reports, versus_labels, versus_outcomes, inhouse_reports[-3:]


def print_versus_reports(
    reports_by_pair: dict[tuple[str, str], list[dict[str, Any]]],
    labels_by_pair: dict[tuple[str, str], tuple[tuple[str, str], tuple[str, str]]],
    outcomes_by_pair: dict[tuple[str, str], Counter[str]],
) -> None:
    """Print configured head-to-head matches, newest first."""
    for (first_id, second_id), reports in reports_by_pair.items():
        (first_name, first_display_id), (second_name, second_display_id) = (
            labels_by_pair[(first_id, second_id)]
        )
        print(
            f"\n=== Versus: {first_name} [{first_display_id}] vs "
            f"{second_name} [{second_display_id}] ==="
        )
        if not reports:
            print("No eligible opposing-team matches found.")
            continue

        outcomes = outcomes_by_pair[(first_id, second_id)]
        match_count = outcomes["matches"]
        if match_count:
            first_wins = outcomes["first_wins"]
            draws = outcomes["draws"]
            first_losses = outcomes["first_losses"]
            print(
                f"Record across {match_count} eligible head-to-head match(es):"
            )
            print(
                f"  {first_name} [{first_display_id}]: "
                f"W {first_wins} ({first_wins / match_count:.1%}), "
                f"D {draws} ({draws / match_count:.1%}), "
                f"L {first_losses} ({first_losses / match_count:.1%})"
            )
            print(
                f"  {second_name} [{second_display_id}]: "
                f"W {first_losses} ({first_losses / match_count:.1%}), "
                f"D {draws} ({draws / match_count:.1%}), "
                f"L {first_wins} ({first_wins / match_count:.1%})"
            )

        for report in reversed(reports[-20:]):
            score_one, score_two = report["scores"]
            print(
                f"\n{report['match_date'] or 'Date unknown'} | {report['parsedlog']} | "
                f"Final score: {score_one}-{score_two} | {report['url']}"
            )
            if score_one > score_two:
                results = ("WIN", "LOSE")
            elif score_one < score_two:
                results = ("LOSE", "WIN")
            else:
                results = ("DRAW", "DRAW")
            for team_number in (1, 2):
                _print_game_team(report, team_number, results[team_number - 1])


def _print_game_team(report: dict[str, Any], team_number: int, result: str) -> None:
    players = report[f"team{team_number}_players"]
    before = report[f"team{team_number}_before"]
    after = report[f"team{team_number}_after"]
    total_before = report[f"team{team_number}_rating_total_before"]
    total_after = report[f"team{team_number}_rating_total_after"]
    probability = report.get(f"team{team_number}_win_probability")
    probability_label = (
        f", win probability {probability:.1%}" if probability is not None else ""
    )
    print(
        f"  [{result}] Team {team_number} "
        f"(rating total {total_before:.1f} -> {total_after:.1f}"
        f"{probability_label}):"
    )
    for identity, name, player_id in players:
        shown_id = player_id or "no ID"
        print(f"    {name} [{shown_id}]: {before[identity]:.1f} -> {after[identity]:.1f}")


def print_recent_inhouse_games(reports: list[dict[str, Any]]) -> None:
    print("\n## 🏆 Recent Inhouse Games")
    if not reports:
        print("No eligible 4v4 Inhouse games found.")
        return
    for report in reports:
        score_one, score_two = report["scores"]
        if score_one > score_two:
            results = ("🟩 WIN", "🟥 LOSS")
        elif score_one < score_two:
            results = ("🟥 LOSS", "🟩 WIN")
        else:
            results = ("🟨 DRAW", "🟨 DRAW")
        print(
            f"\n### {report['match_date'] or 'Date unknown'}"
        )
        team_one_won = score_one > score_two
        team_two_won = score_two > score_one
        if score_one == score_two:
            team_one_color = team_two_color = "\x1b[1;33m"
        else:
            team_one_color = "\x1b[1;32m" if team_one_won else "\x1b[1;31m"
            team_two_color = "\x1b[1;32m" if team_two_won else "\x1b[1;31m"
        reset = "\x1b[0m"
        print("```ansi")
        print(
            f"{team_one_color}{'TEAM 1':<20}{reset}"
            f"{team_two_color}{'TEAM 2':>20}{reset}"
        )
        score_one_label = f"{score_one} 🏁" if team_one_won else str(score_one)
        score_two_label = f"{score_two} 🏁" if team_two_won else str(score_two)
        print(
            f"{team_one_color}{score_one_label:<20}{reset}"
            f"{team_two_color}{score_two_label:>20}{reset}"
        )
        print("```")
        print(report["url"])
        for team_number in (1, 2):
            players = report[f"team{team_number}_players"]
            before = report[f"team{team_number}_before"]
            after = report[f"team{team_number}_after"]
            total_before = report[f"team{team_number}_rating_total_before"]
            total_after = report[f"team{team_number}_rating_total_after"]
            probability = report[f"team{team_number}_win_probability"]
            print(
                f"**{results[team_number - 1]} · Team {team_number}** — "
                f"Win probability **{probability:.1%}** · "
                f"Team rating {total_before:.0f} → {total_after:.0f}"
            )
            name_width = max(4, *(len(name) for _, name, _ in players))
            change_header = "RATING CHANGE (BEFORE → AFTER; DELTA)"
            print("```text")
            print(f"{'PLAYER':<{name_width}}  {change_header:>{len(change_header)}}")
            print(f"{'-' * name_width}  {'-' * len(change_header)}")
            for identity, name, _player_id in players:
                adjustment = after[identity] - before[identity]
                change = (
                    f"{before[identity]:.0f} → {after[identity]:.0f} "
                    f"({adjustment:+.0f})"
                )
                print(f"{name:<{name_width}}  {change}")
            print("```")
        print("\n---")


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
            "after seeding ratings from all history, replay the most recent X eligible "
            "4v4 games in chronological order"
        ),
    )
    parser.add_argument(
        "--rating-system",
        choices=("elo", "trueskill"),
        default="elo",
        help="rating algorithm to use (default: elo)",
    )
    parser.add_argument(
        "--show-stat-pages",
        action="store_true",
        help="include the stat-page links column in the main rankings table",
    )
    args = parser.parse_args()
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        ranking, stats, versus_reports, versus_labels, versus_outcomes, inhouse_reports = rank_database(
            database_path,
            deduplicate_player_ids=args.deduplicate_player_ids == "true",
            last_games=args.last_games,
            rating_system=args.rating_system,
        )
    except (sqlite3.Error, ValueError) as error:
        parser.error(f"Could not rank database {database_path}: {error}")

    print(
        f"Games: {stats['games_rated']} rated, "
        f"{stats['games_skipped']} skipped (not 4v4 after de-duplication), "
        f"{stats['games_total']} total."
    )
    if args.rating_system == "elo":
        print(f"Rating system: Elo; starts at {INITIAL_ELO:.0f}; K={K_FACTOR:.0f}.")
    else:
        print("Rating system: TrueSkill; ranking uses conservative skill (mu - 3*sigma).")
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
        print_versus_reports(versus_reports, versus_labels, versus_outcomes)
        print_recent_inhouse_games(inhouse_reports)
        return 0

    games_header = "Games recent/all-time" if args.last_games is not None else "Games"
    rating_header = "Elo" if args.rating_system == "elo" else "TrueSkill (mu-3*sigma)"
    headers = ("Rank", rating_header, games_header, "Player names", "Player ID")
    if args.show_stat_pages:
        headers += ("Example stat page",)
    output_rows = [
        (
            str(player["rank"]),
            f"{player['rating']:.1f}",
            (
                f"{player['games_in_last_x']}/{player['games_played']}"
                if args.last_games is not None
                else str(player["games_played"])
            ),
            _truncate_player_names(player["player_name"]),
            player["player_ids"] or "(no ID)",
        ) + ((player["example_stat_pages"] or "(unavailable)",)
             if args.show_stat_pages else ())
        for player in ranking
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in output_rows))
        for index in range(len(headers))
    ]
    widths[3] = PLAYER_NAMES_MAX_LENGTH
    print()
    header_line = (
        f"{headers[0]:>{widths[0]}}  {headers[1]:>{widths[1]}}  "
        f"{headers[2]:>{widths[2]}}  {headers[3]:<{widths[3]}}  "
        f"{headers[4]:<{widths[4]}}"
    )
    if args.show_stat_pages:
        header_line += f"  {headers[5]}"
    print(header_line)
    print("  ".join("-" * width for width in widths))
    for row in output_rows:
        line = (
            f"{row[0]:>{widths[0]}}  {row[1]:>{widths[1]}}  {row[2]:>{widths[2]}}  "
            f"{row[3]:<{widths[3]}}  {row[4]:<{widths[4]}}"
        )
        if args.show_stat_pages:
            line += f"  {row[5]}"
        print(line)
    print_versus_reports(versus_reports, versus_labels, versus_outcomes)
    print_recent_inhouse_games(inhouse_reports)
    return 0


def _most_common_name(counts: Counter[str]) -> str | None:
    if not counts:
        return None
    return min(counts, key=lambda name: (-counts[name], name.casefold(), name))


def _truncate_player_names(value: str) -> str:
    if len(value) <= PLAYER_NAMES_MAX_LENGTH:
        return value
    return value[:PLAYER_NAMES_MAX_LENGTH - 3].rstrip() + "..."


if __name__ == "__main__":
    raise SystemExit(main())
