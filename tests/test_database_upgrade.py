"""Upgrade a populated diary created with reusable integer keys."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import app
import db


class DatabaseUpgradeTest(unittest.TestCase):
    """Keep old links, relationships, and the new ID sequences across initialization."""

    def test_upgrade_existing_diary(self):
        """Explicit nonconsecutive IDs and dependent data survive a repeatable upgrade."""
        with TemporaryDirectory() as directory, patch.dict(
            app.config, DATABASE=str(Path(directory) / "legacy.db")
        ), app.app_context():
            with app.open_resource("schema.sql", mode="r") as source:
                legacy_schema = source.read().replace(" PRIMARY KEY AUTOINCREMENT", " PRIMARY KEY")
            connection = db.get_connection()
            connection.executescript(legacy_schema)
            connection.executescript("""
                INSERT INTO users (id, username, password_hash) VALUES (3, 'Traveller', 'fixture');
                INSERT INTO flights (id, user_id, departure_date, departure_code, arrival_code)
                    VALUES (7, 3, '2025-01-01', 'HEL', 'AMS'), (24, 3, '2025-02-01', 'AMS', 'HEL');
                INSERT INTO flight_reviews (flight_id, overall_rating, review)
                    VALUES (24, 5, 'Great service');
                INSERT INTO comments (id, flight_id, user_id, body, created_at)
                    VALUES (36, 24, 3, 'Great trip', '2025-02-02 08:00:00');
            """)
            db.init_db()
            self.assertEqual([row[0] for row in db.query("SELECT id FROM flights ORDER BY id")],
                             [7, 24])
            self.assertEqual(tuple(db.query("SELECT flight_id, overall_rating, review "
                                            "FROM flight_reviews")[0]), (24, 5, "Great service"))
            self.assertEqual(tuple(db.query("SELECT id, flight_id, user_id, body, created_at "
                                            "FROM comments")[0]),
                             (36, 24, 3, "Great trip", "2025-02-02 08:00:00"))
            db.execute("DELETE FROM flights WHERE id = 24")
            self.assertFalse(db.query("SELECT id FROM comments"))
            self.assertFalse(db.query("SELECT flight_id FROM flight_reviews"))
            db.init_db()
            flight_id = db.execute("""INSERT INTO flights
                (user_id, departure_date, departure_code, arrival_code)
                VALUES (3, '2025-03-01', 'HEL', 'AMS')""")
            self.assertGreater(flight_id, 24)
            self.assertGreater(db.execute("INSERT INTO comments (flight_id, user_id, body) "
                                          "VALUES (?, 3, 'Another trip')", [flight_id]), 36)
            self.assertFalse(db.query("PRAGMA foreign_key_check"))
