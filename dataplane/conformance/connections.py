"""How many connections the data plane opens to a backend that is slow to answer.

Run from the repository root, after `cargo build --release` in dataplane/:

    python dataplane/conformance/connections.py

Without a limit, every request waiting on a backend holds a connection of its own, so a moment's
stall with thousands of requests a second opens thousands of connections: more than a backend's
server allows (nginx closes idle ones to make room, and requests sent on them fail) or more than
the gateway has local ports for. `--max-backend-connections` caps them; requests past the cap wait
for a connection, as the Python gateway's client waits for one from its pool.

A backend that takes a moment over every answer counts the connections open to it at once. Many
requests are sent together through the data plane with a small cap: every one must be answered,
and the backend must never see more connections than the cap. The same with a large cap must
open more, or the check proves nothing.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "dataplane/target/release/dataplane"
KEY = "sk-connections-check"
SENT = 48  # requests in flight at once
DELAY = 0.2  # seconds the backend takes over each answer


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Backend:
    """Answers every request after DELAY, keeping connections open, and records the most open at once."""

    def __init__(self):
        self.lock, self.open, self.most = threading.Lock(), 0, 0
        self.listener = socket.create_server(("127.0.0.1", 0), backlog=1024)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def reset(self):
        with self.lock:
            self.most = self.open

    def accept(self):
        while True:
            conn, _ = self.listener.accept()
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with self.lock:
            self.open += 1
            self.most = max(self.most, self.open)
        try:
            buf = b""
            while True:
                while b"\r\n\r\n" not in buf:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    buf += chunk
                _, buf = buf.split(b"\r\n\r\n", 1)
                time.sleep(DELAY)
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 11\r\n\r\n{\"ok\":true}")
        except OSError:
            pass
        finally:
            with self.lock:
                self.open -= 1
            conn.close()


def through(backend, cap, tmp):
    """The most connections the backend saw open at once, and the statuses of SENT requests sent together."""
    snapshot = os.path.join(tmp, f"snapshot-{cap}.json")
    with open(snapshot, "w") as f:
        json.dump({"revision": "connections", "keys": [{"hash": hashlib.sha256(KEY.encode()).hexdigest(), "id": "k1",
                                                        "rate_limit_per_minute": 1_000_000, "rate_limit_per_hour": 1_000_000}]}, f)
    port = free_port()
    plane = subprocess.Popen([str(BIN), "--listen", f"127.0.0.1:{port}", "--snapshot", snapshot, "--workers", "2",
                              "--max-backend-connections", str(cap), "--backend", f"http://127.0.0.1:{backend.port}",
                              "--control", f"http://127.0.0.1:{free_port()}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        url = f"http://127.0.0.1:{port}/api/slow"
        time.sleep(0.5)
        if plane.poll() is not None:
            sys.exit(f"the data plane exited at once (code {plane.returncode}); does it know --max-backend-connections?")
        for _ in range(100):
            try:
                if httpx.get(url, headers={"X-API-Key": KEY}, timeout=5).status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.05)
        time.sleep(1)  # let the warm-up connection settle
        backend.reset()
        # A client of its own per request: each arrives on a connection of its own, spread over both workers.
        get = lambda _: httpx.get(url, headers={"X-API-Key": KEY}, timeout=30).status_code
        with ThreadPoolExecutor(SENT) as pool:
            statuses = list(pool.map(get, range(SENT)))
        return backend.most, statuses
    finally:
        plane.terminate()
        plane.wait(timeout=10)


def main():
    if not BIN.exists():
        print(f"build the data plane first: {BIN} is missing")
        return 2
    backend = Backend()
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for cap, within in ((4, True), (1024, False)):
            most, statuses = through(backend, cap, tmp)
            answered = statuses.count(200) == SENT
            ok = answered and ((most <= cap) if within else (most > 4))
            what = f"at most {cap}" if within else "more than 4 (so the small cap is what held them)"
            print(f"{'PASS' if ok else 'FAIL'}  --max-backend-connections {cap}: {SENT} requests at once opened {most} connections, "
                  f"expected {what}; {statuses.count(200)}/{SENT} answered 200")
            failed += not ok
    print(f"{failed} FAILED" if failed else "ALL PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
