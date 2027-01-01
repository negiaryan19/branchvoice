"""Real 9-service Docker Compose readiness, auth, worker recovery, and Playwright E2E smoke check.

Requires a live isolated Compose stack (`agent-api` on 8801, `cloud-api` on 8800,
`frontend` on 8080). Never mocks responses and cleans up all synthetic owners.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request
import uuid

from playwright.sync_api import sync_playwright


def _http_json(base: str, method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _wait_ready(agent_url: str, cloud_url: str, frontend_url: str, timeout_s: int = 90) -> dict:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            c1, b1 = _http_json(agent_url, "GET", "/api/agent/ready")
            c2, b2 = _http_json(cloud_url, "GET", "/api/v1/ready")
            c3, _ = _http_json(frontend_url, "GET", "/healthz")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(2)
            continue
        if c1 == 200 and c2 == 200 and c3 == 200 and isinstance(b1, dict) and b1.get("execution_ready"):
            return {"agent_ready": b1, "cloud_ready": b2}
        last_err = f"agent={c1}, cloud={c2}, frontend={c3}"
        time.sleep(2)
    raise AssertionError(f"Compose stack not ready within {timeout_s}s ({last_err})")


def _compose_cmd(project: str, compose_file: str, env_file: str | None) -> list[str]:
    cmd = ["docker", "compose", "-p", project]
    if env_file:
        cmd += ["--env-file", env_file]
    cmd += ["-f", compose_file]
    return cmd


def _cleanup_owners(compose: list[str], owner_ids: list[str]) -> None:
    script = """
