#!/usr/bin/env bash
# Break the demo app on purpose and watch KubeSentinel respond.
set -euo pipefail
NS=demo
APP=deploy/demo-app
KUBECTL=${KUBECTL:-kubectl}

inject() {
  $KUBECTL -n $NS exec $APP -- python -c \
    "import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8000/chaos/$1', method='POST'))"
}

case "${1:-}" in
  crash|unready|oom|cpu) inject "$1" ;;
  bad-release) $KUBECTL -n $NS set env $APP CRASH_ON_START=true ;;
  bad-image)
    image=$($KUBECTL -n $NS get $APP -o jsonpath='{.spec.template.spec.containers[0].image}')
    $KUBECTL -n $NS set image $APP demo-app="${image%:*}:does-not-exist" ;;
  *) echo "usage: $0 crash|unready|oom|cpu|bad-release|bad-image" >&2; exit 1 ;;
esac
echo "injected '$1' - watch the dashboard"
