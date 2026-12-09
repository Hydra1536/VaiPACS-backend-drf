# Frontend bootstrap

This guide is for developers and AI agents starting the web frontend for this backend, in its own repo: a landing page, a public blog and an admin interface, all in **one app**.
It records what the backend provides (screens → endpoints → permissions, the auth flows) and gives the frontend repo its starting rules (§9) and roadmap (§8).

Read [frontend-integration.md](frontend-integration.md) first: it covers typed-client codegen (orval), the response and error rules, and `apiFetch`. This guide builds on it.

## 1. Choose a variant

| | **Next.js** (recommended) | **React only** (Vite SPA) |
|---|---|---|
| Public pages and blog | Server-rendered (SSR/ISR): fast first paint, full SEO, link previews | Rendered in the browser: search engines and link previews see little unless you add prerendering |
| Token storage | httpOnly cookies set by Next.js route handlers (BFF). JavaScript never sees a token | Access token in memory, refresh token in `localStorage` (readable by any XSS) |
| Hosting | Needs a Node server (Vercel, Docker, a VPS) | Static files (any CDN, S3, nginx) |
| Complexity | Higher: a server and client split, and route handlers | Lower: one client app |

Pick **Next.js** when the landing page and blog need search ranking or link previews. Pick **React only** when SEO doesn't matter (an internal tool), or when hosting must be static.
Everything below applies to both; sections marked **[Next.js]** or **[React]** apply to one only.

## 2. Stack (both variants)
- TypeScript (strict), Tailwind CSS + shadcn/ui, TanStack Query, react-hook-form + zod.
- API client: orval from the backend schema ([frontend-integration.md](frontend-integration.md) §3). Never hand-write request or response types.
- Rich-text editor for blog posts: TipTap (outputs HTML, which is what the backend stores).
- HTML sanitizer for rendering blog content: `isomorphic-dompurify` (Next.js) or `dompurify` (React).
- Tests: Vitest + Testing Library; Playwright for end-to-end tests of the auth flows.
- **[Next.js]** App Router. **[React]** Vite + React Router (data routers).

## 3. Routes and the endpoints behind them

### Public (no login)
| Route | Endpoints | Notes |
|---|---|---|
| `/` landing | `POST /support/v1/contact-us` (`name`, `email`, `message` required; `phone`, `company_name`, `hear_us`) | Show 422 field errors; 429 `throttled` → "try again later" |
| `/blog` | `GET /blog/v1/posts?page=&page_size=`, `GET /blog/v1/categories` | Published posts only, newest first. The list has no category or search filter (see §10) |
| `/blog/[slug]` | `GET /blog/v1/posts/{slug}` | 404 `not_found` → your 404 page. Each call adds one view |
| `/support` (optional) | `POST /support/v1/support-info` | |

Post fields for pages and SEO: `title`, `seo_title`, `meta_description`, `keywords`, `header_image_url`, `content` (**HTML: always sanitize before rendering**), `published_at`, `category`.

### Admin (`/admin/...`, logged-in admins only)
| Route | Endpoints | Module → action needed |
|---|---|---|
| `/admin/login` | see §4 | — |
| `/admin` dashboard | `GET /app-admin/v1/dashboard-summary` (blog counts only if the blog app is installed) | `dashboard` → `view` |
| `/admin/posts` | `GET/POST /blog/v1/admin/posts` (filters `status`, `category`, `search`), `GET/PUT/DELETE …/posts/{id}` | `blog_posts` → `view` / `create` / `edit` / `delete` |
| `/admin/categories` | `GET/POST /blog/v1/admin/categories`, `GET/PUT/DELETE …/{id}` | `blog_categories` → same actions |
| `/admin/media` | `GET/POST /blog/v1/admin/media` (multipart `file`), `GET/DELETE …/{id}` | `blog_media` → `view` / `create` / `delete` |
| `/admin/users` | `GET /app-admin/v1/users?search=`, `GET/DELETE …/users/{id}` | `users` → `view` / `delete` |
| `/admin/users/{id}/roles` | `PUT /app-admin/v1/users/{id}/roles` | `roles` → `assign` |
| `/admin/roles` | `GET /app-admin/v1/permissions` (the catalogue for the role editor), `GET/POST /app-admin/v1/roles`, `GET/PUT/DELETE …/roles/{id}` | `roles` → `view` / `create` / `edit` / `delete` |
| `/admin/audit` | `GET /audit/v1/admin/logs` (filters), `GET /audit/v1/admin/actions`, purge preview and purge | `audit_log` → `view` / `delete` |
| `/admin/inbox` | `GET /support/v1/admin/contact-us`, `DELETE …/{id}`, `GET /support/v1/admin/support-info` | `contact_messages`, `support_requests` |
| `/admin/profile` | `GET /auth/v1/user-basic-info`, `PUT …/user-update-name`, `POST …/upload-profile-image`, `PUT …/change-password` | any logged-in user |

