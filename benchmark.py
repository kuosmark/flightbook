"""Compare Flightbook profile response times with and without flights_user_date."""

from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import platform
import random
import re
import secrets
from shutil import copyfile
import sqlite3
from statistics import quantiles
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from app import app
import db
import flights

TRAVELLERS = 1_000
FLIGHTS_PER_TRAVELLER = 100
FLIGHT_COUNT = TRAVELLERS * FLIGHTS_PER_TRAVELLER
AIRPORTS = ("AMS", "ARN", "BCN", "BER", "CDG", "CPH", "DUB", "FCO",
            "FRA", "HEL", "LHR", "LIS", "MAD", "OSL", "VIE", "ZRH")
PROFILE = "/travellers/Traveller1"
WARMUPS = 3
SAMPLES = 20


class BenchmarkDate(date):
    """Keep the profile's current year aligned with the generated flights."""

    @classmethod
    def today(cls):
        """Return the last day in the benchmark's date range."""
        return cls(2026, 12, 1)


def flight_rows(rng):
    """Interleave diaries while giving each traveller the same number of flights."""
    owners = list(range(1, TRAVELLERS + 1)) * FLIGHTS_PER_TRAVELLER
    rng.shuffle(owners)
    last_day = BenchmarkDate.today()
    for owner in owners:
        departure, arrival = rng.sample(AIRPORTS, 2)
        day = last_day - timedelta(days=rng.randrange(3650))
        yield owner, day.isoformat(), departure, arrival


def seed_database(path):
    """Build the indexed diary and return the expected history for Traveller1."""
    rng = random.Random(42)
    app.config["DATABASE"] = path
    with app.app_context():
        db.init_db()
        with db.get_connection() as connection:
            connection.executemany(
                "INSERT INTO users (id, username, password_hash) VALUES (?, ?, '')",
                ((i, f"Traveller{i}") for i in range(1, TRAVELLERS + 1)))
            connection.executemany(
                """INSERT INTO flights (user_id, departure_date, departure_code, arrival_code)
                   VALUES (?, ?, ?, ?)""", flight_rows(rng))
            connection.executemany(
                "INSERT INTO flight_reviews (flight_id, overall_rating) VALUES (?, ?)",
                ((i, rng.randint(1, 5)) for i in range(1, FLIGHT_COUNT + 1, 2)))
        rows = db.query("""SELECT id FROM flights WHERE user_id = 1
                           ORDER BY departure_date DESC, id DESC""")
        return [str(row["id"]) for row in rows]


def check_profile(client, expected_ids):
    """Check both pages and explain the actual history query outside the timed runs."""
    pages = []
    with app.app_context():
        statements = []
        db.get_connection().set_trace_callback(statements.append)
        for number, path in enumerate((PROFILE, PROFILE + "?page=2")):
            response = client.get(path)
            html = response.get_data(as_text=True)
            ids = re.findall(r'id="flight-(\d+)"', html)
            start = number * flights.PAGE_SIZE
            if response.status_code != 200 or ids != expected_ids[start:start + flights.PAGE_SIZE]:
                raise RuntimeError(f"Unexpected flight history on {path}")
            pages.append(html)
        history = next((sql for sql in statements if sql.startswith(flights.FLIGHT_SELECT)), None)
        if history is None:
            raise RuntimeError(f"Missing flight history query in the SQLite trace for {PROFILE}")
        for row in db.query("EXPLAIN QUERY PLAN " + history):
            print(" ", row["detail"])
    return pages


def measure(client, databases):
    """Time one full profile request per database, alternating which goes first."""
    samples = {label: [] for label in databases}
    for iteration in range(WARMUPS + SAMPLES):
        order = databases if iteration % 2 == 0 else reversed(databases)
        for label in order:
            app.config["DATABASE"] = databases[label]
            start = perf_counter()
            response = client.get(PROFILE)
            elapsed_ms = (perf_counter() - start) * 1000
            if response.status_code != 200:
                raise RuntimeError(f"Profile returned HTTP {response.status_code}")
            if iteration >= WARMUPS:
                samples[label].append(elapsed_ms)
    return samples


@patch("app.date", BenchmarkDate)
def main():
    """Run on two temporary copies of the same data, differing only by one index."""
    with TemporaryDirectory() as directory, patch.dict(
        app.config, TESTING=True, SECRET_KEY=secrets.token_bytes(32)
    ):
        indexed = Path(directory) / "indexed.db"
        baseline = Path(directory) / "baseline.db"
        expected_ids = seed_database(indexed)
        copyfile(indexed, baseline)
        with closing(sqlite3.connect(baseline)) as connection:
            connection.execute("DROP INDEX flights_user_date")

        print(f"Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}")
        print(f"{TRAVELLERS:,} travellers, {FLIGHT_COUNT:,} flights, {PROFILE}")
        databases = {"Without index": baseline, "With index": indexed}
        client = app.test_client()
        pages = {}
        for label, path in databases.items():
            print(label)
            app.config["DATABASE"] = path
            pages[label] = check_profile(client, expected_ids)
        if pages["Without index"] != pages["With index"]:
            raise RuntimeError("The two databases rendered different profiles")

        print(f"Pages 1 and 2 match. Timing page 1 ({WARMUPS} warm-ups, {SAMPLES} samples each).")
        for label, times in measure(client, databases).items():
            lower, median, upper = quantiles(times, method="inclusive")
            print(f"{label}: median {median:.2f} ms, middle 50% {lower:.2f}–{upper:.2f} ms")


if __name__ == "__main__":
    main()
