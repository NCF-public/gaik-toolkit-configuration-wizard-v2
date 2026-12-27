# Architecture

The Solution Wizard takes a user from a description of a need to a tested proof of concept (PoC). This page describes its parts and how they work together. It applies to every installation, whatever platform it runs on.

## The parts

```mermaid
flowchart TB
  user["User's browser"] --> web["Web app"]
  user --> signin["Sign-in service"]
  web --> api["Wizard API"]
  api --> db[("Database")]
  api --> files[("Session files")]
  api --> agent["Wizard agent"]
  agent --> model["Language model"]
  api --> sandbox["Sandbox"]
  sandbox --> model
  api -.-> aiops["AIOps monitoring"]
  sandbox -.-> aiops
```

| Part | What it does |
|---|---|
| Web app | The user interface and the sign-in. The browser talks to the web app and, when signing in, to the sign-in service. It never calls the API: the web app does that from the server. |
| Wizard API | Sessions, gates, usage limits, settings and files. It decides who may do what; the web app only shows it. |
| Wizard agent | Holds the conversation, chooses GAIK components and writes the blueprint and the PoC package. It works with a limited set of tools. |
| Sandbox | Runs the generated PoC apart from the rest, each run in an environment of its own. |
| Database | Sessions, conversations, blueprint versions, users and settings. |
| Session files | Each session's inputs, package and run results. |
| Malware scanner | Checks uploaded files before they are stored. Optional. |
| Content check | An outside service that checks uploaded images and documents for harmful content before they are stored. Optional. |
| AIOps monitoring | Logs, metrics and traces. Optional: the wizard works without it. |

## How a session goes

1. The user describes the need and the agent asks what is missing.
2. **Gate 1:** the user approves the requirements.
3. **Gate 2:** the user approves the solution and its components.
4. The agent builds the PoC package and it is run in the sandbox.
5. **Gate 3:** the user approves the PoC.
6. **Gate 4:** the user approves the handover, which is the documentation and the deployment package, and the session is finished.

The user or the agent can open an approved gate again. Once Gate 3 is approved, a change to the solution or the package opens its gate again by itself. The admin decides whether a gate needs a second person's approval.

## Language models

- The admin chooses the provider and the models in the organisation settings, unless the installation has locked them.
- The choice applies to the agent. PoC runs use the provider set for the installation.
- The usage tier decides which models a user may choose.

## What an installation needs

- a container platform that can run the web app, the API and separate sandbox runs
- a PostgreSQL database and persistent storage for the session files
- a sign-in service for the users
- access to a language model provider
