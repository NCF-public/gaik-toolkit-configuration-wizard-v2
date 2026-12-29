# Run Solution Wizard V2 on your own computer

This guide starts the wizard (web app, API with its agent, database) in Docker containers. The steps
are the same on Windows, macOS and Linux. You do not install Python, Node.js or anything in WSL
yourself.

It is for trying the wizard and for development. It has built-in accounts and no sign-in service, and
it answers only on your own computer. For real users, or for a model of your own, follow
[INSTALL.md](INSTALL.md), which also [compares the levels](INSTALL.md#choose-the-level). To change the
code and run the tests, see [WIZARD-DEV.md](../WIZARD-DEV.md).

## What you need

- Docker with Docker Compose and Buildx (`docker buildx version`), and Git. How to install Docker on each system is in the
  [monitoring stack's guide](../../gaik-aiops/LOCAL-INSTALL.md#what-you-need).
- Memory: at least 4 GB for Docker. At rest the wizard uses about 0.2 GB, and each session
  with a running agent adds about 0.2 GB. The first build takes over 3 GB, so with 4 GB do not run
  the monitoring stack during it. Disk: about 15 GB free, or 20 GB with the monitoring stack.
- For the chat: a Microsoft Foundry resource with a Claude model, its name and its key. Without them
  the wizard starts and you can look around, but the agent cannot answer.
- For use cases that extract data from documents or audio: an Azure OpenAI resource with a deployed
  model, its address and its key. The wizard makes the schema of the data with it. Without them it
  cannot finish the package of such a use case.
- Ports 3000, 5432 and 8100 free. You can move 3000 and 5432
  ([how](#when-something-is-wrong)), but not 8100.

**What works only on Kubernetes:** test runs of a PoC. Locally the wizard still builds the package,
and you can download it and run it yourself.

## 1. Get the code

```bash
git clone https://github.com/NCF-public/gaik-toolkit-configuration-wizard-v2.git
cd gaik-toolkit-configuration-wizard-v2/implementation_layer/wizard_api
```

On Windows, if Git says `Filename too long`, run `git config --global core.longpaths true` and clone
again.

Run every command below in the `wizard_api` folder.

## 2. Give the wizard its model

Make a file named `.env` in the `wizard_api` folder, with your own values:

```text
CLAUDE_CODE_USE_FOUNDRY=1
ANTHROPIC_FOUNDRY_RESOURCE=<the resource's name, not its address>
ANTHROPIC_FOUNDRY_API_KEY=<the key>
ANTHROPIC_MODEL=<the name of the model's deployment>
AZURE_API_KEY=<the key>
AZURE_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_API_VERSION=<version>
AZURE_DEPLOYMENT=<the name of the model's deployment>
```

The first four are for the chat. The `AZURE_` lines are for use cases that extract data from
documents or audio; leave them out if you have no Azure OpenAI resource.

Git ignores the file. Keep it out of messages and screenshots: whoever has a key can use the model
at your cost.

## 3. Start the wizard

```bash
docker compose up -d --build
```

The first start builds the images and can take 15 minutes or more. The wizard is ready when
http://localhost:8100/health answers `"status":"ok"`.

## 4. Sign in

Open http://localhost:3000 and sign in with a built-in account:

| Email | Password |
|---|---|
| `dev@gaik.local` | `gaik` |
| `dev2@gaik.local` | `gaik2` |

Start a session and write what you want to build. The first answer takes about half a minute,
because the agent starts first.

## Stop, update, remove

| To | Run |
|---|---|
| Stop. The sessions stay | `docker compose down` |
| Start again | `docker compose up -d` |
| Update to the newest code | `git pull`, then `docker compose up -d --build` |
| Remove the sessions and their files as well. This cannot be undone | `docker compose down -v` |

## Together with the monitoring stack

Both use port 3000. Move the wizard to another port by adding a line to the `.env` file:

```text
WIZARD_UI_HOST_PORT=3001
```

If 3001 is taken too, use any free port.

Run `docker compose up -d` again and open the wizard at that port, here http://localhost:3001. Then start the stack by
[its own guide](../../gaik-aiops/LOCAL-INSTALL.md). Give Docker at least 8 GB of memory for both.

They run side by side. The local wizard does not send its records to the stack.

## When something is wrong

| What you see | What to do |
|---|---|
| `port is already allocated` for 3000 | Set `WIZARD_UI_HOST_PORT` as above |
| The same for 5432 | Another Postgres is running. Add `POSTGRES_HOST_PORT=5433` to `.env` |
| The same for 8100 | Stop the program that uses it. The wizard's API has no other port |
| The agent says `AZURE_API_KEY not found in environment` | Add the `AZURE_` lines of step 2 to `.env`, run `docker compose up -d` and ask the agent to try again |
| The chat does not answer | Read `docker compose logs wizard-api`. `Not logged in` means the values of step 2 are missing. `There's an issue with the selected model` means the resource has no deployment of the name in `ANTHROPIC_MODEL` |
| You changed `.env` and nothing happened | Run `docker compose up -d` again |
