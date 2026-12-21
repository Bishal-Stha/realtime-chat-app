# CSIT Study-Group Real-Time Chat

A small, practical real-time chat app for university study groups built with FastAPI WebSockets, SQLAlchemy, and React (Vite).

> All seeded accounts and messages are **fake demo data** for local testing only.

## Features

- **Persistence-first messaging:** every message is inserted and committed with an `INTEGER PRIMARY KEY AUTOINCREMENT` ID *before* broadcasting, so live streams and REST history share one canonical order.
- **Presence across multiple tabs:** `ConnectionManager` tracks sockets per `(room_id, user_id)`. A user only broadcasts `offline` once their *last* tab closes or is pruned.
- **Typing indicators & heartbeat:** typing events are relayed without persisting (client expires after ~3 s); server sends periodic `ping` frames and expects `pong` to drop stale sockets.
- **Reconnect with gap-fill:** the frontend reconnects with exponential backoff, calls `GET /rooms/{id}/messages?after_id=<last_id>`, and deduplicates messages by server `id`.
- **Responsive UI:** React + Vite layout built for both desktop and narrow mobile screens (390 px).

## Quick start

Backend:

```bash
pip install -r requirements.txt
cp .env.example .env   # optional — replace JWT_SECRET before deploying
python -m backend.seed
uvicorn backend.main:app --reload --port 8000
```

Frontend:

```bash
cd frontend
pnpm install
pnpm run dev
```

Open `http://127.0.0.1:5173`. Fake demo accounts seeded by default:

- `alice@example.com` / `StudyDemo123!`
- `bob@example.com` / `StudyDemo123!`

Set `VITE_API_URL` (and optionally `VITE_WS_URL`, which otherwise derives `ws://` / `wss://` from `VITE_API_URL`) if your backend runs on a different host or port.

## Deployment

