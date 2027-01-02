# BranchVoice

**Phase 1 task desk** · [Run the three-tool agent](PHASE1.md) at `/tasks`. See the [20-command offline evaluation](TASK_RESULTS.md). The original PR workflow is still available at `/` after the frontend build.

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

## Trusted local Sentinel policy

`backend/sentinel.py` is a deterministic gate between untrusted planning and
trusted local tools. Construct it with the local workspace roots the user has
selected, then evaluate a `ProposedAction`. Read-only operations use an exact
command allowlist and return `ALLOW`; state-changing operations return `ASK`
only when target, command where required, and full commit SHA are present. The
`approval_binding` SHA-256 changes if any approved field changes. Unknown
actions, shell composition, workspace escapes, forced recursive deletion,
Keychain access, environment dumps, and `.env`, `.ssh`, `.aws`, `/etc`, or
`/System` targets return `DENY`. The Sentinel performs no execution itself.

## Durable cloud jobs (development)

The cloud API runs separately from the local UI. Docker Compose starts PostgreSQL,
Redis, a migration service, a dispatcher, a Celery worker and the API. Its port
is bound to loopback. This single-user development slice submits a repository-pinned
job, creates a persistent step approval atomically, and records an idempotent
`APPROVED` or `REJECTED` decision (`APPROVED` / `CANCELLED` job state) before
any sandbox execution layer is added.

```bash
docker compose up --build -d
curl --fail http://127.0.0.1:8800/api/v1/ready
```

### Walkthrough: submit → reopen → decide → reconnect

1. **Submit** a job pinned to your repository branch and full commit SHA (`POST /api/v1/jobs`):

```bash
sha=$(git -C /path/to/FlowCast rev-parse HEAD)
curl --fail-with-body http://127.0.0.1:8800/api/v1/jobs \
  -H 'Content-Type: application/json' \
  -d "{\"input_text\":\"Backend tests chalao aur PR description bana do.\",\"repo_context\":{\"repo\":\"FlowCast\",\"branch\":\"fix/redis-lock\",\"commit_sha\":\"$sha\"}}"
# -> {"id":"<JOB_UUID>","status":"QUEUED","events_url":"/api/v1/jobs/<JOB_UUID>/events"}
```

2. **Stream** initial events until `AWAITING_APPROVAL` and note the last numeric `id:` (`CURSOR`), then close the connection:

```bash
curl -N http://127.0.0.1:8800/api/v1/jobs/<JOB_UUID>/events
# ...
# id: 3
# event: job
# data: {"type": "AWAITING_APPROVAL", "payload": {"command": "pytest tests/backend -q", "commit_sha": "<40-char-sha>"}}
```

3. **Reopen** the pending approval later (`GET /api/v1/jobs/<JOB_UUID>/approval`):

```bash
curl --fail http://127.0.0.1:8800/api/v1/jobs/<JOB_UUID>/approval
# -> {"approval_id":"<APPROVAL_UUID>","job_id":"<JOB_UUID>","step_id":1,"job_status":"AWAITING_APPROVAL","step_status":"AWAITING_APPROVAL","repo":"FlowCast","branch":"fix/redis-lock","commit_sha":"<40-char-sha>","command":"pytest tests/backend -q","decision":"PENDING","decided_at":null,"created_at":"...","events_url":"/api/v1/jobs/<JOB_UUID>/events"}
```

4. **Decide** (`POST /api/v1/jobs/<JOB_UUID>/approvals/<APPROVAL_UUID>` with `"APPROVED"` or `"REJECTED"`):

```bash
curl --fail-with-body -X POST http://127.0.0.1:8800/api/v1/jobs/<JOB_UUID>/approvals/<APPROVAL_UUID> \
  -H 'Content-Type: application/json' \
  -d '{"decision":"APPROVED"}'
# -> {"approval_id":"<APPROVAL_UUID>","job_id":"<JOB_UUID>","step_id":1,"job_status":"APPROVED","step_status":"APPROVED","repo":"FlowCast","branch":"fix/redis-lock","commit_sha":"<40-char-sha>","command":"pytest tests/backend -q","decision":"APPROVED","decided_at":"...","created_at":"...","events_url":"/api/v1/jobs/<JOB_UUID>/events"}
```

