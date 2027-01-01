from fastapi.testclient import TestClient


class AuthedTestClient(TestClient):
    """Compatibility alias for TestClient (local token auth is disabled)."""

    pass
