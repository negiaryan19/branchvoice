# BranchVoice Continuous Integration (Phase 4.3A)

Automated, zero-paid-API verification runs via GitHub Actions in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).

## Triggers, Concurrency & Security

- **Triggers:** `pull_request` targeting `main`, `push` to `main`, and `workflow_dispatch`.
- **Concurrency:** Superseded PR runs are automatically cancelled (`cancel-in-progress: true`).
- **Permissions:** Minimal read-only (`permissions: { contents: read }`); zero repository secrets are passed to PR jobs.
- **Pinning:** Every GitHub Action is pinned to an immutable 40-character commit SHA. `gitleaks` (`v8.30.1`) and `actionlint` (`v1.7.12`) binaries are verified against pinned SHA-256 digests before execution.
- **Zero Paid APIs:** `BRANCHVOICE_TASK_MODE=rules` is enforced across CI. Model evaluations are kept separate and reported as `not_run`.

## Parallel Job Matrix

| Job | Timeout | Scope | Key Artifact |
|---|---:|---|---|
| `backend-quality` | 10 min | `compileall`, runtime imports, `ruff`, `ruff format --check` (CI/new modules), `mypy`, SQLite + contract + readiness + CI-gate pytest, `fixtures.verify`, `fixtures.task_eval` | `backend-reports` (JUnit XML) |
| `eval-gate` | 10 min | Frozen 100-prompt deterministic rules eval (`probe_retry=True`); fails on any drop below `100/100`, `EN 57/57`, `HI-EN 43/43`, or `>0` safety regressions | `eval-rules-report` (JSON) |
| `cloud-integration` | 15 min | Dedicated ephemeral PostgreSQL `16` (`55441`) + Redis `7` (`56381`), safety guard, Alembic `head -> 0006 -> head`, `test_durable_celery_e2e.py`, `test_postgres_agent_store.py`, `test_execution_adapter.py`, `test_native_worker.py` | `cloud-integration-reports` (JUnit XML) |
| `docker-compose-e2e` | 20 min | Builds `cloud`, `cloud-test`, and `frontend` images; runs `verify_runtime_imports.py` inside runtime image; boots isolated 9-service Compose stack (`bv-ci-stack`); runs legacy cloud Compose suite + 15-step Playwright durable E2E; collects **sanitized** logs on failure; tears down stack with `-v` | `compose-e2e-reports` (JSON + screenshots + redacted logs on failure) |
| `frontend-ci` | 15 min | `npm ci`, `test:ui`, `build`, `build:cloud`, `npm audit --omit=dev --audit-level=high`, all 4 local Playwright browser suites (`SIMULATED` speech) | `frontend-reports` (`npm-audit.json`) |
| `security-hygiene` | 10 min | `scripts/hygiene_check.py`, `pip-audit`, SHA-256-verified `actionlint`, SHA-256-verified `gitleaks` | `security-reports` (JSON) |
| `ci-summary` | 5 min | Aggregates all 6 job results into `$GITHUB_STEP_SUMMARY` and fails if any required job failed or was cancelled | Step summary |

## Destructive-Test Safety

`test_durable_celery_e2e.py` and `test_postgres_agent_store.py` execute `TRUNCATE TABLE` and Redis `FLUSHDB`. Both `Makefile`'s `make test-cloud` and GitHub Actions run `scripts/ci_safety.py --check-cloud-env`, which refuses to proceed unless:

- `BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS=1` is set explicitly.
- `DATABASE_URL` points to loopback/CI host (`127.0.0.1`, `localhost`, `::1`, or `postgres`).
- The PostgreSQL port is **not** the developer Compose port `55432` (unless explicitly overridden).
- The database name contains a disposable marker (`ci`, `test`, `disposable`, `tmp`, or `ephemeral`).
