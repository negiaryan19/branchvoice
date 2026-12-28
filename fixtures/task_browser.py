"""Local Chromium/Chrome browser check using an ephemeral loopback port.

NOTE: Speech recognition is SIMULATED in this fixture via an injected
window.SpeechRecognition stub. It does NOT test a physical microphone.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

from playwright.sync_api import sync_playwright, expect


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


def smoke_lite(base_url: str, executable_path: str | None):
    """Verify the Python-only fallback UI at /tasks/lite with SIMULATED speech."""
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=executable_path, args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1280, "height": 820})
        page.set_default_timeout(5000)
        failures = []
        page.on("pageerror", lambda exc: failures.append(str(exc)))
        # SIMULATED speech recognition stub — not a real microphone test.
        page.add_init_script("""window.SpeechRecognition=class {
          start(){this.onresult({results:[[{transcript:"Task 1 complete karo"}]]});this.onend()}
        }""")
        page.goto(f"{base_url}/tasks/lite")
        el = page.locator
        expect(el("#mode")).to_have_text("Offline rules")
        el("#text").fill("Add task Buy milk")
        el("#send").click()
        expect(el("#items")).to_contain_text("Buy milk")
        el("#mic").click()
        expect(el("#text")).to_have_value("Task 1 complete karo")
        expect(el("#approval")).not_to_be_visible()
        expect(el("#count")).to_have_text("1 open")
        el("#send").click()
        expect(el("#preview")).to_have_text("#1 · Buy milk")
        expect(el("#count")).to_have_text("1 open")
        el("#cancel").click()
        expect(el("#notice")).to_contain_text("Cancelled")
        expect(el("#count")).to_have_text("1 open")
        el("#mic").click()
        el("#send").click()
        el("#confirm").click()
        expect(el("#count")).to_have_text("0 open")
        page.reload()
        expect(el(".task.done")).to_contain_text("Buy milk")
        expect(el("#ledger")).to_contain_text("voice")
        el("#text").fill("Done tasks dikhao")
        el("#send").click()
        expect(el("#ledger")).to_contain_text("Listed 1")
        for width in (1280, 360):
            page.set_viewport_size({"width": width, "height": 820})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"overflow at {width}"
        assert not failures, failures
        browser.close()
        print("PASS [lite fallback · speech=SIMULATED] create, review, cancel, approve, reload, filter, 1280/360")


if __name__ == "__main__":
    exe = _browser_executable()
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen()
        base_url = f"http://127.0.0.1:{port}"
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app",
             "--fd", str(listener.fileno()), "--log-level", "warning"],
            pass_fds=(listener.fileno(),),
            env={**os.environ, "BRANCHVOICE_DATA": tmp, "BRANCHVOICE_TASK_MODE": "rules"},
        ) as server:
            listener.close()
            try:
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError(f"Server failed to start on ephemeral port {port}.")
                    try:
                        with build_opener(ProxyHandler({})).open(f"{base_url}/api/tasks", timeout=1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError(f"Server timed out on ephemeral port {port}.")
                smoke_lite(base_url, exe)
            finally:
                server.terminate()
                server.wait(timeout=10)
