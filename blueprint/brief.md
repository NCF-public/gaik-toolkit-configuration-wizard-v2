# GAIK toolkit and Solution Wizard v2

Written from the code as it is today. Guesses are marked as guesses.

## What the product is

Two things live in this repository:

1. **The Solution Wizard v2**, the main product of this fork. A person describes in a
   chat what they want AI to do in their work (for example "read our invoices and fill a
   table"). The wizard asks questions, picks ready-made GAIK parts, draws the workflow,
   and builds a small working trial (a "PoC") that can be run and downloaded.
2. **The GAIK toolkit** it builds on: a Python library of ready-made AI parts (read
   documents, pull out fields, transcribe audio, search own documents, write reports),
   a demo website that shows them, and a documentation site. Most of this comes from
   the upstream GAIK project and is brought in from there.

The problem it solves: small and medium companies lack the skills to build AI
solutions from nothing. The wizard and the ready parts get them to a working trial
without writing code.

## Who uses it

- A business person in a company, who describes the use case and approves each step.
- A developer, who uses the Python library or the generated trial package.
- A maintainer, who grants access, deploys and watches how the service runs.
- Who pays: not visible in the code. Guess: project funded (GAIK project), no billing.

## What it does today

Solution Wizard v2:
- Sign-in (accounts from the GAIK demo, an allow-list or an approved access request;
  a Keycloak sign-in service is also set up; test accounts on a developer's machine).
- Sessions: start, continue later, rename, search, download as ZIP, delete.
- Chat with an AI agent (Claude, through Azure Foundry), answers shown as they are written.
- Four approval steps (gates) that the user approves, over 13 phases.
- Workspace: workflow diagram (BPMN) that can be edited, blueprint editor, plain-language
  plan, and a PoC tab to run the trial and edit its files.
- Uploaded files are checked (type, size, virus scan) before the agent sees them.
- The trial runs in a closed box (sandbox) with limits and no open network.
- Limits on use per user, cleanup of old sessions, AI notices, privacy page.
- Finnish and English.

GAIK toolkit:
- The `gaik` Python library, published on PyPI, with an MCP server (a way for AI
  assistants to call it).
- The first Solution Wizard (a skill for coding assistants) with its part catalogue;
  the v2 agent uses it.
- A demo website and its API, a small toolkit API, the documentation site, ready prompts
  and agent skills.
- A monitoring stack (gaik-aiops): dashboards, alerts, run records.

## Delivery today

- Code on GitHub. Work lands on `develop`; `release/wizard-v2` is the main branch.
- Automatic checks on every change: tests, code style, security scans.
- The wizard runs on CSC Rahti (a Finnish cloud) as a staging site, deployed by hand
  from GitHub. There is no `preview` branch yet.

## Outside services

Azure Foundry (Claude), Supabase (accounts), CSC Rahti (hosting), CSC Allas (file
storage, demo), Upstash Redis (trial counter, demo), PyPI, GitHub Pages, and the AI
providers the library supports (OpenAI, Azure OpenAI, Google, Anthropic, CSC Aitta).

## What should change

Size: medium (many users, a small team).

Roles and groups, the same in the wizard, the demo and monitoring:
- Four roles: viewer (looks only), maker (makes and edits sessions, runs trials),
  approver (approves the steps) and admin (gives roles and groups, settings, logs).
- Sessions belong to a group, for example the sales team. The admin decides in which
  groups a person may make sessions. Everyone in a group sees that group's sessions;
  other groups do not.
- An approver is optional: a session can name one, and then only that person approves
  its steps. Without one the maker approves, as today.
- A new person without a role keeps the demo's daily trial allowance and does not get
  into the wizard.
- The role names come from the rule list that monitoring already has
  (`gaik-aiops/wp4/authz`, where the maker is called `expert`).

- Group members only look at each other's sessions. Only the session's maker edits it.
- The maker picks the approver when starting the session.

Still open: where the admin gives roles and where the user accounts live.

Backups of the wizard's database and disk (asked 2026-12-13):

- Today: the wizard's database gets a locked copy every night, kept 14 days. It is
  turned on separately for each site, and the copy sits in the same Rahti project as
  the database. The sign-in service's database has the same kind of nightly copy.
- Missing: the session files on disk (uploads, generated packages, the agent's
  records) have no copy at all, and no copy is kept outside the Rahti project.
- To build: a nightly locked copy of the session files, and a way to bring them back.

Still open: where the copies are kept (CSC Allas outside the project, or the same
project as today), and how much data may be lost at worst.

## Assumptions

- The main product to work on is the Solution Wizard v2, not the library (guess from the
  repository name and the default branch).
- The library (`implementation_layer/src/gaik/`) changes only with the owner's permission,
  as the project rules say.
- A person can be in more than one group and picks the group when starting a session.
- No `factory.json` yet: the factory was not allowed to add it. The commands found in the
  code are `npm ci`, `npm test` (in `implementation_layer/solution_wizard_v2`) and
  `./scripts/dev-stack.sh` (in `implementation_layer/wizard_api`, site at
  http://localhost:3000). The API tests need a database and run in the automatic checks.
- `GITFLOW.md` still names `main` and `dev`; the automatic checks use `develop` and
  `release/wizard-v2`, so those are taken as the real ones.
