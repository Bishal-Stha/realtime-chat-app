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

> All seeded accounts and messages are fake demo data for local testing only.
