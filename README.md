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

> All seeded accounts and messages are fake demo data for local testing only.
