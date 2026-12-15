"""Control loop: detect -> diagnose -> evaluate policy -> act or escalate -> verify.

One deployment has at most one open incident. All state is persisted through the backend,
so retry caps and cooldowns survive a controller restart.
"""
import logging
import os
import time
import uuid

import incident_analyzer as analyzer
import recovery_engine as engine
from policy import evaluate, load_policies
from prometheus_client import Counter, start_http_server

log = logging.getLogger("kubesentinel")
INCIDENTS = Counter("kubesentinel_incidents_total", "Incidents opened", ["category"])
ACTIONS = Counter("kubesentinel_actions_total", "Remediation actions", ["action", "result"])

OPEN = {"detected", "awaiting_approval", "verifying", "escalated"}


class Controller:
    def __init__(self, kube, store, metrics, policies, clock=time.time):
        self.kube, self.store, self.metrics = kube, store, metrics
        self.cfg, self.clock = policies, clock
        self.open = {}     # "ns/deploy" -> incident
        self.history = []  # executed actions, used for caps and cooldowns
        self.releases = {}  # "ns/deploy" -> current release, when it changed, last healthy one
        for inc in reversed(store.all()):
            self.history += [{**a, "key": inc["key"]} for a in inc.get("actions", [])]
            if inc["status"] in OPEN:
                self.open[inc["key"]] = inc

    # ---- helpers -------------------------------------------------------
    def note(self, inc, message, status=None):
        if status:
            inc["status"] = status
        inc["updated_at"] = self.clock()
        inc["timeline"].append({"at": self.clock(), "status": inc["status"], "message": message})
        log.info("%s [%s] %s", inc["key"], inc["status"], message)
        self.store.save(inc)

    def close(self, inc, status, message):
        self.note(inc, message, status)
        self.open.pop(inc["key"], None)

    def escalate(self, inc, reason):
        self.note(inc, f"escalated to a human: {reason}", "escalated")

    def track_release(self, key, deploy, healthy):
        """Watch releases as they happen. Kubernetes reuses old ReplicaSets when a template is
        applied again, so their age alone cannot tell us that something was just deployed."""
        now, fp = self.clock(), analyzer.fingerprint(deploy["spec"]["template"])
        seen = self.releases.setdefault(
            key, {"fp": fp, "changed_at": None, "good": None, "healthy_since": None})
        if seen["fp"] != fp:
            seen.update(fp=fp, changed_at=now, healthy_since=None)
        if not healthy:
            seen["healthy_since"] = None
            return
        seen["healthy_since"] = seen["healthy_since"] or now
        if now - seen["healthy_since"] >= self.cfg["global"]["verify_stable_seconds"]:
            seen["good"] = fp

    # ---- main reconcile pass -------------------------------------------
    def tick(self):
        alerts = self.metrics.alerts()
        summary = []
        for deploy in self.kube.deployments():
            try:
                summary.append(self.reconcile(deploy, alerts))
            except Exception:  # one broken deployment must not stop the loop
                log.exception("reconcile failed for %s", deploy["metadata"]["name"])
        self.store.heartbeat({"at": self.clock(), "deployments": summary,
                              "dry_run": bool(self.cfg["global"].get("dry_run"))})

    def reconcile(self, deploy, alerts):
        g = self.cfg["global"]
        ns, name = deploy["metadata"]["namespace"], deploy["metadata"]["name"]
        key = f"{ns}/{name}"
        replicasets = self.kube.replicasets(ns, deploy)
        all_pods = self.kube.pods(ns, deploy)
        pods = analyzer.current_pods(all_pods, replicasets)

        found = None
        for pod in pods:
            symptom = analyzer.pod_symptom(pod, self.clock(), g["unready_grace_seconds"])
            if symptom:
                found = (pod, *symptom)
                break
        hot = any(a.get("alertname") == "HighCpuUsage" and a.get("namespace") == ns
                  and a.get("deployment") == name for a in alerts)
        if not found and hot and pods:
            found = (pods[0], "high_cpu", "Prometheus alert HighCpuUsage is firing", None)

        self.track_release(key, deploy, engine.is_healthy(deploy) and not found)
        inc = self.open.get(key)
        if inc:
            self.progress(inc, deploy, replicasets, found)
        elif found:
            self.open_incident(key, deploy, replicasets, found)

        status = deploy.get("status", {})
        return {"namespace": ns, "name": name, "desired": deploy["spec"].get("replicas", 1),
                "available": status.get("availableReplicas", 0),
                "restarts": sum(c.get("restartCount", 0) for p in all_pods
                                for c in p.get("status", {}).get("containerStatuses", [])),
                "image": deploy["spec"]["template"]["spec"]["containers"][0]["image"],
                "healthy": engine.is_healthy(deploy) and not found}

    def open_incident(self, key, deploy, replicasets, found):
        pod, symptom, detail, container = found
        ns = deploy["metadata"]["namespace"]
        recent, previous = analyzer.release_info(
            replicasets, self.clock(), self.cfg["global"]["recent_release_seconds"])
        rollback_to = None
        seen = self.releases[key]
        if seen["changed_at"] is not None and seen["good"]:
            # Observed directly: more reliable than ReplicaSet ages.
            age = self.clock() - seen["changed_at"]
            recent = (seen["good"] != seen["fp"]
                      and age < self.cfg["global"]["recent_release_seconds"])
            previous = seen["good"] if recent else previous
            rollback_to = seen["good"] if recent else None
        # A template we changed ourselves (memory bump) must not be mistaken for a new release.
        release = analyzer.fingerprint(deploy["spec"]["template"])
        if any(h["key"] == key and h.get("release") == release for h in self.history):
            recent = False
        category = ("high_cpu" if symptom == "high_cpu"
                    else analyzer.classify(symptom, recent, previous is not None))
        rule = self.cfg["rules"].get(category, self.cfg["rules"]["unknown"])
        inc = {"id": uuid.uuid4().hex[:12], "key": key, "category": category,
               "rollback_to": rollback_to,
               "severity": rule["severity"], "summary": detail, "container": container,
               "status": "detected", "created_at": self.clock(), "updated_at": self.clock(),
               "proposed_action": rule["action"], "release": release, "actions": [], "timeline": [],
               "evidence": analyzer.collect_evidence(
                   self.kube, self.metrics, ns, pod, container,
                   int(replicasets[0]["metadata"].get("annotations", {}).get(
                       "deployment.kubernetes.io/revision", 0)) if replicasets else 0)}
        self.open[key] = inc
        INCIDENTS.labels(category).inc()
        self.note(inc, f"detected {symptom}: {detail}; diagnosed as {category}")
        self.decide(inc, deploy, replicasets)

    def decide(self, inc, deploy, replicasets):
        d = evaluate(self.cfg, inc["category"], inc["key"], self.history, self.clock())
        inc["proposed_action"] = d.action
        if d.outcome == "execute":
            self.act(inc, deploy, replicasets, d.action, d.reason)
        elif d.outcome == "approval":
            inc["approval"] = {"action": d.action, "requested_at": self.clock(),
                               "release": analyzer.signature(deploy["spec"]["template"])}
            self.note(inc, f"waiting for approval of {d.action}: {d.reason}", "awaiting_approval")
        elif d.outcome == "escalate":
            self.escalate(inc, d.reason)
        # "wait": stay in "detected" and re-evaluate on the next tick

    def act(self, inc, deploy, replicasets, action, reason):
        ns = deploy["metadata"]["namespace"]
        rule = {**self.cfg["rules"][inc["category"]], "rollback_to": inc.get("rollback_to")}
        # Record the attempt first: a failing action still counts against the retry cap.
        record = {"action": action, "category": inc["category"], "at": self.clock(),
                  "reason": reason}
        inc["actions"].append(record)
        try:
            record["result"] = engine.execute(
                action, self.kube, ns, deploy, rule, replicasets, inc.get("container"))
        except Exception as exc:
            record["result"] = f"failed: {exc}"
            self.history.append({**record, "key": inc["key"]})
            ACTIONS.labels(action, "error").inc()
            self.escalate(inc, f"{action} failed: {exc}")
            return
        changed = self.kube.deployment(ns, deploy["metadata"]["name"])
        inc["release"] = analyzer.fingerprint(changed["spec"]["template"])
        if action in ("increase_memory", "rollback"):
            record["release"] = inc["release"]
        self.history.append({**record, "key": inc["key"]})
        inc["verify"] = {"deadline": self.clock() + self.cfg["global"]["verify_timeout_seconds"],
                         "healthy_since": None}
        self.note(inc, f"{action}: {record['result']}", "verifying")

    def progress(self, inc, deploy, replicasets, found):
        g, now = self.cfg["global"], self.clock()
        healthy = engine.is_healthy(deploy) and not found

        if inc["status"] == "verifying":
            v = inc["verify"]
            if healthy:
                v["healthy_since"] = v["healthy_since"] or now
                if now - v["healthy_since"] >= g["verify_stable_seconds"]:
                    ACTIONS.labels(inc["actions"][-1]["action"], "recovered").inc()
                    self.close(inc, "resolved", "recovery verified: all replicas healthy")
            else:
                v["healthy_since"] = None
                if now > v["deadline"]:
                    ACTIONS.labels(inc["actions"][-1]["action"], "not_recovered").inc()
                    self.note(inc, "verification timed out", "detected")
                    self.decide(inc, deploy, replicasets)
            return

        if healthy:
            # Require the same stability window so a crash loop's brief "ready" is not trusted.
            inc.setdefault("healthy_since", now)
            if now - inc["healthy_since"] >= g["verify_stable_seconds"]:
                self.close(inc, "resolved", "deployment is healthy again")
            return
        inc.pop("healthy_since", None)

        if inc["status"] == "awaiting_approval":
            self.check_approval(inc, deploy, replicasets)
        elif inc["status"] == "detected":
            self.decide(inc, deploy, replicasets)
        elif inc["status"] == "escalated":
            # Someone shipped a change: retire this incident so the new release is assessed.
            if analyzer.fingerprint(deploy["spec"]["template"]) != inc.get("release"):
                self.close(inc, "superseded", "a new release replaced the failing one")

    def check_approval(self, inc, deploy, replicasets):
        ask = inc["approval"]
        if analyzer.signature(deploy["spec"]["template"]) != ask["release"]:
            self.close(inc, "superseded", "deployment changed while waiting; approval discarded")
            return
        decision = self.store.get(inc["id"]).get("decision")
        if not decision:
            if self.clock() - ask["requested_at"] > self.cfg["global"]["approval_ttl_seconds"]:
                self.escalate(inc, "approval request expired")
            return
        inc["decision"] = decision
        if not decision["approved"]:
            self.escalate(inc, f"rejected by {decision['by']}")
        elif self.cfg["global"].get("dry_run"):
            self.escalate(inc, f"dry run: would have executed {ask['action']}")
        else:
            self.act(inc, deploy, replicasets, ask["action"], f"approved by {decision['by']}")


def main():
    from kube import Kube
    from store import Store

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    policies = load_policies(os.getenv("POLICY_FILE", "policies.yaml"))
    kube = Kube(os.getenv("WATCH_NAMESPACES", "demo").split(","))
    store = Store(os.getenv("BACKEND_URL", "http://backend:8000"), os.environ["CONTROLLER_TOKEN"])
    start_http_server(int(os.getenv("METRICS_PORT", "9100")))

    controller = None
    while True:
        try:
            controller = controller or Controller(
                kube, store, analyzer.Metrics(os.getenv("PROMETHEUS_URL", "")), policies)
            controller.tick()
            kube.wait_for_change(policies["global"]["poll_seconds"])
        except Exception:
            log.exception("control loop error; retrying")
            controller = None  # reload state from the backend
            time.sleep(5)


if __name__ == "__main__":
    main()
