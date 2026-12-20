# Third-Party Notices & Asset Provenance

This repository contains no bundled `node_modules/`, Python virtual environment, or third-party binaries. Dependencies are installed separately by users from official registries under their own licenses.

## Python Dependencies

The synthetic demo and core unit/loopback tests require only the **Python 3.14 standard library**.

| Package | Constraint | Verified Local Version | License | Scope |
| --- | --- | --- | --- | --- |
| `psycopg` | `>=3.3,<4` | `3.3.9` | `LGPL-3.0-only` | Optional (`[postgres]`) |
| `psycopg-binary` | via `psycopg[binary]` | `3.3.9` | `LGPL-3.0-only` | Optional (`[postgres]`) |

## Frontend Direct Dependencies (`frontend/package.json`)

Resolved exclusively from `https://registry.npmjs.org` (414 pinned packages in `frontend/package-lock.json`).

| Package | Range | Pinned Version | License | Scope |
| --- | --- | --- | --- | --- |
| `next` | `16.5.0` | `16.5.0` | `MIT` | Runtime |
| `react` | `^19.2.0` | `19.3.1` | `MIT` | Runtime |
| `react-dom` | `^19.2.0` | `19.3.1` | `MIT` | Runtime |
| `@axe-core/playwright` | `4.14.1` | `4.14.1` | `MPL-2.0` | Dev |
| `@playwright/test` | `1.65.2` | `1.65.2` | `Apache-2.0` | Dev |
| `@types/node` | `^22` | `22.20.7` | `MIT` | Dev |
| `@types/react` | `^19` | `19.3.3` | `MIT` | Dev |
| `@types/react-dom` | `^19` | `19.3.0` | `MIT` | Dev |
| `eslint` | `^9` | `9.39.5` | `MIT` | Dev |
| `eslint-config-next` | `16.5.0` | `16.5.0` | `MIT` | Dev |
| `typescript` | `^5.9` | `5.9.3` | `Apache-2.0` | Dev |

## Transitive npm License Summary (`frontend/package-lock.json`)

414 total pinned packages; zero GPL-only and zero unknown licenses:

- `MIT` (330), `Apache-2.0` (37), `ISC` (16), `BSD-2-Clause` (7), `BSD-3-Clause` (2), `CC0-1.0` (1), `0BSD` (1).
- **Notable non-MIT/Apache packages:**
  - `axe-core@4.14.1` and `@axe-core/playwright@4.14.1`: `MPL-2.0` (dev only).
  - `caniuse-lite@1.0.30001830`: `CC-BY-4.0` (runtime; browser compatibility data).
  - `@img/sharp-libvips-*@1.3.5` (10 platform optional packages): `LGPL-3.0-or-later` (optional Next.js image optimization dependencies).
  - `@img/sharp-wasm32@0.35.6`: `Apache-2.0 AND LGPL-3.0-or-later AND MIT` (optional).
  - `@img/sharp-win32-*@0.35.6` (3 platform optional packages): `Apache-2.0 AND LGPL-3.0-or-later` (optional).
  - `argparse@2.0.1`: `Python-2.0` (dev only).
  - `@isaacs/nonrecursive-glob-match@1.1.0` and nested `minimatch@11.0.10`: `BlueOak-1.0.0` (dev only).

Review upstream package license texts directly if redistributing compiled binaries or container images containing optional packages.

## First-Party Assets

- `frontend/app/favicon.ico` (5,430 bytes, SHA-256 `1fe788dee5d1641119fd0e44938f01c8a1c848d1cd4dd110cb4ca46519b5adda`): original 16×16 / 32×32 `J` monogram created for the project in milestone commit `57ccc56` (distinct from Next.js default assets).
- `docs/desktop.png` and `docs/mobile.png`: original screenshots captured directly from the local synthetic demo (`127.0.0.1:3000`), with non-critical PNG metadata chunks stripped. All visible records are fictional.
