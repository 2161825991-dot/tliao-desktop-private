import os
from pathlib import Path

os.environ["TLIAO_ENV"] = "test"
os.environ["TLIAO_DATABASE_URL"] = "sqlite:///./var/relay-test.db"
os.environ["TLIAO_JWT_SECRET"] = "test-jwt-secret-" + "x" * 40
os.environ["TLIAO_CODE_PEPPER"] = "test-code-pepper-" + "y" * 40
os.environ["TLIAO_PUSH_SECRET"] = "test-push-secret-" + "z" * 40
os.environ["TLIAO_DEV_EXPOSE_EMAIL_CODE"] = "true"

import pytest
from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app, code_store


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    for name in ("values", "rate", "attempts"):
        value = getattr(code_store, name, None)
        if value is not None:
            value.clear()
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    with TestClient(app) as value:
        yield value