- **Live Frontend (Vercel):** [https://realtime-chat-app-ui.vercel.app](https://realtime-chat-app-ui.vercel.app)
  When `VITE_API_URL` is not configured, the hosted frontend runs in **Demo Mode (Browser Sync)** using `localStorage` + `BroadcastChannel` so login, registration, room creation, and multi-tab messaging work out of the box without a live server. Set `VITE_API_URL` to connect it to the FastAPI + WebSocket backend below.

### Backend (Render or Railway)

- **Render (`render.yaml`):** Connect this repository as a Blueprint on Render. It provisions a Python web service (`uvicorn backend.main:app --host 0.0.0.0 --port $PORT`, health check `/health`), a managed PostgreSQL database wired to `DATABASE_URL`, and auto-generates `JWT_SECRET_KEY`. Set `CORS_ORIGINS` to your Vercel frontend URL (e.g. `https://realtime-chat-app-ui.vercel.app`).
- **Railway (`railway.toml`):** Create a new service from this repository; `railway.toml` configures Nixpacks with `uvicorn backend.main:app --host 0.0.0.0 --port $PORT` and `/health`. Attach a PostgreSQL plugin (`DATABASE_URL`) and set `JWT_SECRET` (or `JWT_SECRET_KEY`) and `CORS_ORIGINS`.

### Frontend (Vercel)

Deploy `frontend/` as its own Vercel project (using `frontend/vercel.json` for SPA fallback) and configure the following environment variables in Vercel:

- `VITE_API_URL`: Your deployed Render/Railway backend URL (e.g. `https://realtime-chat-app-api.onrender.com`)
- `VITE_WS_URL`: Optional explicit WebSocket base URL (e.g. `wss://realtime-chat-app-api.onrender.com`; defaults to `VITE_API_URL` with `http` replaced by `ws`)

## Data model

- `users` — email, display name, Argon2id password hash
- `rooms` & `room_members` — study rooms and explicit membership rows
- `messages` — `id INTEGER PRIMARY KEY AUTOINCREMENT`, `room_id`, `sender_id`, `body`, `created_at_utc`

SQLite (`DATABASE_URL=sqlite:///./chat.db`) is the default with WAL mode enabled. Set `DATABASE_URL` to a PostgreSQL URL to switch databases.

## REST API

| Method | Path | Auth | Notes |
| --- | --- | --- | --- |
| `GET` | `/health` | No | Liveness + active room/connection counts |
| `POST` | `/auth/register` | No | Creates user (Argon2id), returns JWT |
| `POST` | `/auth/login` | No | Verifies password, returns JWT |
| `GET` | `/auth/me` | Bearer | Current user profile |
| `GET` | `/rooms` | Bearer | Lists rooms with membership & online counts |
| `POST` | `/rooms` | Bearer | Creates a room and joins creator |
| `POST` | `/rooms/{id}/join` | Bearer | Idempotently joins a room |
| `GET` | `/rooms/{id}/messages?limit=&before_id=&after_id=` | Bearer (member) | Returns `403` for non-members; scroll-back (`before_id`) and gap-fill (`after_id`) |

## WebSocket protocol (`WS /ws/rooms/{room_id}?token=<jwt>`)

JWT validity and room membership are checked **before** `accept()`. Unauthorized connections close immediately with code `1008` (Policy Violation).

> **Token-in-query-param trade-off:** Browsers cannot attach custom `Authorization` headers to the native `WebSocket` handshake. Passing `?token=` enables strict pre-accept auth, but query strings can appear in reverse-proxy access logs (this app itself never logs tokens). In production, prefer an `HttpOnly` session cookie, a short-lived one-time WS ticket, or an initial `auth` frame after connect.

| Direction | `type` | Payload fields | Persisted? | Notes |
| --- | --- | --- | --- | --- |
| Client -> Server | `message` | `body`, optional `client_ref` | Yes | Inserted & committed before broadcast |
| Server -> Room | `message` | `message: {id, room_id, sender_id, sender_name, body, created_at_utc}`, optional `client_ref` | Yes | Canonical server `id` matches REST history |
| Client -> Server | `typing` | `is_typing` (`bool`) | No | Relayed to others in the room |
| Server -> Others | `typing` | `room_id`, `user_id`, `display_name`, `is_typing` | No | Client clears indicator after ~3 s |
| Server -> Client | `presence_snapshot` | `room_id`, `online_users: [{user_id, display_name}]` | No | Always sent as frame #1 before room registration |
| Server -> Room | `presence` | `room_id`, `user_id`, `display_name`, `status`, `online_users` | No | Emitted on first tab open / last tab close |
| Server -> Client | `ping` | `ts` | No | Default interval `25s`, timeout `60s` |
| Client -> Server | `pong` | — | No | Refreshes socket liveness |
| Client -> Server | `ping` | — | No | Server immediately replies `pong` |
| Server -> Client | `error` | `detail` | No | Validation error; socket stays open |

## Presence & reconnect flow

1. On connect, the server sends `presence_snapshot` *before* adding the socket to the room map so concurrent joins never interleave a `presence` event ahead of the snapshot.
2. When a socket drops, the client waits with exponential backoff (`1s -> 2s -> 4s ...`, capped at `15s` + jitter) and pauses while `navigator.onLine` is false.
3. On reconnect, the client fetches `GET /rooms/{id}/messages?after_id=<last_seen_id>` and merges REST + live WebSocket messages by `id`.
4. Any dead socket caught during `broadcast()` is pruned immediately without disrupting healthy clients.

## 50-client WebSocket load test

Run the self-contained benchmark (starts a temporary local `uvicorn` + SQLite DB):

```bash
python scripts/load_test.py
```

Latest measured result saved in [results/load_test.json](results/load_test.json) and [results/load_test.txt](results/load_test.txt) (single local process, `10` senders × `2` messages, `20 ms` pacing):

| Metric | Result |
| --- | --- |
| Concurrent WebSocket clients | `50` (connected in `0.113 s`) |
| Messages sent | `20` |
| Deliveries received | `1000 / 1000` (`100.0%`) |
| Unique broadcast IDs / DB rows | `20 / 20` |
| Total fan-out time | `0.429 s` (`2333.7` deliveries/sec) |
| Latency min / mean / p50 | `1.64` / `4.95` / `5.0` ms |
| Latency p95 / p99 / max | `7.74` / `9.23` / `10.0` ms |
| Errors | `0` |

## Tests & CI

```bash
pytest --cov=backend --cov-report=term-missing
```

Covers auth, room membership enforcement (`403` REST / `1008` WS), persistence-first broadcasts, `before_id` pagination and `after_id` gap-fill ordering, multi-tab presence, non-persisted typing relay, heartbeat `ping`/`pong`, and dead socket pruning. CI runs backend tests, the sole-`README.md` check, and `pnpm run build` via [.github/workflows/ci.yml](.github/workflows/ci.yml).

## Known limitations

- **Single-instance in-memory state:** active sockets and presence live in one process. Scaling to multiple workers or servers requires a shared fan-out layer (such as Redis Pub/Sub) and a shared presence store.
- **No end-to-end encryption (E2EE):** messages are stored as plaintext in the database so the server can serve paginated history and gap-fill.
- **SQLite defaults:** great for local dev and modest rooms, but heavy concurrent write load should move to PostgreSQL via `DATABASE_URL`.
- **No message editing, deletion, attachments, or read receipts:** intentionally kept out of scope to keep the protocol and codebase easy to read.
