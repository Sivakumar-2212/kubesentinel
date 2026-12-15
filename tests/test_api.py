import pytest
from app import MemoryStore, create_app
from fastapi.testclient import TestClient

OP, CT = "operator-token-0123456789", "controller-token-0123456789"


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client():
    return TestClient(create_app(MemoryStore(), OP, CT))


def put(client, status):
    body = {"id": "abc", "status": status, "created_at": 1}
    return client.put("/api/incidents/abc", json=body, headers=auth(CT))


def decide(client, token=OP, approved=True):
    return client.post("/api/incidents/abc/decision",
                       json={"approved": approved, "by": "asha"}, headers=auth(token))


def test_everything_requires_a_token(client):
    assert client.get("/api/incidents").status_code == 401
    assert client.get("/api/cluster").status_code == 401
    assert client.get("/healthz").status_code == 200


def test_controller_cannot_approve_its_own_request(client):
    put(client, "awaiting_approval")
    assert decide(client, token=CT).status_code == 401


def test_decision_is_single_use_and_survives_updates(client):
    put(client, "awaiting_approval")
    assert decide(client).status_code == 200
    assert decide(client, approved=False).status_code == 409
    assert put(client, "verifying").json()["decision"]["approved"] is True


def test_cannot_decide_unless_waiting(client):
    put(client, "escalated")
    assert decide(client).status_code == 409


def test_weak_or_shared_tokens_are_refused():
    with pytest.raises(RuntimeError):
        create_app(MemoryStore(), OP, OP)