The exact permission per operation is in the schema as `x-required-permissions`. The module and action names above are what `GET /auth/v1/user-permissions` returns in `modules`.

**Blog editor details**
- Upload images first (`POST /blog/v1/admin/media`, multipart). Insert the returned `file` URL into the editor HTML. Use the media `id` as the post's `header_image`.
- `slug` is required and must be unique: generate it from the title and let the user edit it. A duplicate comes back as a 422 field error.
- `status` is `draft` or `published` (`BlogPostStatusEnum`).

**Role editor details**
- The guard errors are expected UI states, not bugs. Show them as messages:
  - `permission_not_held`: you can only grant permissions you have;
  - `role_not_manageable`;
  - `cannot_change_own_roles`;
  - `not_an_admin`;
  - `role_name_taken`.
- Only offer the permissions the current user holds (from `user-permissions`), unless they are a superuser.

## 4. Auth flows

**Login** (`POST /auth/v1/login` with `{email, password}`) returns `data.status`:
- `success`: `access_token`, `refresh_token`, `user_type` and `email_verified` are present.
- `otp`: show a code screen. `data.platform` is `email` or `sms`. Submit `POST /auth/v1/login-otp-verify` with `{email, token}`; it returns the same result with `status: success`. Admins get this step only when the backend sets `ADMIN_MFA_ENABLE=true`.
- Errors: 401 `invalid_credentials` (one message for every failure); 403 `account_inactive`; 429 `throttled`.

**Google**
1. `GET /auth/v1/login/google?client_state=<random>` returns `data.login_url`. Store `client_state`, then send the browser to the URL.
2. The backend redirects to `FRONTEND_REDIRECT_URL` with `?status=success&code=…&state=…` or `?status=failed&msg=…`. Check that `state` matches.
3. `POST /auth/v1/google/exchange` with `{code}` within 60 seconds. It returns the same login result.

**Refresh:** on 401 `token_not_valid`, call `POST /auth/v1/refresh-tokens` with `{refresh_token}` and retry the request once.
- A failed refresh is a **422** with a `refresh_token` field error, not a 401. Treat any non-200 as "log out".
- The response contains both tokens; the refresh token doesn't rotate.

**Logout:** `POST /auth/v1/logout` with `{refresh_token}` revokes it. Then clear the local state. Changing or resetting the password also revokes refresh tokens.

**After login:** call `GET /auth/v1/user-permissions`. If `is_admin` is false, don't enter `/admin` (show "no access"). Refetch it after any 403 `permission_denied` and when the window regains focus. Roles can change during a session.

### [Next.js] Tokens in httpOnly cookies (BFF)
The browser never holds a token. All calls that need a login go through the Next.js server.

- **Route handlers** (`app/api/auth/*`, browser URLs `/auth/*`): `login`, `otp-verify`, `google/exchange`, `logout`.
  - Each calls the backend, then sets two cookies: `access` and `refresh`. Both are `httpOnly`, `Secure`, `SameSite=Lax`, `Path=/`.
  - It returns only `{status, platform}` or the error body to the browser, never the tokens.
