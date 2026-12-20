"""FastAPI application for CSIT Study-Group Real-Time Chat."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from backend.auth import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from backend.config import Settings, get_settings
from backend.database import (
    create_db_engine,
    create_session_factory,
    init_db,
    yield_session,
)
from backend.manager import ConnectionManager
from backend.models import Message, Room, RoomMember, User, format_utc_iso
from backend.schemas import (
    AuthResponse,
    CreateRoomRequest,
    LoginRequest,
    MessageOut,
    MessagesPage,
    RegisterRequest,
    RoomOut,
    UserOut,
)
from backend.seed import seed_database

_bearer = HTTPBearer(auto_error=False)


def serialize_user(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        created_at_utc=format_utc_iso(user.created_at_utc),
    )


def serialize_message(msg: Message) -> MessageOut:
    return MessageOut(
        id=msg.id,
        room_id=msg.room_id,
        sender_id=msg.sender_id,
        sender_name=msg.sender.display_name if msg.sender else f"User {msg.sender_id}",
        body=msg.body,
        created_at_utc=format_utc_iso(msg.created_at_utc),
    )


def _is_member(db: Session, room_id: int, user_id: int) -> bool:
    existing = db.scalar(
        select(RoomMember.id).where(
            RoomMember.room_id == room_id,
            RoomMember.user_id == user_id,
        )
    )
    return existing is not None


def _build_room_out(
    db: Session,
    room: Room,
    user_id: int,
    manager: ConnectionManager,
) -> RoomOut:
    member_count = db.scalar(
        select(func.count(RoomMember.id)).where(RoomMember.room_id == room.id)
    ) or 0
    last_message_id = db.scalar(
        select(func.max(Message.id)).where(Message.room_id == room.id)
    )
    return RoomOut(
        id=room.id,
        name=room.name,
        topic=room.topic,
        is_member=_is_member(db, room.id, user_id),
        member_count=int(member_count),
        online_count=manager.online_count(room.id),
        last_message_id=last_message_id,
        created_at_utc=format_utc_iso(room.created_at_utc),
    )


async def _broadcast_with_presence(
    manager: ConnectionManager,
    room_id: int,
    payload: dict[str, object],
    exclude: WebSocket | None = None,
) -> None:
    """Broadcast a payload and emit offline presence for any pruned last socket."""
    went_offline = await manager.broadcast(room_id, payload, exclude=exclude)
    for offline_user in went_offline:
        await manager.broadcast(
            room_id,
            {
                "type": "presence",
                "room_id": room_id,
                "user_id": offline_user["user_id"],
                "display_name": offline_user["display_name"],
                "status": "offline",
                "online_users": manager.get_online_users(room_id),
            },
        )


def _persist_message(
    session_factory: object,
    room_id: int,
    sender_id: int,
    sender_name: str,
    body: str,
) -> MessageOut:
    """Insert and commit a message row before broadcasting it (persistence-first)."""
    with session_factory() as db:  # type: ignore[operator]
        msg = Message(room_id=room_id, sender_id=sender_id, body=body)
        db.add(msg)
        db.commit()
        db.refresh(msg)
        return MessageOut(
            id=msg.id,
            room_id=msg.room_id,
            sender_id=msg.sender_id,
            sender_name=sender_name,
            body=msg.body,
            created_at_utc=format_utc_iso(msg.created_at_utc),
        )


def create_app(
    database_url: str | None = None,
    settings: Settings | None = None,
    auto_seed: bool | None = None,
) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    cfg = settings or get_settings()
    resolved_db_url = database_url or cfg.database_url
    should_seed = (
        auto_seed if auto_seed is not None else os.getenv("AUTO_SEED", "1") != "0"
    )

    engine = create_db_engine(resolved_db_url)
    session_factory = create_session_factory(engine)
    manager = ConnectionManager()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db(engine)
        if should_seed:
            with session_factory() as db:
                seed_database(db)
        yield
        engine.dispose()

    app = FastAPI(
        title="CSIT Study-Group Real-Time Chat API",
        version="0.4.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.manager = manager

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_db(request: Request) -> Generator[Session, None, None]:
        yield from yield_session(request.app.state.session_factory)

    def get_current_user(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
        db: Session = Depends(get_db),
    ) -> User:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )
        try:
            payload = decode_access_token(credentials.credentials, request.app.state.settings)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc

        user = db.get(User, payload["user_id"])
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not found",
            )
        return user

    @app.get("/health")
    def health(request: Request) -> dict[str, object]:
        mgr: ConnectionManager = request.app.state.manager
        return {
            "status": "ok",
            "active_rooms": mgr.total_rooms(),
            "active_connections": mgr.total_connections(),
        }

    @app.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
    def register(
        body: RegisterRequest,
        request: Request,
        db: Session = Depends(get_db),
    ) -> AuthResponse:
        existing = db.scalar(select(User).where(User.email == body.email))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with that email already exists",
            )
        user = User(
            email=body.email,
            display_name=body.display_name,
            password_hash=hash_password(body.password),
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        token = create_access_token(
            user.id, user.email, user.display_name, request.app.state.settings
        )
        return AuthResponse(access_token=token, user=serialize_user(user))

    @app.post("/auth/login", response_model=AuthResponse)
    def login(
        body: LoginRequest,
        request: Request,
        db: Session = Depends(get_db),
    ) -> AuthResponse:
        user = db.scalar(select(User).where(User.email == body.email))
        if user is None or not verify_password(body.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )
        token = create_access_token(
            user.id, user.email, user.display_name, request.app.state.settings
        )
        return AuthResponse(access_token=token, user=serialize_user(user))

    @app.get("/auth/me", response_model=UserOut)
    def me(current_user: User = Depends(get_current_user)) -> UserOut:
        return serialize_user(current_user)

    @app.get("/rooms", response_model=list[RoomOut])
    def list_rooms(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> list[RoomOut]:
        rooms = db.scalars(select(Room).order_by(Room.id.asc())).all()
        mgr: ConnectionManager = request.app.state.manager
        return [_build_room_out(db, room, current_user.id, mgr) for room in rooms]

    @app.post("/rooms", response_model=RoomOut, status_code=status.HTTP_201_CREATED)
    def create_room(
        body: CreateRoomRequest,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> RoomOut:
        existing = db.scalar(select(Room).where(Room.name == body.name))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A room with that name already exists",
            )
        room = Room(name=body.name, topic=body.topic, created_by_id=current_user.id)
        db.add(room)
        db.flush()
        db.add(RoomMember(room_id=room.id, user_id=current_user.id))
        db.commit()
        db.refresh(room)
        return _build_room_out(db, room, current_user.id, request.app.state.manager)

    @app.post("/rooms/{room_id}/join", response_model=RoomOut)
    def join_room(
        room_id: int,
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> RoomOut:
        room = db.get(Room, room_id)
        if room is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Room not found",
            )
        if not _is_member(db, room_id, current_user.id):
            db.add(RoomMember(room_id=room_id, user_id=current_user.id))
            db.commit()
        return _build_room_out(db, room, current_user.id, request.app.state.manager)

    @app.get("/rooms/{room_id}/messages", response_model=MessagesPage)
    def get_room_messages(
        room_id: int,
        limit: int = Query(default=50, ge=1, le=200),
        before_id: int | None = Query(default=None, ge=1),
        after_id: int | None = Query(default=None, ge=0),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> MessagesPage:
        if before_id is not None and after_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide either before_id or after_id, not both",
            )
        room = db.get(Room, room_id)
        if room is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Room not found",
            )
        if not _is_member(db, room_id, current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Join this room before reading its message history",
            )

        base_stmt = (
            select(Message)
            .options(joinedload(Message.sender))
            .where(Message.room_id == room_id)
        )

        if after_id is not None:
            # Reconnect gap-fill: return strictly newer messages in ascending server order.
            rows = db.scalars(
                base_stmt.where(Message.id > after_id)
                .order_by(Message.id.asc())
                .limit(limit + 1)
            ).all()
            has_more = len(rows) > limit
            selected = rows[:limit]
        elif before_id is not None:
            # Scroll-back pagination: fetch newest items strictly older than before_id.
            rows = db.scalars(
                base_stmt.where(Message.id < before_id)
                .order_by(desc(Message.id))
                .limit(limit + 1)
            ).all()
            has_more = len(rows) > limit
            selected = list(reversed(rows[:limit]))
        else:
            # Initial load: fetch most recent messages and display oldest -> newest.
            rows = db.scalars(
                base_stmt.order_by(desc(Message.id)).limit(limit + 1)
            ).all()
            has_more = len(rows) > limit
            selected = list(reversed(rows[:limit]))

        serialized = [serialize_message(msg) for msg in selected]
        next_before_id = serialized[0].id if (has_more and after_id is None and serialized) else None
        last_id = serialized[-1].id if serialized else None

        return MessagesPage(
            room_id=room_id,
            messages=serialized,
            has_more=has_more,
            next_before_id=next_before_id,
            last_id=last_id,
        )

    @app.websocket("/ws/rooms/{room_id}")
    async def room_websocket(
        websocket: WebSocket,
        room_id: int,
        token: str | None = Query(default=None),
    ) -> None:
        cfg: Settings = websocket.app.state.settings
        mgr: ConnectionManager = websocket.app.state.manager
        sf = websocket.app.state.session_factory

        # Authenticate JWT and verify room membership BEFORE accepting.
        if not token:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Missing token")
            return
        try:
            payload = decode_access_token(token, cfg)
        except ValueError:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid token")
            return

        user_id = int(payload["user_id"])
        with sf() as db:
            user = db.get(User, user_id)
            room = db.get(Room, room_id)
            if user is None or room is None or not _is_member(db, room_id, user_id):
                await websocket.close(
                    code=status.WS_1008_POLICY_VIOLATION,
                    reason="Unauthorized for this room",
                )
                return
            display_name = user.display_name

        await websocket.accept()
        # Send the initial presence snapshot BEFORE registering the socket in
        # the room broadcast map so concurrent joins cannot interleave a
        # `presence` frame ahead of `presence_snapshot`.
        existing_online = mgr.get_online_users(room_id)
        if not any(u["user_id"] == user_id for u in existing_online):
            initial_online = sorted(
                [*existing_online, {"user_id": user_id, "display_name": display_name}],
                key=lambda item: (item["display_name"].lower(), item["user_id"]),
            )
        else:
            initial_online = existing_online
        try:
            await websocket.send_json(
                {
                    "type": "presence_snapshot",
                    "room_id": room_id,
                    "online_users": initial_online,
                }
            )
        except Exception:  # noqa: BLE001 - client dropped during handshake
            return

        became_online, online_users = mgr.connect(room_id, user_id, display_name, websocket)
        if became_online:
            await _broadcast_with_presence(
                mgr,
                room_id,
                {
                    "type": "presence",
                    "room_id": room_id,
                    "user_id": user_id,
                    "display_name": display_name,
                    "status": "online",
                    "online_users": online_users,
                },
                exclude=websocket,
            )

        async def _heartbeat_loop() -> None:
            interval = max(cfg.heartbeat_interval_seconds, 0.2)
            timeout = max(cfg.heartbeat_timeout_seconds, interval * 1.5)
            while True:
                await asyncio.sleep(interval)
                if mgr.is_stale(websocket, timeout):
                    with suppress(Exception):
                        await websocket.close(
                            code=status.WS_1001_GOING_AWAY, reason="Heartbeat timeout"
                        )
                    return
                try:
                    await websocket.send_json({"type": "ping", "ts": time.time()})
                except Exception:  # noqa: BLE001 - socket already gone
                    return

        heartbeat_task = asyncio.create_task(_heartbeat_loop())

        try:
            while True:
                raw_text = await websocket.receive_text()
                mgr.touch(websocket)
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    await websocket.send_json(
                        {"type": "error", "detail": "Invalid JSON message"}
                    )
                    continue

                if not isinstance(data, dict):
                    await websocket.send_json(
                        {"type": "error", "detail": "Payload must be a JSON object"}
                    )
                    continue

                event_type = data.get("type")

                if event_type == "pong":
                    continue

                if event_type == "ping":
                    await websocket.send_json({"type": "pong", "ts": time.time()})
                    continue

                if event_type == "typing":
                    is_typing = bool(data.get("is_typing", True))
                    await _broadcast_with_presence(
                        mgr,
                        room_id,
                        {
                            "type": "typing",
                            "room_id": room_id,
                            "user_id": user_id,
                            "display_name": display_name,
                            "is_typing": is_typing,
                        },
                        exclude=websocket,
                    )
                    continue

                if event_type == "message":
                    raw_body = data.get("body", "")
                    if not isinstance(raw_body, str):
                        await websocket.send_json(
                            {"type": "error", "detail": "Message body must be a string"}
                        )
                        continue
                    cleaned = raw_body.strip()
                    if not cleaned:
                        await websocket.send_json(
                            {"type": "error", "detail": "Message body cannot be empty"}
                        )
                        continue
                    if len(cleaned) > cfg.max_message_length:
                        await websocket.send_json(
                            {
                                "type": "error",
                                "detail": f"Message exceeds {cfg.max_message_length} characters",
                            }
                        )
                        continue

                    # Persistence-first: commit DB row BEFORE broadcasting so live
                    # stream and paginated/gap-fill history share canonical server IDs.
                    saved = await asyncio.to_thread(
                        _persist_message, sf, room_id, user_id, display_name, cleaned
                    )
                    outbound: dict[str, object] = {
                        "type": "message",
                        "message": saved.model_dump(),
                    }
                    client_ref = data.get("client_ref")
                    if isinstance(client_ref, str) and len(client_ref) <= 64:
                        outbound["client_ref"] = client_ref
                    await _broadcast_with_presence(mgr, room_id, outbound)
                    continue

                await websocket.send_json(
                    {"type": "error", "detail": f"Unknown event type: {event_type}"}
                )
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
            went_offline, remaining_online = mgr.disconnect(room_id, user_id, websocket)
            if went_offline:
                await _broadcast_with_presence(
                    mgr,
                    room_id,
                    {
                        "type": "presence",
                        "room_id": room_id,
                        "user_id": user_id,
                        "display_name": display_name,
                        "status": "offline",
                        "online_users": remaining_online,
                    },
                )

    return app


app = create_app()
