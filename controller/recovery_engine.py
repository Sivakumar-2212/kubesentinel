"""Executes the small, fixed set of remediation actions. Nothing else can change the cluster."""
import re
from datetime import UTC, datetime

from incident_analyzer import RESTART_ANNOTATION, fingerprint, release_info

UNITS = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "M": 10**6 / 2**20, "G": 10**9 / 2**20}


class ActionError(Exception):
    pass


def to_mi(quantity):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(Ki|Mi|Gi|M|G)?", str(quantity))
    if not match:
        raise ActionError(f"cannot parse memory quantity {quantity}")
    number, unit = float(match[1]), match[2]
    return number * UNITS[unit] if unit else number / 2**20


def restart(kube, ns, deploy, rule, replicasets, container):
    stamp = datetime.now(UTC).isoformat()
    kube.patch_deployment(ns, deploy["metadata"]["name"], {
        "spec": {"template": {"metadata": {"annotations": {RESTART_ANNOTATION: stamp}}}}})
    return "triggered a rolling restart"


def rollback(kube, ns, deploy, rule, replicasets, container):
    target = next((r for r in replicasets
                   if fingerprint(r["spec"]["template"]) == rule.get("rollback_to")), None)
    target = target or release_info(replicasets, 0, 0)[1]
    if target is None:
        raise ActionError("no earlier revision to roll back to")
    template = target["spec"]["template"]
    template["metadata"].get("labels", {}).pop("pod-template-hash", None)
    # JSON Patch "replace" so fields added by the bad release are removed, not merged
    kube.patch_deployment(ns, deploy["metadata"]["name"],
                          [{"op": "replace", "path": "/spec/template", "value": template}])
    images = ", ".join(c["image"] for c in template["spec"]["containers"])
    return f"rolled back to the template of {target['metadata']['name']} ({images})"


def scale_up(kube, ns, deploy, rule, replicasets, container):
    current = deploy["spec"].get("replicas", 1)
    if current >= rule["max_replicas"]:
        raise ActionError(f"already at max_replicas={rule['max_replicas']}")
    kube.patch_deployment(ns, deploy["metadata"]["name"], {"spec": {"replicas": current + 1}})
    return f"scaled from {current} to {current + 1} replicas"


def increase_memory(kube, ns, deploy, rule, replicasets, container):
    spec = next((c for c in deploy["spec"]["template"]["spec"]["containers"]
                 if c["name"] == container), None)
    limit = (spec or {}).get("resources", {}).get("limits", {}).get("memory")
    if not limit:
        raise ActionError("container has no memory limit to raise")
    old = to_mi(limit)
    new = min(int(old * 2), rule["max_memory_mi"])
    if new <= old:
        raise ActionError(f"already at max_memory_mi={rule['max_memory_mi']}")
    kube.patch_deployment(ns, deploy["metadata"]["name"], {"spec": {"template": {"spec": {
        "containers": [{"name": container, "resources": {"limits": {"memory": f"{new}Mi"}}}]}}}})
    return f"raised memory limit of {container} from {limit} to {new}Mi"


HANDLERS = {"restart": restart, "rollback": rollback, "scale_up": scale_up,
            "increase_memory": increase_memory}


def execute(action, kube, ns, deploy, rule, replicasets, container):
    if action not in HANDLERS:
        raise ActionError(f"unknown action {action}")
    return HANDLERS[action](kube, ns, deploy, rule, replicasets, container)


def is_healthy(deploy):
    status, want = deploy.get("status", {}), deploy["spec"].get("replicas", 1)
    return (status.get("observedGeneration", 0) >= deploy["metadata"].get("generation", 0)
            and status.get("updatedReplicas", 0) == want
            and status.get("replicas", 0) == want
            and status.get("availableReplicas", 0) == want)
