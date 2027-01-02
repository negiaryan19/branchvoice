SHELL := /bin/bash
PYTHON ?= python3
BRANCHVOICE_TASK_MODE ?= rules
CLOUD_PG_PORT ?= 55441
CLOUD_REDIS_PORT ?= 56381
CLOUD_DB_NAME ?= bv_ci_disposable
CLOUD_PG_USER ?= bv_ci
CLOUD_PG_PASS ?= bv_ci_local

.PHONY: lint test test-cloud test-ui test-eval test-e2e hygiene ci

lint:
	$(PYTHON) -m compileall -q backend fixtures tests scripts
	$(PYTHON) scripts/verify_runtime_imports.py
	ruff check --select E,F --ignore E501 backend fixtures tests scripts
	ruff format --check backend/cloud/migrations_meta.py backend/cloud/owner_cli.py scripts tests/cloud/test_final_readiness_regressions.py tests/cloud/test_compose_runtime_contract.py tests/cloud/test_ci_gates.py
	mypy

hygiene:
	$(PYTHON) scripts/hygiene_check.py

test:
	BRANCHVOICE_TASK_MODE=$(BRANCHVOICE_TASK_MODE) $(PYTHON) -m pytest -v tests/test*.py tests/cloud/test_voice_intent.py tests/cloud/test_final_readiness_regressions.py tests/cloud/test_compose_runtime_contract.py tests/cloud/test_ci_gates.py
	BRANCHVOICE_TASK_MODE=$(BRANCHVOICE_TASK_MODE) $(PYTHON) -m fixtures.verify
	BRANCHVOICE_TASK_MODE=$(BRANCHVOICE_TASK_MODE) $(PYTHON) -m fixtures.task_eval

test-cloud:
	@set -eu; \
	PG="bv-local-ci-pg-$$$$"; RD="bv-local-ci-rd-$$$$"; \
	cleanup() { docker rm -f "$$PG" "$$RD" >/dev/null 2>&1 || true; }; \
	trap cleanup EXIT; \
	docker run -d --rm --name "$$PG" -e POSTGRES_USER=$(CLOUD_PG_USER) -e POSTGRES_PASSWORD=$(CLOUD_PG_PASS) -e POSTGRES_DB=$(CLOUD_DB_NAME) -p 127.0.0.1:$(CLOUD_PG_PORT):5432 postgres:16-alpine >/dev/null; \
	docker run -d --rm --name "$$RD" -p 127.0.0.1:$(CLOUD_REDIS_PORT):6379 redis:7-alpine >/dev/null; \
	for i in $$(seq 1 30); do \
		if docker exec "$$PG" pg_isready -U $(CLOUD_PG_USER) -d $(CLOUD_DB_NAME) >/dev/null 2>&1 && docker exec "$$RD" redis-cli ping >/dev/null 2>&1; then break; fi; \
		sleep 1; \
	done; \
	export DATABASE_URL="postgresql+psycopg://$(CLOUD_PG_USER):$(CLOUD_PG_PASS)@127.0.0.1:$(CLOUD_PG_PORT)/$(CLOUD_DB_NAME)"; \
	export TEST_POSTGRES_URL="$$DATABASE_URL"; \
	export REDIS_URL="redis://127.0.0.1:$(CLOUD_REDIS_PORT)/0"; \
	export TEST_REDIS_URL="$$REDIS_URL"; \
	export BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS=1; \
	$(PYTHON) scripts/ci_safety.py --check-cloud-env; \
	$(PYTHON) -m alembic upgrade head; \
	$(PYTHON) -m alembic downgrade 0006; \
	$(PYTHON) -m alembic upgrade head; \
	$(PYTHON) -m pytest -v tests/cloud/test_durable_celery_e2e.py tests/cloud/test_postgres_agent_store.py tests/cloud/test_execution_adapter.py tests/cloud/test_native_worker.py

test-ui:
	npm ci --prefix frontend
	npm run test:ui --prefix frontend
	npm run build --prefix frontend
	npm run build:cloud --prefix frontend

test-eval:
	BRANCHVOICE_TASK_MODE=rules $(PYTHON) scripts/eval_gate.py --output artifacts/eval_rules_report.json

test-e2e:
	BRANCHVOICE_TASK_MODE=rules $(PYTHON) -m fixtures.agent_browser
	BRANCHVOICE_TASK_MODE=rules $(PYTHON) -m fixtures.workspace_browser
	BRANCHVOICE_TASK_MODE=rules $(PYTHON) -m fixtures.pr_workspace_browser
	BRANCHVOICE_TASK_MODE=rules $(PYTHON) -m fixtures.task_browser

ci: lint hygiene test test-eval test-ui test-e2e test-cloud