- **Browser URLs = page URLs** (universal rule): the browser calls `/<page path>[/<id>][/<action>]` (e.g. `/worklist`, `/patients/{id}`, `/auth/login`), never `/api/...` or a backend path. Data calls send `X-BFF: 1`; `middleware.ts` rewrites them to the internal handlers under `app/api/` and returns 404 for direct `/api/...` requests. A server-side route table maps each browser route to its backend endpoint and is the allow-list; the client keeps typed calls through a type-only map (backend paths never reach the bundle). WebSockets follow the same rule.
- **Proxy** `app/api/[...path]/route.ts` (reached only through the rewrite):
  - forwards the method, query and body to `API_BASE_URL`, adding `Authorization: Bearer <access cookie>`;
  - on 401 `token_not_valid`, it refreshes with the refresh cookie, updates the cookies and retries once;
  - on a failed refresh, it clears both cookies and returns 401.
  - For multipart uploads, forward the raw body and the original `Content-Type`.
- **Client components:** call the page-shaped routes with `X-BFF: 1` and no token handling (the proxy does it).
- **Server components:** public pages call the backend directly with no token (`blogV1PostsList(...)`). Admin server components read the `access` cookie and pass it per call (never through the module-level `tokenStore`).
- `middleware.ts`: redirect `/admin/*` (except `/admin/login`) to `/admin/login` when there's no `refresh` cookie. This is only a UX shortcut; the backend still checks every call.
- **CSRF:** `SameSite=Lax` plus a check that the `Origin` header matches your site on every non-GET proxy request.
- The backend sees requests from your server, so `CORS_ALLOWED_ORIGINS` can stay empty for the BFF. Set `NUM_PROXIES` correctly on the backend so throttling and audit IPs aren't all your server's IP. Forwarding `X-Forwarded-For` from the proxy is part of phase 3.

### [React] Tokens in the browser
- Keep the access token in memory (`tokenStore` from frontend-integration.md). Keep the refresh token in `localStorage` so a reload keeps the session.
- This is readable by any XSS, so:
  - always sanitize blog HTML;
  - set a strict Content-Security-Policy;
  - never use `dangerouslySetInnerHTML` on unsanitized input.
- Backend settings: add your origin to `CORS_ALLOWED_ORIGINS`. Email verification and Google redirects need `ALLOWED_REDIRECT_ORIGINS` and `FRONTEND_REDIRECT_URL`.
- A route guard on `/admin/*` checks for a token and `is_admin`. As with Next.js, it's a UX shortcut only.

## 5. Permission-gated UI
- Build the admin menu from `modules`. Show a menu entry when its module has `view`; show buttons for `create`, `edit`, `delete` and `assign`. Superusers get every module.
- Never assume a permission from `user_type` or role names. Use `modules` only.
- If a 403 still happens (a role changed mid-session), refetch `user-permissions` and re-render. Don't log the user out.

## 6. Public blog rendering
- **[Next.js]**
  - List and detail pages are Server Components with `revalidate` (ISR, e.g. 60 s).
  - `generateMetadata` uses `seo_title` (fallback `title`), `meta_description`, `header_image_url` (Open Graph) and `keywords`.
  - `app/sitemap.ts` pages through `GET /blog/v1/posts`.
  - ISR serves cached pages, so the backend `views` count only grows when a page regenerates. Use analytics for real view counts.
- **[React]** Fetch on the client with TanStack Query. Set the title and meta per route (e.g. `react-helmet-async`). For SEO, add a prerender step at build time, or accept client-only rendering.
- Both: sanitize `content` and allow only the tags and attributes the editor produces. Add `loading="lazy"` to images.

