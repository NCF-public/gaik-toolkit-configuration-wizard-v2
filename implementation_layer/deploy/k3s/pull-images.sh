#!/bin/bash
# Pulls the wizard's four images from ECR (built by the CodeBuild project in aws/buildspec-images.yml)
# and imports them into k3s under the names deploy.sh uses, in place of build-images.sh. Run on the
# node; the instance role needs read access to ECR (AmazonEC2ContainerRegistryReadOnly).
#   implementation_layer/deploy/k3s/pull-images.sh <tag>
set -euo pipefail
V="${1:?usage: pull-images.sh <tag>}"
REGION="${AWS_REGION:-eu-north-1}"
REG="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.$REGION.amazonaws.com"
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REG" >/dev/null
for i in api poc-runner scanner web; do
  docker pull -q "$REG/gaik-wizard/$i:$V" >/dev/null
  docker tag "$REG/gaik-wizard/$i:$V" "gaik/wizard-$i:$V"
  docker save "gaik/wizard-$i:$V" | sudo k3s ctr images import - >/dev/null
done
docker logout "$REG" >/dev/null
echo "pulled and imported: gaik/wizard-{api,poc-runner,scanner,web}:$V"
