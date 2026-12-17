import json
import sqlite3
import unittest


class WorkspaceTest(unittest.TestCase):
    def test_sqlite_json_round_trip(self):
        record = {"game": "example", "score": 3}
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE TABLE records (payload TEXT NOT NULL)")
            connection.execute(
                "INSERT INTO records (payload) VALUES (?)", (json.dumps(record),)
            )
            (payload,) = connection.execute("SELECT payload FROM records").fetchone()
            (count,) = connection.execute("SELECT COUNT(*) FROM records").fetchone()

        self.assertEqual(json.loads(payload), record)
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
