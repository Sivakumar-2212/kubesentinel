"""Thin wrapper around the Kubernetes API. Everything that talks to the cluster lives here."""
import time

from kubernetes.client.rest import ApiException

from kubernetes import client, config

MANAGED_LABEL = "kubesentinel.io/managed"


class Kube:
    def __init__(self, namespaces):
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        self.core = client.CoreV1Api()
        self.apps = client.AppsV1Api()
        self.api = client.ApiClient()
        self.namespaces = namespaces

    def _dict(self, obj):
        return self.api.sanitize_for_serialization(obj)

    def deployments(self):
        """Only deployments that opted in with the managed label."""
        out = []
        for ns in self.namespaces:
            res = self.apps.list_namespaced_deployment(ns, label_selector=f"{MANAGED_LABEL}=true")
            out += [self._dict(d) for d in res.items]
        return out

    def deployment(self, ns, name):
        return self._dict(self.apps.read_namespaced_deployment(name, ns))

    def replicasets(self, ns, deploy):
        """ReplicaSets owned by this deployment, newest revision first."""
        uid = deploy["metadata"]["uid"]
        items = [self._dict(r) for r in self.apps.list_namespaced_replica_set(ns).items]
        owned = [r for r in items
                 if any(o.get("uid") == uid for o in r["metadata"].get("ownerReferences", []))]
        return sorted(owned, key=revision, reverse=True)

    def pods(self, ns, deploy):
        labels = deploy["spec"]["selector"]["matchLabels"]
        selector = ",".join(f"{k}={v}" for k, v in labels.items())
        res = self.core.list_namespaced_pod(ns, label_selector=selector)
        return [self._dict(p) for p in res.items]

    def logs(self, ns, pod, container, previous):
        try:
            # _preload_content=False returns the raw bytes instead of a repr() string
            res = self.core.read_namespaced_pod_log(
                pod, ns, container=container, previous=previous, tail_lines=60,
                _preload_content=False)
            return res.data.decode("utf-8", "replace")
        except ApiException:
            return ""

    def events(self, ns, pod):
        res = self.core.list_namespaced_event(ns, field_selector=f"involvedObject.name={pod}")
        items = sorted((self._dict(e) for e in res.items),
                       key=lambda e: e.get("lastTimestamp") or e.get("eventTime") or "")
        return [f"{e.get('type')} {e.get('reason')}: {e.get('message')}" for e in items[-15:]]

    def patch_deployment(self, ns, name, body):
        """A list body is sent as JSON Patch, a dict as a strategic merge patch."""
        self.apps.patch_namespaced_deployment(name, ns, body)

    def wait_for_change(self, timeout):
        """Event-driven wake-up: return as soon as a pod changes, or after `timeout` seconds."""
        from kubernetes import watch

        per_ns = max(1, int(timeout / max(1, len(self.namespaces))))
        for ns in self.namespaces:
            w = watch.Watch()
            try:
                seen = self.core.list_namespaced_pod(ns).metadata.resource_version
                for _ in w.stream(self.core.list_namespaced_pod, ns,
                                  resource_version=seen, timeout_seconds=per_ns):
                    w.stop()
                    time.sleep(1)  # debounce bursts of pod events
                    return
            except ApiException:
                time.sleep(per_ns)


def revision(obj):
    return int(obj["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision", 0))
