# Architecture

```mermaid
flowchart LR
  subgraph EC2[EC2 running K3s]
    C[controller] -- watch and patch --> A[(Kubernetes API)]
    A --> D[demo-app]
    C -- metrics and alerts --> P[Prometheus]
    C -- incidents --> B[backend]
    B --> R[(Redis)]
    F[React dashboard] -- approve or reject --> B
    G[Grafana] --> P
  end
  U[Operator] --> F
  GH[GitHub Actions] -- OIDC and SSM --> EC2
  GH -- images --> GHCR[(GHCR)]
```

## Incident lifecycle

```mermaid
stateDiagram-v2
  [*] --> detected
  detected --> verifying: auto action
  detected --> awaiting_approval: risky action
  detected --> escalated: no safe action
  awaiting_approval --> verifying: approved
  awaiting_approval --> escalated: rejected or expired
  awaiting_approval --> superseded: deployment changed
  verifying --> resolved: stable and healthy
  verifying --> detected: timed out
  escalated --> resolved: healthy again
  escalated --> superseded: new release
```
