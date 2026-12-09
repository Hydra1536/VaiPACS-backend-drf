# Getting started with an AI agent

For engineers starting a new product from this template with an AI coding agent (Claude Code or similar).
Use the three prompts below in order. You don't need to explain the workflow to the agent: [AGENTS.md](../AGENTS.md) already makes it plan first, wait for your "proceed", verify its work and report.

## 1. Set up the project (once, at the start)

```text
This repo is our team's Django + DRF backend template. I'm starting a new product from it.

First read AGENTS.md, readme.md, docs/agents/codebase_map.md and docs/roadmap.md, then
tell me in a short summary what the template already provides.

Then follow readme.md "Start a new project from this template", except anything that
touches .env (I'll do that myself). Product details:
- Project name: <Name>
- One-line description: <what the product does>
- DOCKER_PROJECT_SLUG: <slug>
- External services we'll use: <e.g. Postgres, Redis, SMTP/SES, S3; not Twilio>

Send me a plan first, as AGENTS.md requires. Don't change any code before I say "proceed".
```

Then create `.env` from `.env.example` yourself, with new secret keys (readme.md, step 5).

## 2. Turn the product into a roadmap (once, after setup)

```text
Here is what we're building:

<Describe the product: who uses it, the main features, the admin features, any
integrations. Paste a spec, user stories or a prototype's database schema if you have one.>

Using what the template already provides (auth, roles and permissions, audit log, blog,
support, the API contract), do this:
1. Ask me any questions where the requirements are ambiguous. Don't guess.
2. Map each feature to "already provided", "extend an existing app" or "new app".
3. Propose phases for docs/roadmap.md: high-level, each one a PR reviewable in about
   30 minutes, in dependency order, with the models, endpoints and permissions each adds.
4. Flag anything that would change auth, permissions or the API contract, or needs a
   new dependency.

Only a plan for now. Once I approve it, write it into docs/roadmap.md.
```

## 3. Build each phase (repeat for every phase)

```text
Continue with the next phase in docs/roadmap.md. Send its detailed implementation plan first.
```

1. Read the plan, answer its questions, and reply `proceed`. If you skip the questions, the agent uses its recommended options and says so.
2. The agent implements the phase, runs the checks and replies with a Done report.
3. Review the diff, then commit with the command it suggests. The agent never commits on its own.
4. Send the same prompt for the next phase. When every phase is done, the agent asks whether to refresh the roadmap.

## Other useful prompts

| Situation | Prompt |
|---|---|
| New session in the middle of a project | `Resume work: read docs/roadmap.md, git status and the current branch, then tell me where we are.` |
| Starting from a prototype | Add to prompt 2: `Treat the prototype as requirements, not code to copy; rebuild it with the template's conventions.` |
| A one-off change (no phase) | Describe the change. The agent sends a plan, and you reply `proceed`. Small tasks don't go into the roadmap. |
| A question about the code | Just ask. Questions are answered directly, without a plan. |
| Building the frontend | In the frontend repo, point its agent at this repo's [frontend-bootstrap.md](frontend-bootstrap.md) (it includes a starter AGENTS.md for that repo). |

## Before you trust a phase
CI is currently off, so run the checks yourself before committing:
```bash
poetry run ruff check . && poetry run ruff format --check . && poetry run mypy . && poetry run pytest -q
```
