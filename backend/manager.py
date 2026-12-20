"""In-memory, room-scoped WebSocket connection manager.

Design notes & scaling trade-off:
- Tracks active sockets per `(room_id, user_id)` so a single user with multiple
  open browser tabs stays marked online until their *last* tab disconnects.
- Because state lives in process memory, this manager supports a **single
  server instance**. Running multiple workers/replicas requires a shared
  pub/sub fan-out layer (e.g., Redis Pub/Sub) and shared presence store.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    """Manages active WebSocket connections, presence, and safe broadcasts."""

    def __init__(self) -> None:
        # room_id -> {user_id -> set[WebSocket]}
        self._rooms: dict[int, dict[int, set[WebSocket]]] = {}
        # user_id -> display_name
        self._display_names: dict[int, str] = {}
        # websocket -> monotonic timestamp of last client activity / pong
        self._last_seen: dict[WebSocket, float] = {}
        # Cumulative count of dead sockets pruned during broadcast
        self.pruned_socket_count: int = 0

    def connect(
        self,
        room_id: int,
        user_id: int,
        display_name: str,
        websocket: WebSocket,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Register an already-accepted WebSocket in a room.

        Returns `(became_online, online_users)` where `became_online` is True
        only when this is the user's first active connection in the room.
        """
        room_users = self._rooms.setdefault(room_id, {})
        user_sockets = room_users.setdefault(user_id, set())
        became_online = len(user_sockets) == 0
        user_sockets.add(websocket)
        self._display_names[user_id] = display_name
        self._last_seen[websocket] = time.monotonic()
        return became_online, self.get_online_users(room_id)

    def disconnect(
        self,
        room_id: int,
        user_id: int,
        websocket: WebSocket,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Unregister a WebSocket from a room.

        Returns `(went_offline, online_users)` where `went_offline` is True
        only after the user's *last* active connection in the room closes.
        """
        self._last_seen.pop(websocket, None)
        room_users = self._rooms.get(room_id)
        if not room_users:
            return False, []

        user_sockets = room_users.get(user_id)
        if not user_sockets:
            return False, self.get_online_users(room_id)

        user_sockets.discard(websocket)
        went_offline = False
        if not user_sockets:
            room_users.pop(user_id, None)
            went_offline = True

        if not room_users:
            self._rooms.pop(room_id, None)

        return went_offline, self.get_online_users(room_id)

    def touch(self, websocket: WebSocket) -> None:
        """Update the last-seen monotonic timestamp for a socket."""
        if websocket in self._last_seen:
            self._last_seen[websocket] = time.monotonic()

    def is_stale(self, websocket: WebSocket, timeout_seconds: float) -> bool:
        """Return True if the socket has missed heartbeats beyond timeout."""
        last = self._last_seen.get(websocket)
        if last is None:
            return True
        return (time.monotonic() - last) > timeout_seconds

    def get_online_users(self, room_id: int) -> list[dict[str, Any]]:
        """Return deduplicated online users currently connected to a room."""
        room_users = self._rooms.get(room_id, {})
        users = [
            {
                "user_id": user_id,
                "display_name": self._display_names.get(user_id, f"User {user_id}"),
            }
            for user_id, sockets in room_users.items()
            if sockets
        ]
        users.sort(key=lambda item: (item["display_name"].lower(), item["user_id"]))
        return users

    def online_count(self, room_id: int) -> int:
        """Number of unique online users in a room."""
        return len(self._rooms.get(room_id, {}))

    def total_rooms(self) -> int:
        """Number of rooms with at least one active socket."""
        return len(self._rooms)

    def total_connections(self) -> int:
        """Total number of active sockets across all rooms."""
        return sum(
            len(sockets)
            for room_users in self._rooms.values()
            for sockets in room_users.values()
        )

    def user_connection_count(self, room_id: int, user_id: int) -> int:
        """Number of active sockets a user currently holds in a room."""
        return len(self._rooms.get(room_id, {}).get(user_id, set()))

    async def broadcast(
        self,
        room_id: int,
        payload: dict[str, Any],
        exclude: WebSocket | None = None,
    ) -> list[dict[str, Any]]:
        """Broadcast a JSON payload to all sockets in a room.

        Any socket that raises on send is safely pruned. Returns a list of
        `{user_id, display_name}` dicts for users whose *last* connection was
        pruned so the caller can emit accurate offline presence events.
        """
        room_users = self._rooms.get(room_id)
        if not room_users:
            return []

        # Snapshot targets before awaiting network sends.
        targets: list[tuple[int, WebSocket]] = [
            (user_id, ws)
            for user_id, sockets in list(room_users.items())
            for ws in list(sockets)
            if ws is not exclude
        ]

        dead: list[tuple[int, WebSocket]] = []
        for user_id, ws in targets:
            try:
                await ws.send_json(payload)
            except Exception as exc:  # noqa: BLE001 - broken pipes take many forms
                logger.debug("Pruning dead socket in room %s: %s", room_id, type(exc).__name__)
                dead.append((user_id, ws))

        went_offline_users: list[dict[str, Any]] = []
        for user_id, ws in dead:
            self.pruned_socket_count += 1
            went_offline, _ = self.disconnect(room_id, user_id, ws)
            if went_offline:
                went_offline_users.append(
                    {
                        "user_id": user_id,
                        "display_name": self._display_names.get(user_id, f"User {user_id}"),
                    }
                )

        return went_offline_users
