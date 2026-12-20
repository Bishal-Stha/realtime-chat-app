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

## Presence & multi-tab tracking

`ConnectionManager` tracks active sockets per `(room_id, user_id)` in process memory:

- Opening a second browser tab adds another socket under the same user.
- Presence broadcasts `online` only on the user's **first** socket in a room and `offline` only after their **last** socket disconnects (or is pruned).
- Dead sockets caught during broadcast are safely pruned so one dropped client never breaks delivery to others.

> All seeded accounts and messages are fake demo data for local testing only.
