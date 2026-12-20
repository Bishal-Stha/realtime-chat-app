"""End-to-end and unit tests for REST API, WebSockets, presence, gap-fill, and pruning."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from backend.config import Settings
from backend.main import create_app
from backend.manager import ConnectionManager
from backend.models import Message


@pytest.fixture()
def client(tmp_path: Path):
    db_file = tmp_path / "test_chat.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_file}",
        jwt_secret="test-secret-key-for-pytest-only-32bytes!",
        heartbeat_interval_seconds=25.0,
        heartbeat_timeout_seconds=60.0,
    )
    app = create_app(database_url=cfg.database_url, settings=cfg, auto_seed=True)
    with TestClient(app) as test_client:
        yield test_client


def _register(client: TestClient, email: str, name: str, password: str = "StrongPass123!") -> dict[str, Any]:
    res = client.post(
        "/auth/register",
        json={"email": email, "display_name": name, "password": password},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _login(client: TestClient, email: str, password: str = "StudyDemo123!") -> dict[str, Any]:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_endpoint(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["active_connections"] == 0


def test_auth_register_login_me_and_errors(client: TestClient) -> None:
    created = _register(client, "charlie@example.com", "Charlie")
    token = created["access_token"]
    assert created["user"]["email"] == "charlie@example.com"

    # Duplicate email returns 409
    dup = client.post(
        "/auth/register",
        json={
            "email": "CHARLIE@example.com",
            "display_name": "Charlie 2",
            "password": "AnotherPassword1!",
        },
    )
    assert dup.status_code == 409

    # Bad password returns 401
    bad = client.post(
        "/auth/login",
        json={"email": "charlie@example.com", "password": "wrong-password"},
    )
    assert bad.status_code == 401

    # /auth/me validates Bearer token
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers=_auth_header("not-a-jwt")).status_code == 401
    me = client.get("/auth/me", headers=_auth_header(token))
    assert me.status_code == 200
    assert me.json()["display_name"] == "Charlie"


def test_room_membership_enforcement_rest_and_ws(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    eve = _register(client, "eve@example.com", "Eve")

    rooms = client.get("/rooms", headers=_auth_header(alice["access_token"])).json()
    assert len(rooms) == 3
    room_id = rooms[0]["id"]

    # Non-member Eve is denied REST message history with 403
    denied_hist = client.get(
        f"/rooms/{room_id}/messages",
        headers=_auth_header(eve["access_token"]),
    )
    assert denied_hist.status_code == 403

    # Missing token denied WS connect with 1008
    with pytest.raises(WebSocketDisconnect) as exc_missing:
        with client.websocket_connect(f"/ws/rooms/{room_id}"):
            pass
    assert exc_missing.value.code == 1008

    # Invalid token denied WS connect with 1008
    with pytest.raises(WebSocketDisconnect) as exc_bad:
        with client.websocket_connect(f"/ws/rooms/{room_id}?token=bad-token"):
            pass
    assert exc_bad.value.code == 1008

    # Non-member Eve denied WS connect with 1008
    with pytest.raises(WebSocketDisconnect) as exc_non_member:
        with client.websocket_connect(f"/ws/rooms/{room_id}?token={eve['access_token']}"):
            pass
    assert exc_non_member.value.code == 1008

    # After joining, Eve can read history and connect over WS
    joined = client.post(f"/rooms/{room_id}/join", headers=_auth_header(eve["access_token"]))
    assert joined.status_code == 200
    assert joined.json()["is_member"] is True

    allowed_hist = client.get(
        f"/rooms/{room_id}/messages",
        headers=_auth_header(eve["access_token"]),
    )
    assert allowed_hist.status_code == 200

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={eve['access_token']}") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "presence_snapshot"


def test_create_room_auto_joins_creator(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    bob = _login(client, "bob@example.com")

    res = client.post(
        "/rooms",
        headers=_auth_header(alice["access_token"]),
        json={"name": "Networks Quiz", "topic": "TCP congestion control"},
    )
    assert res.status_code == 201
    room = res.json()
    assert room["name"] == "networks-quiz"
    assert room["is_member"] is True
    assert room["member_count"] == 1

    # Duplicate room name returns 409
    dup = client.post(
        "/rooms",
        headers=_auth_header(alice["access_token"]),
        json={"name": "networks-quiz"},
    )
    assert dup.status_code == 409

    # Bob is not yet a member of Alice's new room
    assert client.get(
        f"/rooms/{room['id']}/messages", headers=_auth_header(bob["access_token"])
    ).status_code == 403


def test_persistence_first_ws_broadcast_and_reconnect(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    bob = _login(client, "bob@example.com")
    room_id = client.get("/rooms", headers=_auth_header(alice["access_token"])).json()[0]["id"]

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}") as ws_a:
        assert ws_a.receive_json()["type"] == "presence_snapshot"
        with client.websocket_connect(f"/ws/rooms/{room_id}?token={bob['access_token']}") as ws_b:
            assert ws_b.receive_json()["type"] == "presence_snapshot"
            # Alice sees Bob come online
            presence_up = ws_a.receive_json()
            assert presence_up["type"] == "presence"
            assert presence_up["status"] == "online"

            # Alice sends a message with transient client_ref
            ws_a.send_json({"type": "message", "body": "Saved first!", "client_ref": "req-1"})
            ev_a = ws_a.receive_json()
            ev_b = ws_b.receive_json()

            assert ev_a["type"] == "message"
            assert ev_b["type"] == "message"
            assert ev_a["client_ref"] == "req-1"
            assert ev_a["message"]["id"] == ev_b["message"]["id"]
            assert ev_a["message"]["created_at_utc"] == ev_b["message"]["created_at_utc"]
            broadcast_id = ev_a["message"]["id"]

            # Invalid payloads return error frames without closing the socket
            ws_a.send_text("not json")
            assert ws_a.receive_json()["type"] == "error"
            ws_a.send_json({"type": "message", "body": "   "})
            assert ws_a.receive_json()["type"] == "error"
            ws_a.send_json({"type": "unknown_kind"})
            assert ws_a.receive_json()["type"] == "error"

    # After both sockets disconnect, DB history has the exact same message ID
    hist = client.get(
        f"/rooms/{room_id}/messages", headers=_auth_header(alice["access_token"])
    ).json()
    saved_ids = [m["id"] for m in hist["messages"]]
    assert broadcast_id in saved_ids
    matched = [m for m in hist["messages"] if m["id"] == broadcast_id][0]
    assert matched["body"] == "Saved first!"


def test_pagination_before_id_and_gap_fill_after_id(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    headers = _auth_header(alice["access_token"])
    room = client.post("/rooms", headers=headers, json={"name": "pagination-room"}).json()
    room_id = room["id"]

    sent_ids: list[int] = []
    with client.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}") as ws:
        assert ws.receive_json()["type"] == "presence_snapshot"
        for i in range(1, 13):
            ws.send_json({"type": "message", "body": f"msg-{i}"})
            ev = ws.receive_json()
            sent_ids.append(ev["message"]["id"])

    assert sent_ids == sorted(sent_ids)

    # Latest 5 messages
    page1 = client.get(f"/rooms/{room_id}/messages?limit=5", headers=headers).json()
    assert [m["id"] for m in page1["messages"]] == sent_ids[-5:]
    assert page1["has_more"] is True
    assert page1["next_before_id"] == sent_ids[-5]

    # Next older 5 messages via before_id
    page2 = client.get(
        f"/rooms/{room_id}/messages?limit=5&before_id={page1['next_before_id']}",
        headers=headers,
    ).json()
    assert [m["id"] for m in page2["messages"]] == sent_ids[-10:-5]
    assert page2["has_more"] is True

    # Remaining 2 oldest messages
    page3 = client.get(
        f"/rooms/{room_id}/messages?limit=5&before_id={page2['next_before_id']}",
        headers=headers,
    ).json()
    assert [m["id"] for m in page3["messages"]] == sent_ids[:2]
    assert page3["has_more"] is False

    # Reconnect gap-fill via after_id returns strictly newer messages in ascending order
    gap = client.get(
        f"/rooms/{room_id}/messages?after_id={sent_ids[6]}",
        headers=headers,
    ).json()
    assert [m["id"] for m in gap["messages"]] == sent_ids[7:]
    assert gap["has_more"] is False

    # Both before_id and after_id together rejected with 400
    bad = client.get(
        f"/rooms/{room_id}/messages?before_id={sent_ids[5]}&after_id={sent_ids[2]}",
        headers=headers,
    )
    assert bad.status_code == 400


def test_multitab_presence_stays_online_until_last_tab_closes(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    bob = _login(client, "bob@example.com")
    room_id = client.get("/rooms", headers=_auth_header(alice["access_token"])).json()[0]["id"]
    mgr: ConnectionManager = client.app.state.manager

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={bob['access_token']}") as ws_bob:
        assert ws_bob.receive_json()["type"] == "presence_snapshot"

        # Alice opens Tab 1 -> Bob receives online presence
        tab1 = client.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}")
        ws_a1 = tab1.__enter__()
        try:
            assert ws_a1.receive_json()["type"] == "presence_snapshot"
            on_ev = ws_bob.receive_json()
            assert on_ev["type"] == "presence"
            assert on_ev["status"] == "online"
            assert on_ev["user_id"] == alice["user"]["id"]
            assert mgr.user_connection_count(room_id, alice["user"]["id"]) == 1

            # Alice opens Tab 2 -> count becomes 2, no duplicate online broadcast
            with client.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}") as ws_a2:
                snap2 = ws_a2.receive_json()
                assert snap2["type"] == "presence_snapshot"
                # Deduplicated online_users: still 2 unique users (Alice + Bob)
                assert len(snap2["online_users"]) == 2
                assert mgr.user_connection_count(room_id, alice["user"]["id"]) == 2

                # Close Tab 2 while Tab 1 stays open -> Alice MUST stay online
            assert mgr.user_connection_count(room_id, alice["user"]["id"]) == 1
            assert mgr.online_count(room_id) == 2

            # Verify no offline event was queued by sending a typing event and reading it next
            ws_a1.send_json({"type": "typing", "is_typing": True})
            next_ev = ws_bob.receive_json()
            assert next_ev["type"] == "typing", f"Unexpected event before typing: {next_ev}"
        finally:
            tab1.__exit__(None, None, None)

        # Now Tab 1 (last tab) is closed -> Bob receives offline presence
        off_ev = ws_bob.receive_json()
        assert off_ev["type"] == "presence"
        assert off_ev["status"] == "offline"
        assert off_ev["user_id"] == alice["user"]["id"]
        assert mgr.online_count(room_id) == 1


def test_typing_relay_is_not_persisted(client: TestClient) -> None:
    alice = _login(client, "alice@example.com")
    bob = _login(client, "bob@example.com")
    room_id = client.get("/rooms", headers=_auth_header(alice["access_token"])).json()[0]["id"]

    with client.app.state.session_factory() as db:
        before_count = db.scalar(select(func.count(Message.id)).where(Message.room_id == room_id))

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}") as ws_a:
        assert ws_a.receive_json()["type"] == "presence_snapshot"
        with client.websocket_connect(f"/ws/rooms/{room_id}?token={bob['access_token']}") as ws_b:
            assert ws_b.receive_json()["type"] == "presence_snapshot"
            assert ws_a.receive_json()["type"] == "presence"

            ws_a.send_json({"type": "typing", "is_typing": True})
            typing_ev = ws_b.receive_json()
            assert typing_ev["type"] == "typing"
            assert typing_ev["is_typing"] is True
            assert typing_ev["user_id"] == alice["user"]["id"]

            # Also check client ping -> server pong
            ws_a.send_json({"type": "ping"})
            pong_ev = ws_a.receive_json()
            assert pong_ev["type"] == "pong"

    with client.app.state.session_factory() as db:
        after_count = db.scalar(select(func.count(Message.id)).where(Message.room_id == room_id))
    assert after_count == before_count


def test_server_heartbeat_ping(tmp_path: Path) -> None:
    cfg = Settings(
        database_url=f"sqlite:///{tmp_path}/hb.db",
        jwt_secret="heartbeat-test-secret-32bytes-ok!",
        heartbeat_interval_seconds=0.2,
        heartbeat_timeout_seconds=5.0,
    )
    app = create_app(database_url=cfg.database_url, settings=cfg, auto_seed=True)
    with TestClient(app) as tc:
        alice = _login(tc, "alice@example.com")
        room_id = tc.get("/rooms", headers=_auth_header(alice["access_token"])).json()[0]["id"]
        with tc.websocket_connect(f"/ws/rooms/{room_id}?token={alice['access_token']}") as ws:
            assert ws.receive_json()["type"] == "presence_snapshot"
            hb = ws.receive_json()
            assert hb["type"] == "ping"
            ws.send_json({"type": "pong"})


class _FakeSocket:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("broken pipe")
        self.sent.append(payload)


def test_dead_socket_pruning() -> None:
    async def _run() -> None:
        mgr = ConnectionManager()
        healthy = _FakeSocket(fail=False)
        dead_single = _FakeSocket(fail=True)
        dead_tab = _FakeSocket(fail=True)
        alive_tab = _FakeSocket(fail=False)

        mgr.connect(room_id=1, user_id=1, display_name="Alice", websocket=healthy)  # type: ignore[arg-type]
        mgr.connect(room_id=1, user_id=2, display_name="Bob", websocket=dead_single)  # type: ignore[arg-type]
        mgr.connect(room_id=1, user_id=3, display_name="Carol", websocket=dead_tab)  # type: ignore[arg-type]
        mgr.connect(room_id=1, user_id=3, display_name="Carol", websocket=alive_tab)  # type: ignore[arg-type]

        went_offline = await mgr.broadcast(1, {"type": "message", "body": "hi"})
        assert mgr.pruned_socket_count == 2
        assert len(healthy.sent) == 1
        assert len(alive_tab.sent) == 1
        # Only Bob (whose sole socket died) goes offline; Carol still has alive_tab.
        assert [u["user_id"] for u in went_offline] == [2]
        assert mgr.online_count(1) == 2
        assert mgr.user_connection_count(1, 3) == 1

    asyncio.run(_run())
