# API conventions

## Views
- Base class by audience:
  - `AdminBaseAPIView` for admins. Declare `required_perms = {"GET": ["<app>.view_<model>"], ...}` for every method the view implements; an unmapped method is denied (403), even for superusers. The permission's action follows the method (GET → `view_`, POST → `add_`, PUT/PATCH → `change_`, DELETE → `delete_`) unless it's a listed exception in `admin_permissions_tests.py`.
  - The required permission is added to each admin operation's docs automatically (`AppAutoSchema`: a description line + `x-required-permissions`).
  - Add each permission to the app's `permission_modules` in `apps.py` (module key, label, actions). That's what roles can grant (`utils_common/permission_catalogue.py`).
  - `PublicBaseAPIView` for unauthenticated users (never return PII or lists of user-submitted data).
  - Plain `APIView` for logged-in users (JWT + `IsAuthenticated` are the defaults).
  - Both base classes live in `utils_common/base_views.py`; `IsAdminPerms` and `HasRequiredPerms` in `utils_common/perm_utils.py`.
  - One view serves one audience. An endpoint that is public for one method and admin for another is two views: public under `/<app>/v1/...`, admin under `/<app>/v1/admin/...`.
- Validate input with a serializer. A serializer used by one view only may be a nested class in that view.
- Missing object: `.filter(...).first()` then 404. Never a bare `.get()`.
- Use `F()` for counters, `select_related`/`prefetch_related` on lists, and paginate every list with `CustomPageNumberPagination`.
- URLs: `/<app-prefix>/v1/<kebab-name>`. Reverse names: `<app>:v1:<name>`.

## Response contract
```
200/201  { "msg": "...", "data": {...} }
200      { "count", "next", "previous", "results": [...] }   (lists)
422      { "msg": "Validation failed", "errors": { "<field>": ["..."] } }
4xx/5xx  { "msg": "...", "code": "not_found" }
204      empty body
```
- `data` is always present on success; it's `null` when there is nothing to return.
- Non-JSON bodies: image bytes (`image/png` for thumbnails; `application/dicom` for the original, streamed; updated 2026-12-03), the shared link's manifest (`application/json`), and the receiver inbox's HL7 ACK (`text/plain`, 200 `MSA|AA` and 400 `MSA|AR`). Its other errors (401, 413, 415, 429) stay `{msg, code}` (updated 2026-12-01).
- Build responses with `utils_common/response_utils.py`: `getSuccessResponse`, `getErrorResponse`, `getValidationErrorResponse`. Never invent shapes such as `{"error": ...}`.
- Raised DRF exceptions (`NotFound`, `PermissionDenied`, `ValidationError`, ...) are turned into these shapes by `utils_common/exception_handler.py`. Unknown URLs and crashes return JSON too.
- Document successes with `getSwaggerSuccessResponseSerializer(DataSerializer)` (`nullable=True` when `data` can be `null`), errors with `getSwaggerErrorResponse(description, msg, code)`, redirects with `getSwaggerRedirectResponse(description)` plus `REDIRECT_LOCATION_HEADER` in `parameters`.
- No inline response schemas: every JSON response is a serializer, so codegen gets a named type (`test_no_inline_response_schemas`).
- `app_core/schema_tests.py` fails if any documented 200/201 is not `{msg, data}` or paginated.
- Tests assert shapes with `utils_common/test_utils.py`: `assertSuccess`, `assertPaginated`, `assertError`, `assertValidationError`.

### Error codes
Frontends match on `code`, never on `msg` (messages may change). Codes are `snake_case` and never renamed in `v1`. Add new ones here.

