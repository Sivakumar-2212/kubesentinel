#!/bin/bash
set -euxo pipefail
apt-get update
apt-get install -y git curl

curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='${k3s_version}' sh -

cd /tmp
curl -sfLO https://get.helm.sh/helm-${helm_version}-linux-amd64.tar.gz
curl -sfL https://get.helm.sh/helm-${helm_version}-linux-amd64.tar.gz.sha256sum | sha256sum -c -
tar xzf helm-${helm_version}-linux-amd64.tar.gz
install -m 0755 linux-amd64/helm /usr/local/bin/helm
