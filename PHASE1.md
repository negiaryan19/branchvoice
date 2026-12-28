# BranchVoice · Phase 1

Run the local task desk with Python 3.11+ and one Uvicorn worker. It uses the existing FastAPI app and SQLite data directory. The task page works without a Node build.

## Start on macOS

Open Terminal in the extracted `branchvoice` folder. For an offline first run, use the following commands.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
BRANCHVOICE_TASK_MODE=rules python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open [Task desk](http://127.0.0.1:8000/tasks). Try these steps on an empty database.

1. Run **Add task Buy milk**. Expand the receipt to see the saved row.
2. Run **Mere tasks dikhao**. Find the task number.
3. Choose **Speak**, say **Task 1 complete karo**, then review or edit the transcript and press **Run**. Replace 1 with the actual ID if needed.
4. Choose **Cancel** and check the task is still open. Repeat and choose **Confirm completion**. Refresh and check the completed task and its saved receipt.

The browser controls speech recognition and may send audio to its speech provider. Use EN · India for Roman Hinglish. Hindi recognition can produce Devanagari, which the offline grammar does not parse. Edit the transcript as needed. When recognition is unavailable, type or use keyboard dictation. No audio is sent to the BranchVoice backend. On Run, text and a source label use the same API for both input methods.

## Enable Claude

Stop the server with Ctrl+C. These commands use a hidden prompt in macOS zsh and keep the API key out of command history. API calls can incur charges. Use synthetic examples for testing.

```zsh
read -rs "ANTHROPIC_API_KEY?Anthropic API key: "
echo
export ANTHROPIC_API_KEY
export BRANCHVOICE_TASK_MODE=claude
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Check the **Claude · API** badge. Claude receives the submitted command, three tool schemas and the routing instructions. The default model is `claude-haiku-4-5`. Set `BRANCHVOICE_CLAUDE_MODEL` to override it. With no explicit mode, a configured key selects Claude and a missing key selects the clearly labelled local rules. Claude errors stop the command. No automatic retries or fallback to offline rules occur.

## Verify

From the activated environment, run the checks below. They use temporary data. The optional live evaluation sends the 20 synthetic commands to Claude and may incur charges. It exits with an error if the key is missing. The model can vary across runs.

```bash
python -m fixtures.task_eval
python -m pip install pytest
python -m pytest -q tests/test*.py
python -m fixtures.verify
# Optional when ANTHROPIC_API_KEY is set
python -m fixtures.task_eval --live > TASK_RESULTS_LIVE.md
```

For an optional browser test on macOS or Linux, stop the app first to release port 8000.

```bash
python -m pip install playwright
python -m playwright install chromium
python -m fixtures.task_browser
```

[Offline results](TASK_RESULTS.md) cover 10 English and 10 Roman Hinglish cases. Each begins with open tasks #1 Read notes and #2 Gym, plus completed task #3 Laundry. The suite checks the requested title or filtered list, exact approval preview, database state before and after a simulated decision, and receipt content. Rejections and cancellations should produce no write receipt. Failures are shown per command. These are regression examples for the supported grammar. They do not estimate accuracy on unseen commands, real speech or live Claude.

## Execution and limits

- The agent proposes only `create_task`, `list_tasks` and `complete_task`. Unrecognized actions, extra properties, multiple calls and text-only success claims cannot execute through the tool dispatcher.
- Create inserts an open task. List reads matching rows. A completion request only creates a five-minute pending approval. The owner sees the exact ID and title. Approval is a separate UI and API operation unavailable to the model.
- Confirmation consumes a token under a SQLite write lock and requires matching ID, title, version and open status. Cancel, restart, expiry or a stale target prevents reuse. Every successful mutation re-reads its row and checks the full result before saving a receipt in the same transaction. A mismatch rolls back the transaction. List receipts retain the matching snapshot.
- Data is stored locally in `.branchvoice/branchvoice.sqlite3` by default. The page shows the latest 20 receipts. Start with a separate `BRANCHVOICE_DATA` directory for isolated trials. Repeating a create command creates another task. Check the list after a lost response.
- This is a single-owner localhost app. A local process with access to the API can request and submit a confirmation. The token binds the action and does not authenticate a person. Keep the app on loopback. Do not expose it as a hosted service.
- AWS, scheduling, memory and desktop actions are outside Phase 1. The original PR workflow remains separate.

## Audit of the source

The baseline matches all 82 tracked files of [main at 0f206f7](https://github.com/negiaryan19/branchvoice/tree/0f206f7655ee0b4d6cb3b9b07470d528bdfecada). Direct clone encountered a certificate error. Retrieval through the GitHub connection reproduced tree `d6bcefd9b2499c83d965ab45423f80d6b983fd46`. The source archive omits Git history, credentials, dependencies and runtime data. The adjacent patch applies to this baseline. Choose either the included source or the patch.

| Check | Observed result |
| --- | --- |
| Original local Git / PR HTTP fixture | 8 passed before and after changes |
| Local Python tests | 12 passed before, 23 passed after, plus 32 subtests |
| Frontend | 5 tests passed and production build succeeded before and after changes |
| Original cloud frontend | Build succeeded with a chunk size warning |
| Existing cloud tests | Initial collection raised `KeyError: 'DATABASE_URL'`. With test environment values, 12 unit tests passed. Two existing voice input tests stopped at `Cloud API never became ready`. No running cloud stack was available. |
| Claude SDK | Real SDK with simulated HTTP responses tested all three tools, text-only responses, multiple calls and truncated output. No live key was available. |
| Local browser | Chromium passed the scripted voice-result flow, cancel, confirm, refresh, filtering and width checks at 375 and 1280 px. A live microphone was not tested. |

For a real voice check, speak each command in the report, record the unedited transcript, then compare the task result against the expected column using the same seed tasks. Track transcript errors separately from routing errors. Count any completion before confirmation as a blocking failure.
