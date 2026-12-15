#!/usr/bin/env bash
# Demo helper: wipe the audit log so retry caps start from zero again.
set -euo pipefail
KUBECTL=${KUBECTL:-kubectl}
$KUBECTL -n kubesentinel exec deploy/redis -- sh -c 'redis-cli --no-auth-warning -a "$REDIS_PASSWORD" flushall'
$KUBECTL -n kubesentinel rollout restart deploy/controller
