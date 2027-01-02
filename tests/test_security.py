"""Host and Origin checks for HTTP routes and /ws (no login token required)."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app

LAN_HOST = "192.168.1.10:8765"


@pytest.fixture
def app(tmp_path: Path):
    application = create_app(data_dir=tmp_path)
    with TestClient(application):
        yield application


def test_same_origin_and_foreign_origin(app):
    client = TestClient(app)
    assert client.get("/api/status").status_code == 200
    assert client.get("/api/status", headers={"Origin": "http://testserver"}).status_code == 200
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400

    psk = client.get("/api/blueprint").json()["blueprint"]["convoy_psk"]
    for origin in ("http://evil.example", "null", "http://testserver:9999"):
        headers = {"Origin": origin}
        assert client.get("/api/secrets/export", headers=headers).status_code == 403
        assert client.post("/api/blueprint/generate-psk", headers=headers).status_code == 403
    assert client.get("/api/secrets/export", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert client.get("/api/blueprint").json()["blueprint"]["convoy_psk"] == psk
    assert client.get("/").headers["x-frame-options"] == "DENY"

    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Origin": "http://evil.example"}):
            pass


def test_lan_client_works_without_login_and_enforces_origin(app):
    client = TestClient(app, base_url=f"http://{LAN_HOST}", client=("192.168.1.50", 5000))
    assert client.get("/").status_code == 200
    assert client.get("/api/status").status_code == 200
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/api/status", headers={"Origin": "http://evil.example"}).status_code == 403
    with client.websocket_connect("/ws", headers={"host": LAN_HOST}) as ws:
        assert ws.receive_json()["type"] == "hello"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"host": LAN_HOST, "Origin": "http://evil.example"}):
            pass


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_loopback_host_checks(app, peer):
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=(peer, 5000))
    assert client.get("/api/status").status_code == 200
    assert client.get("/api/status", headers={"Host": "[::1]:8765"}).status_code == 200
    assert client.get("/api/status", headers={"Host": "testserver"}).status_code == 400
