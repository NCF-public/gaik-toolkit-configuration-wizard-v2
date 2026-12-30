# Running Solution Wizard V2

This guide is for the person who keeps an installation running after
[INSTALL.md](INSTALL.md): what to look at and when, how to close the service for a break,
and what to do when something goes wrong. Installing and updating are in INSTALL.md,
settings in [SECURITY-SETUP.md](SECURITY-SETUP.md) and keys in [ENCRYPTION.md](ENCRYPTION.md).

The organisation that runs the installation names its own people and is responsible for it.
The software comes as open source, without support or on-call duty.

The commands use `k` and the names of [INSTALL.md, step 1](INSTALL.md#1-get-the-code-and-set-the-values):
set those values first. On OpenShift `oc -n <project>` does the same, and a second
installation in one project has the names `wizard-v2-<instance>-...`.

`admin_cmd` below runs the API's own maintenance commands:

```bash
admin_cmd() { k exec deployment/wizard-v2-api -c wizard-v2-api -- python -m wizard_api.session_admin "$@"; }
```

## Before the first user: write these down

Keep the answers where they can be read when the service is down.

| Question | Answer |
|---|---|
| Who runs the service day to day, and who stands in | |
| Who is called when it is down, at what hours, and how | |
| Who may close the service | |
| Who tells the users, and through what channel | |
| Who handles a personal data breach, and who is the data protection contact | |
| Where the platform's and the model provider's support is reached | |
| Where the keys' stored copies are, and which two people can reach them | |
| Where the backups' copies are outside the cluster | |
| When the keys are changed next, and by whom | |

## Two rules

- **Do not apply the original manifests again to a running installation.** Settings made later
  with `kubectl set env` or `patch` are not in them and are lost. Change one thing at a time
  with `set env` or `set image`, and compare the manifests at an update
  ([Updating](INSTALL.md#updating)).
- **A change to the API ends running replies.** `set env`, `set image` and `rollout restart` all
  replace its pod. Try the change in a test installation first, and make it at a quiet time.

## What to check, and when

| When | What | How |
|---|---|---|
| Daily | The parts are up | `k get pods`: everything `Running` and ready, or `Completed` for a job |
| Daily | Last night's jobs succeeded | `k get cronjobs` and `k get jobs`: the backups and the removal of old sessions |
| Daily | Alerts | Grafana's *Active alerts*, when the [AIOps stack](../../gaik-aiops/README.md) is in use |
| Weekly | Room for the sessions | `k exec deployment/wizard-v2-api -c wizard-v2-api -- df -h /data/sessions`. Above 80 %: [make room](#the-sessions-volume-fills) |
| Weekly | Accounts that wait for approval | [keycloak/README.md](keycloak/README.md#accounts). Those not approved are deleted after 30 days, where that job is installed |
| Weekly | Refused files that wait for an admin | In the wizard: Settings, *Refused files*, when the content check is in use |
| Monthly | Spending | The model provider's bill against the wizard's own figures, which are estimates |
| Monthly | New releases | The wizard's, and the images of Postgres, Keycloak and the scanner |
| Every few months | Rights | Admins, approvers and those who can administer the platform |
| Every few months, and after a new database version | A backup opens | [Restore one](ENCRYPTION.md#5-encrypt-the-backups) into a separate, empty database |
| Yearly | Keys and passwords | [Changing keys and passwords](SECURITY-SETUP.md#changing-keys-and-passwords) |

The jobs run in the night, Helsinki time unless you change `timeZone`: the database backup at
02:20, the removal of old sessions at 02:40, Keycloak's backup at 02:45 and the removal of
accounts not approved at 03:15.

## A break in the service

The web app can show a banner before a break and close the service during it. An open page
keeps the text the user has not sent.

```bash
# Some hours before: a banner. Nothing is refused.
k set env deployment/wizard-v2-web WIZARD_MAINTENANCE=planned \
  WIZARD_MAINTENANCE_START=2027-02-01T16:00:00Z WIZARD_MAINTENANCE_UNTIL=2027-02-01T18:00:00Z
# Close. The address on the list still gets in, to check the service before it opens.
k set env deployment/wizard-v2-web WIZARD_MAINTENANCE=on WIZARD_MAINTENANCE_ALLOW=<your sign-in address>
# Open again.
k set env deployment/wizard-v2-web WIZARD_MAINTENANCE- WIZARD_MAINTENANCE_START- \
  WIZARD_MAINTENANCE_UNTIL- WIZARD_MAINTENANCE_MESSAGE- WIZARD_MAINTENANCE_ALLOW-
```

- Replies already running go on in the API. Give them a few minutes before you stop it.
- The page works while the API is down, but not while the web app itself is.
- Before you open, sign in, open an old session, send a message and start a test run.

All the settings: [openshift/README.md](openshift/README.md#maintenance-break).

## Updating, and going back

[INSTALL.md](INSTALL.md#updating) has the steps. Around them:

1. Read the release's notes, and try the update in a test installation.
2. Close the service, take a backup of the database and of the session files at the same time,
   and check that the backup opens.
3. Write down the images in use: `k get deployments,cronjobs -o wide`. They have to stay in the
   registry until the new version has proved itself.
4. Update, check the service while it is closed, and open it.

**Going back** is a restore, not only an older image: the API changes the database when it
starts, and an older version may not work with it. Stop the API and the web app, restore the
database and the session files from step 2, set the earlier images, and start the API first.
What users did after the backup is lost, so decide before opening whether the update stays.

## Users and their data

- **A new user, or one who leaves.** Approving and closing accounts:
  [keycloak/README.md](keycloak/README.md#accounts). A closed account loses its access within
  15 minutes, or at once with *Sign out* in Keycloak. Its sessions stay until they are deleted
  or grow old.
- **An address goes to another person.** Delete the earlier person's sessions first.
- **An account was made again.** Its old sessions are moved back with
  [`release-account`](../wizard_api/README.md#when-an-account-is-made-again).
- **Someone asks for their data, or for its removal.** `list`, `export` and `delete` of
  [`session_admin`](../wizard_api/README.md#deleting-a-session). To find sessions by e-mail
  address the command needs the web app's owner key; without it the answer can be "0 sessions"
  although there are some. The account, monitoring data, logs and backups are handled
  separately. **Write down the session ids before you delete:** what was stored for monitoring is
  removed by them, and after the removal the account no longer leads to them.
- **A session has to be kept,** for an investigation, say: `admin_cmd protect <session id>`.
  The nightly removal then leaves it, until `--off`.

## When something is wrong

Start with what the parts say about themselves:

```bash
k get pods
k describe pod <pod>                                        # why it does not start: see Events
k logs deployment/wizard-v2-api -c wizard-v2-api --tail=100
k logs deployment/wizard-v2-web --tail=100
```

Errors met at installation, such as sign-in, network rules and models, are in
[INSTALL.md](INSTALL.md#when-something-is-wrong), and those of keys in
[ENCRYPTION.md](ENCRYPTION.md#when-something-is-wrong). In a running service:

| What you see, or the alert | What to do first |
|---|---|
| The service does not answer | `k get pods`. If the API's pod waits for a volume, see [below](#a-volume-does-not-move-with-its-pod). Otherwise its log says why it stopped |
| `WizardApiDown` | The API has sent no metrics for 5 minutes. If the service does not answer, see the row above. If it does, the way to the monitoring is broken: check `CollectorDown`, and the API's log for sends that fail |
| The API started again by itself. `WizardApiRestarted`, `WizardApiMemoryHigh` | `k describe pod` shows `OOMKilled` if the memory ran out. Lower `WIZARD_MAX_LIVE_AGENTS`, or raise the memory limit |
| Uploads are refused. `WizardMalwareScannerDown` | The scanner's log. Uploads work again when it answers. Do not turn the scan off |
| `WizardMalwareSignaturesStale` | The scanner does not reach its update server. Check the network and restart the scanner |
| Replies fail. `WizardModelProviderErrors` | The provider's status page, the key's validity and the spending limit |
| Users are told the service is full. `WizardCapacityRefusals` | Wait, or raise the limits if the platform has room ([limits](../wizard_api/README.md#agent-and-chat-limits)) |
| One session does not answer. `WizardTurnStuck` | The user can stop the reply. Restarting the API ends every running reply, so leave it as the last choice |
| `WizardSessionsVolumeFilling`, `WizardSessionsVolumeFull` | [Make room](#the-sessions-volume-fills) |
| `WizardSessionsOverdue` | The nightly removal has not run: `k get jobs`, then the log of the last one |
| `WizardOwnershipDenials`, `WizardSessionBurst` | Someone may be trying other users' sessions, or a script is running. [Find the account](#from-an-alert-to-an-account), and close it if needed |
| `EventDeliveryBacklog` | Log and audit records are waiting, and none is lost yet. Check the monitoring stack's log sink and database now: the collector gives up after about five minutes |
| `CollectorDown`, `EventDeliveryFailing`, `LogRecordsRefused` | Audit events may be lost while it lasts. The monitoring stack's own pods and storage |
| `SharedWayInDropsLogRecords` | A wizard API may still send to the monitoring stack's shared address, and its audit events are lost. Point it at [a way in of its own](../../gaik-aiops/deploy/k8s/stack/README.md#the-wizard-apis-own-way-in) |

All alerts and their limits:
[dashboards-alerting.md](../../gaik-aiops/wp5-a1/dashboards-alerting.md#alerts). As installed,
alerts are only shown in Grafana. Add a receiver in Alertmanager if someone has to be told.

### From an alert to an account

Alerts and the audit trail do not name a person, and there is no direct way from their ids to an
address. Compare what they show with what does name the account:

- `WizardSessionBurst` gives an owner id. `admin_cmd list <owner id>` lists its sessions, and the
  wizard's usage page shows which user has sessions with those names.
- `WizardOwnershipDenials` gives only the number. The audit trail's `authz.denied` events have the
  times and a pseudonym, the same one for everything the account did. Compare the times with the
  sign-in events in Keycloak ([where they are](keycloak/README.md#second-factor-and-sign-in-events)).

A match in time is a hint, not proof, when many people use the service. If the account cannot be
told and it goes on, close the service.

### The sessions volume fills

Most of the room goes to the sessions themselves: their packages, files and the agent's working
files. They go when the session does, so the lasting ways are a larger volume or a shorter time
that sessions are kept (`WIZARD_SESSION_RETENTION_DAYS`, on the API and on the nightly removal).
Tell the users before you shorten it.

Old test runs can be removed at once, all but the three newest of each session. The session and
its package stay. The first command tells how much it would free, which can be little:

```bash
admin_cmd prune-runs           # lists what would go
admin_cmd prune-runs --apply
```

### A volume does not move with its pod

The API's and the databases' volumes can be used on one machine at a time. If the platform does
not release one after a pod has moved, the new pod stays in `ContainerCreating`, and
`k describe pod` says `FailedAttachVolume` with `already attached`.

- After an ordinary restart, wait first: releasing a volume can take several minutes.
- **Do not restart or delete the other pods that have a volume.** They work now and could end up
  the same way. The web app, the scanner and the sign-in proxy have none.
- Close the service, and ask the platform's support to release the volume. Give them the
  names of the pod, the claim and the volume. The pod starts by itself after that.

The data on the volume is not lost.

### The database or the files are lost

Restore the newest backup into an empty database and the session files from the same time, before
the API's first start there ([how](ENCRYPTION.md#5-encrypt-the-backups)). You need the backups'
private key and its passphrase, the data key of that time and the web app's owner key. Without
the data key the conversations cannot be read.

## A security incident

1. **Write down the time** you learned of it, and keep notes of what is done and by whom.
2. **Limit it.** Choose the smallest that is enough, and leave the API running for now:

   | To stop | Do |
   |---|---|
   | One user | Close the account in Keycloak and sign out its sessions |
   | Everyone | `WIZARD_MAINTENANCE=on` ([above](#a-break-in-the-service)). This replaces the web app's pod, so copy its log first if you can |
   | Spending | Lower the spending limit at the model provider, or revoke the key there |
   | A key that may have leaked | [Copy the logs and revoke it at once](SECURITY-SETUP.md#changing-keys-and-passwords) |

3. **Keep the evidence before you stop or clean up anything.** A pod's log goes with the pod, unless
   logs are collected elsewhere. Copy the logs of the parts concerned and the audit events, and
   protect the sessions concerned with `admin_cmd protect <session id>`, which works only while the
   API runs.
4. **Stop the rest, if it has to stop.** Replies and test runs already going continue after the
   service is closed. `k scale deployment/wizard-v2-api --replicas=0` ends the replies. Then
   `k get jobs,pods` shows the test runs left: copy their logs before you delete them. If the harm
   goes on and cannot wait for step 3, stop first, and write down what was lost.
5. **Find out whether personal data is involved.** If so, tell the data protection contact at
   once. The controller reports a breach to the authority within 72 hours of learning of it,
   unless a risk to people is unlikely, and tells the people concerned if the risk is high. Other
   laws or agreements can set shorter times.
6. **Repair, check and open.** Go through [the security checks](SECURITY-SETUP.md#9-check-the-result)
   first.
7. **Afterwards,** write down what happened, what was decided and what changes. Every personal data
   breach is recorded, also one that is not reported.

Report a weakness in the software itself privately, as [SECURITY.md](../../SECURITY.md) says, and
not in a public issue.
