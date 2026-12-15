#!/usr/bin/env bash
# Build everything and run it on a local Kind cluster.
set -euo pipefail
cd "$(dirname "$0")/.."

kind get clusters | grep -qx kubesentinel || kind create cluster --name kubesentinel
for app in backend controller frontend demo-app; do
  docker build -f "docker/$app.Dockerfile" -t "kubesentinel/$app:local" .
  kind load docker-image "kubesentinel/$app:local" --name kubesentinel
done

helm upgrade --install kubesentinel kubernetes/chart \
  --kube-context kind-kubesentinel -n kubesentinel --create-namespace \
  --set image.registry=kubesentinel --set image.tag=local \
  --set ingress.enabled=false --set grafana.enabled=false
kubectl --context kind-kubesentinel -n kubesentinel rollout restart deploy/backend deploy/controller deploy/frontend
kubectl --context kind-kubesentinel -n kubesentinel rollout status deploy/frontend

echo "Operator token:"
kubectl --context kind-kubesentinel -n kubesentinel get secret kubesentinel-auth \
  -o jsonpath='{.data.operator-token}' | base64 -d; echo
echo "Dashboard: http://localhost:8080"
kubectl --context kind-kubesentinel -n kubesentinel port-forward svc/frontend 8080:80
