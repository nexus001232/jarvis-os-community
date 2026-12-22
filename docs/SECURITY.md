# Security

## Intended Operating Boundary

JARVIS OS Community is designed for **loopback-only** execution (`127.0.0.1:3000` and `127.0.0.1:8765`).

- Do **not** expose either port directly to the public internet or a shared LAN.
- The synthetic demo uses a hardcoded public key (`"a" * 64`) and in-memory fictional data. Never enter real credentials or personal information into the demo.

## Gateway & Session Controls

- `frontend/lib/gateway.ts` enforces exact `Host: 127.0.0.1:3000`, `Origin` checks on writes, `Sec-Fetch-Site` restrictions (`same-origin` or `none`), an explicit route allowlist, `application/json` content type on writes, an 8 KiB body cap, single valid 64-hex session cookie forwarding, and `Cache-Control: no-store`.
- `frontend/next.config.ts` disables `X-Powered-By` and sets `Content-Security-Policy` (`frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'`), `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`.
- `src/jarvis_os/api.py` independently validates loopback origin, session token expiration (8 hours), constant-time comparison (`secrets.compare_digest`), and single-session rotation on login / revocation on logout.

## Secret Isolation

- `scripts/run_demo.py` passes only an allowlist of basic process variables (`PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM`, `TMPDIR`) plus `NEXT_TELEMETRY_DISABLED=1` to Next.js, stripping ambient database, messaging, and Node runtime variables.
- Startup refuses if any `frontend/.env*` file is present.
- For optional PostgreSQL setups, `src/jarvis_os/config.py` requires owner-only (`0600`) non-symlink runtime files, `jarvis_runtime` role, `sslmode=verify-full`, and an absolute owner-only CA file path. Error messages omit secret values.

## Database Least Privilege (Optional PostgreSQL)

- Schema `jarvis` is private; `PUBLIC`, `anon`, `authenticated`, and `service_role` receive no grants.
- `jarvis_runtime` cannot `DELETE`, `TRUNCATE`, alter schema, or mutate task titles and reminder text after insert.
- Row-level security is enabled on `jarvis.tasks`, `jarvis.jobs`, and `jarvis.briefing_schedules`.
- SQL queries in `src/jarvis_os/postgres.py` are parameterized.

## Known Security Limits

- No rate limiting, CSRF double-submit beyond strict same-origin/custom-header checks, or multi-user RBAC is included.
- Server-side idempotency keys for task and reminder creation endpoints are not implemented; ambiguous UI retries are mitigated client-side by closing the editor after uncertain responses.
- Optional third-party dependencies are installed separately by the user and should be audited against your own environment's security policy.

Execution receipts can contain operator-specific data. Use synthetic mode for shared screenshots. The audit view exposes no dispatch controls and reports live_dispatch_enabled as false.
