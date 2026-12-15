"""Deliberately breakable service used to demonstrate self-healing.

Failure markers live in an emptyDir: they survive container restarts (so the pod really
crash-loops) but disappear when the pod is replaced (so a rollout restart really fixes it).
"""
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException

STATE = Path(os.getenv("STATE_DIR", "/tmp/state"))
STATE.mkdir(parents=True, exist_ok=True)

if os.getenv("CRASH_ON_START") == "true":
    raise SystemExit("FATAL: CRASH_ON_START=true (simulated bad release)")
if (STATE / "crash").exists():
    raise SystemExit("FATAL: corrupted local state (simulated application fault)")

app = FastAPI(title="KubeSentinel demo app")


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    if (STATE / "unready").exists():
        raise HTTPException(503, "dependency connection lost (simulated)")
    return {"status": "ready"}


@app.get("/")
def index():
    return {"service": "demo-app", "version": os.getenv("APP_VERSION", "v1")}


@app.post("/chaos/{kind}")
def chaos(kind: str):
    if kind == "crash":
        (STATE / "crash").touch()
        threading.Timer(0.5, os._exit, args=(1,)).start()
    elif kind == "unready":
        (STATE / "unready").touch()
    elif kind == "oom":
        (STATE / "oom").touch()
        threading.Thread(target=leak, daemon=True).start()
    elif kind == "cpu":
        threading.Thread(target=burn, args=(180,), daemon=True).start()
    else:
        raise HTTPException(404, "unknown failure type")
    return {"injected": kind}


def leak():
    time.sleep(0.5)
    hog = []
    while True:
        hog.append(bytearray(8 * 1024 * 1024))
        time.sleep(0.05)


def burn(seconds):
    end = time.time() + seconds
    while time.time() < end:
        sum(i * i for i in range(10_000))


# An OOM marker keeps the leak going after each restart, like a real memory leak,
# as long as the limit is small. A raised limit gives the app enough headroom.
def limit_bytes():
    try:
        return int(Path("/sys/fs/cgroup/memory.max").read_text())
    except (OSError, ValueError):
        return 0


if (STATE / "oom").exists() and 0 < limit_bytes() < 200 * 1024 * 1024:
    threading.Thread(target=leak, daemon=True).start()
