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

The game-record source and format have not yet been specified. For a JSON API,
`urllib.request` and `json` can fetch a response without an additional library:

```python
import json
from urllib.request import urlopen

with urlopen("https://example.com/game-records", timeout=30) as response:
    data = json.load(response)
```

Replace the example URL with the actual provider's endpoint and handle its
authentication and response format as needed. For example, a JSON response can
be saved as a snapshot and counted with SQLite:

```python
import json
import sqlite3

with sqlite3.connect("games.sqlite3") as connection:
    connection.execute("CREATE TABLE IF NOT EXISTS snapshots (payload TEXT NOT NULL)")
    connection.execute("INSERT INTO snapshots (payload) VALUES (?)", (json.dumps(data),))
    print(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])
```

The count is the number of saved responses, not necessarily the number of games.
Local database files are ignored by Git.

## Tests

```sh
python -m unittest discover -s tests -v
```