import os, sys
from sqlalchemy import create_engine, text
e = create_engine(os.environ["DATABASE_URL"])
oids = sys.argv[1:]
with e.begin() as c:
    tables = [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"))]
    for oid in oids:
        for t in tables:
            cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t"), {"t": t})}
            if "owner_id" in cols:
                c.execute(text(f"DELETE FROM {t} WHERE owner_id = :oid"), {"oid": oid})
        c.execute(text("DELETE FROM owners WHERE id = :oid"), {"oid": oid})
e.dispose()
"""
    subprocess.run(
        compose + ["exec", "-T", "agent-api", "python", "-c", script, *owner_ids],
        check=True,
        text=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--compose-file", default="docker-compose.yml")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--agent-url", default="http://127.0.0.1:8801")
    parser.add_argument("--cloud-url", default="http://127.0.0.1:8800")
    parser.add_argument("--frontend-url", default="http://127.0.0.1:8080")
    parser.add_argument("--output", default="artifacts/durable_e2e_report.json")
    parser.add_argument("--shots-dir", default="artifacts/screenshots")
    args = parser.parse_args(argv)

    compose = _compose_cmd(args.project, args.compose_file, args.env_file)
    shots = Path(args.shots_dir)
    shots.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    ready = _wait_ready(args.agent_url, args.cloud_url, args.frontend_url)
    agent_ready = ready["agent_ready"]
    assert agent_ready["postgres"]["migration_current"] == "0008"
    assert agent_ready["redis"]["ping_reason"] == "pong"
    assert agent_ready["workers"]["celery_online"] >= 1
    assert agent_ready["workers"]["dispatcher_online"] >= 1
    assert agent_ready["workers"]["supervisor_online"] >= 1
    assert agent_ready["anthropic_key_configured"] is False

    # Confirm fail-closed headless /agent and /api/tasks routes.
    c_headless, _ = _http_json(args.agent_url, "GET", "/agent")
    assert c_headless == 503, f"Expected headless /agent 503, got {c_headless}"
    c_tasks, _ = _http_json(args.frontend_url, "GET", "/api/tasks")
    assert c_tasks == 404, f"Expected durable /api/tasks 404, got {c_tasks}"

    tag = uuid.uuid4().hex[:6]
    owner_ids: list[str] = []
    try:
        alice = json.loads(
            subprocess.check_output(
                compose
                + [
                    "exec",
                    "-T",
                    "agent-api",
                    "python",
                    "-m",
                    "backend.cloud.owner_cli",
                    "issue-session",
                    "--username",
                    f"ci-alice-{tag}",
                ],
                text=True,
            ).strip()
        )
        owner_ids.append(alice["owner_id"])
        bob = json.loads(
            subprocess.check_output(
                compose
                + [
                    "exec",
                    "-T",
                    "agent-api",
                    "python",
                    "-m",
                    "backend.cloud.owner_cli",
                    "issue-session",
                    "--username",
                    f"ci-bob-{tag}",
                ],
                text=True,
            ).strip()
        )
        owner_ids.append(bob["owner_id"])

        failed_requests: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()

            def _on_resp(resp):
                if resp.status >= 400 and "/api/agent/session" not in resp.url:
                    failed_requests.append(f"{resp.status} {resp.url}")

            page.on("response", _on_resp)
            page.goto(f"{args.frontend_url}/agent", wait_until="domcontentloaded")
            page.wait_for_selector("#bv-owner-signin-card")
            page.screenshot(path=str(shots / "ci_01_signin_1440.png"))

            page.fill("#bv-owner-token-input", alice["session_token"])
            page.click("#bv-owner-signin-btn")
            page.wait_for_selector("#bv-owner-username")

            cookies = {c["name"]: c for c in ctx.cookies(args.frontend_url)}
            assert cookies["bv_owner_session"]["httpOnly"] is True
            assert cookies["bv_owner_session"]["sameSite"] == "Strict"
            storage_dump = page.evaluate(
                "() => JSON.stringify(localStorage) + '|' + JSON.stringify(sessionStorage) + '|' + location.href"
            )
            assert alice["session_token"] not in storage_dump

            page.fill("#bv-agent-task-input", "CI baseline task")
            page.click("#bv-agent-task-add-btn")
            page.wait_for_selector("#bv-agent-task-list")
            _, t_res = _http_json(args.frontend_url, "GET", "/api/agent/tasks", token=alice["session_token"])
            task_id = t_res["tasks"][0]["id"]

            page.fill("#bv-agent-input", f"Add task CI followup and complete task #{task_id}")
            page.click("#bv-agent-run-btn")
            page.wait_for_function(
                "() => document.querySelector('#bv-agent-run-status')?.textContent?.trim() === 'AWAITING_APPROVAL'",
                timeout=25000,
            )
            page.screenshot(path=str(shots / "ci_02_approval_1440.png"))

            _, runs_res = _http_json(args.frontend_url, "GET", "/api/agent/runs", token=alice["session_token"])
            run_id = runs_res["runs"][0]["id"]

            subprocess.check_call(compose + ["kill", "worker"])
            subprocess.check_call(compose + ["up", "-d", "worker"])

            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#bv-agent-approval", timeout=20000)
            assert page.evaluate("() => document.activeElement?.id || ''") == "bv-agent-reject-btn"

            page.click("#bv-agent-approve-btn")
            page.wait_for_function(
                "() => document.querySelector('#bv-agent-run-status')?.textContent?.trim() === 'VERIFIED'",
                timeout=30000,
            )
            page.screenshot(path=str(shots / "ci_03_verified_1440.png"))

            _, bundle = _http_json(args.frontend_url, "GET", f"/api/agent/runs/{run_id}", token=alice["session_token"])
            assert len(bundle["receipts"]) == 2
            _, tasks_after = _http_json(args.frontend_url, "GET", "/api/agent/tasks", token=alice["session_token"])
            by_title = {t["title"]: t["status"] for t in tasks_after["tasks"]}
            assert by_title == {"CI baseline task": "completed", "CI followup": "open"}

            # Cross-owner isolation
            for method, path in (
                ("GET", f"/api/agent/runs/{run_id}"),
                ("GET", f"/api/agent/runs/{run_id}/events"),
                ("POST", f"/api/agent/runs/{run_id}/cancel"),
            ):
                code, _ = _http_json(
                    args.frontend_url, method, path, {} if method == "POST" else None, token=bob["session_token"]
                )
                assert code == 404, f"Cross-owner {method} {path} returned {code}"

            # API restart persistence
            subprocess.check_call(compose + ["restart", "agent-api"])
            _wait_ready(args.agent_url, args.cloud_url, args.frontend_url)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_function(
                "() => document.querySelector('#bv-agent-run-status')?.textContent?.trim() === 'VERIFIED'",
                timeout=20000,
            )

            # Mobile responsive check
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(200)
            page.screenshot(path=str(shots / "ci_04_mobile_390.png"))
            page.set_viewport_size({"width": 360, "height": 740})
            page.wait_for_timeout(150)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 0, f"Horizontal overflow at 360px: {overflow}px"

            # Logout & revocation
            page.set_viewport_size({"width": 1440, "height": 900})
            page.click("#bv-owner-logout-btn")
            page.wait_for_selector("#bv-owner-signin-card")
            revoked_code, _ = _http_json(args.frontend_url, "GET", "/api/agent/session", token=alice["session_token"])
            assert revoked_code == 401
            assert not failed_requests, f"Unexpected HTTP errors: {failed_requests}"
            browser.close()

        duration_s = round(time.monotonic() - started, 2)
        report = {
            "status": "PASS",
            "duration_seconds": duration_s,
            "migration": agent_ready["postgres"]["migration_current"],
            "redis_ping": agent_ready["redis"]["ping_reason"],
            "workers": agent_ready["workers"],
            "anthropic_key_configured": agent_ready["anthropic_key_configured"],
            "headless_agent_status": c_headless,
            "durable_api_tasks_status": c_tasks,
            "receipts_count": 2,
            "mobile_360_overflow_px": overflow,
            "cross_owner_isolation": "404_verified",
            "worker_restart_recovery": "verified",
            "api_restart_persistence": "verified",
            "logout_revocation": "verified",
        }
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(
                    f"## Durable Compose + Playwright E2E — PASS ({duration_s}s)\n\n"
                    f"- Migration: `{report['migration']}` · Redis: `{report['redis_ping']}`\n"
                    f"- Workers: `{report['workers']}`\n"
                    f"- Receipts: `2` · Mobile `360px` overflow: `{overflow}px`\n"
                    f"- Worker kill/restart recovery, API restart persistence, cross-owner `404`, logout revocation: **PASS**\n\n"
                )
        print(json.dumps(report, indent=2))
        return 0
    finally:
        if owner_ids:
            _cleanup_owners(compose, owner_ids)


if __name__ == "__main__":
    raise SystemExit(main())
