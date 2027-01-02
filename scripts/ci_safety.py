"""Safety guard preventing destructive cloud tests from targeting developer databases."""

from __future__ import annotations

import argparse
import os
import sys
from urllib.parse import parse_qsl, urlsplit

PROTECTED_HOST_PORTS = {55432}
PROTECTED_REDIS_PORTS = {6379}
ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DISPOSABLE_DB_MARKERS = ("ci", "test", "disposable", "tmp", "ephemeral")
FORBIDDEN_PG_QUERY_PARAMS = frozenset(
    {
        "host",
        "hostaddr",
        "port",
        "dbname",
        "service",
        "servicefile",
        "passfile",
        "target_session_attrs",
        "options",
    }
)
FORBIDDEN_REDIS_QUERY_PARAMS = frozenset({"host", "port", "unix_socket_path", "db"})


def _validate_postgres_url(
    raw_url: str,
    *,
    label: str,
    allow_protected_port: str,
    allow_isolated_services: str,
) -> list[str]:
    errors: list[str] = []
    db_clean = raw_url.strip()
    if not db_clean.casefold().startswith(("postgresql://", "postgresql+psycopg://")):
        return [f"{label} must be a postgresql:// or postgresql+psycopg:// URL."]

    parsed = urlsplit(db_clean)
    host = (parsed.hostname or "").casefold()
    try:
        port = parsed.port or 5432
    except ValueError:
        return [f"{label} has an invalid port."]
    dbname = parsed.path.lstrip("/").casefold()

    allowed_hosts = set(ALLOWED_LOCAL_HOSTS)
    if allow_isolated_services.strip() == "1":
        allowed_hosts.add("postgres")
    if host not in allowed_hosts:
        errors.append(f"Refusing non-local/non-CI PostgreSQL host in {label}: {host!r}.")
    if port in PROTECTED_HOST_PORTS and allow_protected_port.strip() != "1":
        errors.append(
            f"Refusing protected developer PostgreSQL port {port} in {label}. "
            "Use an isolated disposable port (e.g. 55441) or dedicated CI service container."
        )
    if not dbname or not any(marker in dbname for marker in DISPOSABLE_DB_MARKERS):
        errors.append(
            f"Refusing database name {dbname!r} in {label}; disposable test DB names must contain "
            f"one of {DISPOSABLE_DB_MARKERS}."
        )
    for param, _val in parse_qsl(parsed.query, keep_blank_values=True):
        if param.casefold() in FORBIDDEN_PG_QUERY_PARAMS:
            errors.append(f"Refusing target-overriding PostgreSQL query parameter {param!r} in {label}.")
    return errors


def _validate_redis_url(
    raw_url: str,
    *,
    label: str,
    allow_protected_redis_port: str,
    allow_isolated_services: str,
) -> list[str]:
    errors: list[str] = []
    rd_clean = raw_url.strip()
    if not rd_clean.casefold().startswith(("redis://", "rediss://")):
        return [f"{label} must be a redis:// or rediss:// URL."]

    rparsed = urlsplit(rd_clean)
    rhost = (rparsed.hostname or "").casefold()
    try:
        rport = rparsed.port or 6379
    except ValueError:
        return [f"{label} has an invalid port."]

    allowed_hosts = set(ALLOWED_LOCAL_HOSTS)
    if allow_isolated_services.strip() == "1":
        allowed_hosts.add("redis")
    if rhost not in allowed_hosts:
        errors.append(
            f"Refusing non-isolated Redis host in {label}: {rhost!r} "
            "(set BRANCHVOICE_CI_ISOLATED_SERVICES=1 only inside dedicated disposable CI networks)."
        )
    if rport in PROTECTED_REDIS_PORTS and allow_protected_redis_port.strip() != "1":
        errors.append(
            f"Refusing default/developer Redis port {rport} in {label}. "
            "Use an isolated disposable port (e.g. 56381) or set BRANCHVOICE_ALLOW_PROTECTED_REDIS_PORT=1 for an ephemeral service."
        )
    for param, _val in parse_qsl(rparsed.query, keep_blank_values=True):
        if param.casefold() in FORBIDDEN_REDIS_QUERY_PARAMS:
            errors.append(f"Refusing target-overriding Redis query parameter {param!r} in {label}.")
    return errors


