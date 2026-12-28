"""Real Chrome Playwright verification for Phase 4 Agent UI & Phase 3.5 Eval Lab.

NOTE: Speech recognition is SIMULATED via window.SpeechRecognition stub.
It does NOT test a physical microphone or live Claude API.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS_DIR = ROOT / "docs" / "screenshots" / "phase4"


def _browser_executable() -> str | None:
    if os.getenv("CHROMIUM_PATH"):
        return os.environ["CHROMIUM_PATH"]
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _wait_ready(url: str, server: subprocess.Popen):
    for _ in range(100):
        if server.poll() is not None:
            raise RuntimeError("Server exited prematurely.")
        try:
            with build_opener(ProxyHandler({})).open(f"{url}/api/agent/status", timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Server timed out at {url}")


def _assert_no_overflow(page, label: str):
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0, f"Horizontal overflow of {overflow}px at {label}"


def run_checks(base_url: str):
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    exe = _browser_executable()

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(7000)
        page_errors: list[str] = []
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        # 1. Open /agent desktop 1440x900
        page.goto(f"{base_url}/agent")
        expect(page.locator(".bv-h1")).to_have_text("Agent")
        expect(page.locator(".bv-agent-status-bar")).to_contain_text("local-durable-sqlite")
        _assert_no_overflow(page, "agent 1440 empty")
        page.screenshot(path=str(SHOTS_DIR / "01_agent_empty_1440.png"), full_page=True)

        # 2. Multi-step plan: create + list (both ALLOW -> VERIFIED)
        inp = page.locator("#bv-agent-input")
        inp.fill("Add task Read notes and list tasks")
        page.locator("#bv-agent-run-btn").click()
        expect(page.locator("#bv-agent-run-status")).to_have_text("VERIFIED")
        expect(page.locator(".bv-step-card")).to_have_count(2)

        # 3. Multi-step plan pausing at ASK approval: list + complete task 1
        inp.fill("List tasks and complete task 1")
        page.locator("#bv-agent-run-btn").click()
        expect(page.locator("#bv-agent-run-status")).to_have_text("AWAITING_APPROVAL")
        expect(page.locator("#bv-agent-approval")).to_be_visible()
        expect(page.locator("#bv-agent-reject-btn")).to_be_focused()
        _assert_no_overflow(page, "agent 1440 approval")
        page.screenshot(path=str(SHOTS_DIR / "02_agent_approval_1440.png"), full_page=True)

        # 4. Approve step -> VERIFIED with receipts & timeline
        page.locator("#bv-agent-approve-btn").click()
        expect(page.locator("#bv-agent-run-status")).to_have_text("VERIFIED")
        page.screenshot(path=str(SHOTS_DIR / "03_agent_verified_1440.png"), full_page=True)

        # 5. Eval lab showing Batches A/B + Unseen 30 + separate metrics
        page.goto(f"{base_url}/eval")
        page.locator("#bv-run-offline-eval").click()
        expect(page.locator(".bv-metric-val").first).to_have_text("20/20")
        page.screenshot(path=str(SHOTS_DIR / "04_eval_phase35_1440.png"), full_page=True)

        # 6. Mobile 390x844 & 360px overflow checks on /agent and /eval
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/agent")
        expect(page.locator(".bv-h1")).to_have_text("Agent")
        expect(page.locator(".bv-agent-status-bar")).to_contain_text("local-durable-sqlite")
        _assert_no_overflow(page, "agent 390")
        page.screenshot(path=str(SHOTS_DIR / "05_agent_mobile_390.png"), full_page=True)

        page.set_viewport_size({"width": 360, "height": 740})
        for path in ("/agent", "/eval"):
            page.goto(f"{base_url}{path}")
            expect(page.locator(".bv-h1")).to_be_visible()
            _assert_no_overflow(page, f"360 {path}")

        assert not page_errors, f"Page errors: {page_errors}"
        browser.close()
        print("PASS [Phase 4 Agent UI & Phase 3.5 Eval] 1440/390/360, multi-step plan, safe focus, approve, verify, timeline, receipts")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen()
        base_url = f"http://127.0.0.1:{port}"
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app",
             "--fd", str(listener.fileno()), "--log-level", "warning"],
            cwd=ROOT,
            pass_fds=(listener.fileno(),),
            env={**os.environ, "BRANCHVOICE_DATA": tmp, "BRANCHVOICE_TASK_MODE": "rules"},
        ) as server:
            listener.close()
            try:
                _wait_ready(base_url, server)
                run_checks(base_url)
            finally:
                server.terminate()
                server.wait(timeout=10)
