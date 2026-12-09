# Roadmap

Single source of truth for work spanning sessions. Per project: the boilerplate ships only the structure.

**Rules**
- Plans are proposed in chat; only **approved** plans are written here.
- One-off / single-session tasks don't go here.
- Upcoming phases stay high-level. The detailed plan is written into "Current phase" just before it starts, against the current code.
- One owner per phase. Each phase is one branch, and one PR reviewable in about 30 min; split bigger work (5a, 5b…).
- On finishing: collapse the phase to one line under "Done", remove fixed items from `docs/agents/known_debt.md`.
- End every work session with a dated progress-log entry (done / next / blockers, 2–3 lines).
- When the last phase finishes (nothing current or upcoming), ask whether to refresh this file. On yes: reset it to this skeleton (rules, empty table and sections) and leave one line under "Done": `Earlier phases: git history up to <short commit>, <date>`. On no: keep it, and ask again only after the next phase finishes.

## Status
| # | Phase | Status | Owner | Branch |
|---|---|---|---|---|
| 1 | Foundation + Orders | Built, awaiting owner test | | — |
| 2 | Study, expected series and DICOM upload | Built, awaiting owner test (rebuilt 2026-12-03) | | — |
| 3 | Viewer and Volume Pace stepping | Built, awaiting owner test (viewer on canvas with window/level, 2026-12-03; Volume Pace removed in phase 7, updated 2026-12-03) | | — |
| 7 | Sectra alignment, UI re-base and bug fixes | Built 2026-12-03, awaiting owner test; tests and dependency removal pending (updated 2026-12-03) | | — |
| 4 | Vector annotations | Built, awaiting owner test/manual checks (updated 2026-12-03) | | — |
| 5 | Reporting and image selection | Built, awaiting owner test (updated 2026-12-03) | | — |
| 6 | De-identified HL7 dispatch + Demo External Receiver | Built (backend and frontend), awaiting owner test (updated 2026-12-03) | | — |
| 8 | Case upload upgrade (ZIP, idempotent import, multi-frame) | Built, owner testing pending (updated 2026-12-04) | | — |
| 9 | Sectra reading layout, viewer dark default, 3D cursor and reference lines | Built 2026-12-05, awaiting owner test; backend tests not run (updated 2026-12-05) | | — |

## Current phase

### Phase 1: Foundation + Orders
Plan: see [../docs/phases/phase 1/phase 1-spec.md](../../docs/phases/phase%201/phase%201-spec.md) (scope and tasks). Backend tasks T1.2–T1.6 and T1.14 (tests).

Progress log:
- 2026-11-30: done: all phase-1 backend code + tests written (not run) / next: owner poetry install, migrate, seed_demo, pytest / blockers: none

### Phase 2: Study, expected series and DICOM upload (updated 2026-12-03)
Plan: see [../docs/phases/phase 2/phase 2-spec.md](../../docs/phases/phase%202/phase%202-spec.md) (scope and tasks). Backend tasks T2.1–T2.9 and T2.15 (tests), in `app_imaging`. Migrations `0005_series_dicom_fields`, `0006_series_uid_constraints` (updated 2026-12-03).

Progress log:
- 2026-12-01: done: backend built (models, upload, processing, complete/reopen, comparison, seed and generator commands), pytest cases written (not run) / next: owner runs pytest, then the phase 2 manual testing guide / blockers: none
- 2026-12-03: done: study-level upload with series grouped by SeriesInstanceUID, series slot tags, expected-series complete check, thumbnail-only processing with the identity header rewrite, mypy fixes; tests rewritten (not run) / next: owner runs pytest, then the phase 2 manual checks / blockers: tagging after Complete doesn't reopen the study (open follow-up); accession 17 characters vs DICOM 16 (known risk)

### Phase 3: Viewer and Volume Pace stepping
Plan: see [../docs/phases/phase 3/phase 3-spec.md](../../docs/phases/phase%203/phase%203-spec.md) (scope and tasks). Backend tasks T3.1 and T3.6 (tests): the original DICOM and thumbnail endpoints, the manifest endpoint, `series.view` and `series.dicom_view` audits (updated 2026-12-03).

Progress log:
- 2026-12-01: done: image, thumbnail and viewer manifest endpoints built, pytest cases written (not run) / next: owner runs pytest, then the phase 3 manual testing guide (includes the PRD metric) / blockers: none
- 2026-12-03: done: PNG image endpoint removed; `GET instances/{id}/dicom` streams the original (audited once per user, series and 5 min); viewer decodes it in the browser with window/level presets / next: owner runs Vitest and pytest, then manual checks / blockers: none

