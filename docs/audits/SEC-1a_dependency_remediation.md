# SEC-1a — Dependency remediation record

**Milestone:** SEC-1a (institutional readiness plan, requirement **S1**). Base: `main` at `b4e211c2`.
**Date:** 2026-11-28. **Scope:** `backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json`,
and the tests that had to change to run on the newer libraries. No trading, risk, execution or broker code is
touched, and nothing is deployed by this change.

This is a record of findings and of what was done about them. It is not a statement that the application is
secure: an audit tool reports known advisories against declared versions only.

## Before and after

| Audit | Before | After |
| --- | --- | --- |
| `pip-audit -r backend/requirements.txt` | 34 findings in 5 packages: starlette 14, cryptography 14, scikit-learn 2, python-dotenv 2, pytest 2 | **No known vulnerabilities found** |
| `npm audit` (`frontend/package-lock.json`) | 11 findings: 2 critical, 3 high, 6 moderate | 5 findings: 2 critical, 1 high, 2 moderate (all in the development toolchain; see "Remaining findings") |

## Backend changes (`backend/requirements.txt`)

| Package | From | To | Reason |
| --- | --- | --- | --- |
| fastapi | 0.111.0 | 0.140.13 | The 0.111 line caps Starlette below 0.38; the Starlette fixes need 1.3.1 or later |
| starlette | (transitive, 0.37.2) | **1.3.1, now pinned** | 14 advisories; FastAPI no longer caps Starlette, so without a pin the image would take whatever was newest on build day |
| pydantic | 2.7.1 | 2.10.6 | Required by the new FastAPI (>= 2.9) |
| cryptography | 41.0.7 | 50.0.2 | 14 advisories; 49.0.0 still carried PYSEC-2026-3552, fixed in 50.0.0 |
| scikit-learn | 1.4.2 | 1.5.2 | PYSEC-2024-110 (fixed in 1.5.0) |
| python-dotenv | 1.0.1 | 1.2.2 | PYSEC-2026-2270 (fixed in 1.2.2) |
| pytest | 8.2.0 | 9.0.3 | PYSEC-2026-1845 (fixed in 9.0.3) |
| pytest-asyncio | 0.23.6 | 1.3.0 | Needed for pytest 9 |

`pip check` reports no broken requirements.

### Applicability triage (what the code actually uses)
Each finding is listed with whether this application reaches the vulnerable code. All were fixed regardless.

- **Starlette**: multipart form parsing (PYSEC-2026-1943, -1941, -249), Host-header / `request.url` reconstruction
  (-161, -248), Windows `StaticFiles` (-2281), `HTTPEndpoint` method dispatch (-2280). A search of `backend/app` finds
  no `UploadFile`, `Form(`, `request.form`, `StaticFiles`, `HTTPEndpoint`, `request.url` or `url_for`, so no direct use.
  FastAPI and Starlette still use URL handling internally (for example redirects), and Caddy sits in front, so none of this
  was treated as safe to leave.
- **cryptography**: the only use is Fernet for broker credential encryption (`services/credential_cipher.py`,
  `broker_paper_preflight.py`). The advisories concern TLS server, certificate-chain, PKCS12 and bundled OpenSSL paths
  that this code does not call; the upgrade is still the right fix.
- **scikit-learn**: the finding concerns `TfidfVectorizer`, which is not used.
- **python-dotenv**: `set_key` / `unset_key` are not used.
- **pytest**: a development dependency (local denial of service via a predictable temp directory). It is installed in the
  production image because `requirements.txt` is shared; see "Remaining requirements".

## Frontend changes
- `npm audit fix` (non-breaking): updated `browserslist`, `postcss-selector-parser`, `source-map-js`,
  `baseline-browser-mapping` and related transitive packages in the lockfile only.
- `react-router-dom` 6.22 to **7.18.7** (the fix for the router advisories, including an open-redirect issue in `Link` /
  `useNavigate`, is only in 7.x). The typecheck is clean and all unit and browser tests pass; the 12 imports in `src/`
  needed no change.

## Compatibility verification
- **Baseline before any change** (backend, PostgreSQL tests included): 4674 passed, 1 xfailed, 0 failed.
- **After:** 4675 passed, 1 xfailed, 0 failed (the extra test is the new route-visibility test below).
- CI coverage gates, run exactly as `.github/workflows/ci.yml` runs them: critical-module gate 96.71% (floor 95%),
  broker OAuth 100%, Flex intake 100%, history staging 100%; whole-app 83.33% (floor 65%), and no leaked asyncio tasks.
