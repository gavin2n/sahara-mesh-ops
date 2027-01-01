import pytest


@pytest.fixture(autouse=True)
def _access_env(monkeypatch):
    monkeypatch.setenv("SAHARA_AUTH_TOKEN", "test-auth-token")
    monkeypatch.setenv("SAHARA_ALLOWED_HOSTS", "testserver")
