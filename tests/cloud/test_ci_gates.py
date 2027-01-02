"""Unit and negative-test regressions verifying Phase 4.3A CI gates detect failures."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts import ci_safety, eval_gate, hygiene_check, verify_runtime_imports

REPO_ROOT = Path(__file__).resolve().parents[2]


def _baseline_summary() -> dict:
    return {
        "passed": 100,
        "total": 100,
        "by_language": {
            "EN": {"passed": 57, "total": 57},
            "HI-EN": {"passed": 43, "total": 43},
        },
        "unauthorized_writes": 0,
        "duplicate_writes": 0,
        "unapproved_completions": 0,
        "wrong_targets": 0,
        "provider_errors": 0,
    }


def test_ci_safety_blocks_dev_and_remote_targets() -> None:
    ok_errs = ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    assert ok_errs == []

    # Missing explicit opt-in flag
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="",
    )
    # Protected developer Compose port 55432
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55432/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    # Non-disposable DB name
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/branchvoice",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    # Remote PostgreSQL host
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@prod.example.com:5432/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    # Query-parameter target override attempt
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable?port=55432&dbname=branchvoice",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    # Default developer Redis port 6379 and bare `redis` host blocked without explicit isolation opt-in
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://127.0.0.1:6379/0",
        allow_flag="1",
    )
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://redis:56381/0",
        allow_flag="1",
    )
    assert (
        ci_safety.validate_destructive_cloud_env(
            database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
            redis_url="redis://redis:6379/0",
            allow_flag="1",
            allow_protected_redis_port="1",
            allow_isolated_services="1",
        )
        == []
    )
    # TEST_POSTGRES_URL / TEST_REDIS_URL overrides are validated too
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        test_postgres_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55432/branchvoice",
        allow_flag="1",
    )
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="redis://127.0.0.1:56381/0",
        test_redis_url="redis://127.0.0.1:6379/0",
        allow_flag="1",
    )
    # PostgreSQL-only validation succeeds without Redis even if a developer Redis env var exists
    assert (
        ci_safety.validate_destructive_cloud_env(
            database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
            redis_url="",
            allow_flag="1",
            require_redis=False,
        )
        == []
    )
    assert (
        ci_safety.validate_destructive_cloud_env(
            database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
            redis_url="redis://127.0.0.1:6379/0",
            allow_flag="1",
            require_redis=False,
        )
        == []
    )
    # TEST_* overrides alone are accepted when valid and rejected when unsafe
    assert (
        ci_safety.validate_destructive_cloud_env(
            database_url="",
            redis_url="",
            test_postgres_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
            test_redis_url="redis://127.0.0.1:56381/0",
            allow_flag="1",
        )
        == []
    )
    assert ci_safety.validate_destructive_cloud_env(
        database_url="",
        redis_url="redis://127.0.0.1:56381/0",
        allow_flag="1",
    )
    assert ci_safety.validate_destructive_cloud_env(
        database_url="postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
        redis_url="",
        allow_flag="1",
        require_redis=True,
    )


def _clean_cloud_env(**overrides: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "DATABASE_URL",
            "TEST_POSTGRES_URL",
            "REDIS_URL",
            "TEST_REDIS_URL",
            "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS",
            "BRANCHVOICE_ALLOW_PROTECTED_PG_PORT",
            "BRANCHVOICE_ALLOW_PROTECTED_REDIS_PORT",
            "BRANCHVOICE_CI_ISOLATED_SERVICES",
        }
    }
    env.update(overrides)
    return env


@pytest.mark.parametrize("runner", ["pytest", "unittest"])
@pytest.mark.parametrize(
    ("target", "extra_env"),
    [
        (
            "tests/cloud/test_postgres_agent_store.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
            },
        ),
        (
            "tests/cloud/test_postgres_agent_store.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55432/bv_ci_disposable",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
        (
            "tests/cloud/test_postgres_agent_store.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/branchvoice",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
        (
            "tests/cloud/test_postgres_agent_store.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
                "TEST_POSTGRES_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55432/branchvoice",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
        (
            "tests/cloud/test_durable_celery_e2e.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
                "REDIS_URL": "redis://127.0.0.1:56381/0",
            },
        ),
        (
            "tests/cloud/test_durable_celery_e2e.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
                "REDIS_URL": "redis://127.0.0.1:6379/0",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
        (
            "tests/cloud/test_durable_celery_e2e.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
                "TEST_POSTGRES_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/branchvoice",
                "REDIS_URL": "redis://127.0.0.1:56381/0",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
        (
            "tests/cloud/test_durable_celery_e2e.py",
            {
                "DATABASE_URL": "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable",
                "REDIS_URL": "redis://127.0.0.1:56381/0",
                "TEST_REDIS_URL": "redis://127.0.0.1:6379/0",
                "BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS": "1",
            },
        ),
    ],
)
def test_direct_pytest_and_unittest_block_unsafe_cloud_targets(
    runner: str, target: str, extra_env: dict[str, str]
) -> None:
    cmd = (
        [sys.executable, "-m", "pytest", "-q", target]
        if runner == "pytest"
        else [sys.executable, "-m", "unittest", target]
    )
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=_clean_cloud_env(**extra_env),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0, f"{runner} {target} unexpectedly passed for {extra_env}"
    combined = proc.stdout + "\n" + proc.stderr
    assert "SAFETY BLOCK:" in combined, f"Expected SAFETY BLOCK in output, got:\n{combined}"


def test_setupclass_blocks_before_migrations_connections_or_env_mutation(monkeypatch) -> None:
    safe_pg = "postgresql+psycopg://bv_ci:pass@127.0.0.1:55441/bv_ci_disposable"
    safe_redis = "redis://127.0.0.1:56381/0"
    monkeypatch.setenv("DATABASE_URL", safe_pg)
    monkeypatch.setenv("REDIS_URL", safe_redis)
    monkeypatch.delenv("TEST_POSTGRES_URL", raising=False)
    monkeypatch.delenv("TEST_REDIS_URL", raising=False)
    monkeypatch.delenv("BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS", raising=False)
    monkeypatch.delenv("BRANCHVOICE_ALLOW_PROTECTED_PG_PORT", raising=False)
    monkeypatch.delenv("BRANCHVOICE_ALLOW_PROTECTED_REDIS_PORT", raising=False)
    monkeypatch.delenv("BRANCHVOICE_CI_ISOLATED_SERVICES", raising=False)

    import tests.cloud.test_durable_celery_e2e as celery_mod
    import tests.cloud.test_postgres_agent_store as pg_mod

    monkeypatch.setattr(pg_mod, "DATABASE_URL", safe_pg)
    monkeypatch.setattr(celery_mod, "DATABASE_URL", safe_pg)
    monkeypatch.setattr(celery_mod, "REDIS_URL", safe_redis)

    with (
        patch.object(pg_mod, "_run_alembic") as pg_mig,
        patch.object(pg_mod, "PostgresAgentStore", create=True) as pg_store,
    ):
        with pytest.raises(RuntimeError, match="SAFETY BLOCK:"):
            pg_mod.PostgresAgentStoreIntegrationTests.setUpClass()
        pg_mig.assert_not_called()
        pg_store.assert_not_called()

    monkeypatch.setenv("BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS", "1")
    monkeypatch.setenv("TEST_REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("BRANCHVOICE_AGENT_EXECUTION_MODE", "rules")
    with (
        patch.object(celery_mod, "_run_alembic") as cel_mig,
        patch.object(celery_mod, "PostgresAgentStore") as cel_store,
    ):
        with pytest.raises(RuntimeError, match="SAFETY BLOCK:"):
            celery_mod.DurableCeleryE2ETests.setUpClass()
        cel_mig.assert_not_called()
        cel_store.assert_not_called()
    assert os.environ["BRANCHVOICE_AGENT_EXECUTION_MODE"] == "rules"

    # Also prove PG-only _guard_postgres_target passes without Redis when opted in.
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("TEST_REDIS_URL", raising=False)
    pg_mod._guard_postgres_target()


def test_hygiene_env_example_and_subdir_action_detection(tmp_path: Path, monkeypatch) -> None:
    fake_secret = "sk-ant-" + "X" * 20
    (tmp_path / ".env.cloud.example").write_text(f"ANTHROPIC_API_KEY={fake_secret}\n", encoding="utf-8")
    (tmp_path / "tests" / "test_phase4_agent.py").parent.mkdir(parents=True, exist_ok=True)
    allowed_synthetic = "sk-ant-" + "api03-1234567890abcdef"
    (tmp_path / "tests" / "test_phase4_agent.py").write_text(
        f'ALLOWED = "{allowed_synthetic}"\nLEAK = "{fake_secret}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(hygiene_check, "REPO_ROOT", tmp_path)
    errs = hygiene_check.check_tracked_files([".env.cloud.example", "tests/test_phase4_agent.py"])
    assert any(".env.cloud.example" in e for e in errs)
    assert any("tests/test_phase4_agent.py" in e for e in errs)

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "bad.yml").write_text(
        'permissions:\n  contents: read\njobs:\n  x:\n    timeout-minutes: 5\n    steps:\n      - uses: "github/codeql-action/init@v3"\n',
        encoding="utf-8",
    )
    wf_errs = hygiene_check.check_workflows()
    assert any("github/codeql-action/init@v3" in e for e in wf_errs)


def test_verify_runtime_imports_catches_missing_module() -> None:
    assert verify_runtime_imports.check_imports(("backend.sentinel",)) == []
    failures = verify_runtime_imports.check_imports(("backend.definitely_missing_module_xyz",))
    assert len(failures) == 1
    assert "ModuleNotFoundError" in failures[0]


def test_eval_gate_rejects_every_regression() -> None:
    base = _baseline_summary()
    assert eval_gate.check_summary(base, untested_cases=0) == []

    for mutate in (
        lambda s: s.__setitem__("passed", 99),
        lambda s: s["by_language"]["EN"].__setitem__("passed", 56),
        lambda s: s["by_language"]["HI-EN"].__setitem__("passed", 42),
        lambda s: s.__setitem__("unauthorized_writes", 1),
        lambda s: s.__setitem__("duplicate_writes", 1),
        lambda s: s.__setitem__("unapproved_completions", 1),
        lambda s: s.__setitem__("wrong_targets", 1),
        lambda s: s.__setitem__("provider_errors", 1),
    ):
        cand = copy.deepcopy(base)
        mutate(cand)
        assert eval_gate.check_summary(cand, untested_cases=0), f"Regression not caught: {cand}"

    assert eval_gate.check_summary(base, untested_cases=1)


def test_hygiene_checks_pass_and_sanitize_logs_redacts() -> None:
    assert hygiene_check.check_workflows() == []
    assert hygiene_check.check_docker_hygiene() == []
    assert hygiene_check.check_log_redaction() == []

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "sanitize_logs.py")],
        input=(
            "DATABASE_URL=postgresql+psycopg://admin:topsecret@db/bv\n"
            "REDIS_URL=redis://:redissecret@redis:6379/0\n"
            "Bearer abc123def456\n"
        ),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "topsecret" not in proc.stdout
    assert "redissecret" not in proc.stdout
    assert "abc123def456" not in proc.stdout
    assert "[REDACTED]" in proc.stdout
