# CSIT Study-Group Real-Time Chat

A lightweight real-time chat app for university study groups built with FastAPI WebSockets, SQLAlchemy, and React (Vite).

## What it includes (in progress)

- Persisted chat history with strict server message ordering (`INTEGER PRIMARY KEY`)
- Room-scoped presence tracking across multiple browser tabs
- Debounced typing indicators and WebSocket heartbeat (`ping` / `pong`)
- Reconnect with exponential backoff and `after_id` gap-fill
- 50-client concurrent WebSocket load test script

## Quick setup

Backend dependencies are listed in [requirements.txt](requirements.txt). Copy [.env.example](.env.example) to `.env` if you want to override defaults.

## Data model & demo seed

- `users`: accounts with Argon2id password hashes (`email`, `display_name`, `password_hash`)
- `rooms` & `room_members`: study-group rooms and explicit membership rows
- `messages`: `INTEGER PRIMARY KEY AUTOINCREMENT` for strict server ordering (`room_id`, `sender_id`, `body`, `created_at_utc`)

SQLite is the default (`DATABASE_URL=sqlite:///./chat.db`) with WAL mode enabled; set `DATABASE_URL` to a PostgreSQL URL to swap databases.

Seed the demo data (idempotent):

```bash
python -m backend.seed
```

Fake demo accounts (for local testing only):
- `alice@example.com` / `StudyDemo123!`
- `bob@example.com` / `StudyDemo123!`

## REST API

| Method | Path | Auth | Notes |
| --- | --- | --- | --- |
| `GET` | `/health` | No | Liveness + active room/connection counts |
| `POST` | `/auth/register` | No | Creates user (Argon2id hash), returns JWT |
| `POST` | `/auth/login` | No | Verifies credentials, returns JWT |
| `GET` | `/auth/me` | Bearer | Current user profile |
| `GET` | `/rooms` | Bearer | Lists rooms with membership & online counts |
| `POST` | `/rooms` | Bearer | Creates a room and joins creator |
| `POST` | `/rooms/{id}/join` | Bearer | Idempotently joins a room |
| `GET` | `/rooms/{id}/messages?limit=&before_id=&after_id=` | Bearer (member) | Returns `403` for non-members; supports scroll-back (`before_id`) and reconnect gap-fill (`after_id`) |

## WebSocket protocol (`WS /ws/rooms/{room_id}?token=<jwt>`)

JWT validity and room membership are checked **before** calling `accept()`. Unauthorized connections close immediately with code `1008` (Policy Violation).

> **Token-in-query-param trade-off:** Browsers cannot attach custom `Authorization` headers to the native `WebSocket` handshake. Passing `?token=` allows strict pre-accept auth, but query strings can show up in reverse-proxy access logs (this app never logs tokens). A production alternative is an HttpOnly cookie or a short-lived single-use ticket endpoint, or authenticating with a first `auth` frame after accept.

| Direction | `type` | Payload fields | Persisted? | Notes |
| --- | --- | --- | --- | --- |
| Client -> Server | `message` | `body`, optional `client_ref` | Yes | Inserted & committed **before** broadcast |
| Server -> Room | `message` | `message: {id, room_id, sender_id, sender_name, body, created_at_utc}`, optional `client_ref` | Yes | Canonical server `id` matches REST history |
| Client -> Server | `typing` | `is_typing` (`bool`) | No | Relayed to others in the room |
| Server -> Others | `typing` | `room_id`, `user_id`, `display_name`, `is_typing` | No | Client expires indicator after ~3 s |
| Server -> Client | `presence_snapshot` | `room_id`, `online_users: [{user_id, display_name}]` | No | Sent once immediately on connect |
| Server -> Room | `presence` | `room_id`, `user_id`, `display_name`, `status` (`online`/`offline`), `online_users` | No | Emitted only on first tab open / last tab close |
| Server -> Client | `ping` | `ts` | No | Heartbeat interval defaults to `25s` (timeout `60s`) |
| Client -> Server | `pong` | — | No | Resets socket liveness timestamp |
| Client -> Server | `ping` | — | No | Server immediately replies `pong` |
| Server -> Client | `error` | `detail` | No | Validation error; socket stays open |

## Reconnect & gap-fill

1. Messages are always saved to the database first and broadcast with the server's autoincrement `id`.
2. When the socket drops, the client reconnects with exponential backoff (`1s -> 2s -> 4s ...` capped at `15s`, with jitter).
3. On reconnect, the client fetches `GET /rooms/{id}/messages?after_id=<last_seen_id>` and merges both REST and live WebSocket messages by `id` (deduplicating duplicates cleanly).

## Presence & multi-tab tracking

`ConnectionManager` tracks active sockets per `(room_id, user_id)` in process memory:

- Opening a second browser tab adds another socket under the same user.
- Presence broadcasts `online` only on the user's **first** socket in a room and `offline` only after their **last** socket disconnects (or is pruned).
- Dead sockets caught during broadcast are safely pruned so one dropped client never breaks delivery to others.

## Running locally

Backend:

```bash
pip install -r requirements.txt
python -m backend.seed
uvicorn backend.main:app --reload --port 8000
```

Frontend:

```bash
cd frontend
pnpm install
pnpm run dev
```

Open `http://127.0.0.1:5173`. Use the demo quick-fill buttons (`Alice (Demo)` in one browser/window and `Bob (Demo)` in another) to test live messaging, multi-tab presence, typing indicators, and reconnect gap-fill. Set `VITE_API_URL` if your backend runs on another host/port.

## Running tests

```bash
pytest --cov=backend --cov-report=term-missing
```

Tests cover REST auth, room membership enforcement (`403` on REST, `1008` on WS), persistence-first WS broadcast (saved ID equals broadcast ID), `before_id` scroll-back & `after_id` gap-fill ordering, multi-tab presence, non-persisted typing relay, heartbeat `ping`/`pong`, and dead socket pruning.

CI runs automatically on push and pull requests via [.github/workflows/ci.yml](.github/workflows/ci.yml).

> All seeded accounts and messages are fake demo data for local testing only.
