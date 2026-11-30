import os

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")

import pytest
from fastapi.testclient import TestClient

from app import admin, web
from app.accounts_web_service import app as accounts_web_app
from app.api import composters
from app.domain import storage
from app.database import Base, SessionLocal, engine
from app.main import app
from app.ml_web_service import app as ml_web_app
from app.models import Composter, Role, User
from app.rate_limit import RateLimitMiddleware
from app.security import hash_password

@pytest.fixture(autouse=True)
def database(monkeypatch):
    middleware = app.middleware_stack
    while middleware is not None:
        if isinstance(middleware, RateLimitMiddleware):
            with middleware._lock:
                middleware._events.clear()
        middleware = getattr(middleware, "app", None)

    def fake_store_photo(file):
        return f"test/deposits/{file.filename or 'photo.jpg'}"

    monkeypatch.setattr(admin, "store_photo", fake_store_photo)
    monkeypatch.setattr(composters, "store_photo", fake_store_photo)
    monkeypatch.setattr(storage, "presigned_url", lambda key: f"http://example.test/{key}")
    monkeypatch.setattr(web, "firmware_rows", lambda: [])
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        db.add_all([
            User(id="user-1", email="user@example.com", password_hash=hash_password("Password1!"), role=Role.USER),
            User(id="mod-1", email="moderator@example.com", password_hash=hash_password("Password1!"), role=Role.MODERATOR),
            User(id="admin-1", email="admin@example.com", password_hash=hash_password("Password1!"), role=Role.ADMIN),
            User(id="engineer-1", email="engineer@example.com", password_hash=hash_password("Password1!"), role=Role.ENGINEER),
            Composter(id="composter-1", name="Test", device_id="device-1", latitude=55.75, longitude=37.61, radius_m=200, secret="test-secret"),
        ])
        db.commit()
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    with TestClient(app) as value:
        yield value


@pytest.fixture
def ml_client():
    with TestClient(ml_web_app) as value:
        yield value


@pytest.fixture
def accounts_client():
    with TestClient(accounts_web_app) as value:
        yield value


def token(client, email="user@example.com"):
    response = client.post("/auth/login", json={"email": email, "password": "Password1!"})
    return response.json()["access_token"]