| Status | `code` | Meaning |
|---|---|---|
| 400 | `parse_error` | Malformed request body |
| 400 | `hl7_parse_error` | Receiver inbox: the ER7 message can't be parsed. The body is an HL7 ACK with `MSA\|AR` (text), not JSON; the reason code is only logged (updated 2026-12-01) |
| 401 | `not_authenticated` | No access token |
| 401 | `authentication_failed` | Credentials rejected by an authenticator |
| 401 | `token_not_valid` | Access token invalid or expired: refresh it |
| 401 | `invalid_credentials` | Login: unknown email or wrong password (one response) (updated 2026-12-03) |
| 401 | `receiver_key_invalid` | Receiver inbox: missing or wrong `X-Receiver-Key`, or no key configured on the server (fail closed); audited as a failed `receiver.message_received` (updated 2026-12-01) |
| 403 | `permission_denied` | Logged in but not allowed |
| 403 | `account_inactive` | Account deactivated |
| 403 | `permission_not_held` | Roles: granting a permission you don't hold |
| 403 | `role_not_manageable` | Roles: the role has permissions you don't hold, or the user is a superuser |
| 403 | `cannot_change_own_roles` | Roles: you can't change your own roles |
| 403 | `not_author` | Annotations: only the author can edit or delete; reports: only the draft's author can save or sign (updated 2026-12-01) |
| 404 | `not_found` | Object or URL doesn't exist; the share link (`/exchange/v1/shared/<token>` and `.../instances/<n>`): the same response for a malformed, unknown or expired token or an unknown image n (updated 2026-12-03) |
| 404 | `invalid_otp` | One-time code (login MFA step, password reset) wrong, expired or used up (updated 2026-12-03) |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 409 | `email_taken` | Email already registered (staff create) (updated 2026-12-03) |
| 409 | `mrn_taken` | Patient create/edit: MRN already registered (case-insensitive) |
| 409 | `order_not_cancellable` | Order cancel: order is not Scheduled |
| 409 | `edit_conflict` | Order cancel or PATCH (priority, reading physician), study complete or reopen, annotation edit: stale `version` (someone else changed it) (updated 2026-12-03) |
| 409 | `priority_locked` | Order PATCH: priority change on an order that is not scheduled, exam begun or ready to read (added 2026-12-03) |
| 409 | `patient_mismatch` | Mismatch attach: the order's patient MRN differs from the header PatientID of the unmatched study (added 2026-12-03) |
| 409 | `role_name_taken` | Roles: name already used (case-insensitive) |
| 409 | `order_cancelled` | Imaging: upload to a cancelled order, Mismatch attach to one; export selection PUT on a cancelled order (updated 2026-12-03) |
| 409 | `series_locked` | Imaging: upload, delete, reopen or comparison change after the report is signed (updated 2026-12-01) |
| 409 | `expected_series_missing` | Imaging: mark complete while an expected series is untagged or has no ready image; body adds `details.missing` (labels) (updated 2026-12-03) |
| 409 | `slot_taken` | Imaging: series tag PATCH with a slot another series of the study already has (updated 2026-12-03) |
| 409 | `report_signed` | Reports: save or sign a report that is already signed; add an addendum instead (updated 2026-12-01) |
| 409 | `report_not_signed` | Reports: addendum on a draft; dispatch preview or send before signing (updated 2026-12-01) |
| 409 | `dispatch_in_progress` | Dispatch send or retry while a send of the study is pending or sent (updated 2026-12-01) |
| 409 | `already_dispatched` | Dispatch: this report version was already acknowledged; add an addendum to send a correction (updated 2026-12-01) |
| 409 | `dispatch_not_failed` | Dispatch retry: the dispatch isn't `failed` (updated 2026-12-01) |
| 409 | `idempotency_conflict` | Order create: the `Idempotency-Key` was used with a different body; dispatch: it was used for another study (updated 2026-12-01) |
| 409 | `images_not_complete` | Reports: sign before the images are marked complete (order not `ready_for_read`) (updated 2026-12-01) |
| 410 | `link_expired` | Demo receiver: reading a message's shared images after the sender's link expired (the sender answers 404) (added 2026-12-03) |
| 413 | `file_too_large` | Imaging: upload over `DICOM_MAX_FILE_MB` (updated 2026-12-01) |
| 413 | `message_too_large` | Receiver inbox: HL7 body over 1 MB (updated 2026-12-01) |
| 415 | `unsupported_media_type` | Wrong `Content-Type` (receiver inbox: not `application/hl7-v2` or `text/plain`, updated 2026-12-01) |
| 422 | `cannot_delete_self` | Admin tried to delete their own account |
| 422 | `not_an_admin` | Roles can only be given to admins |
| 422 | `unprocessable_entity` | Request understood but refused (no field errors) |
| 422 | `invalid_dicom` | Imaging upload or import: not a DICOM Part 10 file with `DICM` at byte 128, or no readable SeriesInstanceUID (updated 2026-12-03) |
| 422 | `nothing_to_complete` | Imaging: mark complete with no ready image (updated 2026-12-01) |
| 422 | `comparison_patient_mismatch` | Imaging: comparison link to a study of another patient (updated 2026-12-01) |
| 422 | `comparison_not_prior` | Imaging: comparison link to the study itself, a later or cancelled study, or one with no ready image (updated 2026-12-01) |
| 422 | `template_not_found` | Reports: first save with an unknown or inactive template, or one for another procedure (updated 2026-12-01) |
| 422 | `comparison_not_linked` | Export selection: `comparison_items` but the study has no linked comparison study (updated 2026-12-01) |
| 422 | `burned_in_image` | Export selection PUT or dispatch send: an image flagged burned-in (`burned_in=yes`); the dispatch preview lists it in `blockers` instead (updated 2026-12-03) |
| 422 | `nothing_selected` | Dispatch send: no current-study image selected; the preview lists it in `blockers` (updated 2026-12-03) |
| 422 | `expected_series_not_selected` | Removed (updated 2026-12-04): any series may be sent; a send still needs >= 1 image (`nothing_selected`) |
| 422 | `attestation_required` | Dispatch send without `attest_no_identifiers: true` (updated 2026-12-01) |
| 429 | `throttled` | Rate limit hit; see the `Retry-After` header |
| 500 | `server_error` | Unexpected error (logged) |
| 500 | `pseudonym_exhausted` | Dispatch preview or send: no free pseudonym or export accession after 10 tries (logged) (updated 2026-12-01) |
| 502 | `link_fetch_failed` | Demo receiver: the sender's share link couldn't be read (timeout, 5xx, wrong type, invalid manifest or DICOM); the reason code is only logged (added 2026-12-03) |
| 503 | `service_unavailable` | `/health/ready` only: database or Redis down (body also has `data` per component) |

