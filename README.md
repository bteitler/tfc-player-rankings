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

The scraper and database tools use Python's standard library. The optional
TrueSkill ranking mode uses the `trueskill` package, installed by `pip install
-e .`.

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
player name, team number, and linked ID (for example, `p3613037`). Stat page
URLs append `.html` to this ID. To list a game's scores and rosters with IDs:

```sql
SELECT g.parsedlog, g.team1_score, g.team2_score,
       p.team_number, p.player_name, p.player_id
FROM games AS g
JOIN players AS p USING (parsedlog)
ORDER BY g.match_date, p.team_number, p.player_name;
```

Run that query with SQLite's command line, or use Python's built-in `sqlite3`
module to iterate over the rows offline.

To migrate IDs in an existing database that still include `.html`, run:

```sh
python -m tfc_player_rankings.patch_database
```

It strips a trailing `.html` from `players.player_id` values and is safe to
run more than once. Use `--db path/to/games.sqlite3` to choose another file.

To rank players using only 4v4 games, run:

```sh
python -m tfc_player_rankings.player_ranker
```

Select TrueSkill instead of the default Elo algorithm with:

```sh
python -m tfc_player_rankings.player_ranker --rating-system trueskill
```

TrueSkill tracks both a skill mean and uncertainty; the table ranks players by
the conservative estimate `mu - 3*sigma`. Install or refresh the project with
`python -m pip install -e .` to install the TrueSkill dependency.

By default, the ranker merges IDs when both have used any same normalized name
at least seven times in eligible 4v4 games. These matches are merged
transitively through shared names. To disable name-based ID merging:

```sh
python -m tfc_player_rankings.player_ranker --deduplicate false
```

To emphasize recent results, seed ratings from the complete history and then
re-apply the latest 50 eligible 4v4 matches from oldest to newest:

```sh
python -m tfc_player_rankings.player_ranker --last-games 50
```

`--last-games X` counts eligible 4v4 matches (after player-ID de-duplication).
The second pass intentionally applies those results again on top of the
all-history ratings; the displayed games-played counts are not doubled. In this
mode, the Games column shows `recent/all-time` appearances (for example,
`8/42`). The 15-game display threshold continues to use the all-time count.

Head-to-head reports are configured in `player_ranker.py` by adding Player ID
pairs to `VERSUS_PLAYER_ID_PAIRS`, for example
`[("p123", "p456"), ("p789", "p012")]`. Each report lists up to the 20 most
recent eligible 4v4 matches where the IDs were on opposing teams, with full
rosters, each player's pre-game and post-game rating, each team's rating total,
and a link to the match page. They also show each player's win/draw/loss percentages
across all opposing-team matches in the active pass. Titles show each player's
common name and ID; teams are marked `[WIN]`, `[LOSE]`, or `[DRAW]`.
When `--last-games` is used, reports come from the replay pass and show ratings
immediately before and after that replayed match.

The tool reads `hampalyzer.sqlite3` without changing it. In the default Elo
mode, it processes games oldest first, starts every player at 1500 Elo,
calculates each team's rating as the average of its four players, and applies a
standard Elo expected-score update with K=40 after each result. All four
players on a team receive the same rating adjustment. TrueSkill mode instead
updates individual skill means and uncertainties from the team result. Games
without exactly four distinct players on each side are skipped. The output
includes each player's number of rated games and their
most frequently used in-game name (alphabetical order breaks frequency ties),
and lists all associated Player IDs. The main ranking table omits stat-page
links by default; add `--show-stat-pages` to include them. Before rating, account
IDs that share any normalized in-game name, used at least seven times by each
ID, are merged transitively; the merged row lists every associated ID and its
example stat page, newest first. The name
column shows up to three most common names in `Primary (aka Alternate, ...)`
format, truncated with `...` at 40 characters. Only players with at least 15
rated 4v4 games appear in the final ranking. Use `--db path/to/games.sqlite3`
to select another database.

The name `lastpick` is excluded from account de-duplication because it is
shared and does not reliably identify one player. It still appears normally
in player names and statistics.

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
