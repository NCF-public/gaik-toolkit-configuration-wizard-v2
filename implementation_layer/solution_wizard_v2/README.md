# GAIK Solution Wizard v2: web app

The Next.js web app of the GAIK Solution Wizard v2. The user describes a use case in a
chat; the wizard's agent designs a GAIK solution for it, and the user approves the result
gate by gate. The app has:

- **Sign-in**: Keycloak, the GAIK demo's Supabase project, or built-in accounts for
  local development. Every route except the public pages is behind `proxy.ts`.
- **Sessions**: the sidebar lists them on every page (search, rename, download as ZIP,
  delete). A new session starts from the first message on the start view (`/`) and takes
  its name from it. The bar at the top of a session shows its four gates: where the
  session is, the steps of each phase, and what to check before an approval. The user
  approves the gates.
- **Chat**: the agent's reply streams in as it is written (server-sent events), and the
  history is kept with the session. With `WIZARD_API_URL` and `WIZARD_AGENT_CHAT=true`
  the reply comes from the agent in `wizard_api`; without them it is a mock reply.
- **Workspace** with three tabs: **Blueprint** (the solution's goal, steps, components
  and settings, with the JSON behind a developer view), **Workflow** (the BPMN 2.0
  diagram, drawn with bpmn-js; shown once the diagram exists) and **PoC** (the generated
  package, its files and its test run).
- **Finnish and English**: Finnish by default, chosen in the account menu in the sidebar
  and kept in a cookie, so it also holds in server rendering and from one visit to the
  next.
- **One design system**: colour, shadow and radius tokens in the `@theme` block of
  `app/globals.css` (for example `bg-surface`, `text-text-muted`, `bg-brand`, and the
  status, gate and `term-*` tokens). Use these tokens, not raw Tailwind colours.

> **Sessions:** without `WIZARD_API_URL` they live in memory (`lib/mock-sessions.ts`),
> which is enough for a quick look at the UI only. For a demo, saved sessions or an
> editable BPMN diagram, set `WIZARD_API_URL` (Postgres through `wizard_api`). See
> [`../WIZARD-DEV.md`](../WIZARD-DEV.md).

## Getting started

To run the whole stack (web app, `wizard_api` and Postgres), follow
[`../WIZARD-DEV.md`](../WIZARD-DEV.md). To run the web app alone, with mock sessions:

1. Install the dependencies:
   ```bash
   npm install
   ```
2. Copy the environment variables:
   ```bash
   cp .env.example .env.local
   ```
