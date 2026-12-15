"""Pure policy evaluation: no Kubernetes or network calls, so it is easy to test."""
from dataclasses import dataclass

import yaml

ACTIONS = {"restart", "rollback", "scale_up", "increase_memory", "none"}
MODES = {"auto", "approval", "escalate"}


@dataclass
class Decision:
    outcome: str  # execute | approval | escalate | wait
    action: str
    reason: str


def load_policies(path):
    with open(path) as f:
        cfg = yaml.safe_load(f)
    for name, rule in cfg["rules"].items():
        if rule["action"] not in ACTIONS or rule["mode"] not in MODES:
            raise ValueError(f"invalid rule: {name}")
    if "unknown" not in cfg["rules"]:
        raise ValueError("an 'unknown' rule is required")
    return cfg


def evaluate(cfg, category, key, history, now):
    """history: executed actions as [{"key", "category", "action", "at"}].

    Retry caps and cooldowns apply per failure category; the window budget applies to all.
    """
    g = cfg["global"]
    rule = cfg["rules"].get(category, cfg["rules"]["unknown"])
    action = rule["action"]
    namespace = key.split("/")[0]

    if namespace in g["protected_namespaces"]:
        return Decision("escalate", "none", f"namespace {namespace} is protected")
    if rule["mode"] == "escalate" or action == "none":
        return Decision("escalate", "none", f"no safe automated action for {category}")

    recent = [h for h in history if h["key"] == key and now - h["at"] < g["window_seconds"]]
    if len(recent) >= g["max_actions_per_window"]:
        return Decision("escalate", action, "action budget for this deployment is exhausted")
    same = [h for h in recent if h["action"] == action and h.get("category") == category]
    if len(same) >= rule["max_attempts"]:
        return Decision("escalate", action, f"retry cap reached ({rule['max_attempts']}x {action})")
    if sum(1 for h in history if now - h["at"] < 3600) >= g["max_actions_global_per_hour"]:
        return Decision("escalate", action, "cluster-wide hourly action limit reached")
    if same and now - max(h["at"] for h in same) < rule["cooldown_seconds"]:
        return Decision("wait", action, "cooldown active")
    if rule["mode"] == "approval":
        return Decision("approval", action, f"{category} needs human approval")
    if g.get("dry_run"):
        return Decision("escalate", action, f"dry run: would have executed {action}")
    return Decision("execute", action, f"within policy for {category}")