Instance reject reasons (`reject_reason`, shown per file) are not HTTP codes. They are listed in [LLD §5](../../../docs/system-design-low-level.md#5-error-codes).

## List search (updated 2026-12-01)
- Use `applySearch(queryset, term, ...)` from `utils_common/search_utils.py` for every list search box. Do not write new `icontains` chains.
  - It runs one `filter()` per word, so with a multi-valued join (such as `groups__name`) each word may match a different related row.
  - `buildSearchQ` returns a single Q and is only safe for single-valued columns. (updated 2026-12-01)
- Every word of `q` must match some column (AND over words, OR over columns). Matching is contains and case-insensitive.
- Pass date columns as `date_fields` (DateTime columns as `<field>__date`). The helper reads day-first dates, a year (1900–2100), or a month and year.
- Pass choice columns as `choice_fields` as `(field, {value: label})`. An exact label or value match wins over a partial one.
- Never log or audit the search text. Audit only `has_query` and the result count.
- Current lists: patients `q` (2–80), worklist `q` (2–80; includes the RIS number, updated 2026-12-01; the reading physician name and the Sectra status words, updated 2026-12-03), Mismatch worklist `q` (2–80, added 2026-12-03), users `search` (up to 80, blank allowed).

## Orders, procedures and series (updated 2026-12-01)
- `POST /ris/v1/admin/orders` takes an optional `procedure` from `ProcedureEnum` (`mri_brain_stroke` default, `mri_brain_routine`, `ct_head`, `xray_chest`, `mri_spine`); unknown → 422. New procedures are a code change (`ProcedureEnum`, `PROCEDURE_LABELS`, `PROCEDURE_SERIES`, a template migration, `ENUM_NAME_OVERRIDES["SlotEnum"]`).
- Order detail, worklist rows and the study overview carry `ris_number` (`RIS-000123`). The study overview also carries `procedure` and `procedure_label`. The RIS number is PHI like the accession: never in audit rows or logs.
- Never assume 6 series. The expected series come from `PROCEDURE_SERIES[order.procedure]`; the study's own series are the uploaded ones (`display_order`), each tagged with a slot or untagged (updated 2026-12-03). Validate slot input against `SERIES_SLOTS`, then against the procedure's slots, then against the study's other tags (`slot_taken`).

## Docs and frontend contract
- Document every endpoint with `extendSchema` (`app_conf/swagger_conf.py`; drf-spectacular's `extend_schema` plus the common errors). Status codes, shapes and pagination must match the real behaviour.
  - Query params: `parameters=[QuerySerializer]`. A `SerializerMethodField` needs a return type hint or `@extend_schema_field`.
  - The schema must generate with zero warnings (`app_core/schema_tests.py`). Check with `poetry run python manage.py spectacular --validate --fail-on-warn --file /dev/null`.
  - In DEBUG: `/api/schema/` (YAML; `?format=json`), `/api/docs/` (Swagger UI), `/api/redoc/`.
- Frontend teams generate typed clients from the schema: see `docs/frontend-integration.md`.
- **Contract file:** `openapi/schema.yaml` is committed. After any API change, run `poetry run python manage.py spectacular --file openapi/schema.yaml` and commit the file in the same PR.
  - `test_committed_schema_is_up_to_date` fails if the file is stale (the `info` block is ignored).
  - CI job `api-contract` runs `oasdiff breaking` (base branch vs PR) and fails on breaking changes: removed or renamed fields and endpoints, changed types or status codes, request fields that became required.
  - For an intended breaking change agreed with the frontend, add the PR label `api-breaking-approved`; the job then only reports. Breaking changes still go to v2 by default.
  - One-time setup per new GitHub repo: `gh label create api-breaking-approved --description "Intended API breaking change, agreed with the frontend" --color D93F0B`.
- **Additive** changes (new endpoint, new optional field) are fine in `v1`.
- **Breaking** changes (remove, rename, change a type or status code) go into `v2_api/`, and `v1` gets a deprecation note.
- Every plan and PR that touches the API includes an **API changes** section the frontend team can read on its own: endpoint, before → after, and whether it's breaking.
- Never rename response fields for style. The frontend depends on them.
