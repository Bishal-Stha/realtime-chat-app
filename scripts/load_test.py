"""50-client concurrent WebSocket load test for realtime-chat-app.

Usage:
    # Self-contained run (spawns a temporary local uvicorn + SQLite DB):
    python scripts/load_test.py

    # Against an already-running server:
    python scripts/load_test.py --url http://127.0.0.1:8000

Writes real measured metrics to results/load_test.json and results/load_test.txt.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import websockets

ROOT = Path(__file__).resolve().parent.parent


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


async def _wait_for_server(base_url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(timeout=2.0) as client:
        while time.monotonic() < deadline:
            try:
                res = await client.get(f"{base_url}/health")
                if res.status_code == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.15)
    raise RuntimeError(f"Server at {base_url} did not become ready within {timeout_s}s")


async def run_load_test(
    base_url: str,
    num_clients: int,
    num_senders: int,
    messages_per_sender: int,
    pacing_ms: float,
    receive_timeout_s: float,
) -> dict[str, Any]:
    run_tag = uuid.uuid4().hex[:8]
    ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")
    room_name = f"loadtest-{run_tag}"
    password = "LoadTestPassword123!"

    errors: list[str] = []
    tokens: list[str] = []
    send_times: dict[str, float] = {}
    latencies_ms: list[float] = []
    unique_msg_ids: set[int] = set()
    received_deliveries = 0
    lock = asyncio.Lock()

    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as http:
        # 1. Register load-test users (small serial chunks avoid SQLite lock spikes).
        for idx in range(num_clients):
            email = f"load-{run_tag}-{idx:02d}@example.com"
            res = await http.post(
                "/auth/register",
                json={
                    "email": email,
                    "display_name": f"LoadUser {idx:02d}",
                    "password": password,
                },
            )
            res.raise_for_status()
            tokens.append(res.json()["access_token"])

        # 2. Create a fresh room and join all clients.
        creator_hdr = {"Authorization": f"Bearer {tokens[0]}"}
        room_res = await http.post(
            "/rooms",
            headers=creator_hdr,
            json={"name": room_name, "topic": "Automated 50-client load test"},
        )
        room_res.raise_for_status()
        room_id = room_res.json()["id"]

        for tok in tokens[1:]:
            join_res = await http.post(
                f"/rooms/{room_id}/join",
                headers={"Authorization": f"Bearer {tok}"},
            )
            join_res.raise_for_status()

    # 3. Connect all WebSocket clients concurrently.
    async def _connect_one(tok: str) -> Any:
        url = f"{ws_base}/ws/rooms/{room_id}?token={tok}"
        ws = await websockets.connect(url, ping_interval=None, max_size=2**20)
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        snap = json.loads(raw)
        if snap.get("type") != "presence_snapshot":
            raise RuntimeError(f"Expected presence_snapshot, got {snap}")
        return ws

    t_connect_start = time.perf_counter()
    sockets = await asyncio.gather(*[_connect_one(tok) for tok in tokens])
    connect_elapsed_s = time.perf_counter() - t_connect_start

    total_expected_sent = min(num_senders, num_clients) * messages_per_sender
    expected_deliveries = total_expected_sent * num_clients
    done_event = asyncio.Event()

    async def _reader(client_idx: int, ws: Any) -> None:
        nonlocal received_deliveries
        try:
            async for raw in ws:
                recv_ts = time.perf_counter()
                data = json.loads(raw)
                kind = data.get("type")
                if kind == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
                    continue
                if kind == "message":
                    ref = data.get("client_ref")
                    msg_id = data.get("message", {}).get("id")
                    async with lock:
                        received_deliveries += 1
                        if isinstance(msg_id, int):
                            unique_msg_ids.add(msg_id)
                        if isinstance(ref, str) and ref in send_times:
                            latencies_ms.append((recv_ts - send_times[ref]) * 1000.0)
                        if received_deliveries >= expected_deliveries:
                            done_event.set()
        except websockets.ConnectionClosed:
            return
        except Exception as exc:  # noqa: BLE001
            errors.append(f"reader[{client_idx}]: {type(exc).__name__}: {exc}")

    reader_tasks = [asyncio.create_task(_reader(i, ws)) for i, ws in enumerate(sockets)]

    # Allow initial presence broadcasts to settle before timing message fan-out.
    await asyncio.sleep(0.25)

    # 4. Send messages from the first `num_senders` clients.
    t_send_start = time.perf_counter()
    sent_count = 0
    for round_idx in range(messages_per_sender):
        for sender_idx in range(min(num_senders, num_clients)):
            client_ref = f"{run_tag}-r{round_idx}-s{sender_idx}"
            payload = {
                "type": "message",
                "body": f"[loadtest] round={round_idx + 1} sender={sender_idx:02d}",
                "client_ref": client_ref,
            }
            send_times[client_ref] = time.perf_counter()
            try:
                await sockets[sender_idx].send(json.dumps(payload))
                sent_count += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"send[{client_ref}]: {type(exc).__name__}: {exc}")
            if pacing_ms > 0:
                await asyncio.sleep(pacing_ms / 1000.0)

    # 5. Wait for all deliveries across all 50 clients.
    try:
        await asyncio.wait_for(done_event.wait(), timeout=receive_timeout_s)
    except asyncio.TimeoutError:
        errors.append(
            f"Timed out waiting for deliveries ({received_deliveries}/{expected_deliveries})"
        )
    total_elapsed_s = time.perf_counter() - t_send_start

    # 6. Close all sockets cleanly.
    await asyncio.gather(*[ws.close() for ws in sockets], return_exceptions=True)
    for task in reader_tasks:
        task.cancel()
    await asyncio.gather(*reader_tasks, return_exceptions=True)

    # 7. Verify DB persistence matches unique broadcast IDs via REST history.
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as http:
        hist_res = await http.get(
            f"/rooms/{room_id}/messages?limit=200",
            headers={"Authorization": f"Bearer {tokens[0]}"},
        )
        hist_res.raise_for_status()
        db_persisted_count = len(hist_res.json()["messages"])

    latencies_ms.sort()
    completeness = (
        (received_deliveries / expected_deliveries) * 100.0
        if expected_deliveries > 0
        else 0.0
    )
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "target_url": base_url,
        "clients_connected": len(sockets),
        "senders": min(num_senders, num_clients),
        "messages_per_sender": messages_per_sender,
        "pacing_ms": pacing_ms,
        "connect_elapsed_s": round(connect_elapsed_s, 3),
        "messages_sent": sent_count,
        "expected_deliveries": expected_deliveries,
        "received_deliveries": received_deliveries,
        "delivery_completeness_pct": round(completeness, 2),
        "unique_broadcast_ids": len(unique_msg_ids),
        "db_persisted_count": db_persisted_count,
        "total_elapsed_s": round(total_elapsed_s, 3),
        "throughput_deliveries_per_sec": round(
            received_deliveries / total_elapsed_s if total_elapsed_s > 0 else 0.0, 1
        ),
        "latency_ms": {
            "min": round(latencies_ms[0], 2) if latencies_ms else 0.0,
            "mean": round(statistics.fmean(latencies_ms), 2) if latencies_ms else 0.0,
            "p50": round(_percentile(latencies_ms, 50), 2),
            "p95": round(_percentile(latencies_ms, 95), 2),
            "p99": round(_percentile(latencies_ms, 99), 2),
            "max": round(latencies_ms[-1], 2) if latencies_ms else 0.0,
        },
        "error_count": len(errors),
        "errors": errors,
    }


def _format_summary(report: dict[str, Any]) -> str:
    lat = report["latency_ms"]
    return "\n".join(
        [
            "CSIT Study-Group Real-Time Chat — 50-Client WebSocket Load Test",
            "================================================================",
            f"Timestamp (UTC):       {report['timestamp_utc']}",
            f"Concurrent clients:    {report['clients_connected']}",
            f"Senders x msgs/sender: {report['senders']} x {report['messages_per_sender']} (pacing {report['pacing_ms']} ms)",
            f"Connect elapsed:       {report['connect_elapsed_s']} s",
            f"Messages sent:         {report['messages_sent']}",
            f"Deliveries received:   {report['received_deliveries']} / {report['expected_deliveries']} ({report['delivery_completeness_pct']}%)",
            f"Unique IDs / DB rows:  {report['unique_broadcast_ids']} / {report['db_persisted_count']}",
            f"Total fan-out time:    {report['total_elapsed_s']} s",
            f"Throughput:            {report['throughput_deliveries_per_sec']} deliveries/sec",
            f"Latency min/mean/p50:  {lat['min']} / {lat['mean']} / {lat['p50']} ms",
            f"Latency p95/p99/max:   {lat['p95']} / {lat['p99']} / {lat['max']} ms",
            f"Errors:                {report['error_count']}",
            "",
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="50-client WebSocket load test")
    parser.add_argument("--url", default=None, help="Existing server base URL (e.g. http://127.0.0.1:8000)")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--senders", type=int, default=10)
    parser.add_argument("--messages-per-sender", type=int, default=2)
    parser.add_argument("--pacing-ms", type=float, default=20.0)
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args()

    proc: subprocess.Popen[str] | None = None
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    base_url = args.url

    try:
        if not base_url:
            port = _find_free_port()
            base_url = f"http://127.0.0.1:{port}"
            temp_dir = tempfile.TemporaryDirectory()
            db_path = Path(temp_dir.name) / "loadtest.db"
            env = os.environ.copy()
            env["DATABASE_URL"] = f"sqlite:///{db_path}"
            env["JWT_SECRET"] = "local-load-test-secret-only-32bytes!"
            env["AUTO_SEED"] = "0"
            env["HEARTBEAT_INTERVAL_SECONDS"] = "25"
            env["HEARTBEAT_TIMEOUT_SECONDS"] = "60"
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "backend.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--log-level",
                    "warning",
                ],
                cwd=str(ROOT),
                env=env,
            )

        async def _execute() -> dict[str, Any]:
            await _wait_for_server(base_url)  # type: ignore[arg-type]
            return await run_load_test(
                base_url=base_url,  # type: ignore[arg-type]
                num_clients=args.clients,
                num_senders=args.senders,
                messages_per_sender=args.messages_per_sender,
                pacing_ms=args.pacing_ms,
                receive_timeout_s=args.timeout,
            )

        report = asyncio.run(_execute())
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if temp_dir is not None:
            temp_dir.cleanup()

    results_dir = ROOT / "results"
    results_dir.mkdir(exist_ok=True)
    json_path = results_dir / "load_test.json"
    txt_path = results_dir / "load_test.txt"

    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary = _format_summary(report)
    txt_path.write_text(summary, encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