### Phase 4: Vector annotations (updated 2026-12-02; updated 2026-12-03)
Plan: see [../docs/phases/phase 4/phase 4-spec.md](../../docs/phases/phase%204/phase%204-spec.md) (scope and tasks). Backend task T4.1 is built and T4.6 cases are written, not run. Model and endpoints in `app_imaging` (migration 0003). Successful annotation-list reads now emit `annotation.view`; phase sign-off awaits owner test/manual verification (updated 2026-12-02).

Progress log:
- 2026-12-02: done: annotation model, migration 0003, geometry checks, list/create and patch/delete endpoints, annotation read/write audits without label text; frontend implementation and test cases are present / next: owner runs pytest, Vitest and manual checks / blocker: owner verification (updated 2026-12-02)
- 2026-12-03: done: annotations drawn on the canvas viewer (original DICOM); the receiver shows annotations from the manifest / next: owner verification / blocker: owner verification (updated 2026-12-03)

### Phase 5: Reporting and image selection (updated 2026-12-03)
Plan: see [../docs/phases/phase 5/phase 5-spec.md](../../docs/phases/phase%205/phase%205-spec.md) (scope and tasks). Backend: `app_report` (templates, draft, sign, addenda) and the export selection in `app_exchange` (by series id; no image cap; expected-series rule).

Progress log:
- 2026-12-03: done: app_report and export selection built; backend and frontend tests written (not run) / next: owner runs pytest and Vitest, then the phase 5 manual checks / blockers: none

### Phase 6: De-identified HL7 dispatch + Demo External Receiver (updated 2026-12-03)
Plan: see [../docs/phases/phase 6/phase 6-implementation-brief.md](../../docs/phases/phase%206/phase%206-implementation-brief.md) (approved decisions, work split) and [phase 6-spec.md](../../docs/phases/phase%206/phase%206-spec.md). Migrations `app_exchange 0002_dispatch`, `0003_purge_image_share_tokens`, `0004_share_token_manifest`; `app_receiver 0001_initial`, `0002_manifest_link` (updated 2026-12-03).

Progress log:
- 2026-12-01: done: app_exchange part (T6.1–T6.5): settings + `.env` keys, models + migration 0002, `deid.py` (scrubText passes all brief §4 vectors in a self-check), `hl7.py`, preview / dispatches / retry / shared-image endpoints, `sendHl7Message`, `purgeShareTokens`, roles, audit, log masking / next: app_receiver (T6.6, parallel), regenerate `openapi/schema.yaml`, pytest BT6.x (T6.9) / blockers: PRD §11 Q4 (Safe Harbor only) still open
- 2026-12-03: done: one share token per dispatch with a manifest and de-identified DICOM stream (audited); `deidentifyDicom`; one RP link in HL7; `requeueStuckDispatches` beat task; receiver stores the manifest link and fetches on demand; frontend export page (preview blockers, send, status chips, retry, corrected result, expiry); tests written (not run) / next: owner runs pytest and Vitest, then the phase 6 manual checks / blockers: PRD §11 Q4 (Safe Harbor only) still open

<!-- When a phase starts, paste its approved detailed plan here:
### Phase N: <name>
Plan: Goal · Approach · Files · API changes · Migrations · Risks · Tests · Out of scope
Progress log:
- YYYY-MM-DD: done … / next … / blockers …
-->

## Upcoming phases
None. Phases 5, 6, 7, 8 and 9 are built and wait for owner tests (updated 2026-12-05). Phase 10 has no backend work (updated 2026-12-07).

### Phase 10: Reading flow (viewer, report, export) and annotation editing (updated 2026-12-07)
Scope: [phase 10-features.md](../../docs/phases/phase%2010/phase%2010-features.md). Spec: [phase 10-spec.md](../../docs/phases/phase%2010/phase%2010-spec.md).
- Backend: no change (updated 2026-12-07). No endpoint, model, migration or permission change. Post-sign mark drawing is covered by the existing case BT4.18 (`annotation_views_tests.py`).
- Pending: owner runs the phase 10 manual checks (frontend only).
- Progress log:
  - 2026-12-07: frontend part built (checklist items 1 to 7); next: unit tests, tsc and eslint, owner manual checks / blockers: none

