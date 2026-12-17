"""Opt-in live integration check for one Hampalyzer Inhouse match.

Run from the repository root with:
    python -m unittest discover -s tests -p integration_hampalyzer.py -v
"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tfc_player_rankings.hampalyzer_scraper import (  # noqa: E402
    fetch_match_details,
    inhouse_games,
    initialize_database,
    save_game,
)


class HampalyzerLiveIntegrationTest(unittest.TestCase):
    def test_download_and_print_one_inhouse_game(self) -> None:
        metadata = next(inhouse_games(), None)
        self.assertIsNotNone(metadata, "No Inhouse games were returned by Hampalyzer")
        assert metadata is not None

        parsedlog = metadata.get("parsedlog")
        self.assertIsInstance(parsedlog, str)
        self.assertTrue(parsedlog)

        score1, score2, players = fetch_match_details(parsedlog)

        # Exercise the same SQLite write path as the scraper, without creating a
        # persistent database file during this live sanity check.
        with sqlite3.connect(":memory:") as connection:
            initialize_database(connection)
            save_game(connection, metadata, score1, score2, players)
            game = connection.execute(
                """SELECT parsedlog, match_date, parsed_date, map, server,
                          num_players, url, team1_score, team2_score
                   FROM games"""
            ).fetchone()
            saved_players = connection.execute(
                """SELECT team_number, player_name, player_id
                   FROM players WHERE parsedlog = ?
                   ORDER BY team_number, player_name""",
                (parsedlog,),
            ).fetchall()

        print("\nData that would be committed to SQLite:")
        print(json.dumps({
            "game": {
                "parsedlog": game[0],
                "match_date": game[1],
                "parsed_date": game[2],
                "map": game[3],
                "server": game[4],
                "num_players": game[5],
                "url": game[6],
                "team1_score": game[7],
                "team2_score": game[8],
            },
            "players": [
                {
                    "team_number": team_number,
                    "player_name": player_name,
                    "player_id": player_id,
                }
                for team_number, player_name, player_id in saved_players
            ],
        }, indent=2, ensure_ascii=False))

        self.assertGreater(len(players), 2, "Expected more than one player per team")
        self.assertTrue(any(team_number == 1 for team_number, _, _ in players))
        self.assertTrue(any(team_number == 2 for team_number, _, _ in players))
        self.assertTrue(all(
            not player_id or (player_id.startswith("p") and not player_id.endswith(".html"))
            for _, _, player_id in players
        ))


if __name__ == "__main__":
    unittest.main(verbosity=2)