3. Choose a sign-in in `.env.local`:
   - **Built-in dev accounts**, the simplest for local work: set
     `NEXT_PUBLIC_DEV_AUTH=true`. The accounts are in `lib/auth.ts`.
   - **Your own Supabase project** (https://supabase.com): set
     `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` (Project Settings →
     API). Also set `WIZARD_ALLOWED_EMAILS`, a comma-separated list: only the listed
     accounts whose address Supabase has confirmed get in, and without the variable
     nobody does. For an account you create yourself, choose "Auto Confirm User" or
     confirm the address. The app has no sign-up of its own: create the accounts in
     Supabase and turn its sign-up off (Authentication → Sign In / Providers → Allow new
     users to sign up).
4. Start the app:
   ```bash
   npm run dev
   ```
   Open http://localhost:3000. A user who is not signed in is sent to `/login`.

## Sign-in

### Keycloak

`WIZARD_AUTH_MODE=proxy` signs users in through Keycloak and oauth2-proxy. The proxy
forwards the user's access token, and the app checks its signature, issuer, client and
group (`lib/proxy-auth.ts`). The `WIZARD_OIDC_*` variables are described in
`.env.example`, and the set-up in
[`../deploy/keycloak/README.md`](../deploy/keycloak/README.md).

### Supabase sign-in (GAIK demo accounts)

`WIZARD_AUTH_MODE=supabase` signs users in through the GAIK demo's Supabase project. The
mode is chosen at run time, so an image built with the dev login works too
(`NEXT_PUBLIC_DEV_AUTH=true` is then ignored). The wizard has no sign-up of its own: the
account is created in the demo, and the sign-in page links to the demo's sign-up
(`WIZARD_SUPABASE_SIGNUP_URL`, by default the demo's `/sign-up`).

Only a confirmed email address gets in, and it must be either in `WIZARD_ALLOWED_EMAILS`
or, with `WIZARD_SUPABASE_ACCESS=access_requests`, have its own row in the demo's
`access_requests` table approved (`status = approved`) for the same address (the row's
`email`). An account that has changed its address needs a new approval. The demo's
`wizard_access` alone does not let anyone in. The row is read with the user's own session,
so the table's row-level security decides what is visible; a missing or unreadable row
lets nobody in. An account waiting for approval is signed out and sent to the sign-in page
with a notice, and an API call without access gets `401`.

`WIZARD_SUPABASE_PENDING_HOURS` also lets in an account that is waiting for approval
(`status = pending`, same address) for a limited time after its sign-up (`created_at`),
for example for an event. Anyone who signs up then gets into the wizard. Before you set it:

- Email confirmation is on; otherwise an address is only a claim.
- Test runs have a key of their own with its own spending cap
  (`WIZARD_POC_RUNNER_SECRET`, `../deploy/openshift/README.md`). The wizard's cost caps
  count the chat only: test runs are limited by the number of concurrent runs and by that
  key.
- `WIZARD_DEPLOYMENT_MAX_COST_USD` suits the event. The per-user cap is per address, so
  only the monthly cap limits someone with several accounts, and when it is reached the
  chat stops for everyone, approved users included.

The time starts at sign-up, so choose enough hours to cover those who signed up before the
event. Remove the variable after the event.

| Variable | Meaning |
| --- | --- |
| `WIZARD_AUTH_MODE` | `supabase` selects this mode |
| `WIZARD_SUPABASE_URL`, `WIZARD_SUPABASE_KEY` | the project's address and public (anon/publishable) key, read at run time; never the secret or service role key |
| `WIZARD_SUPABASE_ACCESS` | `access_requests`: access is read from the demo's table |
| `WIZARD_SUPABASE_PENDING_HOURS` | hours from sign-up during which an account waiting for approval also gets in (above); a whole number, at most `720`, off by default. A rejected account does not get in |
| `WIZARD_SUPABASE_SIGNUP_URL` | the sign-up link; empty hides it |
| `WIZARD_SUPABASE_ACCESS_CACHE_S` | how many seconds an approval is taken as read, default `60`, `0` for off, at most `3600`; a refusal is not remembered, so an approval works at once and a withdrawn one ends within this time |
| `WIZARD_ALLOWED_EMAILS` | further addresses to let in, comma-separated |

Add the wizard's address to the redirect list of the demo's Supabase project, and keep
email confirmation on there.

### Dev login

`NEXT_PUBLIC_DEV_AUTH=true`, a build-time value, turns the dev login on. It is for local
development and test environments, never for production. The accounts come from
`WIZARD_DEV_USERS` (`email:password,email:password`). Without it, a local `next dev` uses
the accounts in `lib/auth.ts`, and a production build has none.

The dev login's cookie is signed and expires after 12 hours (`lib/dev-session.ts`): a
hand-written `gaik_dev_session=dev@gaik.local` is not a session. The signing key is
`DEV_AUTH_SECRET` or, without it, `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` (compose and Rahti
already set it). With neither, a public fallback is used and the log gets a warning,
because the cookie can then be forged.

Attempts are limited (`lib/login-throttle.ts`): after too many failed attempts for the same
account or from the same address in a short time, new attempts are refused for a while with
the same general "wrong email or password" message, even with the right password, and the
answer does not tell whether the account exists. Successful sign-ins are neither counted
nor delayed. The audit event `auth.login` (`denied`) then has `reason: "throttled"`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `WIZARD_DEV_LOGIN_MAX_FAILURES` | `5` | failures within the window before attempts are refused |
| `WIZARD_DEV_LOGIN_WINDOW_S` | `600` | the counting window in seconds |
| `WIZARD_DEV_LOGIN_LOCKOUT_S` | `600` | how long attempts are refused, in seconds |
| `WIZARD_TRUSTED_PROXY_HOPS` | not set | how many proxies in front add to the `X-Forwarded-For` header (on Rahti the router: `1`) |

The client's address is read from `X-Forwarded-For` only when `WIZARD_TRUSTED_PROXY_HOPS`
is set: it is then the entry the last trusted proxy added, not one the client wrote.
Without the setting the header is ignored and only the per-account limit applies.

The counters are in memory, as the web app runs as one replica. They reset on a restart
and are not shared between processes; more replicas would need shared storage (for example
Redis or Postgres).

## Usage tiers, settings and approvers

With `wizard_api`, every user has a usage tier (Advanced, Normal or Lite). It decides what
the start view offers and which caps apply. On the **Settings** page (account menu) a user
sees their own tier and usage, and an admin manages the users, the organisation's settings
and the usage limits. `wizard_api` enforces the limits, not the page: see "Usage tiers and
settings" in [its README](../wizard_api/README.md).

The admin's **Documentation** tab shows the descriptions of the architecture, security and
AIOps monitoring (`content/admin-docs/<name>.<language>.md`). They hold for any
installation: they name no platform, address or project status, which
`lib/admin-docs.test.ts` checks. Always change both languages.

The sign-in says who is an admin (`lib/admin.ts`): with Keycloak the group `wizard-admin`,
with the dev login and Supabase `WIZARD_ADMIN_EMAILS`. In a local `next dev` run the
signed-in user is an admin if the variable is not set.

If a gate needs a second approver, the author sends it for approval, and the approver
reads the session on the page `/approvals/[id]`. Without `wizard_api` (mock data) these
do not exist.

## Maintenance break

`WIZARD_MAINTENANCE=on` closes the service for a break: every page shows the maintenance
page (Finnish first, English below) and every API call gets `503` with a `Retry-After`
header. `planned` refuses nothing and shows a banner about the coming break. The sign-in
pages and `/privacy` stay open, and the addresses in `WIZARD_MAINTENANCE_ALLOW` get in to
check the service. The condition is checked in `proxy.ts` and in the upload routes that
the proxy does not see (`lib/maintenance.ts`). The variables and the steps on Rahti:
"Maintenance break" in [`../deploy/openshift/README.md`](../deploy/openshift/README.md).

## Structure

The main parts:

```
app/
  layout.tsx          root layout (sets <html lang> from the language)
  (app)/              the signed-in user's pages in a shared shell
    layout.tsx        the shell: sidebar (sessions, account) and the page beside it
    page.tsx          start view: one field, from which a session starts
    sessions/[id]/
      page.tsx        session view (top bar with the gates, workspace, chat)
      actions.ts      server actions of the session, such as approving a gate
    approvals/[id]/   a gate waiting for a second approver
    settings/         usage tier, usage, and the admin's settings
  actions.ts          server actions: start, rename and remove a session
  locale-actions.ts   server action: change the language
  api/sessions/
    route.ts          POST: a new session without a first message (tests, scripts)
    [id]/chat/
      route.ts        streams the chat reply (from the agent, or the mock)
      stop/route.ts   POST: stops a reply in progress
    [id]/...          attachments, blueprint, BPMN, PoC, runs, export and others
  login/              sign-in page and its server actions
  help/, privacy/     help page and privacy notice
components/
  sidebar.tsx         sidebar: sessions, new session, account menu
  start-view.tsx      start view: the first message creates the session
  session-bar.tsx     the session's top bar: name and gates (gate-timeline.tsx)
  chat-panel.tsx      chat (reads the event stream and updates as it arrives)
  workspace-panel.tsx workspace: Blueprint, Workflow and PoC tabs
lib/
  sessions.ts         session store: wizard_api, or the mock store without it
  mock-sessions.ts    session model and the in-memory mock store
  current-user.ts     who is signed in, whichever sign-in is used
  i18n.ts             dictionaries (fi/en), getLocale and getI18n
  proxy-auth.ts, supabase-auth.ts, auth.ts
                      the three sign-ins: Keycloak, Supabase, dev accounts
  supabase/           Supabase clients and the session refresh
proxy.ts              Next.js proxy: sign-in, maintenance and request checks
```

## Tests and quality

```bash
npm run test          # unit tests (vitest)
npm run test:e2e      # UI against the mock store (Playwright)
npm run test:all      # both
npm run test:stack    # real wizard_api + Postgres (Docker, the *-stack specs)
npm run acceptance    # generates docs/sprint3-acceptance.md
npm run lint          # ESLint CLI, settings in eslint.config.mjs
```

`npm run test:e2e` does not cover the `*-stack` and `local-agent` specs: they skip
themselves without `PLAYWRIGHT_STACK_E2E` or `PLAYWRIGHT_AGENT_E2E`. The matrix in
[`docs/sprint3-acceptance.md`](docs/sprint3-acceptance.md) shows which acceptance criteria
a pull request's run therefore leaves out. The stack run is nightly on weekdays, in the
workflow `wizard-v2-acceptance.yml`.

The whole stack and CI: [`../WIZARD-DEV.md`](../WIZARD-DEV.md). Security:
[`../../SECURITY.md`](../../SECURITY.md).

## Logging

API routes log structured JSON (`pino`, `lib/logger.ts`) through the `withLogging` wrapper
(`lib/with-logging.ts`): a `traceId`, the event, the HTTP status and the duration of each
request. Sign-ins and changes to sessions, blueprints and BPMN diagrams are also logged as
audit events (`lib/audit.ts`). The `traceId` travels in the `x-trace-id` header from the
proxy (`proxy.ts`) on, also to `wizard_api`.

A user appears in the logs and audit events as a pseudonym (`u_` + 16 hex characters,
`lib/actor-id.ts`), not as an email address: the same person always gets the same
identifier, but the address is not in the log. It is computed with the key
`WIZARD_PSEUDONYM_KEY` or, without it, `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY`; without
either it is a plain hash, and the log gets one warning. In `wizard_api`, sessions belong
to an owner identifier computed with the same key (`o_` + 32 hex characters,
`lib/owner-id.ts`), not to an address. It is made of the account's own id in Keycloak
(`sub`) or Supabase; the development login has only the address. **Do not change the key in an environment that is in
use:** a new key gives everyone a new identifier, and their old sessions no longer show.

Passwords, tokens, cookies and full blueprint or chat contents are never logged.

To read the logs in development:

```bash
npm run dev | npx pino-pretty
```

The level is `debug` in development and `info` in production; `LOG_LEVEL` overrides it
(`warn` and `error` show less). Without `pino-pretty` each event is one line of JSON, easy
to search by `traceId`.
