import os
import tempfile
from pathlib import Path

import pytest

# Always use an isolated local database, regardless of developer credentials.
_TEST_DIR = tempfile.TemporaryDirectory()
os.environ.update({
    "SUPABASE_DB_URL": (
        "postgresql://postgres:postgres@localhost:5432/foundit_test"
        if os.getenv("FOUNDIT_TEST_POSTGRES") == "1"
        else f"sqlite:///{Path(_TEST_DIR.name) / 'test.db'}"
    ),
    "FLASK_SECRET_KEY": "test-only-not-a-production-secret-" * 2,
    "SUPABASE_URL": "https://example.invalid",
    "SUPABASE_KEY": "test-only-key",
    "MAIL_USERNAME": "test@example.invalid",
    "MAIL_PASSWORD": "test-only-password",
    "PUBLIC_BASE_URL": "http://localhost",
    "SESSION_COOKIE_SECURE": "false",
})
from Main import app
from models import Base, engine, SessionLocal, User, Category
from werkzeug.security import generate_password_hash


@pytest.fixture(autouse=True)
def database():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal.begin() as db:
        db.add_all([
            User(username="seller", email="seller@example.invalid", password=generate_password_hash("test-password"), is_confirmed=True),
            User(username="buyer", email="buyer@example.invalid", password=generate_password_hash("test-password"), is_confirmed=True),
            User(username="other", email="other@example.invalid", password=generate_password_hash("test-password"), is_confirmed=True),
            Category(name="Books", type="marketplace"),
            Category(name="Books", type="lost_found"),
        ])
    app.config.update(TESTING=True, MAIL_SUPPRESS_SEND=True, WTF_CSRF_ENABLED=True)
    app.extensions["mail"].suppress = True
    yield
    engine.dispose()


@pytest.fixture
def client():
    return app.test_client()
