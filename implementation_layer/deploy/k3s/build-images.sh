#!/bin/bash
# Builds the wizard's four images from this checkout and imports them into the k3s node's
# containerd, so no registry is needed. Run on the k3s node, from anywhere in the checkout:
#   implementation_layer/deploy/k3s/build-images.sh [version]
# The version is a label only (default: the checkout's tag or commit). The web image is built with
# the development sign-in (NEXT_PUBLIC_DEV_AUTH=true): see README.md, "Sign-in", before exposing it.
set -euo pipefail
cd "$(dirname "$0")/../.."   # implementation_layer
V="${1:-$(git describe --tags --always)}"
# The images are named under wizard.invalid/, a registry name that never resolves (.invalid is
# reserved), so a node that lacks one fails to pull it instead of asking a public registry.
IMG=wizard.invalid/wizard
docker build -q --target production --build-arg APP_VERSION="$V" -t "$IMG-api:$V" -f wizard_api/Dockerfile .
docker build -q -t "$IMG-poc-runner:$V" deploy/poc-runner
docker build -q -t "$IMG-scanner:$V" deploy/scanner
docker build -q --build-arg NEXT_PUBLIC_DEV_AUTH=true --build-arg NEXT_PUBLIC_APP_VERSION="$V" \
  -t "$IMG-web:$V" -f solution_wizard_v2/Dockerfile solution_wizard_v2
for i in api poc-runner scanner web; do
  docker save "$IMG-$i:$V" | sudo k3s ctr images import - >/dev/null
done
echo "built and imported: $IMG-{api,poc-runner,scanner,web}:$V"
