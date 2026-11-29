"""Temporary Flightbook databases for integration tests."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app import app
import db


@contextmanager
def temporary_database():
    """Initialize an isolated database and restore the app configuration on exit."""
    with TemporaryDirectory() as directory, patch.dict(
        app.config, TESTING=True, SECRET_KEY="test-only", DATABASE=str(Path(directory) / "test.db")
    ):
        with app.app_context():
            db.init_db()
        yield
