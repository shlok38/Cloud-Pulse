"""Shared pytest fixtures."""

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_current_user, get_db
from tests.test_api import ADMIN


@pytest.fixture
def client_with():
    """client_with(fake_db, user=ADMIN) -> TestClient with the database and user overridden."""
    def make(db, user=ADMIN):
        app.dependency_overrides[get_db] = lambda: db
        if user is not None:
            app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)  # no "with": lifespan (real DB/Kafka) is not started
    yield make
    app.dependency_overrides.clear()
