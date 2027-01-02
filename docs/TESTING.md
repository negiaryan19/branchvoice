# BranchVoice Local Testing Guide

Use the root [`Makefile`](../Makefile) to reproduce every Phase 4.3A CI check locally without touching paid APIs or existing developer databases.

## Quick Commands

| Command | What it runs | Requires Docker? |
|---|---|---|
| `make lint` | `compileall`, `verify_runtime_imports.py`, `ruff check`, `ruff format --check` (CI/new modules), `mypy` | No |
| `make hygiene` | Tracked-secret scan, workflow pinning/permissions check, Dockerfile/`.dockerignore` checks, log-redaction self-check | No |
| `make test` | SQLite backend pytest, voice/readiness/Compose-contract/CI-gate tests, `fixtures.verify`, `fixtures.task_eval` | No |
| `make test-eval` | Frozen 100-prompt deterministic rules eval gate (`probe_retry=True`) → `artifacts/eval_rules_report.json` | No |
| `make test-ui` | `npm ci`, `test:ui`, `build`, `build:cloud` | No |
| `make test-e2e` | All 4 local Playwright browser suites (`agent_browser`, `workspace_browser`, `pr_workspace_browser`, `task_browser`; speech `SIMULATED`) | No |
| `make test-cloud` | Disposable PG `16` (`55441`) + Redis `7` (`56381`), safety guard, Alembic roundtrip, `test_durable_celery_e2e.py`, `test_postgres_agent_store.py`, `test_execution_adapter.py`, `test_native_worker.py` | **Yes** |
| `make ci` | Runs all targets above in sequence | **Yes** (for `test-cloud`) |

Set `PYTHON=/path/to/venv/bin/python` if your virtual environment is not the default `python3`, e.g.:

```bash
make PYTHON=.venv-cloud/bin/python lint hygiene test test-eval
```

## Installing Dev Tooling

```bash
python3.12 -m venv .venv-ci
source .venv-ci/bin/activate
pip install -r backend/cloud/requirements.txt -r requirements-dev.txt
python -m playwright install chromium
```

## Evaluation Separation

- **Deterministic rules (`scripts/eval_gate.py`):** Offline, zero-cost, required CI gate (`100/100`, `EN 57/57`, `HI-EN 43/43`, `0` unauthorized writes, `0` duplicate writes, `0` unapproved completions, `0` wrong targets).
- **Model evaluations (`claude` / future local Ollama):** Always recorded separately as opt-in runs and reported as `not_run` in automated CI.
- **Speech provenance:** Browser suites inject clearly labeled `SIMULATED` speech transcripts; real-microphone EN/Hinglish WER remains a separate manual evaluation.
