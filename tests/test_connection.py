"""Connection handling against the real SDK interface classes."""
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from meshtastic.ble_interface import BLEInterface
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2

from app import mesh_service
from app.main import create_app


def _assert_disconnected(client: TestClient) -> None:
    st = client.get("/api/status").json()
    assert st["connected"] is False and st["connecting"] is False


@pytest.mark.parametrize(
    "devices,needle",
    [([], "No Meshtastic radio found"), (["COM91", "COM92"], "Several serial ports")],
)
def test_serial_autodetect_errors(tmp_path: Path, monkeypatch, devices, needle):
    # The SDK ignores ports without a USB vendor ID
    ports = [SimpleNamespace(device=d, vid=0x303A, pid=None) for d in devices]
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda *_a, **_k: ports)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/connect", json={"transport": "serial"})
        assert res.status_code == 400 and needle in res.json()["detail"]
        _assert_disconnected(client)


def test_ble_without_devices_fails_cleanly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(BLEInterface, "scan", staticmethod(lambda: []))
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/connect", json={"transport": "ble"})
        assert res.status_code == 400 and "No Meshtastic BLE" in res.json()["detail"]
        _assert_disconnected(client)


def test_sdk_exit_becomes_http_error(tmp_path: Path):
    class Radio(MeshInterface):
        def _sendToRadioImpl(self, toRadio) -> None:
            pass

    radio = Radio()
    radio.myInfo = mesh_pb2.MyNodeInfo(my_node_num=1)
    radio.nodes = {"!00000001": {"num": 1}}
    radio.isConnected.set()
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        app.state.radio.iface = radio
        app.state.radio.transport = "serial"
        res = client.post("/api/messages/send", json={"text": "hi", "destination": "bogus"})
        assert res.status_code == 400 and "aborted" in res.json()["detail"]
        assert client.get("/api/status").status_code == 200


def _frame(message) -> bytes:
    data = message.SerializeToString()
    return bytes([0x94, 0xC3, len(data) >> 8, len(data) & 0xFF]) + data


def _answer_config(conn: socket.socket, buf: bytearray) -> None:
    while True:
        start = buf.find(b"\x94\xc3")
        if start < 0 or len(buf) < start + 4:
            return
        end = start + 4 + (buf[start + 2] << 8) + buf[start + 3]
        if len(buf) < end:
            return
        request = mesh_pb2.ToRadio.FromString(bytes(buf[start + 4 : end]))
        del buf[:end]
        if request.want_config_id:
            node = mesh_pb2.NodeInfo(num=1, user=mesh_pb2.User(id="!00000001", long_name="Fake", short_name="FK"))
            for reply in (
                mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=1)),
                mesh_pb2.FromRadio(node_info=node),
                mesh_pb2.FromRadio(config_complete_id=request.want_config_id),
            ):
                conn.sendall(_frame(reply))


@pytest.fixture
def tcp_server():
    servers = []
    conns = []

    def start(answer: bool) -> int:
        server = socket.create_server(("127.0.0.1", 0))
        servers.append(server)

        def serve(conn: socket.socket) -> None:
            buf = bytearray()
            try:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    if answer:
                        buf.extend(data)
                        _answer_config(conn, buf)
            except OSError:
                pass
            finally:
                conn.close()

        def accept() -> None:
            try:
                while True:
                    conn, _addr = server.accept()
                    conns.append(conn)
                    threading.Thread(target=serve, args=(conn,), daemon=True).start()
            except OSError:
                pass

        threading.Thread(target=accept, daemon=True).start()
        return server.getsockname()[1]

    def drop() -> None:
        """Stop listening first, so that the SDK's reconnect attempt fails."""
        for server in servers:
            # On Linux, close() alone lets a blocked accept() take one more connection
            try:
                server.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # not supported on a listening socket on Windows, where close() is enough
            server.close()
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()

    start.drop = drop
    yield start
    for server in servers:
        server.close()


def _tcp(port: int) -> dict:
    return {"transport": "tcp", "host": "127.0.0.1", "tcp_port": port}