5. **Reconnect** after disconnect using `Last-Event-ID: <CURSOR>` to receive the recorded decision event once:

```bash
curl -N -H 'Last-Event-ID: 3' http://127.0.0.1:8800/api/v1/jobs/<JOB_UUID>/events
# id: 4
# event: job
# data: {"type": "APPROVED", "payload": {"approval_id": "<APPROVAL_UUID>", "step_id": 1, "decision": "APPROVED", "decided_at": "...", "repo": "FlowCast", "branch": "fix/redis-lock", "commit_sha": "<40-char-sha>", "command": "pytest tests/backend -q"}}
```

Notes:
- Decision requests only accept `{"decision": "APPROVED" | "REJECTED"}`; attempting to override `command` or `commit_sha` returns HTTP `422`.
- Repeating the same decision is idempotent and returns the original `decision` and `decided_at` timestamp; sending the opposite decision afterward returns HTTP `409`. Rejection transitions the job to `CANCELLED`.
- Submission commits the job, its initial event and a pending-dispatch flag in one transaction; worker transitions lock `jobs` before inserting the step, `PENDING` approval and `AWAITING_APPROVAL` event together. `/api/v1/ready` verifies Alembic revision `0003` and Redis connectivity.

Run the integration suite with live services:

```bash
docker compose --profile test build cloud-test
docker compose run --rm cloud-test
```

Stop the development stack with `docker compose down`. Named volumes retain
the jobs, approvals and queue.

## Approved cloud execution and receipts

Alembic `0004` adds one durable execution receipt per approved step and a
separate execution dispatch outbox. Rejection creates no receipt. Approvals for
an absolute local repository path are dispatched idempotently; the worker checks
that the checkout is clean and that branch, `HEAD`, saved command, and approved
commit SHA still match before calling the existing `checks.py` runner. The runner
retains its 90-second limit, read-only snapshot, credential-free environment and
`--network=none` Docker isolation. Stdout and stderr are bounded and appended as
ordered `EXECUTION_LOG` events, so reconnecting with `Last-Event-ID` replays the
same evidence. `GET /api/v1/jobs/{job_id}/receipt` returns the pinned final
receipt, including exact exit code and SHA. A nonzero test exit is still a
`VERIFIED` receipt because the failure evidence is real; runner or stale-checkout
errors become `FAILED` or `STALE`.

The Compose worker cannot see arbitrary Mac paths and the dispatcher defaults to
native execution mode. Start the trusted worker on the Mac with explicit workspace
roots. The development Postgres service is exposed only on loopback port `55432`:

```bash
export DATABASE_URL='postgresql+psycopg://branchvoice:branchvoice@127.0.0.1:55432/branchvoice'
export BRANCHVOICE_WORKSPACE_ROOTS="$HOME/Developer:$HOME/Projects"
.venv/bin/python -m backend.cloud.native_worker
```

Each root must already exist and be absolute. The worker claims only receipts with
absolute repository paths inside those roots. It refuses dirty, moved-branch, stale
SHA, and saved-command mismatches before execution. A duplicate worker cannot claim
the same pending receipt; an execution left `RUNNING` for more than three minutes
is reclaimed because the isolated runner has a hard 90-second limit. Never include
the home directory, `.ssh`, `.aws`, or credential folders in workspace roots.
Relative demo repository labels remain approval-only. Docker receives only the
read-only repository snapshot and the fixed check command, never host credentials.

## Voice transcription (development)

The Cloud Studio records up to 60 seconds of audio in the browser and sends it
to the cloud API, which calls Groq's `whisper-large-v3-turbo` model. BranchVoice
does not persist the recording. Put the provider key in the repository root
`.env` file; that file is ignored by Git:

