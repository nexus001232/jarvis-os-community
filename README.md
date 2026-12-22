# JARVIS OS Community

A loopback operations control center for tasks, reminders, background job outcomes, and daily briefing schedules, backed by shared Python services and a reproducible in-memory synthetic demo.

![JARVIS Control Center desktop overview](docs/desktop.png)

[Mobile overview](docs/mobile.png) · [Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [Third-party notices](THIRD_PARTY.md)

## Scope & Boundaries

This community edition exports the Control Center frontend, core Python API/domain services, PostgreSQL migrations, tests, and a synthetic loopback launcher.

- **Included:** Next.js dashboard, same-origin route gateway, loopback Python HTTP API, task/job/worker state rules, optional PostgreSQL schema and role checks, and an in-memory demo fixture with zero external services.
- **Excluded:** Private repository history, internal roadmaps and context notes, personal application trackers, live messaging adapters, deployment infrastructure, credentials, and prebuilt binaries.
- **License:** First-party community source is released under the [MIT License](LICENSE). Separately installed dependencies keep their own licenses; see [THIRD_PARTY.md](THIRD_PARTY.md).

## Quick Start (Synthetic Demo)

Requires Python 3.14+ and Node.js 22.13+. No database, Telegram bot, or external credentials are required.

```bash
python3 -m venv .venv
cd frontend && npm ci && cd ..
.venv/bin/python -B scripts/run_demo.py
```

Open `http://127.0.0.1:3000` and sign in with the public synthetic key:

```text
aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
```

Useful launcher flags:

- `.venv/bin/python -B scripts/run_demo.py --check` — read-only preflight (Python version, files, ports, `frontend/.env*` guard).
- `.venv/bin/python -B scripts/run_demo.py --api-only` — start only the loopback fixture API on `127.0.0.1:8765`.
- `.venv/bin/python -B scripts/run_demo.py --prod` — serve a previously built Next.js bundle (`cd frontend && NEXT_TELEMETRY_DISABLED=1 npm run build`).

The synthetic demo runs in memory, labels every section `"Demo · Fictional data · No messages sent"` via `/api/session`, and sends no external requests or messages.

## Architecture

```mermaid
flowchart LR
    B[Browser] --> UI[Next.js Control Center]
    UI --> GW[Same-origin Route Gateway]
    GW --> API[Loopback Python API]
    API --> SVC[Task and Job Services]
    SVC --> MEM[In-memory Demo Fixture]
    SVC -. optional .-> PG[PostgreSQL + RLS]
```

| Path | Responsibility |
| --- | --- |
| `src/jarvis_os/api.py` | Loopback HTTP API, single revocable session, validation, and JSON responses |
| `src/jarvis_os/tasks.py` | Task invariants and store protocol |
| `src/jarvis_os/jobs.py` | Reminder and `Asia/Taipei` briefing rules, job states, and failure codes |
| `src/jarvis_os/worker.py` | Claim/lease loop with `delivery_started` fence for uncertain delivery |
| `src/jarvis_os/postgres.py` | Optional PostgreSQL stores using parameterized SQL |
| `src/jarvis_os/config.py` | Owner-only runtime file parsing and strict TLS DSN checks |
| `migrations/` | Versioned schema migrations with restricted `jarvis_runtime` grants and RLS |
| `frontend/lib/gateway.ts` | Host, `Origin`, `Sec-Fetch-Site`, cookie, and body-size enforcement |
| `frontend/app/dashboard.tsx` | Dashboard UI, cross-tab logout broadcast, and ambiguous-save handling |
| `frontend/tests/browser_fixture.py` | Synthetic in-memory API fixture used by the demo and Playwright suite |
| `scripts/run_demo.py` | Sanitized loopback launcher with graceful shutdown |

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for state transitions and data boundaries.

## Verified Engineering Guarantees

- **Strict loopback gateway:** Rejects unexpected `Host`, non-same-origin writes, invalid `Sec-Fetch-Site`, malformed/duplicate session cookies, and bodies over 8 KiB (`no-store` responses).
- **Single revocable session:** One active in-memory session (`HttpOnly`, `SameSite=Strict`, rotated on login, invalidated on logout) with same-origin sign-out clearing other open tabs.
- **Ambiguous-save protection:** Closes the task/reminder editor and surfaces `"Save outcome uncertain"` on `>= 500`, `< 400`, or network errors — including when a 20-row reminder cap or stale list read hides a committed insert. Explicit `4xx` rejections keep the editor open for correction.
- **Session-bound demo labeling:** Reads `synthetic` from `/api/session` so a failed `/api/health` (`503`) cannot remove demo warnings.
- **Crash-recovery delivery fence:** Workers persist `delivery_started` before sending; expired leases after that marker become terminal `delivery_uncertain` rather than auto-retrying.
- **Least-privilege SQL schema:** Optional migrations grant column-scoped access to `jarvis_runtime` only, with RLS enabled and no public/anonymous grants.

## Verification

### Backend (synthetic stdlib core — zero external packages)

```bash
env PYTHONPATH=src python3 -B -m unittest \
  tests.test_tasks tests.test_jobs tests.test_dashboard_api tests.test_demo_loopback -v
```

### Backend (full suite with optional PostgreSQL dependency)

Install `psycopg[binary]` (`python3 -m pip install '.[postgres]'`), then run:

```bash
env PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests -v
```

`tests/check_postgres_jobs.py` and `tests/check_postgres_roles.sql` are opt-in checks for an approved disposable PostgreSQL database and are not executed by default.

### Frontend & Playwright

```bash
cd frontend
npm test
npm run lint
npm run typecheck
NEXT_TELEMETRY_DISABLED=1 npm run build
npm run test:browser
```

`npm run test:browser` starts `frontend/tests/browser_fixture.py` using `../.venv/bin/python` and `next dev` on loopback, then runs the Chrome Playwright suite (including `@axe-core/playwright` accessibility checks).

## Known Limitations

- **Loopback demo only:** No public hosting hardening, multi-user accounts, or TLS termination are included.
- **No server-side write idempotency:** Closing the editor prevents blind UI retries after ambiguous responses, not a separately initiated duplicate request.
- **Optional live integrations unverified here:** PostgreSQL persistence (`migrations/`, `postgres.py`) and external message delivery are outside the synthetic demo runtime.
- **Fixed timezone:** Display and briefing scheduling use `Asia/Taipei` (`UTC+08:00`).

## Security

See [docs/SECURITY.md](docs/SECURITY.md) for the loopback threat model, secret isolation rules, and PostgreSQL privilege boundaries. Do not enter real personal or production credentials into the synthetic demo.

The [Executions tab](docs/executions-sim.png) displays synthetic receipt status and integrity checks. The API also supports a local read-only receipt directory. See the architecture and security guides before selecting it.