## 7. Environment
| Variable | Variant | Purpose |
|---|---|---|
| `API_BASE_URL` | Next.js (server only) | Backend URL for route handlers and Server Components |
| `SITE_URL` | Next.js (server only, read at runtime) | The app's public origin(s), comma-separated; the BFF's CSRF origin check and Secure cookies (`https` = Secure). Replaces `NEXT_PUBLIC_SITE_URL` (updated 2026-12-05) |
| `VITE_API_BASE_URL` | React | Backend URL for the browser |
| `API_SCHEMA_URL` | both | Codegen input (the backend dev server's `/api/schema/`, or a path to `openapi/schema.yaml`) |

Backend values to set for the frontend: `FRONTEND_REDIRECT_URL` (e.g. `https://site/admin/login/google`), `ALLOWED_REDIRECT_ORIGINS`, and `CORS_ALLOWED_ORIGINS` (React only).

## 8. Roadmap for the frontend repo
Copy this into the frontend repo's `docs/roadmap.md`. Each phase gets its own detailed plan before any code (§9).

| # | Phase | Contents |
|---|---|---|
| 0 | Scaffold | Chosen variant, TypeScript strict, Tailwind + shadcn/ui, ESLint + Prettier, Vitest, Playwright; orval codegen + `apiFetch`; env validation; CI (lint, type-check, test, build) |
| 1 | Landing | Layout, header and footer, landing sections, contact form (422 / 429 handling), 404 and error pages |
| 2 | Public blog | List with pagination, detail by slug, sanitized HTML, SEO metadata, sitemap (Next.js: ISR) |
| 3 | Admin shell and auth | Login (password, OTP, Google), token handling per §4, logout, `user-permissions` context, permission-gated menu, route guard |
| 4 | Blog CMS | Posts (list with filters, TipTap editor, slug, status, header image), categories, media library |
| 5 | Users and roles | Users list and detail, delete; role editor from the catalogue; assign roles; guard errors as messages |
| 6 | Audit and inbox | Audit log with filters, the actions dropdown, purge with preview and password; contact and support inbox; dashboard |

## 9. Starter AGENTS.md for the frontend repo
Copy this as `AGENTS.md` in the frontend repo and fill in §6. §1 and §5 match the backend's rules.

````markdown
# AGENTS.md

<Next.js | React (Vite)> frontend for <project>: landing page, public blog, admin interface.

## 1. Workflow (mandatory)
- Work as a senior engineer: push back on risky or over-engineered requests, make the smallest change that solves the problem, never claim success without evidence.
- Questions: answer directly. Changes: investigate read-only, then propose a plan (Goal · Approach · Files · Risks · Tests · Out of scope · Questions) and wait for an explicit "proceed". "continue"/"next" means "show the next plan".
- Every phase or sub-step gets its own detailed plan before code. Approved multi-session plans go into `docs/roadmap.md`.
- Verify (§3), then report: Done / Files / Checks / Noticed, not changed.

## 2. Read before you touch
| Task touches | Read first |
|---|---|
| API calls, auth, permissions | backend `docs/frontend-integration.md` and `docs/frontend-bootstrap.md` |
| ongoing phased work | docs/roadmap.md |

## 3. Commands
```bash
pnpm install
pnpm dev
pnpm api:generate          # regenerate the client from the backend schema
pnpm lint && pnpm typecheck && pnpm test && pnpm build
pnpm test:e2e              # Playwright
```

## 4. Conventions
- All API calls go through the generated client (`src/api/generated`, never edited by hand) and `apiFetch`. No hand-written request or response types.
- Branch on error `code`, never on `msg`. Show 422 `errors` next to the form fields.
- Show or hide admin UI only from `user-permissions` `modules`. The backend enforces everything anyway.
- Sanitize all HTML from the API before rendering.
- [Next.js] Tokens live only in httpOnly cookies set by route handlers; client code never reads a token.
- Components: shadcn/ui primitives; forms: react-hook-form + zod; server state: TanStack Query.

## 5. Boundaries
- Ask first: adding or upgrading a dependency, changes to auth or token handling, CI or deploy changes, deleting files.
- Never: commit, push or open a PR unless asked; read or print `.env*` or secrets; edit generated client files; skip or loosen a test to make it pass; work around a missing backend endpoint with a hack (ask for the endpoint instead).

## 6. Project specifics
- Variant: <Next.js | React>. Backend repo: <url>. API base URL per env: <...>.
````

## 10. Known backend gaps for this frontend
Ask for these as backend changes, through the normal plan; don't work around them.
- `GET /blog/v1/posts` has no `category` or `search` filter, so category pages and blog search need a new optional query parameter (an additive change).
- **[React]** No httpOnly refresh-cookie option. If XSS exposure of the refresh token is unacceptable, the backend can add one (an auth change).
