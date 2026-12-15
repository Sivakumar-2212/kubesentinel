"""Detects anomalies, classifies them and gathers evidence (logs, events, metrics)."""
import hashlib
import json
import re
from datetime import datetime

import httpx

RESTART_ANNOTATION = "kubesentinel.io/restartedAt"
SECRET_RE = re.compile(
    r"(?i)((?:password|passwd|secret|token|api[_-]?key|authorization)[\"']?\s*[=:]\s*[\"']?)"
    r"(?:bearer\s+|basic\s+)?[^\s,;\"']+")
URL_CRED_RE = re.compile(r"(\w+://[^/\s:@]*:)[^@\s/]+@")


def redact(text):
    """Logs are stored and shown on the dashboard, so strip obvious credentials."""
    return URL_CRED_RE.sub(r"\1***@", SECRET_RE.sub(r"\1***", text))


def parse_time(value):
    return datetime.fromisoformat(value).timestamp()


def signature(template):
    """Identity of a release: the pod template minus labels and annotations we or K8s add."""
    meta = template.get("metadata", {})
    labels = {k: v for k, v in meta.get("labels", {}).items() if k != "pod-template-hash"}
    notes = {k: v for k, v in meta.get("annotations", {}).items()
             if k not in (RESTART_ANNOTATION, "kubectl.kubernetes.io/restartedAt")}
    return json.dumps([labels, notes, template.get("spec")], sort_keys=True)


def fingerprint(template):
    return hashlib.sha256(signature(template).encode()).hexdigest()[:16]


def release_info(replicasets, now, recent_seconds):
    """Is the current release new, and which earlier ReplicaSet could we roll back to?"""
    if not replicasets:
        return False, None
    current = signature(replicasets[0]["spec"]["template"])
    first_seen = min(parse_time(r["metadata"]["creationTimestamp"]) for r in replicasets
                     if signature(r["spec"]["template"]) == current)
    # Only a release that existed before this one is a rollback target. Without this, a crash
    # shortly after a rollback would "roll back" to the bad release that was just removed.
    previous = next((r for r in replicasets[1:]
                     if signature(r["spec"]["template"]) != current
                     and parse_time(r["metadata"]["creationTimestamp"]) < first_seen), None)
    # Restarts create new ReplicaSets and Kubernetes prunes old ones, so after a restart the
    # ages no longer show when the release shipped. Do not guess: treat it as not recent.
    notes = replicasets[0]["spec"]["template"].get("metadata", {}).get("annotations", {})
    restarted = any(k.endswith("/restartedAt") for k in notes)
    recent = previous is not None and not restarted and now - first_seen < recent_seconds
    return recent, previous


def current_pods(pods, replicasets):
    """Ignore terminating pods and pods left over from older ReplicaSets."""
    live = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
    if not replicasets:
        return live
    want = replicasets[0]["metadata"].get("labels", {}).get("pod-template-hash")
    return [p for p in live if p["metadata"].get("labels", {}).get("pod-template-hash") == want]


def pod_symptom(pod, now, grace):
    """Return (symptom, detail, container) for an unhealthy pod, else None."""
    status = pod.get("status", {})
    for cond in status.get("conditions", []):
        if (cond["type"] == "PodScheduled" and cond["status"] == "False"
                and cond.get("reason") == "Unschedulable"):
            return "unschedulable", cond.get("message", ""), None
    containers = status.get("containerStatuses", [])
    for cs in containers:
        name = cs["name"]
        waiting = cs.get("state", {}).get("waiting") or {}
        reason = waiting.get("reason", "")
        terminated = (cs.get("state", {}).get("terminated")
                      or cs.get("lastState", {}).get("terminated") or {})
        if terminated.get("reason") == "OOMKilled" and not cs.get("ready"):
            return "oom", f"container {name} was OOMKilled", name
        if reason in ("ImagePullBackOff", "ErrImagePull", "InvalidImageName"):
            return "image_pull", waiting.get("message", reason), name
        if reason in ("CreateContainerConfigError", "CreateContainerError", "RunContainerError"):
            return "config", waiting.get("message", reason), name
        if reason == "CrashLoopBackOff":
            code = terminated.get("exitCode")
            return "crash_loop", f"container {name} keeps exiting (code {code})", name
    for cs in containers:
        started = (cs.get("state", {}).get("running") or {}).get("startedAt")
        if started and not cs.get("ready") and now - parse_time(started) > grace:
            return "unready", f"container {cs['name']} failing readiness for {grace}s+", cs["name"]
    return None


def classify(symptom, recent_release, has_previous):
    if symptom == "oom":
        return "oom_killed"
    if symptom == "unschedulable":
        return "unschedulable"
    if symptom == "image_pull":
        return "image_pull" if recent_release else "unknown"
    if symptom == "config":
        return "config_error" if has_previous else "unknown"
    if symptom in ("crash_loop", "unready"):
        if recent_release:
            return "bad_release"
        return "app_crash" if symptom == "crash_loop" else "unready"
    return "unknown"


class Metrics:
    def __init__(self, url):
        self.url = url.rstrip("/") if url else ""

    def query(self, promql):
        if not self.url:
            return None
        try:
            res = httpx.get(f"{self.url}/api/v1/query", params={"query": promql}, timeout=3)
            result = res.json()["data"]["result"]
            return float(result[0]["value"][1]) if result else None
        except (httpx.HTTPError, KeyError, ValueError):
            return None

    def snapshot(self, ns, pod):
        sel = f'namespace="{ns}",pod="{pod}",container!="",container!="POD"'
        working_set = f"sum(container_memory_working_set_bytes{{{sel}}})"
        memory = self.query(f"max_over_time({working_set}[10m:15s])")
        cpu = self.query(f"sum(rate(container_cpu_usage_seconds_total{{{sel}}}[2m]))")
        out = {}
        if memory is not None:
            out["peak_memory_mib_10m"] = round(memory / 2**20, 1)
        if cpu is not None:
            out["cpu_cores_2m"] = round(cpu, 3)
        return out

    def alerts(self):
        """Firing alerts that name a namespace and deployment."""
        if not self.url:
            return []
        try:
            res = httpx.get(f"{self.url}/api/v1/alerts", timeout=3)
            return [a["labels"] for a in res.json()["data"]["alerts"] if a["state"] == "firing"]
        except (httpx.HTTPError, KeyError, ValueError):
            return []


def collect_evidence(kube, metrics, ns, pod, container, release_revision):
    name = pod["metadata"]["name"]
    logs = ""
    if container:
        logs = kube.logs(ns, name, container, True) or kube.logs(ns, name, container, False)
    return {
        "pod": name,
        "logs": redact(logs)[-4000:],
        "events": [redact(e) for e in kube.events(ns, name)],
        "metrics": metrics.snapshot(ns, name),
        "revision": release_revision,
    }
