# GAIK sign-in (Keycloak)

One sign-in for the GAIK apps. Keycloak holds the accounts and the groups; each
app has an oauth2-proxy in front that signs the user in at Keycloak and lets
through only members of the app's group. The apps speak no OIDC themselves, so
the identity source behind Keycloak (its own accounts, Google, later an
organisation's IdP) can change without touching them.

```text
browser ──> Route ──> oauth2-proxy (<stack>-signin) ──> web app ──> wizard_api
                         │  signs in at Keycloak,        checks the forwarded
                         │  admits group wizard-user     token itself
                         ▼                               (lib/proxy-auth.ts)
                   Keycloak (gaik-keycloak, realm gaik)
                         └── own accounts, "Sign in with Google"
```

- `keycloak.yaml`: Keycloak and its own Postgres, one per Rahti project.
- `realm-gaik.json`: the realm, imported on the first start only. Registration is
  off; a new account (also one made by signing in with Google) lands in the group
  `pending` and gets in nowhere until an admin approves it.
- `deploy.sh`: everything below. Secrets are generated and never printed.
- `../openshift/signin-proxy.yaml`, `route-signin.yaml`: the proxy for one wizard
  stack, turned on with `../openshift/deploy.sh signin`.

- `tell-approved.py`: the mail `approve` sends.
- `theme/gaik`: the sign-in pages in the Solution Wizard's look (logo, colours,
  card) and the text of the invitation (`email/`), on top of Keycloak's own theme.
  After changing it:
  `PROJECT=gaik ./deploy.sh theme` (updates it and restarts Keycloak). The
  stylesheet's address carries a digest of its content, so browsers fetch a
  changed one at once; other theme files are cached an hour
  (`KC_SPI_THEME__STATIC_MAX_AGE`); check a
  change at several window widths, the layout changes at PatternFly's breakpoints.
- `../openshift/signin-templates/error.html`: the proxy's error page. For a user
  still in `pending` it says the account awaits approval and offers a sign-out
  at Keycloak, so they can try another account.

