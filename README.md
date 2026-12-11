# BranchVoice

BranchVoice prepares a Markdown PR description from a local Git comparison and, optionally, a check you approve. This first version accepts typed English or Hinglish in a local web UI. It runs on your Mac through a browser.

## Start on your Mac

Use Git, Python 3.11 or newer, and Node 22.12 or newer with npm. From the directory containing the extracted `branchvoice` folder, run:

```bash
cd branchvoice
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m fixtures.create_demo
npm ci --prefix frontend
npm run build --prefix frontend
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000**. FastAPI serves the built React app and API together. Stop with Ctrl+C. On subsequent starts, activate the same environment and run the final command. Use one backend worker.

For frontend development, keep the backend running and open another terminal in `branchvoice/`:

```bash
npm run dev --prefix frontend
```

Open **http://127.0.0.1:5173**. Vite proxies API requests to the local backend.

## Try the demo

1. Click **Open demo**. The fixture opens on `feature/forecast-windows` against `main`. With **Include uncommitted changes** selected, expect three paths: a committed change to `forecast.json`, a working-tree edit to `README.md`, and untracked `notes.md`. Turn the option off to see just `forecast.json`.
2. Enter “PR description mein likho: backend checks chalao.” **Keep as dictation** previews your words. **Draft from diff** generates Markdown with **Check not run**, even when older runs exist. Typing alone starts nothing.
3. Turn **Include uncommitted changes** on. Under **Configured check**, choose a demo scenario and click **Save check**. **Run configured check** opens a preview of the exact argument-quoted command, execution directory, source repo and revision. Choose **Approve and run** or **Cancel**.
4. Open **Open attached output** to inspect stdout and stderr, or save either stream byte-for-byte. Change the scenario, save it, and repeat. **Copy PR draft** copies the displayed Markdown.

| Scenario | Expected evidence |
| --- | --- |
| Passing check | Exit 0, two unittest cases run, terminal summary `OK` |
| Failing check | Exit 1, a real assertion failure for the missing 48-hour horizon |
| Check with a skipped test | Exit 0, terminal summary `OK (skipped=1)` |
| Draft from diff | No attached run ID, Checks section says `Check not run` |

The fixture command runs a bundled, fixed Python unittest harness with isolated interpreter flags. It reads the copied `forecast.json`. This host exception is restricted to the generated fixture path, the bundled harness, and the three exact argument lists. A different command, even in the fixture, requires Docker.

## First FlowCast walkthrough

1. Open a terminal inside **your existing FlowCast checkout** and run `git rev-parse --show-toplevel`. Paste that absolute path into **Local repository** and click **Open repository**.
2. Check the displayed branch and commit. Choose an existing local comparison base, for example `main` or `origin/main`, and click **Apply**. The default uses the locally recorded origin default branch, then `main`, `master`, or `HEAD`. Comparison starts at the common ancestor. Inspection does not fetch, stage files or switch branches.
3. Inspect the changed files. Toggle **Include uncommitted changes** to compare the current working tree or only commits. Working-tree scope includes the net staged and unstaged changes and non-ignored untracked files. Rename pairs appear as a deletion and addition. Tracked line totals exclude binary and untracked file contents.
4. Type “FlowCast ka diff dekho aur PR description draft karo.” Select **Draft from diff** for an immediate local draft. This works with Docker stopped.
5. To run a real check, start Docker Desktop with a local Unix socket and install a trusted runner image. The default is `python:3.12-slim`. If needed, provision it yourself with `docker pull python:3.12-slim`, then reopen the repo. BranchVoice only uses an image already present locally.
6. For a dependency-free Python syntax check, save executable `python` and the following **Arguments** array. Compiled bytecode goes to the container's temporary directory.

   ```json
   ["-X", "pycache_prefix=/tmp/branchvoice-pyc", "-m", "compileall", "-q", "."]
   ```

   For the project's **actual tests**, use a local runner image containing its dependencies and test data. Set `BRANCHVOICE_IMAGE` to that image name when starting the backend. For example, a pytest-equipped image can use executable `python` and arguments `["-m", "pytest", "-q", "-p", "no:cacheprovider"]`. Choose the arguments for your checkout. A syntax check and a test suite report their own results separately.
7. Select **Run configured check**, review the command and working directory, and approve. Read the output and copy the draft. A dirty run can be attached to a working-tree draft for the same snapshot. To attach evidence to a committed-only draft, run the check on a clean checkout of that revision.

## Execution and evidence

- The template uses the Git merge base, commit subjects, file statuses and diff line counts. A zero exit status means the command succeeded. The template quotes a recognized final unittest or pytest summary when the output contains one. Other output is available verbatim in the attached run.
- Approval binds a single use, ten-minute preview to the saved executable, argument array, repository, Git revision, runner image and a fingerprint of working-tree file contents, executable bits and symlink targets. Check and draft requests select fixed backend operations. Typed prose stays in the browser.
- The isolated runner copies tracked and non-ignored untracked inputs into a temporary snapshot, mounts it read-only at `/workspace`, and runs the exact argv without shell interpolation. The container runs as a non-root user with networking disabled, bounded memory and processes, and a writable `/tmp`. It receives no host credentials or Git metadata. Dependencies belong in the image. Checks that need submodules, ignored assets or live services require a different setup. The check time limit is 90 seconds.
- The UI shows **Isolation unavailable** when a local daemon or suitable image cannot be found. The app never falls back to executing a user-configured real-repo command on the host.
- Run evidence records the repo, branch, commit, dirty flag, input fingerprint, argv, working directory, runner, timestamps, exit status, stdout and stderr. **Recent check runs** reopens results after refreshing. **Use in draft** validates the revision and workspace again. Editing an untracked file on the same dirty commit invalidates its earlier evidence.
- Settings and runs stay in `.branchvoice/branchvoice.sqlite3`. The generated fixture lives under `.branchvoice/demo/`. Set `BRANCHVOICE_DATA` to a private local directory to use another location. Generated data, logs, dependencies and build outputs are excluded from Git. The running app uses loopback connections and local assets.

## Repeat the verification

With the virtual environment active, run:

```bash
python -m fixtures.verify
```

The checks start a real HTTP server with a fresh temporary Git fixture and SQLite database. They cover successful, failed and skipped checks, raw output, diff-only drafting, working-tree scope, changed check configuration, stale snapshots and repeated approvals. The generated demo in your normal workspace is preserved.

## Source layout

| Folder | Contents |
| --- | --- |
| `frontend/` | React and TypeScript UI, Vite configuration, npm lockfile |
| `backend/` | FastAPI endpoints, read-only Git inspection, execution, SQLite and Markdown generation |
| `fixtures/` | Demo repository setup, fixed demo check and repeatable verification |

## Durable cloud jobs (development)

The cloud API runs separately from the local UI. Docker Compose starts PostgreSQL,
Redis, a migration service, a dispatcher, a Celery worker and the API. Its port
is bound to loopback. This single-user development slice accepts text and queues
a proposed backend check for approval. Approval decisions and test execution
belong to a later slice.

```bash
docker compose up --build -d
curl --fail http://127.0.0.1:8800/api/v1/ready
```

Submit an example using the actual commit from your FlowCast checkout:

```bash
sha=$(git -C /path/to/FlowCast rev-parse HEAD)
curl --fail-with-body http://127.0.0.1:8800/api/v1/jobs \
  -H 'Content-Type: application/json' \
  -d "{\"input_text\":\"Backend tests chalao aur PR description bana do.\",\"repo_context\":{\"repo\":\"FlowCast\",\"branch\":\"fix/redis-lock\",\"commit_sha\":\"$sha\"}}"
```

Open the returned `events_url` on the same origin. After disconnecting,
substitute the last received numeric event ID for `CURSOR`:

```bash
curl -N http://127.0.0.1:8800/api/v1/jobs/JOB_UUID/events
curl -N -H 'Last-Event-ID: CURSOR' http://127.0.0.1:8800/api/v1/jobs/JOB_UUID/events
```

Submission commits the job, its first event and a pending-dispatch flag in
one transaction. The dispatcher retries after broker failures. Conditional
state transitions make duplicate Celery deliveries safe. The final event
for this slice is `AWAITING_APPROVAL`. A stream subscribes to Redis before
querying PostgreSQL, emits rows in ID order and polls again after missed
wake-ups. Event IDs are global, so gaps between IDs within one job are normal.

Run the integration suite with live services:

```bash
docker compose --profile test build cloud-test
docker compose run --rm cloud-test
```

The suite prints the median, p95 and maximum HTTP submission time for 20
requests. It also checks replay against stored rows, overlapping live messages,
broker retry, duplicate delivery, input validation and a populated migration.
Stop the development stack with `docker compose down`. Named volumes retain
the jobs and queue.
