# KubeSentinel

![Dashboard](docs/dashboard.png)

Self-healing control plane for Kubernetes. Kubernetes restarts broken pods; KubeSentinel finds out
**why** they broke, applies a **policy-limited** fix, **verifies** recovery and keeps an **audit
trail**, asking a human first when a fix is risky.

```
 demo-app ──► controller ──► backend (FastAPI) ──► Redis
    ▲          │  ▲   watch, diagnose,   ▲  audit log, approvals
    └──patch───┘  │   policy, verify     │
             Prometheus ──► Grafana    React dashboard
```

## Failure handling

| Failure | Diagnosis | Response |
|---|---|---|
| Crash loop, no recent release | `app_crash` | rolling restart (max 2) |
| Readiness failing, no recent release | `unready` | rolling restart (max 1) |
| Crash, unready or bad image right after a release | `bad_release` / `image_pull` | roll back |
| OOMKilled | `oom_killed` | double memory limit, **after approval** |
| Broken config reference after a release | `config_error` | roll back, **after approval** |
| High CPU (Prometheus alert) | `high_cpu` | add a replica (max 4) |
| Unschedulable or unrecognised | `unschedulable` / `unknown` | escalate only |

Guardrails (`controller/policies.yaml`): retry caps, cooldowns, a per-deployment and cluster-wide
action budget, opt-in label `kubesentinel.io/managed=true`, namespaced RBAC with no delete, exec or
secret access, stale approvals discarded, `dry_run` mode.

## 1. Run locally (Kind)

Needs Docker, kind, kubectl, helm.

```bash
./kubernetes/kind-up.sh          # prints the operator token; open http://localhost:8080
```

In a second terminal:

```bash
export KUBECTL="kubectl --context kind-kubesentinel"
./tests/chaos/inject.sh crash          # also: unready, oom, cpu, bad-release, bad-image
./tests/chaos/reset-history.sh         # reset retry caps between demo runs
```

Wait for each incident to resolve before injecting the next.

## 2. Deploy to AWS

**Cost:** the default `c7i-flex.large` in Mumbai is about $0.085/hour, roughly $68/month with disk
and public IP if left running. Free Tier credits can cover it; check your billing page and run
`terraform destroy` when done. Prices change, so verify them.

Needs an AWS account, AWS CLI (signed in), Terraform, the GitHub CLI and a **public** GitHub repo.

1. **Create the repo**
   ```bash
   git init -b main && git add . && git commit -m "KubeSentinel"
   gh repo create kubesentinel --public --source . --push
   ```
2. **Provision**
   ```bash
   cd terraform
   cp terraform.tfvars.example terraform.tfvars   # your IP (curl -s https://checkip.amazonaws.com)
   terraform init && terraform apply
   ```
3. **Tell GitHub where to deploy** (still in `terraform/`)
   ```bash
   gh api -X PUT "repos/{owner}/{repo}/environments/production"
   gh variable set AWS_REGION --body ap-south-1
   gh variable set EC2_INSTANCE_ID --body "$(terraform output -raw instance_id)"
   gh variable set AWS_DEPLOY_ROLE_ARN --body "$(terraform output -raw deploy_role_arn)"
   ```
4. **Run the pipeline:** push a commit
   (`git commit --allow-empty -m deploy && git push`).
5. **First time only:** GHCR packages start private. When the deploy job fails to pull images, open
   your GitHub profile → Packages → each of the four → Package settings → change visibility to
   public, then re-run the failed job.
6. **Open** `terraform output -raw dashboard_url`. Get the token:
   ```bash
   eval "$(terraform output -raw shell_command)"   # needs the AWS Session Manager plugin
   sudo k3s kubectl -n kubesentinel get secret kubesentinel-auth -o jsonpath='{.data.operator-token}' | base64 -d
   ```
   Grafana is at `/grafana` (user `admin`, secret key `grafana-password`).
7. **Break things** from that shell:
   ```bash
   cd /opt/kubesentinel && sudo KUBECTL="k3s kubectl" tests/chaos/inject.sh crash
   ```

### If something fails

| Symptom | Check |
|---|---|
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | set `github_owner_id` and `github_repo_id` in tfvars, apply again |
| OIDC provider already exists | `create_github_oidc_provider = false` |
| `ImagePullBackOff` | step 5 |
| Image scan step fails | a fixable critical CVE: rebuild later or bump the base image |
| Dashboard times out | your IP changed; update `allowed_cidrs`, apply |

## Change the policies

Edit `controller/policies.yaml`, then `cp controller/policies.yaml kubernetes/chart/files/`
(a test fails if they differ).

## Develop

```bash
pip install -r requirements-dev.txt && ruff check . && pytest
```

## Known limits

- The dashboard is plain HTTP, so the token is only as safe as the network. Keep the security group
  limited to your IP. A domain plus TLS (cert-manager) is the next step for public access.
- One node, one controller replica: not highly available.
- A rollback changes the cluster but not Git. The next deploy re-applies what Git says.
- `patch` on deployments is powerful: protect the controller's service account and image.
- Terraform state is local. Do not commit it.
