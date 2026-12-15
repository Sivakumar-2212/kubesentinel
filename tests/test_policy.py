from pathlib import Path

from policy import evaluate, load_policies

CFG = load_policies(Path(__file__).resolve().parents[1] / "controller" / "policies.yaml")
KEY = "demo/app"


def done(action, at, key=KEY, category="app_crash"):
    return {"key": key, "category": category, "action": action, "at": at}


def test_chart_ships_the_same_policies():
    root = Path(__file__).resolve().parents[1]
    copy = root / "kubernetes" / "chart" / "files" / "policies.yaml"
    assert copy.read_text() == (root / "controller" / "policies.yaml").read_text(), \
        "run: cp controller/policies.yaml kubernetes/chart/files/"


def test_auto_rule_executes():
    assert evaluate(CFG, "app_crash", KEY, [], 1000).outcome == "execute"


def test_cooldown_then_retry_cap():
    one = [done("restart", 1000)]
    assert evaluate(CFG, "app_crash", KEY, one, 1010).outcome == "wait"
    assert evaluate(CFG, "app_crash", KEY, one, 1200).outcome == "execute"
    two = one + [done("restart", 1200)]
    assert evaluate(CFG, "app_crash", KEY, two, 1400).outcome == "escalate"


def test_caps_are_per_category_but_the_budget_is_shared():
    assert evaluate(CFG, "unready", KEY, [done("restart", 1000)], 1200).outcome == "execute"
    five = [done("restart", 1000) for _ in range(5)]
    assert evaluate(CFG, "unready", KEY, five, 1200).outcome == "escalate"


def test_attempts_expire_after_window():
    old = [done("restart", 0), done("restart", 10)]
    assert evaluate(CFG, "app_crash", KEY, old, 10_000).outcome == "execute"


def test_approval_and_escalation_rules():
    assert evaluate(CFG, "oom_killed", KEY, [], 1000).outcome == "approval"
    assert evaluate(CFG, "unschedulable", KEY, [], 1000).outcome == "escalate"
    assert evaluate(CFG, "never-heard-of-it", KEY, [], 1000).outcome == "escalate"


def test_protected_namespace_is_never_touched():
    assert evaluate(CFG, "app_crash", "kube-system/coredns", [], 1000).outcome == "escalate"


def test_global_limit():
    busy = [done("restart", 1000, f"demo/app{i}") for i in range(10)]
    assert evaluate(CFG, "app_crash", KEY, busy, 1001).outcome == "escalate"
