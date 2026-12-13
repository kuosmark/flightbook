"""SQLite connections and schema initialization."""

from contextlib import closing
import csv
import sqlite3
import unicodedata

from flask import current_app, g


def airport_search_text(value):
    """Ignore case and accents when matching cities and airport names."""
    if value.isascii():
        return value.casefold()
    text = unicodedata.normalize("NFD", value.casefold())
    return "".join(char for char in text if not unicodedata.combining(char))


def get_connection():
    """Reuse one connection for the current application context."""
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        # SQLite's built-in lower() only handles ASCII.
        g.db.create_function("casefold", 1, str.casefold, deterministic=True)
        g.db.create_function("airport_search_text", 1, airport_search_text, deterministic=True)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_connection(_error=None):
    """Close the connection at the end of the application context."""
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


# Columns copied when upgrading diaries created before public IDs used AUTOINCREMENT.
DIARY_COLUMNS = {
    "flights": "id, user_id, departure_date, departure_code, arrival_code, airline, "
              "flight_number, aircraft, seat, cabin_id, purpose_id",
    "comments": "id, flight_id, user_id, body, created_at",
}


def initialize_schema():
    """Install the schema and upgrade existing public IDs in a single transaction."""
    with current_app.open_resource("schema.sql", mode="r") as source:
        schema = source.read()

    # On this dedicated connection, dropping the old flights table must not cascade
    # into reviews or comments. Check the restored relationships before committing.
    with closing(sqlite3.connect(current_app.config["DATABASE"], autocommit=True)) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")
        legacy_tables = connection.execute(
            """SELECT name FROM sqlite_schema WHERE type = 'table'
               AND name IN ('flights', 'comments') AND instr(upper(sql), 'AUTOINCREMENT') = 0"""
        ).fetchall()
        for (table,) in legacy_tables:
            columns = DIARY_COLUMNS[table]
            connection.execute(f"CREATE TEMP TABLE saved_{table} AS SELECT {columns} FROM {table}")
            connection.execute(f"DROP TABLE {table}")

        connection.executescript(schema)
        for (table,) in legacy_tables:
            columns = DIARY_COLUMNS[table]
            connection.execute(
                f"INSERT INTO {table} ({columns}) SELECT {columns} FROM saved_{table}"
            )

        if legacy_tables and connection.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("The diary contains a broken database reference.")
        connection.execute("COMMIT")


def init_db():
    """Create missing tables and load the airport snapshot without deleting user data."""
    initialize_schema()

    with open(current_app.root_path + "/data/airports.csv", encoding="utf-8", newline="") as source:
        rows = csv.DictReader(source)
        with get_connection() as connection:
            connection.executemany(
                """INSERT INTO airports (id, iata_code, name, municipality, iso_country)
                   VALUES (:id, :iata_code, :name, :municipality, :iso_country)
                   ON CONFLICT(id) DO UPDATE SET iata_code = excluded.iata_code,
                   name = excluded.name, municipality = excluded.municipality,
                   iso_country = excluded.iso_country""", rows)


def query(sql, parameters=()):
    """Return rows from a parameterized query."""
    return get_connection().execute(sql, parameters).fetchall()


def execute(sql, parameters=()):
    """Commit a write and return the inserted row ID."""
    connection = get_connection()
    with connection:
        cursor = connection.execute(sql, parameters)
    return cursor.lastrowid
