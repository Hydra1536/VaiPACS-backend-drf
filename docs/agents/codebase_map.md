# Codebase map
Where the shared code lives. Reuse it; don't write a second version.

## Project and config
- `app_core/`: `settings.py` (all env-driven), `settings_test.py`, `env.py` (fails on missing env), `urls.py` (mounts each app), `celery.py`, `health.py` (`/health/live`, `/health/ready` middleware; readme "Health checks").
- `app_conf/`:
  - `swagger_conf.py`: `extendSchema`, `getSwaggerErrorResponse`, `getSwaggerRedirectResponse`, `AppAutoSchema`.
  - `pagination_conf.py`: `CustomPageNumberPagination`.
  - `enum_conf.py`: `AppBaseEnum`.
  - management commands: the boilerplate `seed_db` / `seed_users` were removed (2026-12-03). VaiPacs commands are listed in [backend/readme.md](../../readme.md) (updated 2026-12-03).
- `templates/emails/`: email templates (login MFA code, password reset; updated 2026-12-03).

## Shared helpers (`utils_common/`)
- `base_views.py`: `AdminBaseAPIView`, `PublicBaseAPIView`.
- `perm_utils.py`: `isAdminUser`, `IsAdminPerms`, `HasRequiredPerms`.
- `permission_catalogue.py`: `getPermissionCatalogue`, `getEffectivePerms`, `getEffectiveModules` (built from each app's `permission_modules`).
- `response_utils.py`: `getSuccessResponse`, `getErrorResponse`, `getNotFoundResponse`, `getValidationErrorResponse`.
- `exception_handler.py`: turns DRF exceptions into the response contract; JSON 404/500. `exception_utils.py`: `UnprocessableEntityError`.
- `swagger_utils.py`: `getSwaggerSuccessResponseSerializer`, `getSwaggerPaginatedResponseSerializer`, `getSwaggerQueryParamsSerializer`, `MessageResponseSerializer`, `NULLABLE_URL_FIELD`.
- `test_utils.py`: `assertSuccess`, `assertPaginated`, `assertError`, `assertValidationError`.
- `search_utils.py` (updated 2026-12-01):
  - `applySearch` (list search over columns, dates and choices; one filter per word);
  - `buildSearchQ` (a single Q, for single-valued columns only);
  - `parseSearchDate`.

## Apps
- `app_auth`:
  - `utils.py`: login helpers (`getUserDataForLogin`, `auditLogin`, `auditLoginFailed`), shared error responses (updated 2026-12-03).
  - `models_cache.py`: the one-time-code caches (login MFA, password reset) (updated 2026-12-03).
  - `management/commands/grant_full_admin_role`.
- `app_admin`: `utils.py` has the role grant guards (G1–G5) and `getListDiff`.
- `app_audit`:
  - `utils.py`: `recordAudit`, `getSnapshot`, `getChanges`, the purge.
  - `actions.py`: action constants.
  - `test_utils.py`: `assertAudited`, `assertNotAudited`, `assertNoSecretInAudit`.
- `app_receiver` (the demo external system; imports no core clinical app, guarded by `isolation_tests.py`) (updated 2026-12-01):
  - `hl7.py`: its own ER7 parser `parseOru`, `buildAck`, `unescapeHl7`, `Hl7ParseError`.
  - `utils.py`: `isAllowedShareUrl(url, kind)`, `fetchShared(url, kind)` (SSRF-safe fetch of the manifest or one DICOM; size and deadline caps; 404/410 → `link_expired`), `toCleanManifest`, `toCleanAnnotations`, `maskTokens`, `ReceiverAdminBaseAPIView` (no-store admin base) (updated 2026-12-03).
  - `v1_api/views/messages_views.py`: list, detail, `ReceiverManifestView`, `ReceiverInstanceView`. The image fetch runs here, on demand; there is no receiver task (updated 2026-12-03).
- `services/`: Celery tasks (email, DICOM processing, HL7 send) (updated 2026-12-03).

## Tests
- `conftest.py` fixtures: `create_user_and_client_for_test_case`, `api_client`, `login_user`, `create_new_test_user`.
- Guard tests:
  - `app_admin/v1_api/tests/admin_permissions_tests.py` (permissions);
  - `app_audit/coverage_tests.py` (audit);
  - `app_core/schema_tests.py` (API contract; a 200 may be `image/png`, `application/dicom`, `application/json` or `text/plain`, the receiver's HL7 ACK) (updated 2026-12-01; updated 2026-12-03);
  - `app_receiver/isolation_tests.py` (no `app_ris` / `app_imaging` / `app_report` / `app_exchange` import under `app_receiver/`) (updated 2026-12-01).

## Contract and docs
- `openapi/schema.yaml`: the committed API contract.
- `docs/getting-started.md`: prompts for engineers starting a product with an agent. `docs/roadmap.md`: phased work. `docs/frontend-integration.md` and `docs/frontend-bootstrap.md`: for frontend teams.
