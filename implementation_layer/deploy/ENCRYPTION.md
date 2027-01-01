# Encryption: what an installation must set up

This guide is for whoever installs Solution Wizard V2, on any platform: a server
with containers, Kubernetes, OpenShift or a cloud service. It says what the
software encrypts, what the installation has to encrypt, and how to check both.
It describes what to do, not how any existing installation is set up. Ready-made
commands for OpenShift are in [openshift/README.md](openshift/README.md) and for
Keycloak on OpenShift in [keycloak/README.md](keycloak/README.md).

**Nothing is encrypted at rest until you set it up.** Without a data key the API
starts and works, and stores conversations as plain text. It says so in one line
of its log.

## Before the first user

| # | Do this | Needed |
|---|---|---|
| 1 | [Encrypt the storage](#1-encrypt-the-storage) under the databases, the session files and the backups | Always |
| 2 | [Set the two keys](#2-set-the-two-keys): the API's data key and the web app's key | Always |
| 3 | [Store a copy of both keys](#3-store-a-copy-of-both-keys) outside the installation | Always |
| 4 | [Encrypt the connections](#4-encrypt-the-connections) | From the browser: always. Inside the installation: when traffic crosses a network others can use |
| 5 | [Encrypt the backups](#5-encrypt-the-backups) and restore one as a test | Always |
| 6 | [Check the result](#6-check-the-result) | Always |

A local installation with made-up data can skip all of this. One with real data
cannot: see [A local installation](#a-local-installation).

## Which sign-in service

The wizard's users sign in through Keycloak or through a Supabase project
(`WIZARD_AUTH_MODE`, [web app README](../solution_wizard_v2/README.md#sign-in)). The
service holds the accounts and nothing else: sessions, conversations and blueprints
are in the wizard's own database with either one, so steps 1–6 apply to both. What
differs is who encrypts the accounts:

| Sign-in service | Who encrypts its database and backups |
|---|---|
| Keycloak, run by you | You: steps 1, 4 and 5 |
| Supabase, run by you | You: steps 1, 4 and 5, as for Keycloak |
| Supabase's hosted service | Supabase, which states that it [encrypts customer data at rest and in transit](https://supabase.com/security). Check the points below |

With the hosted service:

- Check the project's region and the data processing agreement: the accounts are
  personal data, and they are outside your installation.
- Check that the plan includes [backups](https://supabase.com/docs/guides/platform/backups).
  If you download one, encrypt it as in step 5.
- Give the wizard only the project's public (publishable) key. The secret key opens
  every account and must not be in the wizard at all.
- If something connects straight to the project's database, turn on
  [SSL enforcement](https://supabase.com/docs/guides/platform/ssl-enforcement);
  without it the database also accepts connections that are not encrypted. The
  wizard itself uses only the project's HTTPS address.

## What is encrypted by what

| Data | Encrypted by the software | Left to the installation |
|---|---|---|
| Conversations and blueprints in the wizard's database | Yes, with a data key | Set the key |
| Users' e-mail addresses in the wizard's database | Yes, with a data key | Set the key |
| Refused files that wait for an admin's review, and the user's note | Yes, with a data key | Set the key |
| Model providers' keys saved in the settings | Always; without a data key they cannot be saved | Set the key |
| A user's own provider key, kept in the user's browser | Yes, with the web app's key | Set the key |
| Secrets given to the containers: provider keys, the service token, database passwords and the keys of this guide | No | The platform's secret store; on a server, a file only the administrator can read |
| Other columns of the wizard's database: owner ids, step and gate states, version notes, settings, usage and times | No | Storage encryption |
| Session files: uploads, generated packages, run results and the agent's own record of the conversation; also the containers' temporary files | **No** | Storage encryption |
| Keycloak's database: names, addresses, password hashes, authenticator app secrets, sign-in events, the realm's signing keys and client secrets | **No** (passwords are hashed) | Storage encryption |
| Accounts in Supabase, when it is the sign-in service: addresses, password hashes and sign-in records | Not by the wizard | [Depends on who runs it](#which-sign-in-service) |
| [Monitoring data](#the-monitoring-stack), when the AIOps stack is used. With `WIZARD_AIOPS_RECORD_TEXT=1` it holds the text of chats whose user allowed it | No | Storage encryption |
| Backups | No, unless the backup job does it | Encrypt each backup |

The data key and storage encryption protect against different things, so an
installation needs both:

- **Storage encryption** covers every file, but only while the disk is not in
  use: a lost disk, a copied volume, a retired server. Whoever can query the
  running database reads everything.
- **The data key** keeps the main content unreadable in the database itself, for
  someone who has a dump or database access but not the key.
- **Neither** protects against someone who can read the running API's
  environment. Limit who can administer the platform and read its secrets.

## 1. Encrypt the storage

Every volume that holds a database, the session files, monitoring data or
backups has to be on encrypted storage, and so does the disk the containers
themselves run on. Do it before the first start: encrypting
a volume that is already in use usually means moving the data.

| Platform | How | Check |
|---|---|---|
| Linux server | LUKS under the volumes, set up when the disk is created; swap too | `lsblk -o NAME,TYPE,MOUNTPOINTS` shows a `crypt` device above the mount |
| macOS computer | FileVault | `fdesetup status` says `FileVault is On.` |
| Cloud disk or managed database | The service's encryption at rest, with the organisation's own key if it requires one | The disk's or database's properties |
| Kubernetes or OpenShift | A storage class whose volumes are encrypted | Ask the platform's operator, and keep the answer in writing |

**The session files need nothing more than this while they are in use.** Uploads, generated
packages and the results of test runs are ordinary files that the agent and the test runs
work on, so the wizard does not encrypt them itself. Encrypted storage is what protects them.
Their backups are encrypted separately ([step 5](#5-encrypt-the-backups)). Many cloud
services encrypt their disks by default, but a server of your own does so only if it was
set up that way. Check it with the table above. While the service is running, the
access rights protect the files: limit who can open the volume and the containers.

On Kubernetes and OpenShift, ask the operator too whether Secrets are encrypted
in the cluster's own store (etcd). A Secret is only base64-encoded, not encrypted.

Keycloak has no setting that encrypts its database. Its storage and its
backups are therefore the only protection for what the table above lists for it.

### The monitoring stack

The same holds for the optional [AIOps stack](../../gaik-aiops/README.md): none of
its services encrypts what it stores as a whole, so each volume has to be on
encrypted storage.

| Service | What it stores | Where |
|---|---|---|
| MLflow | Traces of the agent's work. With `WIZARD_AIOPS_RECORD_TEXT=1` also the text of messages and replies, for users who allowed it | Its database in the stack's Postgres, and the artifact volume |
| Postgres | Log and audit events, with pseudonyms instead of users' identifiers, and MLflow's database | Its own volume |
| Grafana | Accounts, settings and the password it reads the database with | Its own volume |
| Prometheus | Metrics: counts, durations and costs, no message text | Its own volume |

- **Message text is the most sensitive of these.** Do not set
  `WIZARD_AIOPS_RECORD_TEXT=1` before you have checked that the storage under
  Postgres and MLflow is encrypted. The wizard's data key does not cover the text
  once it is in MLflow.
- Grafana encrypts the passwords of its data sources itself, but with a publicly known
  default key unless you set your own (`GF_SECURITY_SECRET_KEY`). Set it before the first
  start: after a later change the passwords have to be entered again.
- Limit who may sign in to MLflow and Grafana. Encrypted storage does not stop anyone
  from reading the data in a running service.

## 2. Set the two keys

### The data key

The API reads its keys from the environment variable `WIZARD_DATA_KEYS`. The form
is `<id>:<key>`: an id you choose (letters, digits, `-` and `_`, at most 32
characters) and 32 random bytes in base64.

Make the key into a file that only you can read. The command prints nothing, and
stops if the file exists:

```bash
( set -C; umask 077; printf 'WIZARD_DATA_KEYS=k%s:%s\n' "$(date +%Y%m%d)" "$(openssl rand -base64 32)" > wizard-data-keys.env )
```

Give the value to the containers through the platform's secret store, or with
`--env-file` where there is none. On Kubernetes, use
`kubectl create secret generic <name> --from-env-file=wizard-data-keys.env`. Where
the name and the value are given separately, the value is what follows the first
`=`. Never put it in git, in an image, in a chat or
on a command line.

| Gets the key | Does not get it |
|---|---|
| The API | The web app |
| Any job of its own that runs `python -m wizard_api.session_admin`, such as the removal of old sessions: it reads the same rows | The agent, when it runs in a pod or container of its own |
| | Sandbox runs |

Run the agent outside the API's container when the installation holds real data: in a
pod per session, or in a container next to the API
([the agent](SECURITY-SETUP.md#4-the-agent-and-the-test-runs)). With neither, the API
starts it in its own container, where the API's secrets are not fully separated from it.

Between the API and an agent in a pod of its own, messages, files' contents and, when a user
uses one, the user's own model key travel on the cluster's network
([section 4](#4-encrypt-the-connections)).

Then start the API. The API image does the rest at each start, before it serves:
it encrypts what is still plain and writes the state to its log:

```text
re-encrypted 0 values with key k20270104
data at rest encrypted with key k20270104; 0 values not on it
```

If you start the API some other way than with the image, run this first, each time:

```bash
alembic upgrade head && python -m wizard_api.data_crypto start
```

**Turning it on later** works the same way: the next start encrypts what is
stored. The earlier plain text can stay in the database's own files and logs for
a while, and stays in old backups until they are deleted. Setting the key before
the first user avoids this.

### The web app's key

The web app makes each user's owner id with `WIZARD_PSEUDONYM_KEY`, from the id their
account has in the sign-in service (from the address with the development login), and seals with it the provider key a user keeps in their
browser. Make it with `openssl rand -base64 32` and set it on the web app before the
first user. The API needs the same key where it checks users' sign-in tokens itself
([SECURITY-SETUP.md](SECURITY-SETUP.md#2-the-api)).

**Never change this key.** With another one, every user gets a new owner id, and
their sessions disappear from their list although the data is still there. If
`WIZARD_PSEUDONYM_KEY` is not set, the web app uses
`NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` for the same thing, and then that one must not
change. In an installation already in use without it, set `WIZARD_PSEUDONYM_KEY` to
the value `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` has now.

### Who can read the keys

- Let only named administrators and the parts in the table read the secrets. On
  Kubernetes, `list` and `watch` on Secrets show their values too, not only `get`,
  and whoever may start a pod in the namespace can read them.
- Where the platform can record reads of a secret, turn it on.
- The API reads its keys from the environment only. It does not call a key vault
  (KMS) itself; a vault can hold the value and hand it to the container at start.

## 3. Store a copy of both keys

**Without the data key nobody can read the encrypted data, and the key cannot be
made again.** Before the first user:

- Store the whole value of `WIZARD_DATA_KEYS`, and the web app's key, in the organisation's password
  manager or key vault, where at least two people can reach it.
- Keep them apart from the database backups. Whoever has both can read everything.
- Write down who is responsible for each key, who can reach it and when it was last
  changed. Not the key itself.
- Compare the stored copies with the values in use, then delete the file from step 2
  unless the installation reads it.

To compare without showing either value, compare their checksums. The first command goes in
the container: the API's for `WIZARD_DATA_KEYS`, the web app's for `WIZARD_PSEUDONYM_KEY`. The
second one, in `bash` on your own computer, waits for you to paste the stored value and press
Enter. **Paste only what follows the first `=`, one value at a time:** never a whole line or
file, because `bash` runs a second line as a command, which shows it and keeps it in the
history. Used so, it shows nothing of the value:

```bash
printf %s "$WIZARD_DATA_KEYS" | sha256sum
( IFS= read -rs v; printf %s "$v" | openssl dgst -sha256 )
```

The two long codes must be the same. If they are not, copy the value again.

## 4. Encrypt the connections

| Connection | What to do |
|---|---|
| Browser to the web app and to the sign-in service | HTTPS only: TLS 1.2 or newer and a certificate the browsers trust. Redirect plain HTTP, and have the proxy send `Strict-Transport-Security`; the web app does not send it |
| Web app to Supabase, when it is used | `https://` address in `WIZARD_SUPABASE_URL` |
| Proxy to the web app, web app to the API, proxy to Keycloak | Plain HTTP inside the installation. Keep it on a private network that only these parts can use; across machines, use an encrypted network or a service mesh |
| API to its database | Same private network, or TLS as below |
| Keycloak to its database | Same private network, or TLS as below |
| API to an agent in a pod of its own: messages, files' contents and a user's own model key | Not encrypted by the software. The pod runs on the API's node, so the traffic normally stays on that machine. If others can use its network, encrypt the pod network, or turn users' own keys off (`WIZARD_OWN_KEYS=0`) |
| API to the model provider | HTTPS, nothing to set |

Where the database is on another machine or is a managed service, turn TLS on in
the database and require it from the client. `verify-full` also checks that the
server is the right one; `require` does not.

```text
WIZARD_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:5432/<database>?sslmode=verify-full&sslrootcert=<path to the CA certificate>
KC_DB_URL=jdbc:postgresql://<host>:5432/<database>?sslmode=verify-full&sslrootcert=<path to the CA certificate>
```

The certificate file has to be readable inside the container. In the database's
`pg_hba.conf`, use `hostssl` lines instead of `host` for these users, so that the
server refuses a connection without TLS.

## 5. Encrypt the backups

A database dump holds everything that is in the database: the wizard's
unencrypted columns, and all of Keycloak. Encrypt each dump for a public key, so
that the machine that takes the backups cannot open them.

In the commands below, `<connection>` starts with `postgresql://`, without the
`+psycopg` of `WIZARD_DATABASE_URL`. Leave the password out of it and give it in a
`PGPASSFILE`.

1. Make an OpenPGP key pair on a computer outside the installation. Store the
   private key and its passphrase like the data key, but in an entry of their own.
2. Give the installation only the public key.
3. Encrypt the dump before it is written to disk:

   ```bash
   set -o pipefail
   rm -f wizard.dump.gpg.part   # left by a failed run; gpg does not overwrite it
   pg_dump -Fc "<connection>" | gpg --batch --encrypt --recipient-file backup-public.asc -o wizard.dump.gpg.part \
     && mv wizard.dump.gpg.part wizard.dump.gpg
   ```

4. Do the same for the database of a sign-in service you run yourself (Keycloak or
   Supabase) and, when it is used, the monitoring stack's.
5. Back up the session files at the same time, encrypted. A database dump does not
   have them. Leave the volume of refused files that wait for a review (`upload-review`) out:
   they are kept for at most 14 days, and a backup would keep them longer. If the volume is
   lost, the users upload those files again.
6. Keep a copy somewhere else than on the installation's own storage, and delete
   old ones on a schedule. A deleted session stays in the backups until then.

Restore one backup as a test before the first user, and again after a change of
the database version. Restore into an empty, separate database, never over the
one in use:

```bash
set -o pipefail
gpg --decrypt wizard.dump.gpg | pg_restore --no-owner --exit-on-error -d "<connection to the empty database>"
```

Then start a separate API and web app on the restored copy and open a session.
Check first that `WIZARD_DATABASE_URL` points at the restored database, and use a
restored copy of the session files: the API changes the database when it starts.
Restore both before the API's first start there: on an empty database the API makes
its own tables, and the restore then fails.

A restore needs all of these: the backup's private key, its passphrase, the data
key the backup was made under, and the web app's key.

## 6. Check the result

**The API's own report.** Run it in the API's container. The first line must name
your key and end in `0 values not on it`:

```bash
python -m wizard_api.data_crypto status
```

If it says `WIZARD_DATA_KEYS is not set`, the key has not reached the API.

**The database itself.** Write a chat message with an unusual word in it, wait for
the reply, then look for that word in a dump:

```bash
pg_dump "<connection>" | awk '/"_enc"/ {e++} /<the unusual word>/ {w++} END {print "encrypted rows: " e+0 ", rows with the word: " w+0}'
```

The first number must be above 0 and the second must be 0. If the first is 0, the
data is not encrypted or `pg_dump` did not reach the right database.

**The rest:**

- [ ] Each volume in step 1 is on encrypted storage, checked and not assumed. With the
      monitoring stack, its volumes too, before message text is recorded.
- [ ] The web app's and the sign-in service's addresses do not work over plain HTTP, other
      than to redirect to HTTPS.
- [ ] The databases and the API cannot be reached from outside the installation.
- [ ] The stored copies of the data key and the web app's key match the ones in
      use, and two people can reach them.
- [ ] A backup has been restored and a session opened from it.

## Changing the data key

This is about `WIZARD_DATA_KEYS` only; the web app's key is not changed (step 2).
Change the data key once a year, when someone who has handled it leaves, and at once if it
may have leaked. Try the change once in a test installation, so that it is familiar
when it is needed in a hurry.

1. Make a new entry with a new id and put it **first**, before the old one,
   separated by a comma: `WIZARD_DATA_KEYS=<new id>:<new key>,<old id>:<old key>`.
   The first key encrypts; every listed key decrypts.
2. Store the new value (step 3), and give it to the API and to every job that has
   the old one.
3. Restart the API. Stop the old one before the new one starts: the old one
   cannot read what the new one writes. The start encrypts everything again with
   the new key.
4. Run `status`. When it says `0 values not on it`, take the old entry out of the
   value and restart.
5. Keep the old key with the backups' keys until the last backup made under it
   has been deleted.

A new key does not protect what already leaked: whoever has the old key and an
old copy of the database can still read that copy. If a key has leaked, also find
out who could have copied the database or a backup, change the other secrets kept in
the same place, and tell the organisation's data protection contact.

## Taking an installation down

Delete the volumes, the backups and the copies of the session files, and have the
platform's operator confirm that the storage is wiped. Destroy the stored copies of
the keys last, when nothing that has to be kept depends on them: without the data
key, the encrypted content in any forgotten copy stays unreadable.

## When something is wrong

| What you see | Reason | What to do |
|---|---|---|
| The API does not start: `WIZARD_DATA_KEYS is not set, but … stored values are encrypted` | The key is gone from the environment | Set it again from the stored copy. Do not make a new one |
| The API does not start: `a stored value is encrypted for key …, which WIZARD_DATA_KEYS does not list` | The value lacks that key, for example after a restore | Add that key's entry back after the current one |
| The API does not start: `is not <id>:<base64 key>`, `is not base64` or `is not 32 bytes` | The value was cut or changed when copied | Copy the whole value again |
| `status` stays above 0, and the rest is in `wizard_settings.secret` | A provider's key was saved under a data key that is no longer listed | Add that data key back, or save the provider's key again in the settings |
| `status` says `WIZARD_DATA_WRITE_PLAIN=1: writing plain` | The setting for going back to an older API version is on, and data is stored unencrypted | Remove the setting and restart |
| Users sign in but their sessions are gone from the list | The web app's key has changed | Set the earlier key again |
| A provider's key cannot be saved in the settings | No data key | Step 2 |
| The removal of old sessions stops with an error | The job does not have the key | Give it the same value as the API |

## A local installation

The Docker Compose stack in `wizard_api/` is for development. It has built-in
accounts and passwords and listens only on the computer itself, and it sets no
data key. Use made-up data in it.

If real data has to go into it, turn on the computer's disk encryption (step 1)
and give the API a key:

1. In `implementation_layer/wizard_api/`, add a data key made as in step 2 to
   `.env`, which git ignores, and make the file readable by you only
   (`chmod 600 .env`).
2. Create `compose.encryption.yml` beside `docker-compose.yml`:

   ```yaml
   services:
     wizard-api:
       environment:
         WIZARD_DATA_KEYS: ${WIZARD_DATA_KEYS:?set it in .env}
   ```

3. Start with both files, every time:

   ```bash
   docker compose -f docker-compose.yml -f compose.encryption.yml up --build -d
   docker compose -f docker-compose.yml -f compose.encryption.yml exec wizard-api python -m wizard_api.data_crypto status
   ```

The key and the database are then on the same computer. The key protects a dump
that is copied elsewhere; for the computer itself, disk encryption is what counts.

The local Keycloak of the AIOps stack (`gaik-aiops/deploy/compose/`) runs in
development mode with a known admin password. Do not put real accounts in it.