### Phase 9: Sectra reading layout, viewer dark default, 3D cursor and reference lines (updated 2026-12-05)
Scope: [phase 9-features.md](../../docs/phases/phase%209/phase%209-features.md). Spec: [phase 9-spec.md](../../docs/phases/phase%209/phase%209-spec.md).
- Built: migration `app_imaging` 0009 (`0009_instance_patient_geometry`, additive: Instance position, orientation and Frame of Reference UID, all nullable); `readInstanceGeometry` at import (validation: both vectors or both null, FoR pattern); viewer manifest fields (`fields=viewer`); `backfill_instance_geometry [--dry-run]` (not DEBUG-gated, idempotent); OpenAPI regenerated.
- Pending: owner runs migrate, backfill dry-run and real run, pytest (`instance_geometry_tests.py`), then the manual checks in phase 9; the backend test cases are planned (not run).
- Progress log:
  - 2026-12-05: backend part built (WP-A) and the frontend part (WP-B, WP-C) / next: owner runs migrate, backfill and pytest, then the phase 9 manual checks / blockers: none

### Phase 8: Case upload upgrade (ZIP, idempotent import, multi-frame) (updated 2026-12-04)
Scope: [phase 8-features.md](../../docs/phases/phase%208/phase%208-features.md). Spec: [phase 8-spec.md](../../docs/phases/phase%208/phase%208-spec.md).
- Built: migration `app_imaging` 0008 (instance frames and geometry fields, Annotation `frame`, indexes, SOP constraint ignores rejected rows); SOP-idempotent import (`duplicate` result, rejected re-send, Mismatch and attach dedupe); uncompressed multi-frame; sort fallback; deterministic storage key; viewer manifest fields; `make_test_bundles` and shared `app_imaging/synthetic/phantom.py` helpers; `make_sample_study` order query fix; `seed_demo_studies` multi-frame sample. OpenAPI regenerated.
- Pending: pytest run (owner), backend test cases (test-writer), ruff and mypy on touched files, owner manual test with the bundles.
- Progress log:
  - 2026-12-04: backend part built; `make_test_bundles` written (run by the owner; output under `docs/samples/test-bundles/`) / next: owner runs migrate, pytest and the manual checks in phase 8 / blockers: none
  - 2026-12-06: test bundles fixed to two reserved orders (`ensureTestBundleOrders`: `ACC-BUNDLE-0001` / `ACC-BUNDLE-0002`, also created by `seed_all`), byte-identical files, mirror to `frontend/test-bundles/`, `prepare-test-bundles.cmd` removed / next: owner runs `make_test_bundles` and the pytest command / blockers: none

### Phase 7: Sectra alignment, UI re-base and bug fixes (updated 2026-12-03)
Scope: [phase 7-features.md](../../docs/phases/phase%207/phase%207-features.md). Spec: [phase 7-spec.md](../../docs/phases/phase%207/phase%207-spec.md).
- Built: import by AccessionNumber and the Mismatch worklist (`UnmatchedStudy`, migration `app_imaging` 0007); worklist priority, reading physician (`app_ris` 0004), server counts and `assigned=me`; status display names; boilerplate removed (`app_admin` 0002–0003, OTP and Google login, blog, support, public API, template app, dashboard summary, `seed_db`); seeds; `make_sample_study`; receiver-key system checks W001/W002.
- Built (updated 2026-12-05): Stripe, Twilio and mysqlclient removed from `pyproject.toml` (plus pytz, beautifulsoup4, google-auth); owner runs `poetry lock` to refresh `poetry.lock`.
- Pending: backend pytest (test-writer); owner decision on the Admin `view_order` gap (Radiologist `change_order` granted 2026-12-04) (updated 2026-12-04).
- Progress log:
  - 2026-12-03: built the backend part; docs synced (PRD, HLD, MLD, LLD, phases 2–7, roadmap, CLAUDE.md BFF table, AGENTS.md, readmes).
  - 2026-12-05: `seed_all` (one-run demo seed) and `ALLOW_DEMO_SEED` / `DEMO_SEED_PASSWORD` / `DEMO_MODEL_CACHE_DIR` added; seed guard is `APP_DEBUG=True` or `ALLOW_DEMO_SEED=true`; setup guide in `backend/readme.md`.
  - 2026-12-05: deploy/ folder removed (no combined prod stack in the repos; prod = backend `docker-compose.yml` + frontend image + owner's TLS proxy, see `backend/readme.md` B); brain model bundled in `app_imaging/synthetic/data/` (`.npz`), so prod `seed_all` matches dev (updated 2026-12-05).
  - 2026-12-04: case upload by Import only (study upload endpoint removed), RBAC re-cut (Front desk and Technologist import and assign; Radiologist never uploads, gains `change_order`), `GET ris/v1/admin/readers`, auto-tag by SeriesDescription, `PROCEDURE_EXTRA_SERIES` (10–15 series per case), `reset_demo_data`, export without required series. No migration. Next: owner pytest run and manual test (updated 2026-12-04).

## Done
- Earlier phases: git history up to `20a8fbb`, 2026-10-06.
