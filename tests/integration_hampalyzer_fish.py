"""Live parser check for the Inhouse match containing an ASCII-art fish name.

Run from the repository root with:
    python -m unittest discover -s tests -p integration_hampalyzer_fish.py -v
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tfc_player_rankings.hampalyzer_scraper import (  # noqa: E402
    fetch_match_details,
    parse_match_details,
)


FISH_MATCH = "Inhouse-2025-Jul-28-24-18"
FISH_NAME = "<'{{{><"


class HampalyzerFishNameIntegrationTest(unittest.TestCase):
    def test_encoded_fish_name_fragments_remain_one_roster_entry(self) -> None:
        html = f"""<h2>Final score: 1 – 2</h2>
        <div>Team A — <a href="p3613037.html">&lt;'{{{{{{&gt;&lt;</a></div>
        <div>Team B — <a href="p3613038.html">opponent</a></div>
        <h3>Offense</h3>"""
        _, _, players = parse_match_details(html, "synthetic-fish-check")
        self.assertEqual(players, [(1, FISH_NAME, "p3613037"),
                                   (2, "opponent", "p3613038")])

    def test_fish_name_does_not_break_roster_parsing(self) -> None:
        team1_score, team2_score, players = fetch_match_details(FISH_MATCH)
        print("\nParsed fish-name match:")
        print(json.dumps({
            "parsedlog": FISH_MATCH,
            "team1_score": team1_score,
            "team2_score": team2_score,
            "players": [
                {
                    "team_number": team_number,
                    "player_name": player_name,
                    "player_id": player_id,
                }
                for team_number, player_name, player_id in players
            ],
        }, indent=2, ensure_ascii=False))

        fish_players = [player for player in players if player[1] == FISH_NAME]
        self.assertTrue(fish_players, f"Expected to find the fish player {FISH_NAME!r}")
        self.assertTrue(any(team == 1 for team, _, _ in players))
        self.assertTrue(any(team == 2 for team, _, _ in players))
        self.assertTrue(all(not player_id.endswith(".html") for _, _, player_id in players))


if __name__ == "__main__":
    unittest.main(verbosity=2)
