"""Audit log, approvals and cluster health API."""
import hmac
import json
import os
import time

from fastapi import Depends, FastAPI, Header, HTTPException
from prometheus_client import make_asgi_app
from pydantic import BaseModel, Field


class MemoryStore:
    """Used by tests and local runs without Redis."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value

    def set_if_absent(self, key, value):
        return self.data.setdefault(key, value) == value

    def add(self, incident_id, score):
        self.data.setdefault("index", {})[incident_id] = score

    def newest(self, limit):
        index = self.data.get("index", {})
        return sorted(index, key=index.get, reverse=True)[:limit]

    def ping(self):
        return True


class RedisStore:
    def __init__(self, url):
        import redis

        self.r = redis.Redis.from_url(url, decode_responses=True, socket_timeout=3)

    def get(self, key):
        return self.r.get(key)

    def set(self, key, value):
        self.r.set(key, value)

    def set_if_absent(self, key, value):
        return bool(self.r.set(key, value, nx=True))

    def add(self, incident_id, score):
        self.r.zadd("index", {incident_id: score})

    def newest(self, limit):
        return self.r.zrevrange("index", 0, limit - 1)

    def ping(self):
        return self.r.ping()


class Decision(BaseModel):
    approved: bool
    by: str = Field(min_length=1, max_length=60)


def create_app(store, operator_token, controller_token):
    if len(operator_token) < 16 or len(controller_token) < 16 or operator_token == controller_token:
        raise RuntimeError("tokens must be two different strings of 16+ characters")
    app = FastAPI(title="KubeSentinel API")
    app.mount("/metrics", make_asgi_app())

    def require(*allowed):
        def check(authorization: str = Header(default="")):
            given = authorization.removeprefix("Bearer ").encode()
            if not any(hmac.compare_digest(given, t.encode()) for t in allowed):
                raise HTTPException(401, "invalid token")
        return Depends(check)

    reader = require(operator_token, controller_token)
    operator = require(operator_token)
    controller = require(controller_token)

    def load(incident_id):
        raw = store.get(f"incident:{incident_id}")
        if raw is None:
            raise HTTPException(404, "incident not found")
        incident = json.loads(raw)
        # Decisions live under their own key so controller writes can never overwrite them.
        decision = store.get(f"decision:{incident_id}")
        if decision:
            incident["decision"] = json.loads(decision)
        return incident

    @app.get("/healthz")
    def healthz():
        try:
            store.ping()
        except Exception as exc:
            raise HTTPException(503, "datastore unavailable") from exc
        return {"status": "ok"}

    @app.put("/api/incidents/{incident_id}", dependencies=[controller])
    def upsert(incident_id: str, incident: dict):
        if incident.get("id") != incident_id:
            raise HTTPException(400, "id mismatch")
        incident.pop("decision", None)
        store.set(f"incident:{incident_id}", json.dumps(incident))
        store.add(incident_id, incident.get("created_at", time.time()))
        return load(incident_id)

    @app.get("/api/incidents", dependencies=[reader])
    def list_incidents(limit: int = 50):
        return [load(i) for i in store.newest(max(1, min(limit, 500)))]

    @app.get("/api/incidents/{incident_id}", dependencies=[reader])
    def get_incident(incident_id: str):
        return load(incident_id)

    @app.post("/api/incidents/{incident_id}/decision", dependencies=[operator])
    def decide(incident_id: str, body: Decision):
        if load(incident_id)["status"] != "awaiting_approval":
            raise HTTPException(409, "incident is not awaiting approval")
        value = json.dumps({"approved": body.approved, "by": body.by, "at": time.time()})
        if not store.set_if_absent(f"decision:{incident_id}", value):
            raise HTTPException(409, "a decision was already recorded")
        return load(incident_id)

    @app.put("/api/cluster", dependencies=[controller])
    def put_cluster(snapshot: dict):
        store.set("cluster", json.dumps(snapshot))
        return {"ok": True}

    @app.get("/api/cluster", dependencies=[reader])
    def get_cluster():
        return json.loads(store.get("cluster") or '{"at": 0, "deployments": []}')

    return app


def build():
    url = os.getenv("REDIS_URL")
    return create_app(RedisStore(url) if url else MemoryStore(),
                      os.environ["OPERATOR_TOKEN"], os.environ["CONTROLLER_TOKEN"])
