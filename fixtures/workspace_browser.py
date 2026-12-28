"""Real Chrome/Chromium Playwright verification for the Phase 2 React workspace & Phase 3 eval lab.

NOTE: Speech recognition is SIMULATED via an injected window.SpeechRecognition stub.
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
SHOTS_DIR = ROOT / "docs" / "screenshots" / "phase2"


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
            with build_opener(ProxyHandler({})).open(f"{url}/api/tasks", timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"Server timed out at {url}")


def _assert_no_overflow(page, label: str):
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0, f"Horizontal overflow of {overflow}px at {label}"


def run_checks(base_url: str, save_shots: bool = True):
    exe = _browser_executable()
    if save_shots:
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe, args=["--disable-gpu"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.set_default_timeout(7000)

        page_errors: list[str] = []
        console_errors: list[str] = []
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        # SIMULATED Web Speech API (explicitly NOT a real microphone test)
        page.add_init_script("""window.SpeechRecognition = class {
          start() {
            setTimeout(() => {
              this.onresult({ results: [[{ transcript: "Task 1 complete karo" }]] });
              this.onend();
            }, 120);
          }
          stop() { this.onend && this.onend(); }
          abort() { this.onend && this.onend(); }
        };""")

        # 1. Empty state @ 1440x900
        page.goto(f"{base_url}/today")
        expect(page.locator("#bv-mode-badge")).to_contain_text("Offline rules")
        expect(page.locator(".bv-summary")).to_contain_text("0 open tasks")
        _assert_no_overflow(page, "empty 1440")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "01_today_empty_1440.png"), full_page=True)

        # 2. Keyboard Enter creates tasks
        inp = page.locator("#bv-command-input")
        inp.fill("Add task Read notes")
        inp.press("Enter")
        expect(page.locator("#bv-notice")).to_contain_text("Created #1 · Read notes")
        inp.fill("Add task Buy milk")
        inp.press("Enter")
        expect(page.locator("#bv-notice")).to_contain_text("Created #2 · Buy milk")
        expect(page.locator(".bv-summary")).to_contain_text("2 open tasks")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "02_today_populated_1440.png"), full_page=True)

        # 3. SIMULATED speech -> lands in Review (never auto-runs!)
        page.locator("#bv-mic-btn").click()
        expect(inp).to_have_value("Task 1 complete karo")
        expect(page.locator("#bv-composer-state")).to_contain_text("Review transcript before running")
        expect(page.locator("#bv-approval-preview")).to_have_count(0)
        expect(page.locator(".bv-summary")).to_contain_text("2 open tasks")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "03_transcript_review_1440.png"), full_page=True)

        # 4. Run -> Approval preview opens, safe default focus on "Keep open"
        page.locator("#bv-run-btn").click()
        expect(page.locator("#bv-approval-preview")).to_contain_text("Complete #1 · Read notes")
        expect(page.locator("#bv-keep-open-btn")).to_be_focused()
        expect(page.locator(".bv-summary")).to_contain_text("2 open tasks · 1 waiting for you")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "04_approval_1440.png"), full_page=True)

        # 5. Cancel keeps task open (via keyboard Enter on focused Keep open!)
        page.keyboard.press("Enter")
        expect(page.locator("#bv-notice")).to_contain_text("Cancelled. Task remains open.")
        expect(page.locator(".bv-summary")).to_contain_text("2 open tasks · 0 waiting for you")

        # 6. Re-open approval & confirm completion -> verified receipt
        page.locator('button[aria-label="Complete task #1 Read notes"]').click()
        expect(page.locator("#bv-approval-preview")).to_contain_text("Complete #1 · Read notes")
        page.locator("#bv-confirm-complete-btn").click()
        expect(page.locator("#bv-receipt-title")).to_contain_text("Completed #1 · Read notes")
        expect(page.locator(".bv-summary")).to_contain_text("1 open task")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "05_verified_receipt_1440.png"), full_page=True)

        # 7. Blocked negative command shows honest error (no receipt written)
        inp.fill("Do not complete task 2")
        inp.press("Enter")
        expect(page.locator("#bv-notice")).to_contain_text("Please give one task command")
        expect(page.locator("#bv-composer-state")).to_contain_text("Command did not execute")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "06_error_blocked_1440.png"), full_page=True)

        # 8. Duplicate title disambiguation
        inp.fill("Add task Buy milk")
        inp.press("Enter")
        expect(page.locator("#bv-notice")).to_contain_text("Created #3 · Buy milk")
        inp.fill("Complete Buy milk")
        inp.press("Enter")
        expect(page.locator("#bv-inspector")).to_contain_text("Complete #2 · Buy milk")
        expect(page.locator("#bv-inspector")).to_contain_text("Complete #3 · Buy milk")

        # 9. Deep links & History search
        page.goto(f"{base_url}/tasks?view=tasks")
        expect(page.locator(".bv-task-row.done")).to_contain_text("Read notes")
        page.goto(f"{base_url}/history")
        expect(page.locator(".bv-receipt-row")).to_have_count(4)
        page.locator('input[type="search"]').fill("Read notes")
        expect(page.locator(".bv-receipt-row")).to_have_count(2)
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "07_history_1440.png"), full_page=True)

        # 10. Eval lab runs isolated original 20 suite without mutating user tasks
        page.goto(f"{base_url}/eval")
        page.locator("#bv-run-offline-eval").click()
        expect(page.locator(".bv-metric-val").first).to_have_text("20/20")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "08_eval_lab_1440.png"), full_page=True)

        # 11. Settings dark theme check
        page.goto(f"{base_url}/settings")
        page.get_by_role("button", name="Dark").click()
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.goto(f"{base_url}/today")
        expect(page.locator(".bv-summary")).to_contain_text("2 open tasks")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "09_today_dark_1440.png"), full_page=True)

        # Switch back to light for responsive checks
        page.goto(f"{base_url}/settings")
        page.get_by_role("button", name="Light").click()

        # 12. Tablet 1024x768 & Mobile 390x844 & 360px overflow check
        page.set_viewport_size({"width": 1024, "height": 768})
        page.goto(f"{base_url}/today")
        expect(page.locator(".bv-h1")).to_have_text("Today")
        _assert_no_overflow(page, "1024x768")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "10_today_1024.png"), full_page=True)

        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/today")
        expect(page.locator(".bv-bottom-nav")).to_be_visible()
        _assert_no_overflow(page, "390x844")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "11_today_mobile_390.png"), full_page=True)

        # Mobile bottom sheet approval check
        page.locator('button[aria-label="Complete task #2 Buy milk"]').click()
        expect(page.locator("#bv-approval-preview")).to_contain_text("Complete #2 · Buy milk")
        if save_shots:
            page.screenshot(path=str(SHOTS_DIR / "12_approval_mobile_390.png"), full_page=False)
        page.locator("#bv-keep-open-btn").click()

        # 360px narrow mobile overflow check across routes
        page.set_viewport_size({"width": 360, "height": 740})
        for path in ("/today", "/tasks?view=tasks", "/approvals", "/history", "/eval", "/settings"):
            page.goto(f"{base_url}{path}")
            expect(page.locator(".bv-h1")).to_be_visible()
            _assert_no_overflow(page, f"360px {path}")

        # 13. Original PR workspace still reachable at /
        page.set_viewport_size({"width": 1280, "height": 820})
        page.goto(f"{base_url}/")
        expect(page.locator("h1")).to_have_text("PR workspace")

        # Filter expected console error from intentional 422 blocked command check
        unexpected_console = [
            msg for msg in console_errors
            if "422" not in msg and "409" not in msg and "Failed to load resource" not in msg
        ]
        assert not page_errors, f"Page errors: {page_errors}"
        assert not unexpected_console, f"Console errors: {unexpected_console}"

        browser.close()
        print("PASS [Phase 2/3 workspace · speech=SIMULATED] 1440/1024/390/360, keyboard, approval, cancel, verify, dup choices, history, eval 20/20, dark mode, PR workspace")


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
