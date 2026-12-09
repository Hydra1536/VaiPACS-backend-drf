# AGENTS.md

Django 5.2 + DRF REST API backend (Python 3.12). This repo is also our team boilerplate:
§1–§5 are shared rules (keep them the same across projects); §6 is filled in per project.

## 1. Workflow (mandatory for every engineer and agent)
Work as a senior engineer with 20+ years of experience:
- Push back on risky or over-engineered requests and offer a better option with its trade-offs. The engineer decides.
- Make the smallest change that fully solves the problem. No drive-by refactors or unrequested features.
- Never claim success without evidence.

Questions and explanations: answer directly, no plan needed. The steps below apply to any **change**.
**Resuming work:** read `docs/roadmap.md`, `git status` and the current branch before anything else.

1. **Investigate** read-only. Ask when requirements are ambiguous; don't guess.
2. **Propose a plan** in the chat: Goal · Approach (and why) · Files (A/M/D) · API contract changes · Migrations · Risks/rollback · Tests · Out of scope · Questions.
   - *Trivial change* (a typo, comment, or one-line change to one file that doesn't change behaviour): use one line instead, "Will change X in <file> because Z. Proceed?"
   - **Every phase, sub-step or feature gets its own detailed implementation plan before any code**, even when its parent phase or roadmap entry is already approved. Detailed means: per file, what changes and how (functions, before → after per endpoint), the tests, and the checks.
3. **Wait** for an explicit "proceed". No edits, migrations, installs or git operations before it.
   - "continue" / "next" means: present the next step's detailed plan. It is not approval to implement.
   - Approval covers that plan only.
   - If the plan has to change, stop and propose again.
   - Work spanning sessions or phases: write the approved plan into `docs/roadmap.md` before implementing. Single-session tasks don't need a roadmap entry.
4. **Implement exactly the plan.** Split large work into phases, each approved separately.
5. **Verify** (§3). For roadmap work, update the phase status and add a dated progress-log entry. Then reply with only:
   ```
   Done: <one line>
   Files: M|A|D <path>: <why>          (one line each)
   Migrations: none | <file>
   Checks: ruff · mypy · pytest <scope>: <result>
   Noticed, not changed: <optional, one line each>
   ```
   If that leaves no current or upcoming phases in the roadmap, end the report by asking whether to refresh it (see its Rules).

## 2. Read before you touch
| Task touches | Read first |
|---|---|
| ongoing phased work, resuming a session | docs/roadmap.md |
| finding shared helpers, starting a new project | docs/agents/codebase_map.md, readme.md ("Start a new project") |
| views, serializers, urls, API docs | docs/agents/api.md |
| models, migrations, enums, settings | docs/agents/data.md |
| auth, permissions, tokens/OTP, public endpoints | docs/agents/security.md |
| tests | docs/agents/testing.md |
| creating an app | docs/agents/new_app.md |
| refactoring existing code | docs/agents/known_debt.md |

## 3. Commands
```bash
poetry install
poetry run python manage.py runserver
# dev server with reload (Windows cmd). Repeat --reload-ignore-dirs once per folder (one value each; a space list fails).
# The ignores stop restarts mid-upload; --reload-ignore-worker-failure keeps the reloader alive after a code error (updated 2026-12-03); --respawn-failed-workers brings a crashed worker back and --workers-kill-timeout 5 stops a reload waiting forever on a slow request, so the BFF does not get resets for long (updated 2026-12-05)
poetry run granian --interface wsgi app_core.wsgi:application --host 127.0.0.1 --port 8000 --reload --reload-ignore-dirs media --reload-ignore-dirs .cache --reload-ignore-dirs .ruff_cache --reload-ignore-dirs openapi --reload-ignore-dirs docs --reload-ignore-patterns "db\.sqlite3" --reload-ignore-worker-failure --respawn-failed-workers --workers-kill-timeout 5
# dev processes, one cmd window each (full list: readme.md "Local development" step 4) (updated 2026-12-03):
#   Memurai (Redis) service running, the granian line above, Celery worker (--pool=solo), Celery beat, Mailpit, frontend npm run dev
poetry run pytest [<app>] -q        # uses app_core.settings_test; needs Postgres + filled .env
poetry run ruff check . && poetry run ruff format --check .
poetry run mypy .
poetry run python manage.py makemigrations <app> --name <short_desc>
poetry run python manage.py spectacular --file openapi/schema.yaml   # after any API change; commit it
```
If a check isn't configured yet, say so in the report. Never skip it silently.

## 4. Core conventions
- **Naming (house rule; do NOT convert to PEP 8):**
  - Functions, methods and Celery tasks: `camelCase`.
  - Variables, arguments, fixtures, modules: `snake_case`.
  - Classes: `PascalCase`. Constants: `UPPER_SNAKE`.
  - *Why:* callables stand out from variables, as in `user_data = getUserDataForLogin(user)`.
  - *Exception:* names Django, DRF or pytest call by name stay snake_case: `get/post/...`, `get_queryset`, `has_permission`, `to_representation`, `validate_<field>`, `get_<field>`, `test_*`.
- **Views:** every endpoint is an explicit `APIView` subclass. No generics, viewsets or routers. Business logic stays in the view. Logic shared by two or more views goes in `<app>/utils.py`.
- **Responses:**
  - Success: `{msg, data}`.
  - Lists: DRF pagination.
  - Validation failure: 422 `{msg, errors}`.
  - Other errors: `{msg, code}`.
- **The OpenAPI schema is the frontend's contract.** Docs must match behaviour. Breaking changes go only in a new API version.
- **Config:** read env-driven settings through `django.conf.settings`, and add new variables to `.env.example`.
- **Logging:** use `logging.getLogger(__name__)`. No `print()`. Never log secrets, tokens or OTPs.
- **Side effects** (email, SMS, outside HTTP calls) go in Celery tasks in `services/`, with JSON-serialisable arguments (ids, not model instances).

## 5. Boundaries
**Ask first:**
- Adding or upgrading a dependency.
- A migration that changes or drops existing data.
- An API contract change.
- Changes to auth, permissions or settings.
- Changes to Docker, CI or deploy.
- Deleting files.

**Never:**
- Commit, push, branch or open a PR unless asked.
- Read, print or edit `.env` or any secret.
- Edit an applied migration.
- Run `seed_db` (it runs `flush`) or any destructive command against a non-test database.
- Skip or loosen a test to make it pass.
- Force-push.

## 6. Project specifics (edit per project)
- **Project:** VaiPacs: a radiology PACS web app (DICOM study storage, web viewer, worklists, radiology reports).
- **Workspace rules:** `../CLAUDE.md` (mandatory task workflow, model routing) also applies. Here, agents deliver all the steps of a prompt in one reply, without waiting for "proceed" (this overrides §1 step 3). The §5 "Ask first" items still stop work. `.env` exception to §5 "Never": an agent may read or edit `.env` when the task needs it. It first names the file, the keys and the reason, and gets the owner's yes. It never prints secret values. In this project agents never run pytest: the §1 report's `Checks` line lists ruff/mypy results, followed by the exact failure-only pytest command for the owner (`poetry run pytest <files> -q --tb=short --no-header -rfE -p no:warnings > "..\docs\logs\backend logs\pytest-fail.log" 2>&1`). All logs go to `../docs/logs/backend logs/` unless the owner names another place.
- **Phases:** product phases and their scope live in the workspace `../docs/phases/phase N/`. `docs/roadmap.md` here tracks only the backend execution of a phase (status, branch, progress log), by phase number, and never copies its scope.
- **Local dev:** native PostgreSQL 17, Redis (Memurai on Windows) and Mailpit, with no Docker. The Docker files are for production only.
- **PHI / HIPAA:** the project must stay HIPAA compliant. Follow `../.claude/skills/hipaa-compliance/SKILL.md` for every change touching patient data. Use synthetic data only in code, tests, fixtures and logs. Never log patient identifiers. Audit PHI reads as well as writes. Unhandled errors are logged as exception class and frames only, never the message (message too when APP_DEBUG=True) (updated 2026-12-05). With `APP_DEBUG` off, startup requires `DEID_UID_SALT` and `SECURE_HSTS_SECONDS` > 0 (updated 2026-12-05).
- **Apps:**
  - `app_auth`: users, JWT, MFA login step (OTP), password reset and set-password (updated 2026-12-03: Google login, register, OTP-only login and verification removed).
  - `app_admin`: user admin, roles and permissions (updated 2026-12-03: dashboard summary removed).
  - `app_audit`: always-on audit log (`recordAudit`), admin read API and 365-day purge.
  - `app_ris`: patients, orders (accession `ACC-YYYYMMDD-NNNN` and a separate global RIS number `RIS-000123`, both from `takeNextCounterValue()` in `utils.py`; `createOrder(accession_number=...)` only for the two reserved test-bundle orders, updated 2026-12-06; `procedure` from the seeded `ProcedureEnum`, no admin UI), worklist (admin `/ris/v1/admin/...`; server counts, `assigned=me`, `PATCH orders/{id}` for priority and reading physician, updated 2026-12-03); `GET readers` (active radiologists, `{id, name}` only, gated by `assign_order`, for the assign menu; updated 2026-12-04); `seed_demo` command (`APP_DEBUG=True` or `ALLOW_DEMO_SEED=true`) (updated 2026-12-01, 2026-12-05).
  - `app_imaging`: studies (the fixed series of the order's procedure, from `PROCEDURE_SERIES` in `enums.py`; 6 for the stroke protocol; plus the optional `PROCEDURE_EXTRA_SERIES`, 10–15 series per case in total) (updated 2026-12-04), series, instances; `processInstance` (`services/imaging_services.py`); images come in only by import by AccessionNumber (no study upload endpoint; a new series whose SeriesDescription is a free expected label is tagged by `getOrCreateSeries`) and the Mismatch worklist (`UnmatchedStudy`, `/imaging/v1/admin/import` and `/unmatched`; updated 2026-12-04); viewer image and thumbnail endpoints; vector annotations (author-only edit, optimistic `version`) (admin `/imaging/v1/admin/...`); import is idempotent by SOPInstanceUID (`duplicate`, nothing stored); uncompressed multi-frame files are accepted (`number_of_frames`, Annotation `frame`); storage keys are UUID-only (updated 2026-12-04); `make_test_bundles` (`APP_DEBUG=True` or `ALLOW_DEMO_SEED=true`, writes the five synthetic import bundles to `docs/samples/test-bundles/` and mirrors them to `frontend/test-bundles/` (`--frontend-out`, `--no-frontend`); shared synthetic helpers in `app_imaging/synthetic/phantom.py`) (updated 2026-12-04); always for the two reserved orders from `ensureTestBundleOrders()` (in the command module; MRN `9000001`/`ACC-BUNDLE-0001`, `9000002`/`ACC-BUNDLE-0002`, created once, never changed; `seed_all` calls it too), byte-identical files on every run (fixed UIDs, dates, ZIP times); no `--mrn` and no reset script (updated 2026-12-06); the 5-minute beat job `requeueStuckInstances` (`app_imaging/tasks.py`) queues `processInstance` again for an image left in `processing` over 5 minutes, e.g. after a worker restart lost its task (updated 2026-12-04); `make_synthetic_dicom`, `make_sample_study` (import-ready sample for a seeded order, `--unmatched`; updated 2026-12-03), `seed_demo_studies` (full protocol, `--slices` default 8), `seed_demo_reading` (annotations, reports, export selections on the ready studies) and `reset_demo_data --yes` (deletes clinical rows and media, keeps users, roles and the audit log; `APP_DEBUG=True` only) commands (`APP_DEBUG=True` or `ALLOW_DEMO_SEED=true`, updated 2026-12-04, 2026-12-05); `seed_all` runs the demo seed in one go (same guard), then creates the two reserved test-bundle orders (updated 2026-12-06). Env keys (updated 2026-12-05): `ALLOW_DEMO_SEED`, `DEMO_SEED_PASSWORD`, `DEMO_MODEL_CACHE_DIR` (optional override of the brain model folder; the model is bundled in `app_imaging/synthetic/data/`, updated 2026-12-05), see [backend/readme.md](readme.md) "Setup guide" C; instance geometry (updated 2026-12-05): `image_position_patient`, `image_orientation_patient` and `frame_of_reference_uid` are nullable, read at import by `readInstanceGeometry` (`services/imaging_services.py`) and sent in the viewer manifest (`fields=viewer`); `backfill_instance_geometry [--dry-run]` (not DEBUG-gated, idempotent) fills older ready images once.
  - `app_report`: report templates (one seeded per procedure: "MRI Brain: stroke protocol" plus "<procedure label> report" for the others; updated 2026-12-01), report draft/sign/addenda (admin `/reports/v1/admin/...`); signing locks the study and moves the order to *Reported*; the sign and addendum writes are `signReport` / `addReportAddendum` in `utils.py` (updated 2026-12-01).
  - `app_exchange`: export selection by series id (current + comparison series: whole series or single images, no cap; any series may be sent, a send needs >= 1 image (`nothing_selected`); the tagged expected series are picked by default before the first save; updated 2026-12-04), clinical information (admin `/exchange/v1/admin/...`); `ageBand()` is the only way age leaves the PHI zone, and no part of the date of birth ever does (updated 2026-12-03).
    De-identified HL7 dispatch (phase 6, updated 2026-12-03): `deid.py` (pseudonyms, export accession, `scrubText`, `deidentifyStudy` with preview `blockers`, `deidentifyDicom` + `findDobLeaks`), `hl7.py` (`buildOru` with one RP OBX carrying the share link, `parseAck`), dispatch preview / send (`Idempotency-Key` required) / retry under `/exchange/v1/admin/...`. Send again (updated 2026-12-05): send body `resend: true` makes a new dispatch, message (new control id) and share link from the current selection and annotations; without it an acked version returns `already_dispatched`; a pending or sent message always returns `dispatch_in_progress` (`getActiveDispatch` in `utils.py`). Preview returns `annotation_count` (0 when annotations are off). One public token-only share link per dispatch: `/exchange/v1/shared/<token>` (JSON manifest, export UIDs) and `/exchange/v1/shared/<token>/instances/<n>` (DICOM read from storage and de-identified on the fly; stored files never change) (throttle `shared_images`, every fetch audited, token masked in logs), the outbox task `sendHl7Message` (`services/hl7_services.py`; needs a running Celery worker, no eager fallback), the daily `purgeShareTokens` and the 5-minute `requeueStuckDispatches` beat jobs.
  - `app_receiver`: the demo external system (ADR-5; imports no core clinical app, `isolation_tests.py`): public HL7 inbox `POST /receiver/v1/hl7-inbox` (`X-Receiver-Key`, ACK text, MSH-10 dedupe), its own ER7 parser (`hl7.py`), stores only the share link (no image copies), and the de-identified read API (admin `/receiver/v1/admin/...`: messages, `messages/<id>/manifest` and `messages/<id>/instances/<n>` read through the link server-side with the SSRF-safe `fetchShared` in `utils.py`; raw HL7 with share tokens masked) (updated 2026-12-03).
  - `app_conf`: shared config.
  - `services/`: Celery tasks.
- **External services:** PostgreSQL, Redis, Celery, SMTP/SES, S3 (updated 2026-12-03: Twilio and Google OAuth removed; updated 2026-12-05: Stripe and mysqlclient removed too; run `poetry lock` once, owner step).
- **Frontend:** a separate service and git repo, checked out at `../frontend` in the workspace (Next.js + Tailwind + shadcn/ui, rules in `../frontend/AGENTS.md`). There's no code dependency between them, only the HTTP API. It consumes the OpenAPI schema (drf-spectacular, OpenAPI 3: `/api/schema/` in DEBUG; client codegen in `docs/frontend-integration.md`; screens, auth flows and the frontend repo's starter rules in `docs/frontend-bootstrap.md`).