- **Pickled models:** XGBoost regressor and classifier objects pickled under scikit-learn 1.4.2 load under 1.5.2 and
  predict identically (maximum difference 0.0, no sklearn version warning). This used synthetic models; it does not
  prove the server's own model artifact loads. The scorer already falls back to heuristic scoring if a model fails to
  load (`services/signal_scorer.py`).
- Frontend: typecheck clean, 1292 unit tests passed, production build succeeded and the full Playwright suite passed (592 tests, Chromium).
- **Not run here:** the Docker image build (no Docker in the sandbox), any production environment, any broker.

### Tests that had to change (the application did not)
- Five "the route is registered" tests and the edge-ledger mount test read `route.path` straight off `app.routes`.
  Newer FastAPI stores included routers as lazy `_IncludedRouter` wrappers, so they now use `tests/route_paths.py`, which
  walks both shapes and keeps an assertion that the path is present.
- `test_no_leaked_coordinator_workers.py` read a pytest-8 fixture attribute; it now reads either the old or the pytest 8.4+
  attribute and still fails if the fixture or its `autouse` marker disappears.
- **A real blind spot, found because of the above.** The default-deny route audit (`test_auth_route_coverage.py`) skipped
  any route registered with an empty path (for example `@router.post("")` under `/api/edge-ledger`) when it walked the
  newer route shape, so those routes were never checked. It now keeps them, and a new test fails if a root-of-prefix route
  becomes invisible again. With the fix, every enumerated route is still protected or deliberately public.

## Deployment implications
- Backend and frontend images must be rebuilt (`deploy/hetzner/update.sh` already rebuilds with `--no-cache`). No
  migration, no new environment variable, no configuration change.
- After the first deploy, check the backend log for "Failed to load model" or version warnings from the signal scorer; if
  they appear, retrain the model with the new libraries. Scoring falls back to the heuristic rather than failing.
- Rollback is a revert of this change and a rebuild.
- Existing broker credentials (Fernet) are unaffected: the token format is stable across cryptography versions.

## Remaining findings and what clearing them requires

**Frontend development toolchain, 5 findings** (esbuild moderate, vite high, vite-node moderate, vitest critical,
tinypool critical). These affect the development server and the test runner, not the shipped bundle (the production image
serves static files with nginx). They are not cleared because the fixes are major-version changes with an environment
prerequisite:

| Package | Needed | Prerequisite |
| --- | --- | --- |
| vitest (and tinypool, vite-node) | 5.1.2 or later | **Node 22.12+ (or 24+)**; CI (`ci.yml`, `node-version: "20"`, two jobs) and `frontend/Dockerfile` (`FROM node:20-alpine`) must move first |
| vite (and esbuild) | 8.4.0 | Node 20.19+ or 22.12+; `@vitejs/plugin-react` and the Vite config need re-checking |

Planned as **SEC-1a-2**: first move CI and the frontend build image to Node 22 in its own change and let the full suite
pass, then bump vite and vitest, then run the full browser suite. It changes the build environment, so it is a separate,
reviewable decision. Until then the exposure is: do not run the Vite dev server or the Vitest UI on an untrusted network
or against untrusted input.

## Remaining requirements and follow-ups (not findings)
- **SEC-1b:** the two CI audit steps still run with `|| true`; after this change the backend audit is clean, so it can be made
  release-blocking now, with an allow-list for the frontend toolchain findings above (each with an owner and an expiry).
- **pytest in the production image:** `requirements.txt` is shared by CI and the Dockerfile. Splitting
  `requirements-dev.txt` would drop pytest (and its finding class) from the runtime image; this needs a CI and Dockerfile change.
- **Test-suite warnings (not new behaviour):** pytest-asyncio 1.x warns for four sync tests marked `asyncio`
  (`test_worker_scope_pg.py`, `test_connection_version.py`); Starlette's `TestClient` warns that `httpx` use is deprecated
  in favour of `httpx2`. Neither affects production code.
- **Version drift:** `uvicorn` (0.29.0), `httpx` (0.27.0) and others were left as they are; they had no findings.
