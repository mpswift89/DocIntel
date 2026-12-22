"""Run the whole CargaMesh stack natively (no Docker needed): `make dev`.

Starts crm-api, the three MCP servers, the orchestrator and (optionally) the Vite dashboard as child
processes with prefixed, coloured logs; waits for health checks; stops everything on Ctrl-C.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / ".venv" / "bin"
COLORS = ["\033[36m", "\033[35m", "\033[33m", "\033[32m", "\033[34m", "\033[91m"]
RESET = "\033[0m"

SERVICES = [
    ("crm-api", [str(BIN / "crm-api")], 8100, "/healthz"),
    ("mcp-crm-read", [str(BIN / "mcp-crm-read")], 8101, "/healthz"),
    ("mcp-crm-write", [str(BIN / "mcp-crm-write")], 8102, "/healthz"),
    ("mcp-tariff-kb", [str(BIN / "mcp-tariff-kb")], 8103, "/healthz"),
    ("orchestrator", [str(BIN / "orchestrator")], 8000, "/readyz"),
]


def pump(name: str, color: str, proc: subprocess.Popen[str]) -> None:
    assert proc.stdout
    for line in proc.stdout:
        sys.stdout.write(f"{color}{name:>14}{RESET} │ {line}")
    sys.stdout.flush()


def wait_http(url: str, timeout: float = 60) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status < 500:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-web", action="store_true", help="do not start the Vite dashboard")
    args = ap.parse_args()

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    procs: list[subprocess.Popen[str]] = []

    def stop(*_: object) -> None:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()

    signal.signal(signal.SIGTERM, lambda *_: (stop(), sys.exit(0)))
    services = list(SERVICES)
    if not args.no_web:
        services.append(("dashboard", ["npm", "run", "dev", "--", "--host", "127.0.0.1"], 5173, "/"))
    try:
        for i, (name, cmd, port, health) in enumerate(services):
            cwd = ROOT / "web" / "crm-dashboard" if name == "dashboard" else ROOT
            proc = subprocess.Popen(cmd, cwd=cwd, env={**env, "PORT": str(port)}, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            procs.append(proc)
            threading.Thread(target=pump, args=(name, COLORS[i % len(COLORS)], proc), daemon=True).start()
            if not wait_http(f"http://127.0.0.1:{port}{health}", 90):
                print(f"!! {name} did not become healthy on :{port}", file=sys.stderr)
                stop()
                return 1
            print(f"✔ {name} ready on http://127.0.0.1:{port}", flush=True)
        print("\nCargaMesh is up:\n  dashboard     http://127.0.0.1:5173\n  orchestrator  http://127.0.0.1:8000/docs\n"
              "  crm-api       http://127.0.0.1:8100/docs\n  MCP servers   :8101/mcp  :8102/mcp  :8103/mcp\nCtrl-C to stop.\n")
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
        dead = [services[i][0] for i, p in enumerate(procs) if p.poll() is not None]
        print(f"!! process exited: {dead}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        stop()


if __name__ == "__main__":
    raise SystemExit(main())