Groups: `pending` (waiting for approval), `wizard-user` (Solution Wizard),
`wizard-admin` (its admin, who is in `wizard-user` too: usage tiers, settings and
usage in the wizard itself),
`demo-user` (reserved for the demo app), `admin` (approvers), `aiops-admin` and
`aiops-viewer` (the AIOps stack's Grafana and MLflow, in project `gaik-aiops`;
the maintainers' Rahti deployment guide for the AIOps stack says what each gets).

Encrypting Keycloak's database, connections and backups:
[ENCRYPTION.md](../ENCRYPTION.md).

## Bringing it up

```bash
cd implementation_layer/deploy/keycloak
PROJECT=gaik ./deploy.sh up       # Keycloak + database, realm gaik
PROJECT=gaik ./deploy.sh setup    # groups, second factor, events, approvers, nightly clean-up
```

Keycloak is then at `https://gaik-keycloak-<project>.2.rahtiapp.fi`. The master
admin's console is `/admin` (realm master: no GAIK account works there; approvers
use `/admin/gaik/console/`); the first admin's password is in the Secret
`gaik-keycloak-admin` (`oc extract secret/gaik-keycloak-admin --to=-`). Keep
that password: `setup`, `add-*` and `approve` sign in with it from the Secret. For
your own work make yourself an account ([below](#second-factor-and-sign-in-events)).

## Putting a wizard stack behind it

```bash
PROJECT=gaik ./deploy.sh add-client wizard-v2-kc https://wizard-v2-kc-web-gaik.2.rahtiapp.fi
cd ../openshift
PROJECT=gaik INSTANCE=kc ./deploy.sh signin       # proxy, Route, web app settings
PROJECT=gaik INSTANCE=kc ./deploy.sh signin-off   # back to the stack's own sign-in
```

The client id is the stack's name (`wizard-v2`, `wizard-v2-s4`, ...): the web
app checks that the token was issued to it. A stack whose users signed in some other way
until now keeps their sessions only when they are put back under the addresses first
([the steps](../../wizard_api/README.md#before-a-change-of-sign-in-service)). `deploy.sh manifests` keeps a stack's
sign-in as it is.

## Second factor and sign-in events

Every account signs in with a password and an authenticator app (TOTP: Google
Authenticator, Microsoft Authenticator, 1Password and the like). A new account
sets the app up at its first sign-in; `setup` asks the same of existing accounts
that have none. We recommend it for everyone: a password alone can be guessed,
reused or phished.

An organisation that decides otherwise can require it of admins only:

```bash
PROJECT=gaik SECOND_FACTOR=admins ./deploy.sh setup   # or all, the default
```

The choice is kept in the realm, so later runs of `setup` need no variable. Members
of `admin`, `wizard-admin` and `aiops-admin` always need the app, also when they are
added in the console: the sign-in flow `gaik browser` asks them. Someone who is signed in when
they are added is asked at the next sign-in; *Sign out* on the user's *Sessions* tab makes
that now. Others may still set one up in their account (`/realms/gaik/account`), and are
then asked for it.

After the app the user saves twelve recovery codes. Each works once in place of the app
(*Try another way* on the sign-in page).

A sign-in through Google skips Keycloak's password form, so a
flow after it (`gaik post broker otp`) asks for the app as well. Someone who
loses both their phone and the recovery codes: an approver removes the app in the
console (Users → the user → Credentials): both *OTP* and *Recovery codes*, because the sign-in
otherwise asks for a code that is left. The next sign-in sets up new ones.

People sign in to realm `gaik` on its sign-in pages only: `setup` turns off direct access
grants (a token for a password, without the pages) in the client `admin-cli`. Leave them off
in clients you add.

The master admin (the first admin) has no second factor: the scripts sign in with
it by password grant. It has a long random password, and brute-force detection is
on in realm master. People who maintain Keycloak use accounts of their own in realm
master, with the role `admin`: `setup` makes every account there but the first admin
set up an authenticator app at its next sign-in, if it has none.

Where the console has an address of its own (`KC_HOSTNAME_ADMIN` on the deployment),
`setup` also moves realm master's sign-in to that address. The public address then
needs only `/realms/gaik` and `/resources`. Run `setup` again after changing the
address.

Sign-ins, failed sign-ins and second-factor changes are kept 30 days (Realm
settings → Events → User events), admin changes 90 days.

## Mail

Invitations, password resets and address checks need a mail server and an address to
send from:

```bash
PROJECT=gaik ./deploy.sh theme                                   # the mails' texts
PROJECT=gaik ./deploy.sh mail gaik@example.org smtp.example.org 587
```

A Keycloak installed before the mails' texts were part of `keycloak.yaml` needs the
new manifest first (`up`); `mail` says so.

A server that asks for a sign-in: read `SMTP_USER` and `SMTP_PASSWORD` into the
environment first (`read -rs`, so the password is not in the shell history). They go
to Keycloak and to the Secret `gaik-keycloak-mail`. The connection uses STARTTLS;
`SMTP_STARTTLS=false` turns it off, for a server inside the cluster only.

The sender's domain has to allow the mail server (SPF, and DKIM where the server signs),
or the mails can end up as spam. Send yourself an invitation before inviting others.

`mail` also turns on *Forgot password?* and the check of a new address. How long the
links work:

| Link | Works for |
|---|---|
| Invitation | 14 days |
| Checking an address | 3 days |
| Resetting a password | 1 day |

A reset link does not replace the second factor: after a reset the user signs in with the
new password and the app they have.

## Accounts

### Inviting users

Needs [mail](#mail). One address, or a file with one address per line and optionally a
group (`wizard-user` unless given):

```bash
PROJECT=gaik ./deploy.sh invite ada@example.org
PROJECT=gaik ./deploy.sh invite users.txt
PROJECT=gaik ./deploy.sh remind --dry-run   # mailed 7 days ago or more, and no password yet
PROJECT=gaik ./deploy.sh remind             # send those a new link
```

An invitation is the approval as well: the account is in its group at once and never in
`pending`. The link in the mail sets the password and shows that the address is its
owner's, and the page after it leads to the app (`SIGNIN_CLIENT`, `wizard-v2` unless set;
its address comes from `add-client`). Invite the same address again to send a new link; an
account in use is left as it is. An earlier unused link still works until it expires.
Someone who signed up themselves and waits in `pending` is approved and told so by mail, once
they have verified their address. `remind` counts the days from the last mail.

`--no-mail` makes the accounts without sending anything. That is the way to move the users of
an earlier sign-in service: make the accounts ahead of time, and run `invite` again with the
same file when the service changes. Passwords cannot be moved. Check the addresses first,
because whoever owns an address gets what belongs to it in the app.

### Adding accounts with a temporary password

Without a mail server.

A file with one address per line, optionally with a group:

```text
ada@example.org
bob@example.org,wizard-user
carol@example.org,pending
```

```bash
PROJECT=gaik ./deploy.sh add-users users.txt
```

Each account gets a random temporary password that must be changed at the first
sign-in. The passwords are written to `users-passwords-<time>.csv` next to the
file, readable by you only; they never appear on the screen. Hand each one to
its owner over a channel of its own (not in the same message as the address and
the link), then delete the file. An address that already has an account is
skipped. To add an account to one more group (for example `aiops-viewer`):
`PROJECT=gaik ./deploy.sh join someone@example.org aiops-viewer`.

### Approvers (group admin)

Members of the realm's group `admin` may view, approve, disable and delete
users of realm `gaik`, and nothing else: no realm settings, no other realm. They
use their own account in the realm console,
`https://gaik-keycloak-<project>.2.rahtiapp.fi/admin/gaik/console/`, so the
master admin's password is needed only to repair Keycloak itself. Make an
approver with `invite` or `add-users` (`someone@example.org,admin`). Every change is in the
realm's admin events (Realm settings → Events → Admin events), with who made it,
kept 90 days; the changed objects' contents are not stored there.

An approver can also add someone to `admin`; keep the group small.

### Approving someone who signed in with Google

They land in `pending` and see a page saying their account awaits approval.
Approve them; when [mail](#mail) is set, they are told by mail:

```bash
PROJECT=gaik ./deploy.sh approve someone@gmail.com
PROJECT=gaik ./deploy.sh users        # every account and its groups
```

Or in the console: Users → the user → Groups → Join group `wizard-user`, Leave
`pending`. The console sends no mail about it.

### Unapproved accounts are deleted after 30 days

Every night at 03:15 (Helsinki) the CronJob `gaik-keycloak-prune-pending`
(`keycloak-maintenance.yaml`, script `prune-pending.sh`) deletes accounts that
have been in `pending` for more than 30 days, so the addresses of people who never
got in are not kept. It runs as the realm's own maintenance client
(`gaik-maintenance`, users of this realm only), logs counts and account ids, not
addresses, and never touches a client's service account. By hand:

```bash
PROJECT=gaik ./deploy.sh prune-pending 30 --dry-run   # what would go
PROJECT=gaik ./deploy.sh prune-pending 30
```

An app that lets people in on its own approval, as the GAIK demo does, leaves its users in
`pending` here. Where such an app uses this Keycloak, keep them: only accounts whose
address was never confirmed are then deleted. The choice stays when `setup` is run again,
and `off` undoes it. Everyone else who confirmed an address and was never approved stays
too, so remove those by hand.

```bash
PROJECT=gaik KEEP_VERIFIED=on ./deploy.sh setup
```

### Closing an account

Console: Users → the user → Enabled off (keeps the record) or Delete. Sessions
end at the next token renewal, within 15 minutes; Sessions → Sign out ends them
at once.

## Backups

Every night at 02:45 (Helsinki) the CronJob `gaik-keycloak-backup`
(`keycloak-backup.yaml`) dumps the database, checks the dump and keeps it on the
volume `gaik-keycloak-backup` encrypted for the GAIK team's public key (Secret
`gaik-keycloak-backup-key`), as `keycloak-<date>.dump.gpg`. Dumps 14 days old or
older are deleted, except the 3 newest.

```bash
PROJECT=gaik ./deploy.sh backup-key backup-public.asc   # set or replace the public key
PROJECT=gaik ./deploy.sh backup                         # install the CronJob and take a backup now
PROJECT=gaik ./deploy.sh backups                        # the latest run and the dumps kept
```

The key belongs to the GAIK team; making it, changing it and restoring a dump
are in the operations guide the team was given.

## Sign in with Google

Needs a Google OAuth client, created once in a Google Cloud project that the
project (not a person) owns:

1. console.cloud.google.com → APIs & Services → OAuth consent screen: External,
   app name GAIK, the project's support address; scopes `openid`, `email`,
   `profile` only. Publish it: in Testing mode only listed test users can sign in.
2. Credentials → Create credentials → OAuth client ID → Web application.
   Authorised redirect URI:
   `https://gaik-keycloak-<project>.2.rahtiapp.fi/realms/gaik/broker/google/endpoint`
3. Give the client id and secret to the script through the environment (read the
   secret without echo, so it is not in the shell history):

```bash
read -r GOOGLE_CLIENT_ID; read -rs GOOGLE_CLIENT_SECRET; export GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET
PROJECT=gaik ./deploy.sh add-google
```

The Keycloak sign-in page then shows "Google". A personal Google account is
identified by its address only: the organisation does not manage it, and its
second factor is up to its owner. That is why every Google account waits in
`pending` until approved, and why access is closed in Keycloak, not at Google.
Name and address pass to Google's sign-in; say so in the privacy notice.

## The AIOps stack (Grafana, MLflow)

Grafana signs in here with its own OIDC support; MLflow, which has none, behind
an oauth2-proxy like the wizard's. Both are in project `gaik-aiops` and reach
Keycloak over its public address. Their clients and how the groups map are in
the maintainers' Rahti deployment guide for the AIOps stack (Signing in).

## Adding another app

1. `PROJECT=gaik ./deploy.sh add-client <app> https://<app address>` makes the
   client and the Secret `<app>-signin` (client-id, client-secret, cookie-secret).
2. Run an oauth2-proxy like `../openshift/signin-proxy.yaml` with `--upstream`
   at the app and `--allowed-group` at its group (`demo-user`), and point the
   app's Route at the proxy.
3. In the app, take the user from `X-Forwarded-Access-Token` and check its
   signature against `http://gaik-keycloak:8080/realms/gaik/protocol/openid-connect/certs`,
   the issuer, `azp` = the client id, the expiry and the group
   (`solution_wizard_v2/lib/proxy-auth.ts` does this in about 150 lines, no
   dependencies). Take the user from the signed token, not from
   `X-Forwarded-Email`. Tie a user's data to `sub`, the account's own id: an
   address can later belong to someone else.

### An app that signs in through another service

The GAIK demo signs in through Supabase, which returns from Keycloak to an address of its
own. Give that address as the callback; signing out returns to the app:

```bash
PROJECT=gaik ./deploy.sh add-client gaik-demo https://<the demo> https://<project-ref>.supabase.co/auth/v1/callback
```

Supabase needs the client id and the secret from the Secret `gaik-demo-signin`. The demo
approves its users itself, so turn on `KEEP_VERIFIED` ([above](#unapproved-accounts-are-deleted-after-30-days)).

## Next steps

- Serve the admin console on its own hostname (`KC_HOSTNAME_ADMIN`), run `setup`, and
  publish only `/realms/gaik` and `/resources` on the public address, before the realm
  holds real users.
- Decide who owns and updates Keycloak after the hand-over.
