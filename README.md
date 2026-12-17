# tfc-player-rankings

Python workspace for analyzing in-house player rankings.

## Setup

Requires Python 3.9 or later with SQLite support. Create a virtual environment
and install the package:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

The workspace uses the Python standard library for HTTP, JSON, SQLite, and
tests; no runtime dependencies are required.

## Working with game data

Download games in the **Inhouse** server column to a local SQLite database:

```sh
python -m tfc_player_rankings.hampalyzer_scraper
```

This creates `hampalyzer.sqlite3` in the current directory. It follows the
Hampalyzer logs API pagination, fetches each parsed match page, saves the
metadata, final score, and roster, and prints each match URL to stdout. Each
game is committed as it is downloaded, so completed games remain available if
a later request fails. A game that cannot be fetched, parsed, or saved is
reported and skipped; a final summary gives the failed count and percentage.
Games already present in the database are skipped without fetching their
parsed match pages again. Player names that do not match a player link are
still saved with an empty `player_id`, and the progress output counts these.
Team 1 in the database is Team A on Hampalyzer; Team 2 is Team B. Choose
another database path with `--db path/to/games.sqlite3`.

The database has `games` and `players` tables. Each player row includes the
player name, team number, and linked ID (for example, `p3613037.html`). To list
a game's scores and rosters with IDs:

```sql
SELECT g.parsedlog, g.team1_score, g.team2_score,
       p.team_number, p.player_name, p.player_id
FROM games AS g
JOIN players AS p USING (parsedlog)
ORDER BY g.match_date, p.team_number, p.player_name;
```

Run that query with SQLite's command line, or use Python's built-in `sqlite3`
module to iterate over the rows offline.

To sanity check one live Inhouse game without creating a database file, run
the opt-in integration test:

```sh
python -m unittest discover -s tests -p integration_hampalyzer.py -v
```

It prints the game row and player rows that would be saved. This test makes
live requests to Hampalyzer and is excluded from the normal test discovery.

To check the known ASCII-art fish name in its specific match, run:

```sh
python -m unittest discover -s tests -p integration_hampalyzer_fish.py -v
```

That test fetches just the match page for `Inhouse-2025-Jul-28-24-18` and prints
the parsed score, players, and any IDs found.

## Tests

```sh
python -m unittest discover -s tests -v
```
