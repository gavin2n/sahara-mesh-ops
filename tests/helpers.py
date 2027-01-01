from fastapi.testclient import TestClient


class AuthedTestClient(TestClient):
    """TestClient that sends the app's access token with every request."""

    def __init__(self, app, **kwargs):
        super().__init__(app, headers={"Authorization": f"Bearer {app.state.auth_token}"}, **kwargs)