```bash
GROQ_API_KEY=gsk_your_key_here
```

Restart `cloud-api` after adding or changing the key:

```bash
docker compose up --build -d cloud-api
npm run dev:cloud --prefix frontend
```

The transcription response preserves both the provider output and the normalized
command text as `raw_text` and `clean_text`. It also returns a conservative
allowlisted intent (`action`, `target`, `command`, and `params`). Unknown speech
returns `action: "unknown"` and never invents a shell command. Edit
`config/aliases.json`, or point `BRANCHVOICE_ALIASES_FILE` at a private JSON
file with the same schema, to add spoken technical terms and local path aliases.

When the API runs directly on an Apple Silicon Mac, install `mlx-whisper` in
that environment and set `VOICE_TRANSCRIBER=mlx` to use it without Groq.
`VOICE_TRANSCRIBER=auto` (the default) uses Groq when configured and falls back
to local `mlx-whisper` when the provider is unavailable. The Docker cloud API
normally uses Groq because MLX is a macOS Apple Silicon runtime.

Open `http://127.0.0.1:5174/cloud.html#/workspace`, allow microphone access, then use the
button or press **Option+Space** to start and stop recording. The returned text
is inserted into the editable intent field. The shortcut works while the
BranchVoice page is open and focused. A system-wide Fn shortcut requires the
native desktop helper and macOS Accessibility permission.

## Phase 4.2B Durable Agent Stack (Zero-Cost Local Demo)

Run PostgreSQL, Redis, Alembic migrations, `agent-api`, the transactional outbox
`dispatcher`, recovery `supervisor`, and the Celery `worker` locally with **no paid
API keys** (`router_mode=rules`). Copy `.env.cloud.example` to `.env` if you want
to customize ports or credentials:

```bash
cp .env.cloud.example .env
# Edit POSTGRES_PASSWORD in .env for your local environment
docker compose up --build -d postgres redis migrate agent-api dispatcher supervisor worker
curl --fail http://127.0.0.1:8801/api/agent/ready
```

Endpoints exposed on `http://127.0.0.1:8801`:
- `GET /api/agent/health` — live liveness, migration head (`0008`), Redis ping, worker heartbeats, and outbox backlog.
- `GET /api/agent/ready` — returns `200` only when PostgreSQL, migration `0008`, Redis, a Celery worker with `branchvoice.agent.execute_run`, and the dispatcher are all healthy (`503` otherwise).
- `POST /api/agent/runs` — returns `202` in `BRANCHVOICE_AGENT_EXECUTION_MODE=celery` after committing the run and outbox intent atomically.
- `GET /api/agent/runs/{id}/checkpoints`, `GET /api/agent/runs/{id}/receipts`, `POST /api/agent/runs/{id}/retry`, `GET /api/agent/approvals/pending`, `GET /api/agent/outbox/failed`.

Shut down gracefully with `docker compose down` (volumes `pgdata` and `redisdata` preserve state).
To run the real PG + Redis + Celery E2E test suite against disposable Docker containers:

```bash
make test-cloud
```

## Automated CI & Local Developer Commands (Phase 4.3A)

GitHub Actions (`.github/workflows/ci.yml`) runs 6 parallel zero-paid-API jobs on every PR targeting `main`: backend quality/lint/types, frozen 100-prompt deterministic eval gate, isolated PostgreSQL 16 + Redis 7 + Celery integration, full 9-service Docker Compose + Playwright E2E, frontend build/audit + 4 local browser suites, and security/secret/workflow hygiene (`gitleaks`, `actionlint`, `pip-audit`).

See [`docs/CI.md`](docs/CI.md) and [`docs/TESTING.md`](docs/TESTING.md) for full details and `Makefile` commands (`make lint`, `make hygiene`, `make test`, `make test-eval`, `make test-ui`, `make test-e2e`, `make test-cloud`, `make ci`).
