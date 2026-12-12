#!/usr/bin/env bash
# Turn the AWS test install on and off, so that it costs nothing by accident.
#
#   wizard-power.sh status      what is on: the instance, model access, Bedrock calls today
#   wizard-power.sh off         model access off, then the instance stopped
#   wizard-power.sh on          the instance started; model access stays off
#   wizard-power.sh model on    model access on (the instance role may call Bedrock)
#   wizard-power.sh model off   model access off
#
# Model access is switched with an explicit Deny on the instance role (inline policy
# "bedrock-off"): while it is there, no Bedrock call from the instance gets through,
# whatever the other policies allow. A stopped instance costs its disk and its
# Elastic IP only (about 10 USD a month); k3s and the pods come back when it starts.
#
# Names can be changed with AWS_REGION, INSTANCE_NAME and ROLE_NAME.
set -euo pipefail

REGION="${AWS_REGION:-eu-north-1}"
INSTANCE_NAME="${INSTANCE_NAME:-gaik-wizard-k3s}"
ROLE_NAME="${ROLE_NAME:-gaik-wizard-bedrock}"
DENY_NAME="bedrock-off"
A=(aws --region "$REGION")

instance_id() {
  "${A[@]}" ec2 describe-instances \
    --filters "Name=tag:Name,Values=$INSTANCE_NAME" \
              "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[0].Instances[0].InstanceId' --output text
}

model_state() {
  if aws iam get-role-policy --role-name "$ROLE_NAME" --policy-name "$DENY_NAME" >/dev/null 2>&1; then
    echo off
  else
    echo on
  fi
}

model_off() {
  aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name "$DENY_NAME" --policy-document '{
    "Version": "2012-10-17",
    "Statement": [{
      "Sid": "ModelAccessOff",
      "Effect": "Deny",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream",
                 "bedrock:Converse", "bedrock:ConverseStream",
                 "bedrock:Retrieve", "bedrock:RetrieveAndGenerate"],
      "Resource": "*"
    }]
  }'
  echo "model access: off"
}

model_on() {
  aws iam delete-role-policy --role-name "$ROLE_NAME" --policy-name "$DENY_NAME" 2>/dev/null || true
  echo "model access: on (remember: wizard-power.sh model off when you are done)"
}

status() {
  local iid state calls
  iid="$(instance_id)"
  state="$("${A[@]}" ec2 describe-instances --instance-ids "$iid" \
    --query 'Reservations[0].Instances[0].State.Name' --output text)"
  calls="$("${A[@]}" cloudwatch get-metric-statistics --namespace AWS/Bedrock \
    --metric-name Invocations --period 86400 --statistics Sum \
    --start-time "$(date -u +%Y-%m-%dT00:00:00Z)" --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --query 'Datapoints[0].Sum' --output text)"
  [ "$calls" = "None" ] && calls=0
  echo "instance:     $state"
  echo "model access: $(model_state)"
  echo "Bedrock calls today (UTC): $calls"
}

case "${1:-status}" in
  status) status ;;
  off)
    model_off
    iid="$(instance_id)"
    "${A[@]}" ec2 stop-instances --instance-ids "$iid" >/dev/null
    "${A[@]}" ec2 wait instance-stopped --instance-ids "$iid"
    echo "instance: stopped" ;;
  on)
    iid="$(instance_id)"
    "${A[@]}" ec2 start-instances --instance-ids "$iid" >/dev/null
    "${A[@]}" ec2 wait instance-running --instance-ids "$iid"
    echo "instance: running (the pods need a few minutes); model access: $(model_state)" ;;
  model)
    case "${2:-}" in
      on) model_on ;;
      off) model_off ;;
      *) echo "usage: $0 model on|off" >&2; exit 2 ;;
    esac ;;
  *) echo "usage: $0 status|on|off|model on|model off" >&2; exit 2 ;;
esac
