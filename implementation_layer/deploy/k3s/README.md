# Solution Wizard v2 on k3s, with Amazon Bedrock

An alternative install of the Solution Wizard v2: one virtual machine running
[k3s](https://k3s.io), with the agent and the PoC test runs on Amazon Bedrock. The
example below uses an AWS EC2 instance; the scripts need only a k3s node, and Bedrock
only for the models.

The OpenShift install in [`../openshift`](../openshift) is unchanged. This folder adds
files only: `deploy.sh` renders the same manifests from `../openshift` and patches what k3s
does not do by itself.

**Status: a test install.** It ran on one EC2 instance in eu-north-1: web, API, database,
scanner and the model gateway start, the sandbox network policy holds, and a gateway call
reached Bedrock. Not yet checked end to end: an agent conversation and a PoC test run (they
waited for the account's Anthropic model access, step 1). Sign-in goes through its own Keycloak
(see "Sign-in"); the install is for synthetic test data, not customer data.

| File | What it is |
|---|---|
| `build-images.sh` | Builds the four images on the node and imports them into k3s (no registry) |
| `deploy.sh` | Makes the Secrets, applies the manifests, sets the Bedrock settings |
| `litellm.yaml` | The model gateway for the PoC test runs (prompt caching on the system message), and the policy that lets the runs reach it |
| `aws/bedrock-invoke-policy.json` | The instance role's only permission: invoke Anthropic models on Bedrock |
| `aws/ec2-trust-policy.json` | Lets EC2 take that role |
| `aws/budget.json` | A monthly cost budget (100 USD) |
| `aws/cloudwatch-agent.json` | The CloudWatch agent on the node: the wizard's container logs and the node's memory, disk and swap |
| `aws/guardrail.json` | A Bedrock guardrail: a Finnish personal identity code is refused in a request and masked in an answer, e-mail and phone numbers masked in answers, keys and passwords refused, no prompt-attack filter (gaik's components put their own instructions in the user message, which it read as an attack) |
| `aws/dlm-policy.json` | Daily snapshots of the instance's disk, the last 7 kept |
| `aws/token-cost-alarm.json` | A CloudWatch alarm when the day's model use, estimated from tokens, passes 10 USD |
| `keycloak.sh` | Keycloak and the sign-in proxy in front of the web app, from the Rahti manifests |
| `pull-images.sh` | Pulls the images from ECR into k3s, in place of `build-images.sh` |
| `aws/buildspec-tests.yml` | CodeBuild: the wizard API's unit tests on AWS, with a throwaway Postgres |
| `aws/buildspec-images.yml` | CodeBuild: builds the four images and pushes them to ECR |
| `aws/agent-chain.asl.json` | Step Functions: the agent chain from a ticket to a change ready for a person: spec agent, implementation agent and tests, review agent, three attempts |
| `aws/agentcore/agent.py` | The chain's spec and review agents on Bedrock AgentCore Runtime (one runtime, the payload names the role) |
| `aws/agentcore/invoke_agent.py` | Lambda between Step Functions and the AgentCore runtime; keeps a ticket's spec, diff, gates and reviews in S3 |
| `aws/agentcore/*.json` | The roles of the runtime and the Lambda, with placeholders for the account, region and bucket |
| `aws/buildspec-implement.yml` | CodeBuild: the coding agent (Claude Code on Bedrock, or Kiro CLI with `KIRO_API_KEY`) implements the spec, then the tests run |
| `aws/codepipeline.json` | CodePipeline for `develop`: source through a GitHub connection, tests, a person's approval, images |
| `aws/evaluation/` | A synthetic street-works notice set made on Bedrock, and the notice prompt with Sonnet and Haiku variants for Prompt Management |
| `aws/dashboard.json` | A CloudWatch dashboard: tokens and calls per Bedrock model, refusals, latency, the node, recent errors |

## How the models are reached

- **The agent** (Claude Code in the API pod, both containers) runs on Bedrock with
  `CLAUDE_CODE_USE_BEDROCK=1`. The wizard API passes its environment to the agent, so no
  code changes. Credentials come from the instance role via the metadata service (IMDSv2,
  hop limit 2 so a pod reaches it). No key is stored.
- **The PoC test runs** use gaik's `azure` provider, which reads `AZURE_*` from the Secret
  `gaik-demo-api-keys`. Here that points at an in-cluster [LiteLLM](https://docs.litellm.ai)
  gateway, which offers the Azure OpenAI API and calls Bedrock with the instance role. A run
  holds only the gateway's key, and the gateway serves only the model `POC_MODEL` names, so that
  key reaches that model alone. The gateway has no database, so it keeps no per-run keys and no
  spend limit; the cost alarm and `aws/wizard-power.sh` bound the spend. An extra NetworkPolicy
  lets the run pods reach the gateway on port 4000. The sandbox policy itself is unchanged and still blocks the metadata address
  and private ranges.
- Speech to text does not go through the gateway (Bedrock has no Whisper), so PoCs that
  transcribe audio fail here.

Defaults: agent Claude Sonnet 5.5 (`eu.anthropic.claude-sonnet-5-5`), its small model and the
PoC runs Claude Haiku 5.5 (`eu.anthropic.claude-haiku-5-5`), region `eu-north-1`. The `eu.`
profiles keep the requests in EU regions. Change them with the variables at the top of `deploy.sh`; a
`POC_MODEL` that is not in `litellm.yaml` needs an entry there too, or `deploy.sh` stops. Check the
[Bedrock model list](https://docs.aws.amazon.com/bedrock/latest/userguide/models-supported.html)
for current IDs.

## 1. AWS account

Done once, with the AWS CLI signed in as a user that may manage IAM, EC2 and budgets
(`aws configure`). Run from the repository root.

1. **Anthropic model access.** In the Bedrock console, in your region: Model catalog → an
   Anthropic model → submit the use case details. Until then every Claude call is refused
   with "Model use case details have not been submitted".
2. **A role for the instance**, allowed only to invoke Anthropic models:

   ```bash
   aws iam create-role --role-name gaik-wizard-bedrock \
     --assume-role-policy-document file://implementation_layer/deploy/k3s/aws/ec2-trust-policy.json
   aws iam put-role-policy --role-name gaik-wizard-bedrock --policy-name bedrock-invoke-claude \
     --policy-document file://implementation_layer/deploy/k3s/aws/bedrock-invoke-policy.json
   aws iam create-instance-profile --instance-profile-name gaik-wizard-bedrock
   aws iam add-role-to-instance-profile --instance-profile-name gaik-wizard-bedrock --role-name gaik-wizard-bedrock
   ```

3. **A budget**, so cost surprises arrive by email (replace the address and the account id):

   ```bash
   aws budgets create-budget --account-id <account id> \
     --budget file://implementation_layer/deploy/k3s/aws/budget.json \
     --notifications-with-subscribers '[{"Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN","Threshold":80,"ThresholdType":"PERCENTAGE"},"Subscribers":[{"SubscriptionType":"EMAIL","Address":"<you@example.org>"}]}]'
   ```

## 2. The instance

A t3.large (2 vCPU, 8 GiB) with 60 GB of encrypted gp3 and Ubuntu 24.04 is enough for a test
install; the build needs swap on top.

```bash
export AWS_REGION=eu-north-1
MYIP=$(curl -s https://checkip.amazonaws.com)
aws ec2 create-key-pair --key-name gaik-wizard --key-type ed25519 --query KeyMaterial --output text > ~/.ssh/gaik-wizard.pem
chmod 600 ~/.ssh/gaik-wizard.pem
SG=$(aws ec2 create-security-group --group-name gaik-wizard --description "gaik wizard k3s" \
  --vpc-id <vpc id> --query GroupId --output text)
for p in 22 443; do
  aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port $p --cidr "$MYIP/32"
done
aws ec2 run-instances --image-id <Ubuntu 24.04 AMI of the region> --instance-type t3.large \
  --key-name gaik-wizard --security-group-ids "$SG" --iam-instance-profile Name=gaik-wizard-bedrock \
  --metadata-options HttpTokens=required,HttpPutResponseHopLimit=2,HttpEndpoint=enabled \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=60,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=gaik-wizard-k3s}]'
```

The security group lets in only your own address. When it changes, SSH and the web page
time out: add the new address to the group.

An Elastic IP keeps the address over restarts (`aws ec2 allocate-address`,
`aws ec2 associate-address`).

## 3. k3s and the build tools

On the instance (`ssh -i ~/.ssh/gaik-wizard.pem ubuntu@<address>`):

```bash
sudo fallocate -l 8G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab
sudo apt-get update && sudo apt-get install -y docker.io git
sudo usermod -aG docker ubuntu   # sign out and in again
curl -sfL https://get.k3s.io | sudo INSTALL_K3S_EXEC="--write-kubeconfig-mode 600" sh -
```

k3s enforces NetworkPolicies by itself, which the sandbox relies on.

## 4. Build and install

```bash
git clone --depth 1 --branch <release tag> https://github.com/NCF-public/gaik-toolkit-configuration-wizard-v2.git wiz
cd wiz
implementation_layer/deploy/k3s/build-images.sh      # 20 to 40 minutes on a t3.large
implementation_layer/deploy/k3s/deploy.sh
```

Run both with the same version (the default is the checkout's tag). `deploy.sh` can be run
again: it keeps the Secrets it made and applies the rest anew. The site is then at
`https://<address>` (self-signed certificate). Nothing is served on port 80, so the sign-in
and the session never travel unencrypted, and the security group opens 443 only.

## Monitoring with CloudWatch

Bedrock publishes each model's calls, tokens, latency and refusals to CloudWatch by itself (namespace `AWS/Bedrock`). The node adds the wizard's logs and its own memory, disk and swap; the dashboard shows both.

1. Let the instance role write logs and metrics, and create the log group (on your machine):

   ```bash
   aws iam attach-role-policy --role-name gaik-wizard-bedrock \
     --policy-arn arn:aws:iam::aws:policy/CloudWatchAgentServerPolicy
   aws logs create-log-group --log-group-name /gaik/wizard/k3s
   aws logs put-retention-policy --log-group-name /gaik/wizard/k3s --retention-in-days 14
   ```

2. Install and start the agent (on the node, from the checkout):

   ```bash
   curl -sfO https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/amd64/latest/amazon-cloudwatch-agent.deb
   sudo dpkg -i -E amazon-cloudwatch-agent.deb
   sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s \
     -c file:$PWD/implementation_layer/deploy/k3s/aws/cloudwatch-agent.json
   ```

   Each component gets its own log stream (`<instance>-api`, `-web`, `-db`, `-scanner`, `-gateway`, `-retention`), kept 14 days. The PoC runs' output is not sent: it can hold content from a user's files. The copy in CloudWatch is outside the wizard's own clean-up, so deleting a session or the retention CronJob does not reach it. Keep test data synthetic; before real use, the privacy notice and deletion on request have to cover this copy, or the agent is left out.

3. Create the dashboard (on your machine):

   ```bash
   aws cloudwatch put-dashboard --dashboard-name gaik-wizard \
     --dashboard-body file://implementation_layer/deploy/k3s/aws/dashboard.json
   ```

## Guardrail, backups, audit trail and a cost alarm

Optional, each on its own (on your machine, from the repository root; `A=implementation_layer/deploy/k3s/aws`).

- **Guardrail.** `aws bedrock create-guardrail --cli-input-json file://$A/guardrail.json`, then `aws bedrock create-guardrail-version --guardrail-identifier <id>`. Check it on its own with `aws bedrock-runtime apply-guardrail` and a synthetic text. Bedrock masks only in answers: the identity code is therefore refused in a request and masked in an answer. The guardrail is not yet attached to the agent or the gateway; that needs its id and version on the calls.
- **Backups.** Tag the instance `backup=gaik-wizard-daily`, run `aws dlm create-default-role --resource-type snapshot`, then `aws dlm create-lifecycle-policy --description "gaik wizard instance daily keep 7" --state ENABLED --execution-role-arn <AWSDataLifecycleManagerDefaultRole arn> --policy-details file://$A/dlm-policy.json`.
- **Audit trail.** A CloudTrail trail to a private, encrypted S3 bucket with log file validation records who did what in the account, beyond the 90 days the console keeps. A trail's first copy of management events is free; the bucket costs cents.
- **Cost alarm.** An SNS topic with your e-mail (confirm the subscription from the mail), then `aws cloudwatch put-metric-alarm --cli-input-json file://$A/token-cost-alarm.json` with the topic's ARN in place of `TOPIC`. The model ids in it must match the ones `deploy.sh` uses.

## On AWS's own tools: CI, images, the agent chain, a knowledge base

These are the pieces of the AI-native way of working that run on AWS; each is optional.

- **Model call log.** `aws bedrock put-model-invocation-logging-configuration` with a CloudWatch log group, a role Bedrock may assume to write it, and `textDataDeliveryEnabled`, `imageDataDeliveryEnabled`, `embeddingDataDeliveryEnabled` and `videoDataDeliveryEnabled` all `false`: every call is logged with its model, tokens and time, never its text. It is a setting of the account and region, so it covers every Bedrock call there.
- **Guardrail on the gateway.** Run `deploy.sh` with `BEDROCK_GUARDRAIL_ID` and `BEDROCK_GUARDRAIL_VERSION` set; the instance role also needs `bedrock:ApplyGuardrail` (in `aws/bedrock-invoke-policy.json`). A request the guardrail stops gets a 400 from the gateway before the model is called. On the request only the latest user message is checked (`experimental_use_latest_role_message_only`), and the gateway drops `top_p`: Claude 4.5 and later on Bedrock refuse it beside `temperature`, which gaik's Azure client sends.
- **Tests in CodeBuild.** A project with the public repository as its source (no GitHub connection needed for a public repository), `aws/buildspec-tests.yml` as its buildspec, the `aws/codebuild/standard:7.0` image, privileged mode, and a role that may write its log group and test reports. The JUnit report shows in CodeBuild's Reports.
- **Images in ECR.** Repositories `gaik-wizard/api`, `poc-runner`, `scanner` and `web` (scan on push, the last 10 images kept), a project with `aws/buildspec-images.yml` (`BUILD_GENERAL1_LARGE`, privileged), its role allowed to push to them. On the node: the AWS CLI (`sudo snap install aws-cli --classic`), the instance role with `AmazonEC2ContainerRegistryReadOnly`, then `pull-images.sh <tag>` and `deploy.sh <tag>`.
- **The agent chain.** Three parts, each with its role (the policy files in `aws/agentcore/` and `aws/codepipeline-*.json` name what each may do; fill in the account, region and bucket):
    - *Agents on AgentCore.* Zip `aws/agentcore/agent.py` with `requirements.txt` installed for Linux ARM64 and Python 3.12 (`uv pip install --target pkg --python-platform aarch64-manylinux2014 --python-version 3.12 -r requirements.txt`), put it in a private bucket, and `aws bedrock-agentcore-control create-agent-runtime` with a `codeConfiguration` (`PYTHON_3_12`, entry point `agent.py`) and the role in `trust-policy.json` / `execution-policy.json`. The spec agent writes testable behaviour and acceptance tests; the review agent answers in JSON, and a reply that is not that JSON counts as a failed review.
    - *The Lambda* `aws/agentcore/invoke_agent.py` (Python 3.12, ARM64, boto3 bundled), with `AGENT_RUNTIME_ARN` and `CHAIN_BUCKET`. A ticket's work is kept under `chain/<execution>/` in the bucket: `spec.md`, `diff.patch`, `gates.json`, `review-<n>.json`.
    - *The implementation build:* a CodeBuild project on the public repository with `aws/buildspec-implement.yml` inline, privileged, `CHAIN_BUCKET` set, its role allowed to invoke the Anthropic models and to read and write `chain/*`. The build succeeds whatever the tests say; `gates.json` carries the verdict and the failing tests' tail.

  Then `aws stepfunctions create-state-machine` (or `update-state-machine`) with `aws/agent-chain.asl.json`, `${InvokeAgentFunction}` and `${ImplementProject}` filled in, and a role that may invoke the Lambda, run the project and create the `StepFunctions*` EventBridge rule the `.sync` integration uses. Start it with `{"ticket": "..."}`. A change whose tests pass and whose review passes ends ready for a person; otherwise the review's findings go to the next attempt, and after three a person takes the ticket. Nothing is pushed: a person reads `diff.patch` and opens the pull request.
- **The pipeline.** `aws codeconnections create-connection --provider-type GitHub`, then finish the connection in the console (it stays `PENDING` until someone authorises it on GitHub). Two CodeBuild projects with source type `CODEPIPELINE` and the test and image buildspecs, the role in `aws/codepipeline-*.json`, then `aws codepipeline create-pipeline --cli-input-json` with `aws/codepipeline.json` filled in. It does not start on a push (`DetectChanges` false) until the connection works and someone turns it on.
- **Prompt Management.** `aws bedrock-agent create-prompt --cli-input-json file://aws/evaluation/prompt-street-works.json`, then `create-prompt-version`. `aws/evaluation/make_dataset.py` writes the synthetic notices the prompt is evaluated on (invented municipalities and streets only).
- **Knowledge base.** A private S3 bucket with the source texts, an S3 Vectors bucket and index (1024 dimensions, cosine, `AMAZON_BEDROCK_TEXT` and `AMAZON_BEDROCK_METADATA` not filterable), a role for Bedrock with the Titan Text Embeddings V2 model, the bucket and the index, then `aws bedrock-agent create-knowledge-base` (`S3_VECTORS` storage), a data source and an ingestion job. `aws bedrock-agent-runtime retrieve` searches it without a Claude model. The test install holds the RTTI regulation (EU) 2022/670 and the ITS directive 2010/40/EU in English and Finnish, from EUR-Lex.

## Sign-in

`deploy.sh` starts the wizard with the development sign-in (two shared accounts). Put Keycloak in front of it, as on Rahti, before anyone else uses the install:

```bash
implementation_layer/deploy/k3s/keycloak.sh install     # Keycloak and its database, realm gaik, the GAIK look
implementation_layer/deploy/k3s/keycloak.sh signin      # the wizard's client, the oauth2-proxy, the web app behind it
implementation_layer/deploy/k3s/keycloak.sh users 3     # tester1..3@gaik.local in wizard-user
```

- The Keycloak and proxy manifests are the Rahti ones (`../keycloak/keycloak.yaml`, `../openshift/signin-proxy.yaml`), read and rendered for k3s: no Route, this install's addresses, the proxy talking to Keycloak inside the cluster.
- Addresses: `https://<ip with dashes>.sslip.io` for the wizard and `https://kc.<ip with dashes>.sslip.io` for Keycloak, both names of the node's own address (sslip.io), or `WEB_HOST` and `KC_HOST`. Only the wizard's name leads to the app; the bare IP address no longer does.
- TLS is Traefik's own self-signed certificate: the browser warns once for each name. A certificate from Let's Encrypt needs port 80 open to the internet for its check; it is not set up here.
- The realm signs in by e-mail. The test accounts' first passwords are in `~/wizard-kc-users.txt` on the node (mode 600), and each is changed at the first sign-in. New accounts land in `pending` as on Rahti; an admin moves them to `wizard-user` in the console (`https://kc.<…>/admin`, admin in the Secret `gaik-keycloak-admin`).
- `keycloak.sh setup` makes first and last name optional and keeps sign-in events for 30 days; with `KC_REQUIRE_TOTP=1` every new account sets up an authenticator app, as on Rahti.
- `deploy.sh` keeps the web app behind the proxy when it is run again.
- On one 2-CPU node the API pod's CPU requests are lowered to 250m a container (`deploy.sh`), so that Keycloak, the proxy and the PoC runs fit.

## Check it

```bash
sudo k3s kubectl -n wizard get pods                      # all Running
sudo k3s kubectl -n wizard logs deploy/wizard-litellm | tail
aws bedrock get-use-case-for-model-access --region eu-north-1   # from your machine: submitted?
```

Then start a session in the web app, and once the blueprint is approved, a PoC test run.

## Cost

Roughly, per month: the instance with its disk and address 60 to 80 USD when it runs all the
time (stop it when not in use), plus the model use. Bedrock bills per token; in eu-north-1
Claude Haiku 5.5 costs about a twentieth of Claude Sonnet 5.5 (0.11 and 0.55 against 2.20 and 11
USD per million input and output tokens, for prompts up to 100 000 tokens).
`aws/token-cost-alarm.json` uses these prices; change them, and its model IDs, with the models. A
managed cluster (EKS) would add its control plane fee on top, which is not needed for one node. A normal full session through the gates with a PoC
run costs about 1.5 USD on Rahti; the one street-works session run here cost more, because its
PoC was run several times while faults of this install were fixed in the same session.

### Turn it off between uses

`aws/wizard-power.sh` switches the instance and the model access separately, so that neither
runs up a bill by accident:

```bash
aws/wizard-power.sh status      # instance state, model access, Bedrock calls today
aws/wizard-power.sh off         # model access off, then the instance stopped
aws/wizard-power.sh on          # the instance started; model access stays off
aws/wizard-power.sh model on    # model access on, only when you are about to use it
aws/wizard-power.sh model off
```

Model access is turned off with an explicit Deny on the instance role (inline policy
`bedrock-off`), which wins over the policy that allows the calls. While it is off, the web
app works but the agent and the PoC runs get no answer from the model. A stopped instance
costs its disk and its Elastic IP only, about 10 USD a month; k3s brings the pods back when it
starts. The switch covers the instance only: IAM users with Bedrock rights of their own can
still call the models.

## What differs from the OpenShift install

| | OpenShift (Rahti) | k3s (this folder) |
|---|---|---|
| Images | BuildConfigs into the project registry | built on the node, imported into k3s as `wizard.invalid/wizard-*` with pull policy `Never` |
| Pod user | assigned by OpenShift | set to 1001 by `deploy.sh` |
| Public address | Route with TLS | Traefik Ingress, self-signed certificate |
| Agent model | Claude on Azure Foundry | Claude on Bedrock, instance role |
| PoC run model | Azure OpenAI | LiteLLM gateway to Bedrock |
| Sign-in | OIDC proxy, Keycloak | the same, with its own Keycloak (`keycloak.sh`); development sign-in until then |
| Session retention | `cronjob-session-retention.yaml`, 90 days | the same CronJob, 90 days |

## Remove it

```bash
sudo k3s kubectl delete namespace wizard        # on the node: the install and its data
aws ec2 terminate-instances --instance-ids <instance id>
aws ec2 release-address --allocation-id <allocation id>
```

The role, the instance profile, the security group and the budget stay until removed.
