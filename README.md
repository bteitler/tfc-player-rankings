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

Print parsed log links for every game in the **Inhouse** server column:

```sh
python -m tfc_player_rankings.hampalyzer_scraper
```

Run it from the repository root after installing the package (or set
`PYTHONPATH=src` when running directly from a checkout). It follows the
Hampalyzer logs API pagination and prints one absolute URL per matching game.

The scraper only prints links; it does not save game data locally.

## Tests

```sh
python -m unittest discover -s tests -v
```
