# Frontend integration

For frontend engineers building a web or mobile client against this backend, in their own repo.
You generate a typed client from the backend's OpenAPI schema instead of writing API calls by hand.
When the API changes, you regenerate, and the compiler shows what to fix.

The VaiPacs web app runs on Node 24 (`frontend/.nvmrc`) (updated 2026-12-05).

Tested on 2026-10-05 against this repo's schema with orval 8.40.0 (Node 22.23), TypeScript 5,
@tanstack/react-query 5, openapi-typescript 7.13.0, openapi-fetch 0.17.0, and
openapi-generator 7.25.0 `dart-dio` (Dart 3.13).

## 1. Where the schema comes from

Generate from the backend **dev server**:

| What | URL (dev server, `APP_DEBUG=True`) |
|---|---|
| Schema (OpenAPI 3, YAML) | `http://localhost:8000/api/schema/` (`?format=json` for JSON) |
| Browsable docs | `http://localhost:8000/api/docs/` (Swagger UI), `/api/redoc/` |

- Point codegen at it with `API_SCHEMA_URL` (examples below), using your local backend or a shared dev server.
- These URLs exist **only when DEBUG is on**. Production has no schema endpoint, so never generate from production.
- The same schema is committed in the backend repo as `openapi/schema.yaml`. CI keeps it identical to the code. Use it when no dev server is available (CI, offline), or to pin a release tag for a mobile build.

## 2. Rules every client must follow

