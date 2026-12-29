# Architecture

The Solution Wizard takes a user from a description of a need to a tested proof of concept (PoC). This page describes its parts and how they work together. The diagram also shows what is on in this installation.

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