def test_tcp_connect_succeeds(tmp_path: Path, tcp_server):
    port = tcp_server(answer=True)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/connect", json=_tcp(port))
        assert res.status_code == 200
        assert res.json()["connected"] is True
        assert res.json()["local_node"]["node_id"] == "!00000001"
        assert client.post("/api/disconnect").json()["connected"] is False


def test_pending_connect_stays_responsive_and_cancels(tmp_path: Path, tcp_server):
    port = tcp_server(answer=False)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        for _attempt in range(2):  # the second round proves a retry is accepted
            results = []
            thread = threading.Thread(target=lambda: results.append(client.post("/api/connect", json=_tcp(port))))
            thread.start()
            deadline = time.monotonic() + 5
            while not client.get("/api/status").json()["connecting"]:
                assert time.monotonic() < deadline
                time.sleep(0.05)

            started = time.monotonic()
            with client.websocket_connect("/ws") as ws:
                assert ws.receive_json()["status"]["connecting"] is True
            assert client.post("/api/connect", json=_tcp(port)).status_code == 409
            assert time.monotonic() - started < 5

            client.post("/api/disconnect")
            thread.join(timeout=10)
            assert not thread.is_alive() and results[0].status_code == 409
            _assert_disconnected(client)


def test_lost_tcp_link_is_not_reported_connected(tmp_path: Path, tcp_server):
    port = tcp_server(answer=True)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        assert client.post("/api/connect", json=_tcp(port)).status_code == 200
        tcp_server.drop()
        deadline = time.monotonic() + 20
        while True:
            st = client.get("/api/status").json()
            if not st["connected"] and st["link_lost"]:
                break
            assert time.monotonic() < deadline, st
            time.sleep(0.1)
        after = client.post("/api/disconnect").json()
        assert after["connected"] is False and after["link_lost"] is False


def test_radio_reboot_drops_then_restores_status(tmp_path: Path):
    class Radio(MeshInterface):
        def _sendToRadioImpl(self, toRadio) -> None:
            pass

        def _startHeartbeat(self) -> None:
            pass

    radio = Radio()
    radio.myInfo = mesh_pb2.MyNodeInfo(my_node_num=1)
    radio.isConnected.set()
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        app.state.radio.iface = radio
        app.state.radio.transport = "serial"
        assert client.get("/api/status").json()["connected"] is True
        radio._handleFromRadio(mesh_pb2.FromRadio(rebooted=True).SerializeToString())
        assert client.get("/api/status").json()["connected"] is False
        done = mesh_pb2.FromRadio(config_complete_id=radio.configId)
        radio._handleFromRadio(done.SerializeToString())
        assert client.get("/api/status").json()["connected"] is True


_RADIO_CSV = "rx lat,rx long,rx snr\n31.0,-4.0,5\n31.1,-4.1,bad\n"


def _fake_network(monkeypatch, addresses: dict, respond) -> list:
    """Stub DNS and HTTP for the CSV pull only; returns the requests that were sent."""
    sent = []

    def getaddrinfo(host, port, *_args, **_kwargs):
        ip = addresses.get(host, host)
        ip = "127.0.0.1" if ip == "2130706433" else ip
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    def handler(request):
        sent.append(request)
        return respond(request)

    real_client = httpx.Client
    monkeypatch.setattr(mesh_service, "socket", SimpleNamespace(getaddrinfo=getaddrinfo, SOCK_STREAM=socket.SOCK_STREAM))
    monkeypatch.setattr(
        mesh_service,
        "httpx",
        SimpleNamespace(Client=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)),
    )
    return sent


