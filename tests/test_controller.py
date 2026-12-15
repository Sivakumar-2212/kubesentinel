"""Drives the whole control loop against a fake cluster with a fake clock."""
import copy
from datetime import UTC, datetime
from pathlib import Path

import pytest
from incident_analyzer import Metrics, classify, pod_symptom, redact
from policy import load_policies
from watcher import Controller

CFG = load_policies(Path(__file__).resolve().parents[1] / "controller" / "policies.yaml")
T0 = 1_800_000_000


def iso(at):
    return datetime.fromtimestamp(at, UTC).isoformat()


def template(image, limit="128Mi"):
    return {"metadata": {"labels": {"app": "demo"}}, "spec": {"containers": [
        {"name": "app", "image": image, "resources": {"limits": {"memory": limit}}}]}}


class FakeKube:
    def __init__(self, images=("app:1",)):
        self.patches = []
        self.state = None  # None means healthy
        self.rs = [{"metadata": {"name": f"demo-{i}", "labels": {"pod-template-hash": str(i)},
                                 "creationTimestamp": iso(T0 - 10_000 if i == 1 else T0 - 60),
                                 "annotations": {"deployment.kubernetes.io/revision": str(i)}},
                    "spec": {"template": template(img)}}
                   for i, img in enumerate(images, 1)][::-1]

    def deployments(self):
        ready = 0 if self.state else 1
        return [{"metadata": {"namespace": "demo", "name": "app", "uid": "u", "generation": 1},
                 "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "demo"}},
                          "template": copy.deepcopy(self.rs[0]["spec"]["template"])},
                 "status": {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1,
                            "availableReplicas": ready}}]

    def deployment(self, ns, name):
        deploy = self.deployments()[0]
        for patch in self.patches:
            spec = patch["spec"]["template"].get("spec", {}) if isinstance(patch, dict) else {}
            if "containers" in spec:
                change = patch["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
                deploy["spec"]["template"] = template("app:1", change["memory"])
        return deploy

    def replicasets(self, ns, deploy):
        return copy.deepcopy(self.rs)

    def pods(self, ns, deploy):
        status = {"name": "app", "ready": not self.state, "restartCount": 0, "state": {}}
        if self.state == "crash":
            status["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
        if self.state == "oom":
            status["lastState"] = {"terminated": {"reason": "OOMKilled"}}
        return [{"metadata": {"name": "p",
                              "labels": self.rs[0]["metadata"]["labels"]},
                 "status": {"containerStatuses": [status]}}]

    def logs(self, *args):
        return "boom password=hunter2"

    def events(self, *args):
        return []

    def patch_deployment(self, ns, name, body):
        self.patches.append(body)


class FakeStore:
    def __init__(self):
        self.saved, self.decisions = {}, {}

    def save(self, inc):
        self.saved[inc["id"]] = copy.deepcopy(inc)

    def get(self, i):
        return {**self.saved[i], **({"decision": self.decisions[i]} if i in self.decisions else {})}

    def all(self):
        return list(self.saved.values())[::-1]

    def heartbeat(self, snapshot):
        self.snapshot = snapshot


class Clock:
    now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def make(kube, clock, store=None):
    store = store or FakeStore()
    return Controller(kube, store, Metrics(""), CFG, clock), store


def only(store):
    (incident,) = store.saved.values()
    return incident


def advance(ctrl, clock, seconds):
    clock.now += seconds
    ctrl.tick()


def test_crash_restart_verified(clock):
    kube = FakeKube()
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    assert only(store)["category"] == "app_crash"
    assert only(store)["status"] == "verifying"
    assert "hunter2" not in only(store)["evidence"]["logs"]
    kube.state = None
    advance(ctrl, clock, 5)
    assert only(store)["status"] == "verifying"  # not stable long enough yet
    advance(ctrl, clock, 31)
    assert only(store)["status"] == "resolved"
    assert len(kube.patches) == 1


def test_never_loops_forever(clock):
    kube = FakeKube()
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    for _ in range(100):
        advance(ctrl, clock, 20)
    assert len(kube.patches) == 2
    assert only(store)["status"] == "escalated"


def test_retry_cap_survives_controller_restart(clock):
    kube = FakeKube()
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    ctrl, _ = make(kube, clock, store)
    for _ in range(100):
        advance(ctrl, clock, 20)
    assert len(kube.patches) == 2


def test_bad_release_rolls_back(clock):
    kube = FakeKube(images=("app:1", "app:broken"))
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    assert only(store)["category"] == "bad_release"
    assert kube.patches[0][0]["value"]["spec"]["containers"][0]["image"] == "app:1"


def test_never_rolls_forward_to_a_removed_bad_release(clock):
    kube = FakeKube(images=("app:1", "app:broken"))
    kube.rs.reverse()  # after a rollback the older ReplicaSet is current again
    kube.rs[0]["metadata"]["creationTimestamp"] = iso(T0 - 120)
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    assert only(store)["category"] == "app_crash"


def test_redeploying_an_old_bad_template_rolls_back_to_last_healthy(clock):
    kube = FakeKube()
    ctrl, store = make(kube, clock)
    ctrl.tick()
    advance(ctrl, clock, 40)  # app:1 is now known to be healthy
    bad = {"metadata": {"name": "demo-0", "labels": {"pod-template-hash": "0"},
                        "creationTimestamp": iso(T0 - 50_000), "annotations": {}},
           "spec": {"template": template("app:broken")}}
    kube.rs.insert(0, bad)  # an old ReplicaSet being reused
    kube.state = "crash"
    advance(ctrl, clock, 5)
    assert only(store)["category"] == "bad_release"
    assert kube.patches[0][0]["value"]["spec"]["containers"][0]["image"] == "app:1"


def test_replicasets_left_by_restarts_do_not_look_like_a_new_release(clock):
    kube = FakeKube(images=("app:broken", "app:1"))
    notes = {"annotations": {"kubesentinel.io/restartedAt": "x"}, "labels": {"app": "demo"}}
    kube.rs[0]["spec"]["template"]["metadata"] = notes
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    assert only(store)["category"] == "app_crash"


def test_oom_waits_for_approval(clock):
    kube = FakeKube()
    kube.state = "oom"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    assert only(store)["status"] == "awaiting_approval"
    advance(ctrl, clock, 60)
    assert kube.patches == []
    store.decisions[only(store)["id"]] = {"approved": True, "by": "asha"}
    advance(ctrl, clock, 5)
    limits = kube.patches[0]["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
    assert limits["memory"] == "256Mi"


def test_own_memory_change_is_not_treated_as_a_bad_release(clock):
    kube = FakeKube()
    kube.state = "oom"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    first = only(store)["id"]
    store.decisions[first] = {"approved": True, "by": "asha"}
    advance(ctrl, clock, 5)
    kube.rs.insert(0, {"metadata": {"name": "demo-2", "labels": {"pod-template-hash": "2"},
                                    "creationTimestamp": iso(clock.now), "annotations": {}},
                       "spec": {"template": template("app:1", "256Mi")}})
    kube.state = None
    advance(ctrl, clock, 5)
    advance(ctrl, clock, 40)
    kube.state = "crash"
    advance(ctrl, clock, 5)
    newest = max(store.saved.values(), key=lambda i: i["created_at"])
    assert newest["id"] != first and newest["category"] == "app_crash"


def test_rejection_does_nothing(clock):
    kube = FakeKube()
    kube.state = "oom"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    store.decisions[only(store)["id"]] = {"approved": False, "by": "asha"}
    advance(ctrl, clock, 5)
    assert kube.patches == []
    assert only(store)["status"] == "escalated"


def test_stale_approval_is_discarded(clock):
    kube = FakeKube()
    kube.state = "oom"
    ctrl, store = make(kube, clock)
    ctrl.tick()
    first = only(store)["id"]
    store.decisions[first] = {"approved": True, "by": "asha"}
    kube.rs[0]["spec"]["template"] = template("app:2")
    advance(ctrl, clock, 5)
    assert kube.patches == []
    assert store.saved[first]["status"] == "superseded"


def test_new_release_retires_an_escalated_incident(clock):
    kube = FakeKube()
    kube.state = "crash"
    ctrl, store = make(kube, clock)
    for _ in range(30):
        advance(ctrl, clock, 20)
    first = only(store)["id"]
    kube.rs.insert(0, {"metadata": {"name": "demo-2", "labels": {"pod-template-hash": "2"},
                                    "creationTimestamp": iso(clock.now), "annotations": {}},
                       "spec": {"template": template("app:broken")}})
    advance(ctrl, clock, 5)
    advance(ctrl, clock, 5)
    assert store.saved[first]["status"] == "superseded"
    newest = max(store.saved.values(), key=lambda i: i["created_at"])
    assert newest["category"] == "bad_release"


def test_classification():
    assert classify("crash_loop", True, True) == "bad_release"
    assert classify("image_pull", False, False) == "unknown"
    assert classify("unready", False, True) == "unready"


def test_brief_unreadiness_is_ignored():
    pod = {"status": {"containerStatuses": [
        {"name": "app", "ready": False, "state": {"running": {"startedAt": iso(T0)}}}]}}
    assert pod_symptom(pod, T0 + 10, 60) is None
    assert pod_symptom(pod, T0 + 90, 60)[0] == "unready"


@pytest.mark.parametrize("line", [
    "password=hunter2", "API_KEY: hunter2", '{"token": "hunter2"}',
    "Authorization: Bearer hunter2", "redis://user:hunter2@redis:6379"])
def test_redaction(line):
    assert "hunter2" not in redact(line)
