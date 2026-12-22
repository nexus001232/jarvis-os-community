# Architecture

JARVIS OS Community separates transport checks, domain rules, persistence adapters, and the synthetic demo harness into small modules with narrow interfaces.

## Request Flow

1. **Browser UI (`frontend/app/dashboard.tsx`)** calls same-origin `/api/*` endpoints via `frontend/lib/api.ts`.
2. **Route gateway (`frontend/lib/gateway.ts`, `frontend/app/api/[...segments]/route.ts`)** validates `Host` (`127.0.0.1:3000`), `Origin`, `Sec-Fetch-Site`, path allowlists, content type, session cookie shape, and payload size (max 8 KiB) before forwarding to `http://127.0.0.1:8765`.
3. **Python HTTP API (`src/jarvis_os/api.py`)** enforces single-session authentication (`Session`), request origin/header checks, and domain validation before delegating to `TaskService` and `JobService`.
4. **Domain services (`src/jarvis_os/tasks.py`, `src/jarvis_os/jobs.py`)** implement task lifecycle rules, reminder validation, `Asia/Taipei` briefing scheduling, and failure classification independent of HTTP or SQL.
5. **Storage backends:**
   - **Synthetic demo (`frontend/tests/browser_fixture.py`):** In-memory `MemoryStore` wrapped in `DemoAPI`, which adds `"synthetic": true` to `/session`.
   - **Optional PostgreSQL (`src/jarvis_os/postgres.py`):** Parameterized SQL over the private `jarvis` schema defined in `migrations/`.

## Ambiguous Save Handling

A `POST /api/tasks` or `POST /api/reminders` request can succeed on the server while its HTTP response is lost. Subsequent reads can still omit the new item due to stale caches or the 20-reminder view cap.

- **Ambiguous failures (`status >= 500 || status < 400`, including network aborts):** The UI closes the editor immediately, refreshes lists, and displays `"Save outcome uncertain"` so operators do not submit a blind retry.
- **Explicit rejections (`4xx`):** The editor stays open with the validation alert so the operator can correct and resubmit.
- **Cross-tab logout:** Signing out broadcasts over same-origin storage/channel handling so sibling tabs clear cached views and return to sign-in.
- **Demo labeling:** Bound to `/api/session` (`synthetic: true`), independent of `/api/health`.

## Worker State Machine & Delivery Fence

`src/jarvis_os/worker.py` and `migrations/0002_create_jobs.sql` model reminders and morning briefings with explicit states: `queued`, `running`, `completed`, `failed`, and `canceled`.

- Claims use transactional row locking with a `lease_token` and `lease_until` deadline (`attempts` bounded to `0..3`).
- Before calling a delivery adapter, the worker records `delivery_started = true`.
- If a lease expires **before** `delivery_started`, the job may be reclaimed within the retry budget.
- If a lease expires **after** `delivery_started`, the job transitions to terminal `failed` with `last_error = 'delivery_uncertain'` to avoid automatic duplicate delivery.

## Optional PostgreSQL Schema

- `migrations/0001_create_tasks.sql`: `jarvis.tasks` with title constraints, `jarvis_runtime` column-scoped grants (no `DELETE`, no title `UPDATE`), and RLS enabled.
- `migrations/0002_create_jobs.sql`: `jarvis.jobs` and `jarvis.briefing_schedules` with state/lease/delivery check constraints, partial indexes for queued/leased scans, `jarvis_runtime` grants only, and RLS enabled.
- `src/jarvis_os/config.py`: Rejects non-`jarvis_runtime` logins, `libpq` service overrides, missing `sslmode=verify-full`, relative/group-writable CA paths, and group/world-readable runtime files.
- `src/jarvis_os/container_runtime.py`: Optional heartbeat helper for containerized worker execution; unused by the synthetic demo.

## Boundaries

- `frontend/tests/browser_fixture.py` serves fictional records only and returns `"synthetic": true` on `/session`.
- `scripts/run_demo.py` launches both servers on `127.0.0.1` with a minimal frontend environment allowlist and refuses startup if `frontend/.env*` exists.
- The community release intentionally omits live messaging transport, CLI account discovery, and deployment manifests.

The Executions tab reads authenticated GET /executions through the dashboard gateway. The demo uses SimulatedExecutionStore by default. An explicitly configured JARVIS_EXECUTION_DIR selects the read-only FilesystemExecutionStore.
