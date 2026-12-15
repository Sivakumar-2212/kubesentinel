# Interview walkthrough

## 30-second pitch
"Kubernetes restarts a crashing pod but never tells you why. I built a controller that collects
logs, events and metrics, classifies the failure, applies a fix only if policy allows it, checks
that it worked, and records everything. Risky fixes wait for a human."

## Demo order (about 5 minutes)
1. `crash`: restart, verification, evidence on the dashboard.
2. `bad-release`: automatic rollback.
3. `oom`: approval prompt, approve it, memory limit doubles.

## Questions to prepare
**Why not just liveness probes?** They restart one container. They cannot roll back a release,
raise a limit, or explain the cause.

**How do you stop remediation loops?** Attempts are recorded before an action runs, persisted in
Redis (so a controller restart does not reset them), capped per failure type, with a shared budget.

**Why one controller replica?** Two writers would double-remediate. High availability would need
leader election with a Lease.

**Watch or poll?** A watch wakes the loop early; every pass lists the full state, so a missed event
is corrected on the next pass (level-triggered reconciliation).

**Why not an Operator with CRDs?** Fewer moving parts for this scope. Policies as a CRD is the
natural next step.

**How is the pipeline secured?** OIDC instead of stored AWS keys, SSM instead of SSH, actions pinned
to commit hashes, image scanning, IMDSv2 with hop limit 1.

**Bugs you hit and fixed** (good story material):
- After a rollback, a new crash could "roll back" to the bad release. Fix: only releases older
  than the current one are targets.
- An escalated incident hid later failures on the same deployment. Fix: a new release retires it.
- Retry caps were shared across unrelated failures. Fix: caps per failure type plus one budget.

## Limits to admit
Single node, rule-based classification (no ML), plain HTTP, rollback drifts from Git.

## Resume bullets
Use only after you have deployed it and can explain each part.
- Built a Python Kubernetes controller that diagnoses pod failures from logs, events and Prometheus
  metrics and applies policy-limited remediation (restart, rollback, scale, memory increase) with
  human approval for risky actions.
- Deployed it with a FastAPI and React dashboard on AWS (EC2, K3s) using Terraform, Helm and a
  GitHub Actions pipeline with OIDC authentication and image scanning.
