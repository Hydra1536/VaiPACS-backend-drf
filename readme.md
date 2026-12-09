# VaiPacs backend (Django REST, from the team template)

A production-ready **Django 5.2 LTS + Django REST Framework** backend (Python 3.12) that a team uses as the starting point for new projects. It already includes authentication, an admin area with role-based permissions, an audit log and a typed API contract for frontends. Start building features on day one. (updated 2026-12-05: blog and contact/support forms removed)

- **Starting a product with an AI agent:** copy the prompts in [docs/getting-started.md](docs/getting-started.md).
- **People writing code by hand:** read this file, then the rules in [AGENTS.md](AGENTS.md) §4–§5 and the topic guides in [docs/agents/](docs/agents/).
- **AI agents:** start at [AGENTS.md](AGENTS.md). It points to everything else.
- **Frontend developers:** [docs/frontend-integration.md](docs/frontend-integration.md) (typed client) and [docs/frontend-bootstrap.md](docs/frontend-bootstrap.md) (building the website and admin UI).
- **Production:** [B. Production deployment](#b-production-deployment-updated-2026-12-05) (backend compose here, frontend image, the owner's TLS proxy) (updated 2026-12-05).
- **Git:** this repo and `frontend/` are two separate repos. See [Git: two repos](#git-two-repos-updated-2026-12-05) (updated 2026-12-05).

---

## What's in the box

| Feature | Where | Notes |
|---|---|---|
| Email/password auth, JWT (access + refresh, revocation) | `app_auth` | Login, logout, refresh, change/reset/set password (updated 2026-12-03: register and account deletion removed) |
| MFA login step (email code) | `app_auth` | `MFA_ENABLE`, `ADMIN_MFA_ENABLE`; codes from `secrets`, attempt limits, throttling (updated 2026-12-03: OTP-only login and SMS removed) |
| Admin area: users, roles | `app_admin` | `/app-admin/v1/...` (updated 2026-12-03: dashboard summary removed) |
| **Roles and permissions** (Discord-style) | `app_admin`, `utils_common/perm_utils.py` | Roles = Django Groups; one permission per HTTP method on every admin endpoint; grant guards so admins can't escalate |
| **Audit log** (always on) | `app_audit` | Append-only record of every login and write, with redaction; admin read API; 365-day purge |
| One response shape for every endpoint | `utils_common/response_utils.py` | `{msg, data}`, paginated lists, 422 `{msg, errors}`, `{msg, code}` |
| OpenAPI 3 contract | `openapi/schema.yaml`, drf-spectacular | Committed and kept in sync by a test; breaking changes caught by `oasdiff` |
| Background jobs | `services/`, Celery + Redis | Email (updated 2026-12-05: SMS removed) |
| Throttling, CORS, secure cookies, env-driven settings | `app_core/settings.py` | Startup fails clearly on missing env |
| Tooling | ruff, mypy, pytest, pre-commit, GitHub Actions | ~490 tests |
| Docker (production only) | `Dockerfile`, `docker-compose.yml` | Prod image with granian; the stack is this compose file (updated 2026-12-05) |

---

## Start a new project from this template

1. Copy the repo into a new GitHub repository. Don't fork it; the history belongs to the template.
2. Rename:
   - `name` in `pyproject.toml`;
   - this README's title;
   - `PROJECT_GIVEN_NAME` and `DOCKER_PROJECT_SLUG` in `.env`.
3. Fill in [AGENTS.md](AGENTS.md) §6 (project, apps, external services). Leave §1–§5 as they are; they're shared across projects.
4. Check [docs/roadmap.md](docs/roadmap.md) is the empty skeleton (rules, empty status table). If it has phases, reset it as its last rule describes.
5. Copy `.env.example` to `.env` and fill it in. Generate new values for `DJANGO_APP_SECRET_KEY` and `JWT_SECRET_KEY`; never reuse them across projects.
6. Create the first admin:
   - `python manage.py createsuperuser` gives a superuser with `user_type=admin`;
   - `python manage.py grant_full_admin_role --email <email>` gives a non-superuser admin every permission.
7. One-time GitHub setup: create the label `api-breaking-approved` (see [docs/agents/api.md](docs/agents/api.md)).

---

## Requirements

- **Python 3.12** (pinned in `.python-version`), **Poetry 2.x**
- **PostgreSQL 17** and **Redis** (Memurai on Windows), installed natively for local development
- **Node 24** for the frontend ([../frontend/README.md](../frontend/README.md))

## Setup guide (updated 2026-12-05)

One guide for three jobs. Pick the part you need:

| Part | Use it when | Section |
|---|---|---|
| A. Dev on a Windows PC | You code or test on your own PC | [Dev on a Windows PC](#a-dev-on-a-windows-pc-updated-2026-12-05) |
| B. Production deployment | You put VaiPacs on a Linux server | [Production deployment](#b-production-deployment-updated-2026-12-05) |
| C. Demo data (seed) | You want synthetic patients, logins and images | [Demo data (seed)](#c-demo-data-seed-updated-2026-12-05) |

Local development runs natively on Windows: no Docker. Docker files are for production only. Commands for Windows are Command Prompt (cmd). Commands for the server are Linux shell. (updated 2026-12-05)

### A. Dev on a Windows PC (updated 2026-12-05)

#### Fresh Windows PC (updated 2026-12-05)

Run these once, in order. Replace the `<...>` placeholders; never paste real passwords or keys into a shared file.

1. **Install:** Python 3.12 (python.org, tick "py launcher"), Git, Node.js 24, PostgreSQL 17 (installer), Memurai (Redis-compatible Windows service), Mailpit (`mailpit.exe`, inbox at http://localhost:8025).
2. **Poetry 2.x:** `py -3.12 -m pip install --upgrade "poetry>=2,<3"`. (The lock file was written by Poetry 2.5.2.)
3. **Clone** both repos side by side in one workspace folder:
   ```
   git clone <backend-repo-url> backend
   git clone <frontend-repo-url> frontend
   ```
4. **PostgreSQL role and database** (`psql` is in `C:\Program Files\PostgreSQL\17\bin`). The role needs `CREATEDB`, because pytest creates its own test database:
   ```
   "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -h 127.0.0.1
   CREATE ROLE <db-user> LOGIN PASSWORD '<db-password>' CREATEDB;
   CREATE DATABASE <db-name> OWNER <db-user>;
   \q
   ```
5. **Redis:** `sc query Memurai` must say `RUNNING`. If not, in an admin cmd: `net start Memurai`.
6. **Environment file:**
   ```
   cd backend
   copy .env.example .env
   notepad .env
   ```
   Set these keys (the rest can stay as in `.env.example`):
   - `APP_DEBUG=True`, `APP_ENVIRONMENT=dev`;
   - `DJANGO_APP_SECRET_KEY` and `JWT_SECRET_KEY`: random values, e.g. `py -3.12 -c "import secrets; print(secrets.token_urlsafe(50))"`;
   - `DB_ENGINE=django.db.backends.postgresql`, `DATABASE_NAME`, `DB_HOST=127.0.0.1`, `DB_PORT=5432`, `DB_USER`, `DB_PASS` (the values from step 4);
   - `REDIS_URL=redis://127.0.0.1:6379/1` (use `127.0.0.1`, not `localhost`: on Windows `localhost` waits about 2 s per connection);
   - `HL7_RECEIVER_API_KEY` and `RECEIVER_INBOX_API_KEY`: the **same** random value (a mismatch fails every HL7 send);
   - `DEID_UID_SALT`: a random value. In dev it defaults to the secret key; set it anyway so export UIDs don't change when the secret key does.
   - SQLite fallback (updated 2026-12-06): with `DB_ENGINE` empty and `APP_DEBUG=True`, dev uses SQLite at `backend\db.sqlite3` with a 30 s wait for the write lock, so parallel imports, Celery and beat do not fail with "database is locked". Postgres is still the recommended dev DB.
7. **Install the packages:**
   ```
   poetry env use 3.12
   poetry install
   poetry run python manage.py migrate
   ```
   If Poetry can't find Python 3.12, pass the full path to its `python.exe` instead of `3.12`. The virtualenv is created in `backend\.venv`.
8. **Seed the demo data** (synthetic only; full steps in [C. Demo data](#c-demo-data-seed-updated-2026-12-05)). One command, about 2 to 4 minutes:
   ```
   poetry run python manage.py seed_all
   ```
   It creates the 5 demo logins with password `Vaipacs@123`, 40 patients, 36 orders and the synthetic MRI studies. Optional: `poetry run python manage.py createsuperuser` for your own admin login. (updated 2026-12-05)
9. **Start the processes** (next section). The frontend setup is in [../frontend/README.md](../frontend/README.md).

**Owner step, once:** the Stripe, Twilio and mysqlclient packages were removed from `pyproject.toml` (updated 2026-12-05). Run `poetry lock` in `backend` and commit the new `poetry.lock`. Until then the lock still lists the removed packages.

#### Start the dev processes (updated 2026-12-03, 2026-12-05)

Run each one in its own cmd window, all left running. Open every window in the workspace folder (the one that holds `backend\` and `frontend\`).

| Process | Command |
|---|---|
| Redis (Memurai service) | `sc query Memurai` must say `RUNNING`; if not, in an admin cmd: `net start Memurai` |
| Mailpit | `mailpit.exe` (inbox http://localhost:8025) |
| API server (reload) | `cd backend && poetry run granian --interface wsgi app_core.wsgi:application --host 127.0.0.1 --port 8000 --reload --reload-ignore-dirs media --reload-ignore-dirs .cache --reload-ignore-dirs .ruff_cache --reload-ignore-dirs openapi --reload-ignore-dirs docs --reload-ignore-patterns "db\.sqlite3" --reload-ignore-worker-failure --respawn-failed-workers --workers-kill-timeout 5` |
| Celery worker (uploads, exports) | `cd backend && poetry run celery -A app_core worker --loglevel=info --pool=solo` |
| Celery beat (scheduled tasks) | `cd backend && poetry run celery -A app_core beat --loglevel=info` |
| Frontend | `cd frontend && npm run dev` (its `API_BASE_URL=http://127.0.0.1:8000`) |

`--reload-ignore-dirs` takes one folder per flag, so it is repeated (granian 2.8 rejects a space-separated list). `--reload-ignore-worker-failure` keeps the reloader running after a code error, so the next save restarts the app. `--respawn-failed-workers` brings a crashed worker back, and `--workers-kill-timeout 5` stops a reload from waiting forever on a slow request; without them the BFF logs `upstream_unavailable GET TypeError ECONNRESET` (updated 2026-12-05). After changing `.env`, restart the API server and the Celery worker.

Login-code and password-reset emails land in the Mailpit inbox. API docs: http://localhost:8000/api/docs/ (DEBUG only).

**Open the app:** http://localhost:3000 (the frontend), then sign in with a demo login from [C. Demo data](#c-demo-data-seed-updated-2026-12-05). The API itself is at http://127.0.0.1:8000.

#### Run the tests (updated 2026-12-05)

Agents never run tests. The owner runs these in cmd and shares the log file. The `docs\logs` folders must exist. Each run overwrites the log.

```
cd backend && poetry run pytest -q --tb=short --no-header -rfE -p no:warnings > "..\docs\logs\backend logs\pytest-fail.log" 2>&1
cd frontend && npx vitest run --reporter=dot > "..\docs\logs\frontend logs\vitest-fail.log" 2>&1
```

For one file, add its path after `pytest` or `vitest run`. The log holds failures only.

### B. Production deployment (updated 2026-12-05)

Production has three parts. There is no combined stack in the repos any more (updated 2026-12-05):

| Part | What it is | Where it is defined |
|---|---|---|
| Backend | `docker-compose.yml` in this repo: services `django`, `migrate`, `celery`, `celery_beat`, `redis`, `postgres` | this repo (updated 2026-12-05) |
| Frontend | The image built from `frontend/Dockerfile` (Node 24, standalone, port 3000). Runtime env: `API_BASE_URL`, `SITE_URL` | frontend repo, [../frontend/README.md](../frontend/README.md) (updated 2026-12-05) |
| TLS reverse proxy | nginx or Caddy on the host, with HTTPS | owner's server setup (requirements below) (updated 2026-12-05) |

The compose `django` service publishes only `127.0.0.1:${DOCKER_DJANGO_EXPORT_PORT:-8001}`. Postgres and Redis are host-only too. Run the compose file on the Linux server with `docker compose up -d`.

**Proxy requirements** (the owner's server setup; the proxy config is not in the repos) (updated 2026-12-05):

- Terminate HTTPS and send HSTS. The backend needs `SECURE_HSTS_SECONDS` > 0.
- Overwrite `X-Forwarded-For` with the real client address. Do not pass on a client's own value.
- Forward `Host` and `X-Forwarded-Proto`.
- Allow request bodies up to 60 MB (DICOM uploads and ZIP import).
- Use 130 s timeouts (long uploads and exports).
- Send `/exchange/v1/shared/*` straight to the backend API (HL7 share links). Send everything else to the frontend container.
- Publish only ports 80 and 443 from the server.
- Set `NUM_PROXIES=1` in `backend/.env`.
- `SECURE_SSL_REDIRECT` can stay `false`: the proxy does the http-to-https redirect. Set `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` to the public host.
- The BFF calls the backend over plain http inside the server. That is expected.

1. Set the env keys in `backend/.env` (the server's file). With `APP_DEBUG=False`, startup stops if one of the required keys is missing (updated 2026-12-05):

   | Key | Rule |
   |---|---|
   | `APP_DEBUG` | `False` |
   | `APP_ENVIRONMENT` | anything except `dev` (for example `prod`); `dev` starts `runserver` in the image |
   | `DJANGO_APP_SECRET_KEY` | required; random, never reused |
   | `JWT_SECRET_KEY` | required; random, never reused |
   | `ALLOWED_HOSTS` | required; your real host names |
   | `CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS` | your https site origin |
   | `DEID_UID_SALT` | required; random, keep it stable |
   | `SECURE_HSTS_SECONDS` | required, greater than 0 |
   | `HL7_RECEIVER_API_KEY` | required; same value as `RECEIVER_INBOX_API_KEY` |
   | `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` | SMTP for the set-password and login-code emails |
   | `NUM_PROXIES` | number of reverse proxies in front (`1`: one proxy on the host). Used for throttling and audit IPs (updated 2026-12-05) |

   `SITE_URL=https://<domain>` is a frontend setting, not a backend one: see [../frontend/README.md](../frontend/README.md) (updated 2026-12-05).
2. Run the first setup once, in this order (Linux):
   1. `python manage.py seed_clinical_roles` (creates the 4 roles).
   2. `python manage.py createsuperuser`.
   3. Log in, open **Admin > Staff**, add each real user with one role (Admin, Front desk, Technologist, Radiologist).
   4. Create your own named Admin account and use it for daily work. A superuser can do everything, so keep it for first setup only. For a non-superuser admin: `python manage.py grant_full_admin_role --email <email>`.
3. Check the emails arrive: create the first user, and confirm the set-password email reaches the inbox. New users set their password through the emailed code, so SMTP must work before you invite anyone.
4. Do not seed a real hospital database. Use [C. Demo data](#c-demo-data-seed-updated-2026-12-05) only on a separate demo deployment.

### C. Demo data (seed) (updated 2026-12-05)

Synthetic data only. Never put real patients into a seeded database (see the cautions below).

#### The command

`poetry run python manage.py seed_all` (Linux: `python manage.py seed_all`) runs, in one go:

1. `seed_clinical_roles`: the 4 roles.
2. `seed_demo`: 5 staff logins, 40 synthetic patients, 36 orders.
3. `seed_demo_studies`: synthetic brain-MRI studies, processed in the same run (no Celery worker needed).
4. `seed_demo_reading`: annotations, reports and export selections on three studies.
5. The two reserved test-bundle orders (updated 2026-12-06): synthetic patients MRN `9000001` (BUNDLE^Alpha) and `9000002` (BUNDLE^Beta) with scheduled stroke-protocol orders `ACC-BUNDLE-0001` and `ACC-BUNDLE-0002`, no images. The files in `docs/samples/test-bundles/` (and `frontend/test-bundles/`) always match them. Created once; an existing one is never changed.

| Option | Default | What it does |
|---|---|---|
| `--slices N` | 8 | Slices per image stack, 1 to 64 |
| `--no-studies` | off | Staff, patients and orders only |
| `--no-reading` | off | No annotations, reports or export selections |
| `--password <pw>` | dev default | Staff password. Shows in shell history: prefer `DEMO_SEED_PASSWORD` |
| `--reset-passwords` | off | Production-style runs only: also reset the password of staff that exist |

It is idempotent: a second run creates no duplicates and deletes nothing. The 2 Mismatch samples come back after one is attached or discarded.

#### Demo logins (dev)

| Email | Role |
|---|---|
| `admin@g.com` | Admin |
| `desk@g.com` | Front desk |
| `tech@g.com` | Technologist |
| `rad@g.com` | Radiologist |
| `rad1@g.com` | Radiologist |

Dev password: `Vaipacs@123`. It is set on every run in dev.

#### What you get

- 40 synthetic patients and about 36 orders over the last 10 days (3 cancelled).
- Ready, partly imported and reject samples, with earlier priors.
- Reading data: annotations, a draft report, a signed report with an addendum, export selections.
- Mismatch samples (accession `EXT-0000001`).

#### Brain model source (updated 2026-12-05)

`loadBrainModel` (`app_imaging/synthetic/model.py`) looks for the model in this order:

| Step | Source | When |
|---|---|---|
| a | `backend/.cache/brainweb/*.npy` (git-ignored dev cache) | if the file exists |
| b | `backend/app_imaging/synthetic/data/subject04_crisp_1mm.npz` (bundled, tracked) | always, works in the Docker image |
| c | Download from BrainWeb, then cache | only when `APP_DEBUG=True` |
| d | Built-in procedural phantom (no anatomy) | when all of the above fail |

Before you make the backend repo public, confirm the BrainWeb redistribution terms (owner step). The bundled file is documented in `backend/app_imaging/synthetic/data/README.md` (citation and how to regenerate it).

#### Reset demo data in dev (updated 2026-12-05)

```
cd backend
poetry run python manage.py reset_demo_data --yes
poetry run python manage.py seed_all
```

`reset_demo_data` deletes every clinical row and the study and unmatched media folders. It keeps users, roles, report templates and the audit log. It only runs with `APP_DEBUG=True`.

#### Production (or a shared demo server)

1. Use a separate demo deployment with its own database and media volume. Drop or recreate the whole thing to reset it.
2. In `backend/.env` set `ALLOW_DEMO_SEED=true` only while you seed, or keep it on only on the demo server.
3. Set the staff password. Export it in the server shell first, so it is not on the command line:
   ```
   export DEMO_SEED_PASSWORD='<long random password>'
   ```
   Required when `APP_DEBUG=False`. The dev password `Vaipacs@123` is refused.
4. Run the seed in the running `django` container (service name `django` in `backend/docker-compose.yml`). The flag `ALLOW_DEMO_SEED=true` is passed for this one run only:
   ```
   docker compose exec -e ALLOW_DEMO_SEED=true -e DEMO_SEED_PASSWORD django python manage.py seed_all
   ```
   `-e DEMO_SEED_PASSWORD` with no value passes the variable from step 3 into the container. Existing accounts keep their password unless you pass `--reset-passwords` (add it after `seed_all`).
5. The brain images use the simulated brain model bundled in the repo: `backend/app_imaging/synthetic/data/subject04_crisp_1mm.npz` (BrainWeb subject 04, cited in `README.md` in that folder). It works in the Docker image with no download and no env var, so a production `seed_all` makes the same series and images as dev. `DEMO_MODEL_CACHE_DIR` is an optional override only (updated 2026-12-05).
6. Deactivate the demo accounts or delete the demo server when the demo ends.

#### Cautions

- `g.com` is a real external domain. A forgot-password or login-code email for a seeded account goes outside. With `ADMIN_MFA_ENABLE=true` the seeded admins cannot log in, because their code goes to `@g.com`.
- The seeded admin has user-admin rights. On an internet-facing demo, use a long random password and deactivate the accounts after the demo.
- Seeding writes no audit rows.
- Synthetic data is not PHI, but mixing it with real patients makes reports and counts misleading. Do not share a production database unless the owner accepts that.
- `seed_demo` refuses (and rolls back) if a demo MRN already belongs to a patient it did not create, so synthetic images never land on a real patient.
- No command removes seeded data in production. Do not run `reset_demo_data` or ad-hoc SQL beside real data.

#### Dev vs prod

| Topic | Dev (Windows PC) | Production / demo server |
|---|---|---|
| `APP_DEBUG` | `True` | `False` |
| Seed allowed | Yes (`APP_DEBUG=True`) | Only with `ALLOW_DEMO_SEED=true` |
| Staff password | `Vaipacs@123`, set every run | From `DEMO_SEED_PASSWORD` (or `--password`), never printed; existing accounts kept |
| `reset_demo_data` | Yes, with `--yes` | Never |
| Brain model | Dev cache, else the bundled file, else download (BrainWeb, cached) | The bundled file; no download (`APP_DEBUG=False`). Same images as dev (updated 2026-12-05) |
| Celery worker | Needed for uploads, exports and e-mail; not for `seed_all` | Runs as a service (`celery`, `celery_beat`) (updated 2026-12-05) |
| Who runs what | You, in cmd | The operator, on Linux (see [B. Production deployment](#b-production-deployment-updated-2026-12-05)) (updated 2026-12-05) |

## Daily commands

```bash
poetry run pytest [<app>] -q                    # needs Postgres + .env; uses app_core.settings_test
poetry run ruff check . && poetry run ruff format --check . && poetry run mypy .
poetry run python manage.py makemigrations <app> --name <short_desc>
poetry run python manage.py spectacular --file openapi/schema.yaml   # after any API change; commit it
```

| Management command | What it does |
|---|---|
| `grant_full_admin_role --email <e>` | Gives an admin a role with every catalogued permission (idempotent) |
| `seed_users` | Removed: there is no such command. Staff logins come from `seed_demo` (updated 2026-12-04) |
| `seed_clinical_roles` | Creates the 4 clinical roles (Admin, Front desk, Technologist, Radiologist) with their permission sets. Idempotent: each rerun rewrites every role's set, so dropped permissions go too (updated 2026-12-04: Front desk and Technologist import, fix and assign; the Radiologist never uploads and gains `change_order` for priority; updated 2026-12-06: Admin no longer has `import_images`, and existing databases need this command re-run) |
| `seed_all` | One-run demo seed: `seed_clinical_roles`, `seed_demo`, `seed_demo_studies` and `seed_demo_reading`, then the two reserved test-bundle orders (`ACC-BUNDLE-0001`, `ACC-BUNDLE-0002`; updated 2026-12-06). Options `--slices`, `--no-studies`, `--no-reading`, `--password`, `--reset-passwords`. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true`; idempotent. See [C. Demo data](#c-demo-data-seed-updated-2026-12-05) (updated 2026-12-05) |
| `seed_demo` | Local demo data (added 2026-11-30): clinical roles, 5 staff logins, 40 synthetic patients and about 36 orders. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-05), idempotent, never flushes. `--with-studies` also runs `seed_demo_studies` (slow) (updated 2026-12-01) |
| `seed_demo_studies` | Adds studies to the `seed_demo` patients: ready, partly uploaded, reject samples and earlier priors, with simulated brain-MRI DICOM (BrainWeb subject 04, cited in the command output). Ready and prior studies get the full stroke protocol: 6 expected + 8 optional series (14), the expected ones tagged. Options `--slices` (default 8), `--limit-studies`, `--no-priors`, `--source`. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-05), idempotent. Ends by running `seed_demo_reading` (updated 2026-12-04) |
| `seed_demo_reading` | Reading data on three `seed_demo_studies` ready-for-read studies: A gets annotations of every kind (one by `rad1@g.com`) and a draft report; B a signed report with an addendum (order *Reported*, study locked) and an export selection; C (the one with a linked comparison) an export selection with comparison images. Runs `seed_clinical_roles` first. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-05), idempotent: a study with any annotation, report or export selection is skipped (added 2026-12-01) |
| `make_synthetic_dicom` | Writes simulated brain-MRI DICOM files into a new empty folder for upload tests (`--patient-id`, `--out`, `--slices` 1–64, and reject flags `--burned-in`, `--monochrome1`, `--multi-frame`, `--jpeg2000`, `--wrong-patient`). Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-01, 2026-12-05) |
| `make_sample_study` | Writes a ready-to-import synthetic stroke study (the full protocol: 6 expected series named by slot label, which Import tags automatically, + 8 optional ones from `PROCEDURE_EXTRA_SERIES`; 54 phantom files, no DOB; updated 2026-12-04) for the first scheduled stroke order without images, or `--order <accession>`, into `docs/samples/sample-study/` (`--out` to change; reruns replace its own files). `--unmatched` also writes `sample-unmatched/` with an unknown accession and MRN. Prints the accession and MRN. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-03, 2026-12-05) |
| `make_test_bundles` | Writes the five synthetic import bundles and a `README.txt` (with a HOW TO TEST section) into `docs/samples/test-bundles/`, and the same files into `frontend/test-bundles/` (`--frontend-out <dir>`; skipped with a note when the frontend folder is missing; `--no-frontend` turns it off). Always for the two reserved orders `ACC-BUNDLE-0001` (MRN `9000001`) and `ACC-BUNDLE-0002` (MRN `9000002`), created first if missing (needs the seeded `desk@g.com` or `tech@g.com`); an order with images is left as it is. Same bytes on every run, so the files can be committed and imported any time. Runs with `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true` (updated 2026-12-06) |
| `reset_demo_data --yes` | Dev reset (added 2026-12-04): in one transaction deletes every clinical row (dispatches, export selections, receiver messages, reports and addenda, annotations, images, series, studies, Mismatch rows, orders, patients, pseudonyms, RIS counters), then removes `media/studies/` and `media/unmatched/`. Keeps users, roles, report templates and the audit log (writes one `demo_data.reset` row with counts). DEBUG only; refuses without `--yes`. Then run `seed_all` (updated 2026-12-05) |
| `seed_db` | Removed (updated 2026-12-03). It used to flush the database; use the commands above |

Sample DICOM folders live outside the repos (updated 2026-12-05): write `--out` to a folder such as `..\synthetic\<name>` in the workspace, never inside `backend\` or `frontend\`. Real DICOM files never go in a repo folder; `*.dcm` and `dicom_test_*/` are git- and docker-ignored. The one tracked exception is the synthetic model folder `app_imaging/synthetic/data/` (updated 2026-12-05).

---

## How to add a feature

The full rules are in [AGENTS.md](AGENTS.md) and [docs/agents/](docs/agents/). In short:

1. **New app:** `poetry run python manage.py startapp <app_name>` (updated 2026-12-03: the template app was removed), then follow [docs/agents/new_app.md](docs/agents/new_app.md).
2. **Models:** one focused migration per change ([docs/agents/data.md](docs/agents/data.md)).
3. **Views:** one explicit `APIView` subclass per endpoint. Choose the base class by audience:
   - `PublicBaseAPIView` for anonymous users;
   - plain `APIView` for logged-in users;
   - `AdminBaseAPIView` for admins: declare `required_perms` per method and add the permissions to `permission_modules` in the app's `apps.py`, so roles can grant them.
4. **Responses:** always through `getSuccessResponse` / `getErrorResponse` / `getValidationErrorResponse`. Lists are paginated with `CustomPageNumberPagination`.
5. **Writes:** call `recordAudit(...)` after every successful change, and for security-relevant failures ([docs/agents/security.md](docs/agents/security.md)). A test fails if you forget.
6. **API docs:** `@extendSchema(...)` on every method, with a response serializer ([docs/agents/api.md](docs/agents/api.md)). Regenerate `openapi/schema.yaml`.
7. **Tests** next to the code in `<app>/v1_api/tests/*_tests.py`: success, auth (anonymous / user / admin), 422, 404, response shape ([docs/agents/testing.md](docs/agents/testing.md)).

Guard tests that fail when a rule is broken:

| Test | Fails when |
|---|---|
| `app_admin/v1_api/tests/admin_permissions_tests.py` | an admin method has no `required_perms`, or a permission isn't catalogued |
| `app_audit/coverage_tests.py` | a write endpoint doesn't call `recordAudit` and isn't exempt |
| `app_core/schema_tests.py` | the schema is stale, has warnings or inline responses, or a success isn't `{msg, data}` / paginated |

Where the shared code lives: [docs/agents/codebase_map.md](docs/agents/codebase_map.md).

## Conventions (summary)

- **Naming** (house rule):
  - functions and methods are `camelCase`, variables and modules `snake_case`, classes `PascalCase`, constants `UPPER_SNAKE`;
  - names Django, DRF or pytest call by name keep their framework spelling (`get`, `get_queryset`, `validate_<field>`, `test_*`).
- **URLs:** `/<app-prefix>/v1/<kebab-name>`; admin endpoints live under `/<app-prefix>/v1/admin/...`. Code is in `<app>/v1_api/`.
- **Versioning:** additive changes (a new endpoint, a new optional field) go into `v1`. Breaking changes (a removed or renamed field, a changed type or status code) go into a new `v2_api/`.
- **Frontend contract:** `openapi/schema.yaml`. Frontends generate typed clients from it and branch on error `code`, never on `msg`.
- **Config:** everything comes from env through `django.conf.settings`; a new variable goes into `.env.example`.
- **Logging:** `logging.getLogger(__name__)`, never `print()`. Never log secrets, tokens or OTPs. An unhandled error is logged as its exception class and frames only, never the message, because a DB error message can carry patient data; with `APP_DEBUG=True` (local dev, synthetic data only) the message is logged too (updated 2026-12-05).
- **Side effects** (email, outside HTTP calls) run as Celery tasks in `services/`.

## Git: two repos (updated 2026-12-05)

- The backend and the frontend are two separate git repos. Run git inside the repo it concerns. Workspace files (`CLAUDE.md`, `docs/`, `designs/`) belong to neither repo.
- Rules live in each repo: backend in this folder (`AGENTS.md`, `docs/`, this readme); frontend in `frontend/` (`AGENTS.md`, `README.md`).
- **Tracked:** code, `openapi/schema.yaml`, `app_imaging/synthetic/data/*` (the bundled brain model), `frontend/src/app/fonts/*`, `poetry.lock`, `package-lock.json`.
- **Ignored:** `.env*` (except `.env.example`), `media/`, `.cache/`, `*.dcm`, `dicom_test_*/`, `*.sqlite3`, `node_modules/`.
- Real DICOM never goes in either repo. The synthetic model folder is the only tracked sample data.

## Deployment

- **Production:** see [B. Production deployment](#b-production-deployment-updated-2026-12-05). The backend compose file is in this repo; the frontend image and the TLS proxy are set up on the server. (updated 2026-12-05)
- `Dockerfile` (updated 2026-12-05): base `python:3.12.13-slim-bookworm`; installs the main Poetry dependencies (no dev group); runs as the non-root user `app` (uid 1000); runs `collectstatic` at build time. The default command is granian. `runserver` runs only when `APP_ENVIRONMENT` is exactly `dev`, so an unset or mistyped value never falls back to it. The health check calls `/health/ready`.
- `docker-compose.yml` (updated 2026-12-05): one build, image `vaipacs-backend`, with `redis:7.4.5` and `postgres:17.6`. The `migrate` and `celery_beat` services disable the image's HTTP health check. `.github/workflows/deploy-vps.yml` deploys this file over SSH: `docker compose build`, then `docker compose up -d --wait` (no `down`).
- Production needs `APP_DEBUG=False`, real `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS`, and `NUM_PROXIES` set to the number of reverse proxies (it affects throttling and audit IPs; the code default is 0, and production sets 1 for the one proxy on the host) (updated 2026-12-05).
- With `APP_DEBUG=False` startup also requires `DEID_UID_SALT` and `SECURE_HSTS_SECONDS` > 0 (updated 2026-12-05). `SECURE_SSL_REDIRECT` stays optional: the reverse proxy does the http-to-https redirect, and internal calls are plain http.
- Django is published on `127.0.0.1:DOCKER_DJANGO_EXPORT_PORT` (default 8001), reachable only from the server itself: put a reverse proxy (nginx, Caddy) on the host in front of it for HTTPS. Postgres and Redis are host-only too. (Docker-published ports bypass `ufw`, so don't publish them on all interfaces.) Every long-running service has `restart: unless-stopped`: it comes back after a crash or a reboot, but not after you stop it yourself. The Docker daemon must start on boot (`sudo systemctl enable docker`).
- Migrations run automatically: the one-shot `migrate` service applies them on every `docker compose up` and exits; `django`, `celery` and `celery_beat` start only after it succeeds. If a migration fails, the app doesn't start and the deploy fails (`docker compose logs migrate`).
- The app services run the code baked into the image (only `./media` is mounted): rebuild (`docker compose build`) to deploy code changes.

### Health checks
| Endpoint | Checks | Use |
|---|---|---|
| `GET /health/live` | the process answers (no database or Redis) | "is it up" |
| `GET /health/ready` | database `SELECT 1` + Redis round-trip; 200, or 503 `service_unavailable` with `data: {"database": "ok"\|"fail", "cache": ...}` | Docker health check, uptime monitors |

- Both are answered by `app_core/health.py` (first in `MIDDLEWARE`), so they work on `http://127.0.0.1:8000` regardless of `ALLOWED_HOSTS` and the SSL redirect. They aren't part of the OpenAPI contract.
- `docker-compose.yml` health checks: `postgres` (`pg_isready`), `redis` (`redis-cli ping`), `django` (`/health/ready`), `celery` (`celery inspect ping`). `celery_beat` has none (the restart policy covers crashes). App services start only after Postgres and Redis are healthy.
- `docker compose ps` shows `healthy` / `unhealthy`. The deploy workflow runs `docker compose up -d --wait --wait-timeout 180`, so a deploy fails if any service isn't healthy within 3 minutes.
- Docker Compose **doesn't restart an unhealthy container** (only one whose process exits). Point an uptime monitor (Uptime Kuma, Better Stack, UptimeRobot, …) at `https://<your-api>/health/ready` to get alerted.