**Success**
- `{"msg": "...", "data": ...}`. `data` is always present (`null` when there's nothing to return).
- Paginated lists: `{"count", "next", "previous", "results"}`, with query params `?page=` and `?page_size=`.
- 204 has no body.

**Errors**
- 422: `{"msg": "Validation failed", "errors": {"field": ["message", ...]}}`. Show the messages next to the form fields.
- Any other error: `{"msg", "code"}`. **Branch on `code`, never on `msg`**; `msg` is for display and can change. Common codes:

| Status | `code` | Meaning |
|---|---|---|
| 401 | `not_authenticated` | No access token |
| 401 | `token_not_valid` | Access token invalid or expired: refresh it |
| 401 | `invalid_credentials` | Login: wrong email or password |
| 401 | `invalid_code` | Google login code invalid, expired or used |
| 403 | `permission_denied` | Logged in but not allowed |
| 403 | `account_inactive` | Account deactivated |
| 404 | `not_found` | Object or URL doesn't exist |
| 409 | `email_taken` / `phone_taken` | Already registered |
| 429 | `throttled` | Too many requests; wait for the `Retry-After` header |
| 500 | `server_error` | Unexpected error |

The full list is in the backend repo, in `docs/agents/api.md` ("Error codes").

**Auth**
- Send `Authorization: Bearer <access_token>` on authenticated requests.
- On **401 `token_not_valid`**:
  1. Call `POST /auth/v1/refresh-tokens` with `{"refresh_token": "..."}`, and save the new `data.access_token`.
  2. Retry the original request **once**.
  3. If the refresh fails, log the user out.
- Login endpoints return `data.status`:
  - `success`: `access_token`, `refresh_token`, `user_type` and `email_verified` are present.
  - `otp`: show the OTP screen. `platform` is `email` or `sms`; then call `POST /auth/v1/login-otp-verify`.
- Google login:
  1. `GET /auth/v1/login/google?client_state=<yours>` returns `data.login_url`. Redirect the browser there.
  2. Google returns to the backend, which redirects to your frontend URL with `?status=success&code=<one-time code>&state=<client_state>`, or with `?status=failed&msg=...`.
  3. Within 60 seconds, `POST /auth/v1/google/exchange` with `{"code": "..."}`. It returns the same login result as above.

**Permissions in the UI (admin area)**
- Call `GET /auth/v1/user-permissions` after login and when the app loads. It returns `is_superuser`, `is_admin`, `roles`, `permissions` (flat, e.g. `"app_blog.change_blogpost"`) and `modules` (grouped, e.g. `{"blog_posts": ["view", "edit"]}`).
- Use it only to show or hide menus and buttons: `modules.blog_posts?.includes("edit")`. The API checks every request anyway.
- Roles can change while the user is logged in: refetch after a 403 `permission_denied` and whenever the admin UI regains focus.
- Each admin operation in the schema lists what it needs in `x-required-permissions` (and in its description).

**Audit log screen (admin)**
- `GET /audit/v1/admin/logs` with filters `actor`, `actor_email`, `action` (exact, or a prefix like `role.`), `category`, `status`, `target_type`, `target_id`, `created_after`, `created_before` (ISO date or datetime). Fill the action dropdown from `GET /audit/v1/admin/actions`.
- Purge: show `GET /audit/v1/admin/logs/purge-preview?older_than_days=365` (the count), then `POST /audit/v1/admin/logs/purge` with `{older_than_days, password}`. Less than 365 days or a wrong password → 422 field errors. Only show the button if `modules.audit_log` includes `"delete"`.

**Types**
- The schema has separate **input** types (`XRequest`, e.g. `BlogPostRequest`) and **output** types (`X`). Send the `Request` type and read the other.
- Enums have stable names, e.g. `BlogPostStatusEnum` and `LoginResultStatusEnum`.
- `nullable` fields can be `null`. Optional fields can be missing.

## 3. React, Next.js, React Native: orval (recommended)

orval generates typed functions and TanStack Query hooks for every endpoint. Requires **Node ≥ 22.18**.

```bash
npm i @tanstack/react-query
npm i -D orval typescript
```

`orval.config.ts`:
```ts
import { defineConfig } from "orval";

export default defineConfig({
  api: {
    input: process.env.API_SCHEMA_URL ?? "http://localhost:8000/api/schema/",
    output: {
      mode: "tags-split",
      target: "src/api/generated",
      schemas: "src/api/generated/model",
      client: "react-query",
      httpClient: "axios", // request-config style; apiFetch below still uses fetch, no axios needed
      override: {
        mutator: { path: "src/lib/apiFetch.ts", name: "apiFetch" },
      },
    },
  },
});
```

`package.json`: `"api:generate": "orval --config orval.config.ts"`. Add `src/api/generated` to the lint/format ignore lists.

`src/lib/apiFetch.ts`: every generated call goes through this. It returns the success body and throws `ApiError` for every error:
```ts
// Every generated call goes through here: base URL, bearer token,
// refresh-on-401 and typed errors. Returns the success body ({msg, data} or a page).
const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string | undefined, // branch on this, never on the message
    message: string,
    public errors?: Record<string, string[]>, // 422 field errors
  ) {
    super(message);
  }
}

// orval types every hook's `error` as this
export type ErrorType<_E> = ApiError;
export type BodyType<B> = B;

// Replace with your storage (httpOnly cookies via a BFF, SecureStore on React Native, ...).
export const tokenStore = {
  access: null as string | null,
  refresh: null as string | null,
};

type RequestConfig = {
  url: string;
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  params?: Record<string, unknown>;
  data?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
};

async function refreshAccessToken(): Promise<boolean> {
  if (!tokenStore.refresh) return false;
  const res = await fetch(`${API_BASE_URL}/auth/v1/refresh-tokens`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: tokenStore.refresh }),
  });
  if (!res.ok) return false;
  tokenStore.access = (await res.json()).data.access_token;
  return true;
}

// `options` lets a call add headers: useX({ request: { headers: {...} } })
export async function apiFetch<T>(
  config: RequestConfig,
  options?: { headers?: Record<string, string> },
): Promise<T> {
  const query = new URLSearchParams(
    Object.entries(config.params ?? {})
      .filter(([, value]) => value !== undefined && value !== null)
      .map(([key, value]) => [key, String(value)]),
  ).toString();
  const isForm = config.data instanceof FormData; // file uploads
  // fetch must set the multipart boundary itself: drop the generated Content-Type
  const headers = Object.fromEntries(
    Object.entries({ ...config.headers, ...options?.headers }).filter(
      ([name]) => !(isForm && name.toLowerCase() === "content-type"),
    ),
  );
  const send = () =>
    fetch(`${API_BASE_URL}${config.url}${query ? `?${query}` : ""}`, {
      method: config.method,
      signal: config.signal,
      headers: {
        ...(isForm || config.data === undefined ? {} : { "Content-Type": "application/json" }),
        ...headers,
        ...(tokenStore.access ? { Authorization: `Bearer ${tokenStore.access}` } : {}),
      },
      body: isForm ? (config.data as FormData) : config.data === undefined ? undefined : JSON.stringify(config.data),
    });

  let res = await send();
  if (res.status === 401) {
    const body = await res.clone().json().catch(() => ({}));
    if (body.code === "token_not_valid" && (await refreshAccessToken())) {
      res = await send(); // retry once with the new access token
    }
  }

  const body = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    throw new ApiError(res.status, body?.code, body?.msg ?? res.statusText, body?.errors);
  }
  return body as T;
}
```

Using the generated hooks:
```tsx
import { useBlogV1PostsList } from "@/api/generated/blog-public/blog-public";
import { useAuthV1LoginCreate } from "@/api/generated/auth/auth";
import { tokenStore } from "@/lib/apiFetch";

export function Posts() {
  const { data, isLoading, error } = useBlogV1PostsList({ page: 1, page_size: 10 });
  if (isLoading) return <p>Loading…</p>;
  if (error) return <p>{error.message}</p>; // error is ApiError
  // paginated: {count, next, previous, results}
  return <ul>{data?.results.map((post) => <li key={post.id}>{post.title}</li>)}</ul>;
}

export function useLogin() {
  return useAuthV1LoginCreate({
    mutation: {
      onSuccess: (body) => {
        // body = {msg, data}; data.status says which fields are present
        if (body.data.status === "success") {
          tokenStore.access = body.data.access_token ?? null;
          tokenStore.refresh = body.data.refresh_token ?? null;
        } else {
          // "otp": show the OTP screen (body.data.platform is email or sms)
        }
      },
      onError: (error) => {
        if (error.code === "invalid_credentials") { /* "wrong email or password" */ }
        if (error.status === 422) { /* error.errors: field -> messages */ }
      },
    },
  });
}
```

Hook and function names come from the backend's operation IDs (`blog_v1_posts_list` → `useBlogV1PostsList` / `blogV1PostsList`). Generated files are grouped by the backend's Swagger tags.

**Next.js**
- In Server Components and route handlers, call the plain functions (`await blogV1PostsList({ page: 1 })`), not the hooks.
- `tokenStore` is module state, which on the server is shared between requests. Server-side, pass the user's token per call (`blogV1PostsList(params, { headers: { Authorization: `Bearer ${token}` } })`), and keep `tokenStore` for client components.
- Prefer httpOnly cookies set by a Next.js route handler over storing tokens in `localStorage`.

**React Native:** same config and mutator. Store tokens in `expo-secure-store` or Keychain/Keystore. Set `NEXT_PUBLIC_API_BASE_URL` (or rename it) to your device-reachable backend URL, e.g. `http://10.0.2.2:8000` on the Android emulator.

### Lighter alternative: openapi-typescript + openapi-fetch
Types only, no hooks, a very small runtime. Pick this if you don't use TanStack Query.
```bash
npm i openapi-fetch && npm i -D openapi-typescript typescript
npx openapi-typescript ${API_SCHEMA_URL:-http://localhost:8000/api/schema/} -o src/api/schema.d.ts
```
In the VaiPacs web app (`frontend/`), skip the commands above: `npm run api:generate` reads `../backend/openapi/schema.yaml` and writes `src/lib/api/schema.d.ts` (updated 2026-12-05).
```ts
import createClient from "openapi-fetch";
import type { paths } from "@/api/schema";

const api = createClient<paths>({ baseUrl: process.env.NEXT_PUBLIC_API_BASE_URL });

const { data, error, response } = await api.POST("/auth/v1/login", {
  body: { email, password },
});
if (error) {
  // error is the typed error body: {msg, code} or {msg, errors}; branch on response.status / error.code
} else {
  data.data.status; // "success" | "otp"
}
```
Add the bearer token and refresh-on-401 with openapi-fetch middleware (`api.use({ onRequest, onResponse })`), following the rules in section 2.

## 4. Flutter: OpenAPI Generator `dart-dio`

Run the generator through Docker, so there's no Java install:
```bash
docker run --rm -v "$PWD":/local openapitools/openapi-generator-cli:v7.25.0 generate \
  -i ${API_SCHEMA_URL:-http://host.docker.internal:8000/api/schema/} \
  -g dart-dio -o /local/packages/api_client \
  --additional-properties=pubName=api_client
cd packages/api_client && dart pub get && dart run build_runner build --delete-conflicting-outputs
```
- From inside Docker, your machine's dev server is `host.docker.internal`, not `localhost`.
- Add it to the app as a path dependency: `api_client: { path: packages/api_client }`.
- The generated code builds cleanly. `dart analyze` only reports unused imports in generated files; exclude `packages/api_client` from your analyzer.

Usage: one `Dio` with an interceptor that follows the rules in section 2. This is a sketch to adapt (`tokenStore` and `refreshAccessToken` are yours); unlike the TypeScript code above, it wasn't compiled in the test run:
```dart
final dio = Dio(BaseOptions(baseUrl: apiBaseUrl));
dio.interceptors.add(InterceptorsWrapper(
  onRequest: (options, handler) {
    final token = tokenStore.access;
    if (token != null) options.headers['Authorization'] = 'Bearer $token';
    handler.next(options);
  },
  onError: (e, handler) async {
    final body = e.response?.data;
    final isExpired = e.response?.statusCode == 401 &&
        body is Map && body['code'] == 'token_not_valid' &&
        e.requestOptions.extra['retried'] != true;
    if (isExpired && await refreshAccessToken()) {   // POST /auth/v1/refresh-tokens
      final retry = e.requestOptions..extra['retried'] = true;
      retry.headers['Authorization'] = 'Bearer ${tokenStore.access}';
      return handler.resolve(await dio.fetch(retry)); // retry once
    }
    handler.next(e); // read body['code'] / body['errors'] where you catch DioException
  },
));
final api = ApiClient(dio: dio);
final posts = (await api.getBlogPublicApi().blogV1PostsList(page: 1)).data; // {count, next, previous, results}
```

## 5. When the API changes

- **Additive changes** (new endpoint, new optional field) can ship at any time. Regenerate to use them.
- **Breaking changes** (removed or renamed field, changed type or status code, newly required input) go to a new version (`/…/v2/…`) by default. In the rare agreed exception, the backend PR has the label `api-breaking-approved` and a release note naming the endpoints and before → after.
- Backend CI fails any unapproved breaking change, so the contract can't change silently.
- After pulling backend changes: regenerate, run the type-check (`tsc --noEmit` / `dart analyze`) and fix what the compiler flags.

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| Codegen can't reach `/api/schema/` | The backend must run with `APP_DEBUG=True`. From Docker use `host.docker.internal`. Without a server, use `openapi/schema.yaml` from the backend repo. |
| `Map.groupBy is not a function` (orval) | Node is too old: use Node ≥ 22.18. |
| Types look stale | Regenerate. The dev server may be on an older backend branch. |
| File upload fails with 4xx/415 | Send `FormData`, and let `fetch` set `Content-Type` (the mutator above already does). |
| 401 loop | The refresh token expired or was revoked (password change or reset revokes it): log the user out. |
| `XRequest` vs `X` types | Send `XRequest`, read `X` (section 2). |
