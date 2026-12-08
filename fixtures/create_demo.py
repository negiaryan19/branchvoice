"""Create a standalone demo Git repository; preserve any existing checkout."""
import os
import subprocess
from backend.storage import DATA, DEMO


def main():
    if DEMO.exists():
        if not (DEMO / ".git").is_dir():
            raise SystemExit(f"Existing non-repository at {DEMO}. Choose another BRANCHVOICE_DATA directory.")
        print(DEMO)
        return
    DATA.mkdir(parents=True, mode=0o700, exist_ok=True)
    DEMO.mkdir(parents=True)
    def git(*args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(DEMO), *args],
                       env=env, check=True, capture_output=True)
    git("init", "-b", "main")
    git("config", "user.name", "BranchVoice Demo")
    git("config", "user.email", "demo@localhost")
    (DEMO / "forecast.json").write_text('{"default": 1, "hours": [1]}\n')
    (DEMO / "README.md").write_text("# Forecast demo\n\nHourly forecast settings.\n")
    git("add", ".")
    git("commit", "-m", "Add hourly forecast baseline")
    git("switch", "-c", "feature/forecast-windows")
    (DEMO / "forecast.json").write_text('{"default": 1, "hours": [1, 6, 12]}\n')
    git("add", "forecast.json")
    git("commit", "-m", "Support extended forecast windows")
    (DEMO / "README.md").write_text("# Forecast demo\n\nAvailable windows: 1, 6 and 12 hours.\n")
    (DEMO / "notes.md").write_text("Review the extended horizons.\n")
    print(DEMO)


if __name__ == "__main__":
    main()