def validate_destructive_cloud_env(
    *,
    database_url: str,
    redis_url: str = "",
    allow_flag: str,
    allow_protected_port: str = "",
    allow_protected_redis_port: str = "",
    allow_isolated_services: str = "",
    test_postgres_url: str = "",
    test_redis_url: str = "",
    require_redis: bool = True,
) -> list[str]:
    errors: list[str] = []
    if allow_flag.strip() != "1":
        errors.append(
            "Refusing destructive TRUNCATE/FLUSHDB cloud tests without BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS=1."
        )

    pg_targets = [
        (label, raw)
        for label, raw in (("DATABASE_URL", database_url), ("TEST_POSTGRES_URL", test_postgres_url))
        if raw.strip()
    ]
    if not pg_targets:
        errors.append("DATABASE_URL or TEST_POSTGRES_URL must be set to a disposable PostgreSQL URL.")
    for label, raw in pg_targets:
        errors.extend(
            _validate_postgres_url(
                raw,
                label=label,
                allow_protected_port=allow_protected_port,
                allow_isolated_services=allow_isolated_services,
            )
        )

    if require_redis:
        redis_targets = [
            (label, raw) for label, raw in (("REDIS_URL", redis_url), ("TEST_REDIS_URL", test_redis_url)) if raw.strip()
        ]
        if not redis_targets:
            errors.append("REDIS_URL or TEST_REDIS_URL must be set to a disposable Redis URL.")
        for label, raw in redis_targets:
            errors.extend(
                _validate_redis_url(
                    raw,
                    label=label,
                    allow_protected_redis_port=allow_protected_redis_port,
                    allow_isolated_services=allow_isolated_services,
                )
            )

    return errors


def assert_safe_destructive_cloud_env(
    *,
    database_url: str | None = None,
    redis_url: str | None = None,
    test_postgres_url: str | None = None,
    test_redis_url: str | None = None,
    require_redis: bool = True,
    extra_postgres_urls: tuple[tuple[str, str], ...] = (),
    extra_redis_urls: tuple[tuple[str, str], ...] = (),
) -> None:
    """Raise RuntimeError before migrations/connections if destructive cloud targets are unsafe."""
    allow_flag = os.getenv("BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS", "")
    allow_protected_port = os.getenv("BRANCHVOICE_ALLOW_PROTECTED_PG_PORT", "")
    allow_protected_redis_port = os.getenv("BRANCHVOICE_ALLOW_PROTECTED_REDIS_PORT", "")
    allow_isolated_services = os.getenv("BRANCHVOICE_CI_ISOLATED_SERVICES", "")

    errors = validate_destructive_cloud_env(
        database_url=os.getenv("DATABASE_URL", "") if database_url is None else database_url,
        redis_url=os.getenv("REDIS_URL", "") if redis_url is None else redis_url,
        test_postgres_url=(os.getenv("TEST_POSTGRES_URL", "") if test_postgres_url is None else test_postgres_url),
        test_redis_url=os.getenv("TEST_REDIS_URL", "") if test_redis_url is None else test_redis_url,
        allow_flag=allow_flag,
        allow_protected_port=allow_protected_port,
        allow_protected_redis_port=allow_protected_redis_port,
        allow_isolated_services=allow_isolated_services,
        require_redis=require_redis,
    )
    for label, raw in extra_postgres_urls:
        if raw.strip():
            errors.extend(
                _validate_postgres_url(
                    raw,
                    label=label,
                    allow_protected_port=allow_protected_port,
                    allow_isolated_services=allow_isolated_services,
                )
            )
    if require_redis:
        for label, raw in extra_redis_urls:
            if raw.strip():
                errors.extend(
                    _validate_redis_url(
                        raw,
                        label=label,
                        allow_protected_redis_port=allow_protected_redis_port,
                        allow_isolated_services=allow_isolated_services,
                    )
                )
    if errors:
        raise RuntimeError("\n".join(f"SAFETY BLOCK: {err}" for err in errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate isolated CI/test database targets.")
    parser.add_argument("--check-cloud-env", action="store_true", required=True)
    args = parser.parse_args(argv)
    if args.check_cloud_env:
        errors = validate_destructive_cloud_env(
            database_url=os.getenv("DATABASE_URL", ""),
            redis_url=os.getenv("REDIS_URL", ""),
            allow_flag=os.getenv("BRANCHVOICE_ALLOW_DESTRUCTIVE_TESTS", ""),
            allow_protected_port=os.getenv("BRANCHVOICE_ALLOW_PROTECTED_PG_PORT", ""),
            allow_protected_redis_port=os.getenv("BRANCHVOICE_ALLOW_PROTECTED_REDIS_PORT", ""),
            allow_isolated_services=os.getenv("BRANCHVOICE_CI_ISOLATED_SERVICES", ""),
            test_postgres_url=os.getenv("TEST_POSTGRES_URL", ""),
            test_redis_url=os.getenv("TEST_REDIS_URL", ""),
        )
        if errors:
            for err in errors:
                print(f"SAFETY BLOCK: {err}", file=sys.stderr)
            return 2
        print("SAFETY OK: isolated disposable PostgreSQL and Redis targets verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