@pytest.mark.parametrize("host", ["192.168.4.1", "meshtastic.local"])
def test_csv_pull_connects_to_the_checked_address(tmp_path: Path, monkeypatch, host):
    sent = _fake_network(
        monkeypatch, {"meshtastic.local": "192.168.4.1"}, lambda _r: httpx.Response(200, text=_RADIO_CSV)
    )
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/tools/pull-v4-csv", json={"host": host})
        assert res.status_code == 200
        assert res.json()["imported"] == 1 and res.json()["skipped"] == 1
    assert sent[0].url.host == "192.168.4.1" and sent[0].headers["host"] == host
    assert (tmp_path / "logs" / res.json()["saved_file"]).exists()


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "169.254.169.254", "8.8.8.8", "2130706433", "192.168.4.1:80", "loop.example", "a/b", ""],
)
def test_csv_pull_refuses_other_hosts(tmp_path: Path, monkeypatch, host):
    sent = _fake_network(monkeypatch, {"loop.example": "127.0.0.1"}, lambda _r: httpx.Response(200, text=_RADIO_CSV))
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/tools/pull-v4-csv", json={"host": host})
        assert res.status_code == 400 and mesh_service._CSV_PULL_ERROR in res.json()["detail"]
    assert not sent


@pytest.mark.parametrize(
    "response",
    [
        lambda: httpx.Response(302, headers={"location": "http://127.0.0.1/"}),
        lambda: httpx.Response(200, text="<html>router login</html>"),
        lambda: httpx.Response(200, text=_RADIO_CSV + "x" * 200),
    ],
)
def test_csv_pull_bad_responses_save_nothing(tmp_path: Path, monkeypatch, response):
    monkeypatch.setattr(mesh_service, "_CSV_MAX_BYTES", 100)
    sent = _fake_network(monkeypatch, {}, lambda _r: response())
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/tools/pull-v4-csv", json={"host": "192.168.4.1"})
        assert res.status_code == 400 and mesh_service._CSV_PULL_ERROR in res.json()["detail"]
    assert len(sent) == 1
    assert not list((tmp_path / "logs").glob("*.csv"))


def test_packet_errors_are_recorded(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        rm = app.state.radio
        rm._on_receive({"fromId": "!00000002", "decoded": {"portnum": "POSITION_APP", "position": {"latitude": "x", "longitude": 1}}})
        rows = rm.db.get_packets()
        assert len(rows) == 1 and rows[0]["summary"] == "[processing error]"
        errors = client.get("/api/status").json()["packet_errors"]
        assert errors["count"] == 1 and "POSITION_APP" in errors["last"]["message"]
        assert "POSITION_APP" in rm.format_ops_log_text()

        rm._on_receive("not a packet")
        assert client.get("/api/status").json()["packet_errors"]["count"] == 2

        rm._record_packet_error("receive", ValueError("TOPSECRET"), {"decoded": {"portnum": "ADMIN_APP"}})
        assert "TOPSECRET" not in rm.format_ops_log_text() + str(rm.status()["packet_errors"])


def test_one_bad_node_does_not_block_the_others(tmp_path: Path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app):
        rm = app.state.radio
        rm.iface = SimpleNamespace(nodes={"bad": {"num": "x"}, "good": {"num": 2}})
        rm._sync_nodedb_from_iface()
        rm.iface = None
        assert [n["node_id"] for n in rm.db.get_nodes()] == ["!00000002"]
        assert rm.status()["packet_errors"]["count"] == 1


def test_jsonl_failure_is_counted(tmp_path: Path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app):
        db = app.state.db

        def fail(_record):
            raise OSError("disk full")

        monkeypatch.setattr(db, "_append_jsonl", fail)
        db.log_packet({"summary": "kept"})
        assert db.get_packets()[0]["summary"] == "kept"
        assert app.state.radio.status()["packet_errors"]["jsonl_failed"] == 1


def test_connect_timeout(tmp_path: Path, tcp_server, monkeypatch):
    monkeypatch.setattr(mesh_service, "_CONNECT_TIMEOUT_SECS", 1.0)
    port = tcp_server(answer=False)
    with TestClient(create_app(data_dir=tmp_path)) as client:
        res = client.post("/api/connect", json=_tcp(port))
        assert res.status_code == 400 and "Timed out" in res.json()["detail"]
        _assert_disconnected(client)
