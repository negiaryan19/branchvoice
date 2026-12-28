"""Regression check using only a throwaway Git repository and ephemeral port."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright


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


def smoke(origin: str):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=_browser_executable(), args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1366, "height": 850},
                                permissions=["clipboard-read", "clipboard-write"])
        page.set_default_timeout(6000)
        failures = []
        page.on("pageerror", lambda e: failures.append(str(e)))

        def click(label):
            page.get_by_role("button", name=label, exact=True).first.click()

        def shot(name):
            if os.getenv("BV_SHOTS"):
                Path(os.environ["BV_SHOTS"]).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=Path(os.environ["BV_SHOTS"]) / (name + ".png"), full_page=True)

        def responsive():
            for width in [1366, 1024, 768, 390, 360]:
                page.set_viewport_size({"width": width, "height": 850})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            page.set_viewport_size({"width": 1366, "height": 850})

        page.goto(origin)
        expect(page.get_by_text("Open demo")).to_be_visible()
        responsive()
        shot("start")
        click("Open demo")
        expect(page.locator(".diff")).to_contain_text("Available windows")
        responsive()
        shot("diff")
        page.get_by_label("Filter files").fill("forecast")
        expect(page.locator(".diff")).to_contain_text("1, 6, 12")
        page.get_by_label("Filter files").fill("")
        page.get_by_text("notes.md", exact=True).first.click()
        expect(page.locator(".preview")).to_contain_text("Untracked file")
        page.get_by_label("Include uncommitted changes").uncheck()
        expect(page.locator(".file")).to_have_count(1)
        page.get_by_label("Include uncommitted changes").check()
        expect(page.locator(".file")).to_have_count(3)
        click("Draft from diff")
        expect(page.locator(".render")).to_contain_text("Check not run")
        page.get_by_label("Reviewer notes").fill("Review the updated forecast.")
        click("Markdown")
        expect(page.locator(".raw")).to_contain_text("Review the updated forecast.")
        click("Preview")
        click("Copy PR draft")
        expect(page.get_by_text("PR draft copied.")).to_be_visible()
        with page.expect_download() as dl:
            click("Save .md")
        text = Path(dl.value.path()).read_text()
        assert "Review the updated forecast" in text and "Check not run" in text
        page.locator("nav button").nth(1).click()
        click("Run configured check")
        expect(page.get_by_role("button", name="Cancel")).to_be_focused()
        click("Cancel")
        expect(page.get_by_text("Cancelled. No command ran.")).to_be_visible()
        click("Run configured check")
        click("Approve and run")
        expect(page.locator(".render")).to_contain_text("Command succeeded")
        responsive()
        shot("draft")
        click("Open attached output")
        expect(page.get_by_role("dialog")).to_contain_text("exit 0")
        page.keyboard.press("Escape")
        page.locator("nav button").nth(1).click()
        page.get_by_label("Demo scenario").select_option("fail")
        click("Save check")
        click("Run configured check")
        click("Approve and run")
        expect(page.locator(".render")).to_contain_text("Command failed")
        click("Switch theme")
        page.locator("nav button").first.click()
        page.set_viewport_size({"width": 390, "height": 850})
        expect(page.locator(".diff")).to_be_visible()
        shot("mobile")
        # Round-trip link back to Personal OS
        page.locator("a.back").click()
        expect(page.locator(".bv-h1")).to_be_visible()
        assert not failures, failures
        browser.close()
        print("PASS [PR Desk] repo, patches, filter, working tree, approval focus, cancel, pass, fail, copy, download, theme, round-trip, 5 widths")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
        env = {**os.environ, "BRANCHVOICE_DATA": tmp, "BRANCHVOICE_TASK_MODE": "rules"}
        subprocess.run([sys.executable, "-m", "fixtures.create_demo"], env=env, check=True)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = "http://127.0.0.1:" + str(listener.getsockname()[1])
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app",
             "--fd", str(listener.fileno()), "--log-level", "warning"],
            pass_fds=(listener.fileno(),),
            env=env,
        ) as server:
            listener.close()
            try:
                for _ in range(60):
                    if server.poll() is not None:
                        raise RuntimeError("Server did not start")
                    try:
                        with build_opener(ProxyHandler({})).open(url + "/api/info", timeout=1):
                            break
                    except OSError:
                        time.sleep(0.1)
                smoke(url)
            finally:
                server.terminate()
                server.wait(timeout=10)
