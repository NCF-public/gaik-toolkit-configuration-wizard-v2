# Security setup for an installation

This guide is for whoever installs Solution Wizard V2 for real users, on any
platform. It lists what the installation has to turn on, decide or limit, and how to
check it. The steps of the installation itself are in [INSTALL.md](INSTALL.md). Encryption and its keys have a guide of their own:
[ENCRYPTION.md](ENCRYPTION.md). It describes what to do, not how any existing
installation is set up. The files in [openshift/](openshift/README.md) and
[keycloak/](keycloak/README.md) do most of this on OpenShift and can be read as an
example elsewhere.

**The defaults suit development on one's own computer.** Several protections are off
until they are set: the API's service token, the malware scan, the data key and the
network rules. The Docker Compose stack in `wizard_api/` is for development only and
is not a base for an installation with real users.

## Checklist

Before the first user:

- [ ] [Encryption](ENCRYPTION.md#before-the-first-user): storage, keys, connections, backups
- [ ] [Sign-in](#1-sign-in): a real sign-in service, no development accounts, named admins
- [ ] [The API](#2-the-api): service token set, users' tokens checked, not reachable from outside
- [ ] [Network](#3-network): only the web app and the sign-in service are public
- [ ] [Agent and test runs](#4-the-agent-and-the-test-runs): a pod for each agent, the list of hosts it may reach, limits, a key of their own
- [ ] [Uploaded files](#5-uploaded-files): malware scan and content check on
- [ ] [Costs and the model provider](#6-costs-and-the-model-provider): caps, agreements, the provider's filters
- [ ] [Personal data](#7-personal-data): retention, deletion, what users are told
- [ ] [Checks](#9-check-the-result) passed

After that: [running it](#8-running-it).

## 1. Sign-in

Choose one with `WIZARD_AUTH_MODE`:

| | Keycloak (`proxy`) | Supabase (`supabase`) |
|---|---|---|
| How | oauth2-proxy in front of the web app; the app checks the token itself too | The web app signs users in to a Supabase project |
| Who gets in | Members of one group (`WIZARD_OIDC_GROUP`, `wizard-user` unless set) | A confirmed address that is listed in `WIZARD_ALLOWED_EMAILS`, or approved in the project's `access_requests` table (`WIZARD_SUPABASE_ACCESS`) |
| Admins | Members of a group (`WIZARD_OIDC_ADMIN`, `wizard-admin` unless set) | Addresses in `WIZARD_ADMIN_EMAILS` |
| Second factor | Required of everyone after `deploy.sh setup` in [keycloak/](keycloak/README.md#second-factor-and-sign-in-events), which we recommend; the organisation can require it of admins only. Set the same in a Keycloak of your own | The wizard does not ask for or check one |

With either one:

- **No development sign-in.** Build the web app without `NEXT_PUBLIC_DEV_AUTH=true`,
  and leave `WIZARD_DEV_USERS` unset. It is a build-time value: a changed setting
  does not turn it off in an image built with it.
- **Leave `WIZARD_TEST_HOOKS` unset** on the API. It is for the project's own tests.
- Name at least two admins, and only those who need it. An admin manages users,
  models and limits.
- Agree who approves accounts and who closes them when a person leaves.
- Sessions belong to the account, not to its e-mail address. Once a person has signed in,
  a new account with the same address does not get their sessions, limits or rights.
- What was saved under an address before that waits for the first account that signs in with
  it: the sessions from before the
  [update that tied them to the account](INSTALL.md#updating), what an admin gave a user who
  has not signed in yet, and what `release-account` put back. If such a person leaves,
  [delete their sessions](../wizard_api/README.md#deleting-a-session) and remove them from
  the list of users before anyone else gets the address.
- When an account has to be made again for the same person,
  [move their sessions](../wizard_api/README.md#when-an-account-is-made-again).

With Keycloak:

- Registration is off, or new accounts wait for approval in a group that gets in
  nowhere.
- Keep the admin console away from the public internet, on an address of its own
  (`KC_HOSTNAME_ADMIN`), and publish only the wizard's own realm (`/realms/gaik/`) and
  `/resources/` on the public address. The setting alone closes neither `/admin` nor the main
  admin's sign-in, `/realms/master/`.
- Each person who maintains Keycloak has an account of their own there, with a second factor.
  The first admin is for the scripts: keep its long random password
  ([how](INSTALL.md#5-start-keycloak)).
- Limit repeated failed sign-ins (brute force detection) and require long passwords.
  [realm-gaik.json](keycloak/realm-gaik.json) has both.

With Supabase:

- *Confirm email* and *Secure email change* are on.
- With `WIZARD_ALLOWED_EMAILS`, turn public sign-up off and invite the users.
  Then only invited people can hold a listed address.
- With `access_requests`, the approval is only as good as the table's own rules. Turn
  row-level security on: a user may read their own row only and write none.
  [access_requests_rules.sql](../toolkit_demo_app/supabase/access_requests_rules.sql)
  sets this. Check it with an ordinary account.
- Leave `WIZARD_SUPABASE_PENDING_HOURS` unset, except for an event: while it is set,
  open sign-up is open access.
- Give the wizard the project's public key only, never the secret one.

## 2. The API

Only the web app may reach the API. With Keycloak the API also checks for itself which
user a call acts for.

1. Make a random service token (`openssl rand -hex 32`) and set it as
   `WIZARD_API_TOKEN`, the **same value** on the API and the web app. A job that
   calls the API needs it too, such as the removal of old sessions. **Without the
   token the API answers anyone who can reach it.**
2. Set `WIZARD_REQUIRE_USER_HEADER=1` on the API. A call that does not name its user
   is then refused.
3. With Keycloak, set `WIZARD_AUTH_MODE=proxy`, the web app's `WIZARD_OIDC_*` settings and
   its `WIZARD_PSEUDONYM_KEY` on the API ([how](INSTALL.md#6-start-the-sign-in-proxy-and-the-web-app)).
   Every call then has to carry the access token of the user it names, and an admin's call an
   admin's token. A test run and the removal of old sessions have no signed-in user: each gets
   a ticket for one address, one user and a short time. **With another sign-in the API trusts
   the web app to name the user**, and the service token and the network rules are what
   protect it.
4. Do not publish the API's address. It has no reason to be reachable from a browser.
5. Set the web app's `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` to a random value of its
   own (`openssl rand -base64 32`), never the one in the development files.

Use a different value for each secret and each installation, and keep them in the
platform's secret store. How to keep and limit them:
[ENCRYPTION.md](ENCRYPTION.md#who-can-read-the-keys).

## 3. Network

Only two addresses are public: the wizard's (the sign-in proxy with Keycloak, the web
app with Supabase) and the sign-in service's. Everything else accepts connections
only from the parts that need it:

| Part | Accepts connections from | Connects to |
|---|---|---|
| Web app | The sign-in proxy with Keycloak, the platform's router with Supabase | The API, the sign-in service. Unless `WIZARD_OWN_KEYS=0` is set, also the model providers whose keys users may save: it checks a key before saving it |
| API | The web app, the test runs, the agents, the session removal job | Its database, the scanner, Keycloak (for its public keys), the model provider, the platform's API to start test runs, the organisation's own Whisper servers when they are used, and the monitoring collector when one is used |
| Agent in a pod of its own | The API | The egress proxy, and the API's `/agent/` addresses |
| Egress proxy | The agents | The hosts on its list: the model provider, and the providers of users' own keys if those are allowed |
| Test runs | Nothing | The API (to fetch the package, and to send recordings for an own Whisper server), the model provider |
| Database | The API, the session removal and backup jobs | Nothing |
| Content check, an outside service | The API | Not in your network |
| Malware scanner | The API | Its signature updates |

- An agent in a pod of its own has network rules of its own. As a container in the
  API's pod it can open the same connections as the API, because network rules apply
  to a whole pod. What keeps them apart there is that the agent has none of the API's
  secrets.
- Block everything else, also between applications that share a project or a
  machine, and block the cloud's metadata address from the agent and the test runs.
- On Kubernetes this is done with network policies.
  [networkpolicy-app.yaml](openshift/networkpolicy-app.yaml) and
  [networkpolicy-sandbox.yaml](openshift/networkpolicy-sandbox.yaml) are examples.
  Policies add up: one that already lets every pod in the project connect cancels
  these. Not every cluster enforces them, so test it.
- A network policy cannot name a domain. For the agents the example has a proxy that
  can ([the agent's way out](#the-agents-way-out)). The test runs do not use it: they
  reach every public address on port 443. If they may reach only the model provider,
  put an egress firewall in between.

**An own Whisper server** for transcription is added in the interface, under Settings.
Test runs never connect to it: they send the recording to the API, which passes it on.
So open the way from the API only, and none from the test runs:

- Serve it over `https`, and accept only calls that carry its key.
- For a server on an internal network, or on plain `http`, list its host in
  `WIZARD_TRANSCRIPTION_HOSTS` on the API. On plain `http` the recordings and the key
  travel unencrypted: use it only inside a network you trust.
- When the API's outgoing connections are limited, allow that one address and port.
  An agent that runs in the API's pod can open the same connection, though it does not
  have the server's key; one in a pod of its own cannot.
  ([README](openshift/README.md#network-policies-of-the-stacks-own-pods-networkpolicy-appyaml))

## 4. The agent and the test runs

The agent reads what users write and upload, and runs commands. A test run executes
code that the agent wrote. Treat both as untrusted.

**The agent:**

- Give each session's agent a pod of its own (`WIZARD_AGENT_IMAGE=api`; the pod is
  [agent-job.yaml](openshift/agent-job.yaml), its network rules
  [networkpolicy-agent.yaml](openshift/networkpolicy-agent.yaml)). It gets the model
  settings and its own session's files, and neither the API's secrets nor another
  session's files. The pod ends with the agent.
- Without Kubernetes, or where the pods do not fit, run the agent in a container next
  to the API (`WIZARD_AGENT_BRIDGE_SOCKET`; example in
  [deployment-api.yaml](openshift/deployment-api.yaml)). That keeps the API's secrets
  from it, but the container is shared by all sessions. Use the pods when the
  installation has several users.
- No root, no added privileges, no platform credentials, and a memory limit. The API's
  image, which the agent uses too, names no user. OpenShift assigns one; elsewhere set
  a non-root user yourself (`runAsUser`, and `fsGroup` for the session files).

<a id="the-agents-way-out"></a>**The agent's way out:**

- An agent in a pod of its own connects to the internet only through a proxy
  ([egress-proxy.yaml](openshift/egress-proxy.yaml)), and the proxy opens connections
  only to the hosts on its list. Set `WIZARD_AGENT_PROXY` on the API to its address.
- The pod has no name service either: the API gives it the addresses it needs. Before
  the agent starts, the pod checks that a public address is closed to it, and ends if it
  is not. If the API cannot look up any public name, this check is left out.
- The list is the ConfigMap `<name>-egress-hosts`. List the model provider's hosts by
  their whole names. A name that starts with a dot allows every subdomain, also those
  of the provider's other customers.
- The list decides which hosts the agents connect to, not what they do there: the proxy
  does not see inside the encrypted connection. A cloud provider may serve several
  customers behind one host or address, so do not rely on the list alone to keep the
  agents to your own resource. If that matters, use a private endpoint for the model. It
  is in your own network, so allow it as a model server of your own (below) and leave the
  provider's public hosts off the list.
- Users' own model keys work only if their providers are on the list. Otherwise turn
  the keys off (`WIZARD_OWN_KEYS=0`). Web search with Claude Code needs nothing on the
  list: the model provider makes the search.
- When own keys are allowed, list `models.dev` too. OpenCode gets the models' prices
  there. Without them the use of some models counts as free, and the spending limits do
  not stop it.
- The proxy's log shows each host the agents asked for. The agent tools also look for
  other services of their own. They work without them, so a refused line is not in
  itself a reason to list a host.
- A model server in your own network is not for the proxy, which reaches public addresses
  only. Name the server's host in `WIZARD_AGENT_NO_PROXY` on the API, and let the agents
  connect to that one address and port
  ([how](INSTALL.md#a-model-server-of-your-own)). If all models are your own, leave the
  proxy's list without any public host.
- To change the list, edit the ConfigMap and restart the proxy
  (`kubectl rollout restart deployment/<name>-egress-proxy`). Running replies end.
  Whoever may do this decides where the agents connect, so the list is not in the
  wizard's own settings. An administrator sees there that the proxy is in use.
- Without the proxy, [networkpolicy-agent-public.yaml](openshift/networkpolicy-agent-public.yaml)
  opens every public address on port 443 to the agents. Without either, the agents
  cannot reach the model provider.

**The test runs:**

- They run as Kubernetes Jobs, so they need Kubernetes or OpenShift. Do not run
  generated packages directly on the server that runs the wizard.
- Keep the limits of [sandbox-job.yaml](openshift/sandbox-job.yaml): ten minutes, no
  root, read-only file system, no platform credentials, no shared volume, limits on
  memory and processor.
- Give them a model key of their own with a spending cap at the provider
  (`WIZARD_POC_RUNNER_SECRET`). The wizard's own cost caps do not count what a test
  run spends. Naming a Secret of its own also lets users edit the package's code,
  which the test runs then execute with that key. So give the key access to nothing
  else, and have the network limits of [section 3](#3-network) in place first.
- Give the API's service account only the right to create, read and delete Jobs and
  to read their pods and logs, and not to read Secrets
  ([rbac.yaml](openshift/rbac.yaml)). It deletes a Job once the result is saved and
  when its session is removed.

Web search is off unless `WIZARD_WEB_SEARCH=1` is set. With it, search terms go to
the model provider's search service.

A person has to read a generated solution before it is used for real. The gates in
the wizard are for that: unless `WIZARD_GATE_APPROVAL` is set,
the maker approves their own work. `second` asks for another person at every gate,
`poc` only at Gate 3, the test run. With `poc` the maker still approves the last one,
Gate 4 (the handover), alone.

A language model reads the text of the files it is given, and wording in a file can affect
its result. The solutions pass file text to the model as data, which lowers this risk but
does not remove it:

- A person checks a result against its sources before it is used: answers from documents,
  collected facts, reports and the assessments a model makes of them.
- Before a solution goes to production, assess this again with its real files, its model
  and what its result decides. Record who accepts the risk that is left.

A solution that answers from documents keeps them in an index, and gaik's `owner` setting says
whose documents each search may use. Before several people use the same index:

- **Documents of one user:** give each user an owner id of their own. Take it from the sign-in,
  never from what the user sends. A `RAGWorkflow` that remembers the conversation needs an object
  of its own for each user too.
- **Documents for everyone**, such as common instructions: keep them in an index of their own with
  one common owner. A search with a user's own id does not find them.
- Set `GAIK_RAG_REQUIRE_OWNER=1` where the solution runs: gaik then refuses an index without an
  owner. This works from gaik 0.17. In an older package the setting does nothing: raise gaik's
  version in its `requirements.txt`, install again and test it.
- An index filled without an owner looks empty when it is opened with one. Index it again.

The owner is a filter inside gaik, not access control. Limit who can reach the database or the
folder of the index separately. The packages the wizard makes use one owner for the whole package,
which is enough for a test run.

## 5. Uploaded files

The API always checks a file's type from its content and refuses documents with
macros or scripts. The malware scan is a separate service:

- Run a scanner and name it in `WIZARD_MALWARE_SCANNER`, `host:port` for ClamAV or
  `icap://…` for another one ([SCANNER.md](openshift/SCANNER.md)). **Without it,
  files are not scanned.**
- Set `WIZARD_MALWARE_SCAN=required` as well. If the scanner's address is then
  missing or it does not answer, uploads are refused instead of let through.
- Let the scanner fetch its signature updates, and follow that it does.

The content check is another service. It refuses images and documents with hate, sexual
content, violence or self-harm before they are stored
([CONTENT-CHECK.md](openshift/CONTENT-CHECK.md)):

- Create an Azure AI Content Safety resource and name it in
  `WIZARD_CONTENT_SAFETY_ENDPOINT`, with its key in `WIZARD_CONTENT_SAFETY_KEY`. The check
  is then on, and a file that cannot be checked is refused. **Without it, the content of
  files is not checked.** The files are sent to that service, so agree on the data
  processing with its provider.
- Choose the resource's region when you create it: the files are processed there. The
  privacy notice tells users to ask your organisation which region it is, so record it
  with your other data processing.
- Keep a limit on what one user's files may cost the service in an hour
  (`WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR`, 600 requests unless set).
- An admin can turn the check off in the settings. To prevent that, add `content_check`
  to `WIZARD_LOCKED_SETTINGS`.
- Recordings and videos are not checked, and the check can miss content. Say in the terms
  of use what may be uploaded.
- Name the admins who review refused files, and agree on what they do if a file may be
  [illegal](openshift/CONTENT-CHECK.md#suspected-illegal-content).

The user is told when a file seems to contain personal data: Finnish personal identity
codes, bank account and payment card numbers, phone numbers and email addresses.

- The API reads the file itself, so nothing is sent to another service, and only the
  number of each kind is shown. The file is not refused: the user decides whether to
  remove it. In the chat the warning comes before the message is sent.
- **Names, street addresses, health data and what images, scanned pages and recordings
  contain are not detected.** Say in the terms of use what personal data may be uploaded.
- In the PoC tab the first test run waits until the user has removed such a file or starts the
  run. The browser tab remembers this over a reload; another tab does not.
- It is on unless `WIZARD_PERSONAL_DATA_CHECK=0`. An admin can turn it off in the
  settings; add `personal_data_check` to `WIZARD_LOCKED_SETTINGS` to prevent that.

## 6. Costs and the model provider

- Set the caps for a session, a user and the whole installation
  (`WIZARD_SESSION_MAX_COST_USD`, `WIZARD_USER_MAX_COST_USD`,
  `WIZARD_DEPLOYMENT_MAX_COST_USD`). The Advanced tier has caps of its own
  (`WIZARD_ADVANCED_SESSION_MAX_COST_USD`, `WIZARD_ADVANCED_USER_MAX_COST_USD`). All
  have default values, 2000 USD a month for the installation; check that they fit.
  `0` turns a cap off.
- Set a cap at the provider too. The wizard's caps are estimates, and they do not
  count test runs or the agent's schema generation.
- Limit how many messages a user may send in a minute
  (`WIZARD_MAX_CHAT_TURNS_PER_MINUTE`). It is off unless set.
- Decide whether users may use their own provider keys. They may unless
  `WIZARD_OWN_KEYS=0` is set. What such a user writes goes to that provider under the
  user's own agreement, not yours.
- Decide which models users may use (`WIZARD_ALLOWED_MODELS`). `WIZARD_LOCKED_SETTINGS` stops changes in the interface.
- Agree on data processing with the provider: the region, how long it keeps what is
  sent, and that it is not used for training. Agree on the same for each external
  transcription service. Everything a user writes and the agent
  reads goes to it.

### The provider's own filters

A model provider can check what is sent to a model and what it answers. These filters are
settings of the provider, not of the wizard, so check them for each model that the
installation uses, and again when a model or its deployment changes.

**Models that Azure sells (Azure OpenAI)**, which the test runs and the schema generation use.
Azure gives a new deployment its default guardrail, `Microsoft.DefaultV2`. It blocks hate,
sexual content, violence and self-harm from medium severity up, in the question and in the
answer, and user messages that try to get round the model's rules (*User prompt attack*).

1. List the deployments and their guardrails:

   ```bash
   az cognitiveservices account deployment list -g <resource group> -n <resource> -o table \
     --query "[].{deployment:name, model:properties.model.name, guardrail:properties.raiPolicyName}"
   ```

2. Every deployment should have `Microsoft.DefaultV2` or a stricter guardrail of your own. In
   your own one, keep the four categories at medium or stricter and *User prompt attack* on,
   with the action that blocks, not the one that only annotates.
3. *Document attack*, which looks for instructions hidden in documents, is off by default. It
   reads only text that a request puts between `<documents>` tags, which the toolkit does not
   do, so it adds nothing to the wizard's test runs. A person checks their result.
4. Audio transcription models are not covered by the guardrails.

**Claude in Microsoft Foundry**, which the agent uses. Foundry has no content filter of its own
for Claude, so there is nothing to turn on there. Claude has Anthropic's safeguards. What
protects the agent in this installation is [the content check of uploads](#5-uploaded-files) and
[the limits on what the agent can do](#4-the-agent-and-the-test-runs). What users write in the
chat does not go through the content check.

**Another provider or a model server of your own.** Find out from the provider which filters
there are and which are on. A model that you run yourself has none unless you add one.

- A filter can miss content and stop ordinary content. Microsoft develops the ones for prompts
  mainly in English, so try them with harmless examples in the languages your users write.
- A stopped request ends the reply or the test run with an error. The monitoring has an alert
  for repeated ones, `WizardProviderBlocks`. Do not loosen a filter for one case before you
  know what it stopped.
- Write down each model's filters, the date you checked them and who did it.

Microsoft's instructions: [the default guardrails](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/default-safety-policies),
[your own guardrail](https://learn.microsoft.com/en-us/azure/foundry/guardrails/how-to-create-guardrails) and
[Claude in Foundry](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/claude-models).

## 7. Personal data

What to decide and record for the GDPR and the EU AI Act is in the
[compliance framework](../../security_compliance_layer/compliance-framework.md). The settings:

- Decide how long sessions are kept (`WIZARD_SESSION_RETENTION_DAYS`, 90 unless set)
  and schedule the removal. **Nothing is removed until you do:**

  ```bash
  python -m wizard_api.session_admin purge           # lists what is due
  python -m wizard_api.session_admin purge --apply   # removes it; run this daily
  ```

  A job in a container of its own needs `WIZARD_DATABASE_URL`, `WIZARD_API_TOKEN`,
  `WIZARD_DATA_KEYS`, `WIZARD_SESSION_RETENTION_DAYS` and the API's address in
  `WIZARD_API_LOCAL_URL`
  ([cronjob-session-retention.yaml](openshift/cronjob-session-retention.yaml)).
- Tell users beforehand when their sessions are removed. The wizard does not send a
  notice.
- Set how long backups, logs and monitoring data are kept too. Removing a session
  does not reach them.
- Fill in the privacy page: `WIZARD_PRIVACY_CONTROLLER`, `WIZARD_PRIVACY_CONTACT` and
  `WIZARD_PRIVACY_LEGAL_BASIS` on the web app. Until all three are set, the page says
  that it is not final. `WIZARD_PRIVACY_DPO`, the data protection officer, is optional. Users
  can read it at `/privacy` before they sign in. Where the GAIK project itself runs the
  service, `WIZARD_PRIVACY_OPERATOR=gaik` fills in the project's own contacts; do not use it
  elsewhere. Read the rest of it too: where the service runs, the 90 days and the
  nightly removal are fixed text in
  [privacy-notice.ts](../solution_wizard_v2/lib/privacy-notice.ts). If yours differ,
  correct both languages and build the image again.
- Tell users what they may enter.
- Name who answers a person's request for their data. `session_admin`
  has the commands `list`, `export` and `delete`
  ([API README](../wizard_api/README.md#deleting-a-session)). To find sessions by
  e-mail address, give the command the web app's owner key for that one run
  (`WIZARD_PSEUDONYM_KEY`). **Without it the answer can be "0 sessions" although there
  are some.** The account in the sign-in service, monitoring data and backups are
  handled separately.

## 8. Running it

The daily work, breaks in the service and faults are in [OPERATIONS.md](OPERATIONS.md).

- **Updates.** Use a released version, and follow the releases. Update the images,
  the database, the sign-in service and the scanner on a schedule, and quickly for a
  security fix. Pin images to a digest, so that a restart does not change the version.
  Take a backup first.
- **Logs.** Send the containers' logs to a place where they stay when a container
  is replaced. The web app and the API write audit events for changes, with a pseudonym
  instead of the address. With Keycloak, sign-ins and failed attempts are only in
  Keycloak's own events: turn them on and keep them. Leave the test runs' logs out of
  the collection, or treat and delete them as user data: a run prints its result files
  to its log, so the log holds content from users' documents.
- **Alerts.** Follow at least: a service that is down, repeated failed sign-ins, a
  scanner that does not answer, storage filling up, and spending. The optional
  [AIOps stack](../../gaik-aiops/README.md) can do it.
- **Rights.** Go through the admins, the approvers and who can administer the
  platform every few months, and when someone leaves.
- **Secrets.** Change the service token, database passwords and provider keys once a
  year and when someone who has seen them leaves. A model provider's key usually does not
  expire by itself, so put the next change in a calendar and name who does it. How, and
  which keys are not changed this way: [below](#changing-keys-and-passwords).
- **Incidents.** Write down who is called, how the service is closed
  (`WIZARD_MAINTENANCE=on` on the web app) and who informs users and authorities.
  Report a weakness in the software as [SECURITY.md](../../SECURITY.md) says.

### Changing keys and passwords

Give every installation its own keys and passwords, test and production too. Then a
leaked key affects one installation, and changing it does not stop the others.

The steps are **not** for [these keys](#keys-with-steps-of-their-own): the web app's owner
key, `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` when it is used as the owner key, the data key
and the backups' private key. Changing them this way can hide users' sessions or make old
data and backups impossible to open.

1. **Make the new value** without showing it on the screen or leaving it in the command
   history. If the service allows two keys at once, as model providers do, leave the old
   one valid for now.
2. **Change it where it is checked and everywhere it is used**, the scheduled jobs too:
   - A database password: in the database, and in its Secret, which holds it twice.
     `database-password` is read by the backup job, `database-url` by the API and by the job
     that removes old sessions. Changing the Secret alone does not change the password in a
     database that is already in use. Keycloak's database has its own password, which
     Keycloak and its backup job read.
   - The service token: the API, the web app, the job that removes old sessions and the
     test runs read the same one.
   - The sign-in service's client secret: in that service and at the sign-in proxy.
   - A model provider's key: everywhere the installation reads it, the agents' and the test
     runs' containers too.
3. **Restart the parts that use it.** They read their secrets when they start; a job reads
   them at its next run. Do it at a quiet time: running replies end, and a test run in
   progress can fail. A new cookie secret at the sign-in proxy signs everyone out.
4. **Check** that signing in, a reply from the wizard and a test run work. Then run each
   scheduled job once and see that it succeeds, the backup and the removal of old sessions
   ([how](INSTALL.md#10-schedule-the-removal-of-old-sessions-and-the-backups)). A job that still has the old value fails only at night, and nobody
   notices it from the page.
5. **Revoke the old value**, and check that it no longer works.
6. **Update the stored copy**, and write down who changed it and when, not the value.

What to restart, and what users notice:

| Changed | Restart | Users notice |
|---|---|---|
| The wizard's database password | The API, right after the database and both values in the Secret | The API is away for a moment, and running replies end |
| The service token | The API and the web app, one right after the other | Errors until both have the new one, and running replies end |
| The sign-in service's client secret | The sign-in proxy, right after the change | New sign-ins fail until the proxy has it |
| The sign-in proxy's cookie secret | The sign-in proxy | Everyone signs in again |
| The model provider's key | The API. An agent that runs in a container next to it restarts too | Running replies end. If the old key is already revoked, replies fail until the restart |
| The test runs' own key | Nothing: the next run reads it | Nothing |

If a key may have leaked:

1. Copy the logs of the parts that use it to a safe place. A restart can remove them.
2. Revoke the key at once and accept the interruption, then go through the steps above.
3. End what was opened with the old value, since a new one does not do it: restart the
   database or close its connections after a new database password, and sign out the open
   sessions after a new password for a sign-in service's administrator.
4. Find out from the provider's and the installation's logs whether the key was used. An
   empty log does not prove that it was not. Have the database log its connections
   (`log_connections`), so that there is something to read.

#### Keys with steps of their own

| Key | How long the same one is needed | If it leaks |
|---|---|---|
| The web app's owner key, `WIZARD_PSEUDONYM_KEY` | [Always](ENCRYPTION.md#the-web-apps-key): with another one, users' sessions disappear from their lists | Keep it, and limit who can read it. Ask the users who keep a provider key of their own in the browser to change that key at the provider |
| `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` | Always, where `WIZARD_PSEUDONYM_KEY` is not set, because it is then the owner key. The example Secret makes only this one | First set `WIZARD_PSEUDONYM_KEY` to its present value. After that this one can be changed with the steps above, and the row above applies to the old value |
| The data key, `WIZARD_DATA_KEYS` | Until everything is encrypted with the new one, and after that as long as a backup made under it is kept | [Its own steps](ENCRYPTION.md#changing-the-data-key), at once |
| The backups' private key and its passphrase | As long as a backup made for it is kept | Make a new pair and give the installation the new public key. Encrypt the old backups again for it or delete them, and only then destroy the old private key |

The platform's own secret storage is enough when few people can read it and the values are
changed as above. A key vault helps when there are many installations, or when every read
has to be recorded. The parts read their values at the start in both cases.

## 9. Check the result

Run the checks from outside the installation, unless the table says otherwise.

| Check | Expected |
|---|---|
| Open the wizard's address without signing in | The sign-in page |
| Sign in with an account that has not been approved | Refused |
| Sign in as an ordinary user and open `/settings` | Only their own tier, limits, usage and preferences; no user list or organisation settings |
| Open a session's address as another user | Not found |
| `curl -s -o /dev/null -w '%{http_code}' http://<API address>:8100/sessions`, from a container that can reach the API | `401` |
| The API's log at start | No line that says `service authentication is DISABLED`; with Keycloak, one that says `users' sign-in tokens are checked` |
| Connect to the API, the database and the scanner from the internet and from another application on the platform | No connection |
| Upload the [EICAR test file](https://www.eicar.org/download-anti-malware-testfile/) (not real malware) saved as `.txt` | Refused |
| Upload a file without signing in | Refused, and nothing is stored |
| In an agent's pod, open `https://example.com` through the proxy, and connect to it directly ([the commands](INSTALL.md)) | Refused by the proxy (403); no connection |
| With the content check on, upload a text the check refuses ([Evaluation](openshift/CONTENT-CHECK.md#evaluation-before-a-rollout)), and ask for a review | Refused; the file waits in the settings under Refused files |
| Stop the scanner and upload any file | Refused; start the scanner again |
| List the Azure deployments' guardrails ([the command](#the-providers-own-filters)) | `Microsoft.DefaultV2` or your own stricter one on each |
| `python -m wizard_api.session_admin purge`, in the API's container | A list, no error |
| [The encryption checks](ENCRYPTION.md#6-check-the-result) | As described there |

Repeat them after a change in the sign-in, the network or the version.
