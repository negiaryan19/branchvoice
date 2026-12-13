# Manual setup and acceptance tasks

The workspace is wired to the local BranchVoice Cloud API. The tasks below cover
human acceptance, provider accounts, trusted native execution, and deployment.

## 1. Review the UI now

- [ ] Open `http://127.0.0.1:5174/cloud.html` after `npm run dev:cloud`.
- [ ] Check landing, local profile/guest entry, Workspace, History and Integrations.
- [ ] Start the Compose stack, submit a SHA-pinned job, reopen its approval, reject
  one job, and approve one job while a trusted worker is running.
- [ ] Confirm SSE reconnect preserves the cursor and a final receipt shows the exact
  command, commit SHA, runner, and exit code.
- [ ] Try the microphone yourself: allow permission, speak, stop, then try denying
  permission. Confirm successful speech lands in the command input and provider
  failures remain actionable.
- [ ] Confirm the microphone indicator ends when you leave Workspace or hide the tab.
- [ ] Check keyboard-only navigation, browser zoom, reduced motion in system settings,
  and a real phone. Confirm readable text, reachable buttons and no page-wide overflow.
- [ ] Review wording, branding and sample content before marking the draft PR ready.

## 2. Resend email setup — when email is needed

- [ ] Create or sign into your Resend account yourself.
- [ ] Choose a sending subdomain that you own, such as `mail.your-domain.com`.
- [ ] Add it under Domains, copy the exact DNS records provided by Resend into
  your DNS host, and wait for the dashboard to report verification. Preserve
  existing mail records; use Resend's provider-specific DNS guide if needed.
- [ ] Decide the From address, display name, reply-to inbox, and the email types
  you actually want (for example, sign-in or a completed-handoff notification).
- [ ] Create a sending API key restricted to the intended domain where available.
  Store it in the **future backend's secret manager**, not in browser code,
  `VITE_*` variables, local storage, a Git commit, or a PR comment.
- [ ] Once the backend mail integration exists, send a test to your own inbox and
  verify delivery, the From identity, links, and reply behavior.

Official guides: [verified domains](https://resend.com/docs/dashboard/domains/introduction)
and [API key management](https://resend.com/docs/dashboard/api-keys/introduction).

**Backend work still needed:** a server mail adapter, templates, authenticated
triggers, rate limiting, retry/idempotency handling, delivery-event verification
and failure reporting. Email sign-in also needs token issuance, expiry and session
validation. Resend transports mail; this PR does not implement those auth flows.
No Resend environment variable is consumed by this frontend.

## 3. GitHub and account sign-in

- [ ] Choose the production domain and confirm the account-auth approach.
- [ ] Register the GitHub application required by that approach. If using a GitHub
  App for repository integration, request only the repository permissions needed
  for the intended read and PR operations, and install on a test repository first.
- [ ] Set the callback URL to the actual server callback once it is implemented.
  `#/login` is a client demo route, not an OAuth callback.
- [ ] Store app credentials in the backend secret manager.
- [ ] Test sign-in, sign-out, expired sessions, declined authorization, and denied
  repository access after the backend integration is implemented.

Official guide: [GitHub user authorization callback URLs](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-user-authorization-callback-url).

**Backend work still needed:** the auth exchange, session handling, token storage,
repository permissions and editor context bridge. The existing local display name
is only a browser profile and confers no authentication or authorization.

## 4. Voice services

- [ ] Create/sign into Sarvam and select the speech-to-text API suitable for the
  live workflow. Confirm your account's model access and usage limits.
- [ ] Put the provider key in the server secret manager.
- [ ] Decide whether Whisper fallback is local or hosted; provision that option
  only if it is needed, and keep hosted provider credentials server-side.
- [ ] After integration, test English, Hinglish, repo names, silence, permission
  denial, interruptions and network loss. Decide audio retention and explain it
  in the product before enabling uploads.

Official guide: [Sarvam speech API choices](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/which-api-to-use).

The backend already provides audio upload, Groq Whisper transcription, alias and
filler cleanup, structured intent, and optional local MLX fallback. Production
still needs authentication, quotas, retention policy, cancellation, and provider
monitoring.

## 5. Cloud execution and durable history

- [ ] Choose the deployment environment for the existing cloud API, PostgreSQL,
  Redis and workers; configure secrets, migrations, persistence and backups there.
- [ ] Configure the frontend's same-origin API routing to the deployed API.
  The Vite development proxy is not a production reverse proxy.
- [ ] Set a Grafana URL only once a dashboard exists and access is configured.
- [ ] After live wiring, verify reopen/approve/reject/reconnect against real
  commit-pinned jobs, including worker failure and moving branch HEAD.

The workspace already connects to jobs, SSE replay, durable approvals, and server
receipts. A trusted native worker must be installed for absolute Mac repository
paths because Compose cannot access arbitrary host paths. GitHub publishing still
needs a configured MCP transport and credentials behind Sentinel approval.

## 6. Frontend deployment

- [ ] Choose a host, repository branch and domain.
- [ ] Use `frontend` as the build root, install with `npm ci`, build with
  `npm run build:cloud`, and publish `frontend/dist-cloud` relative to the repo
  (or `dist-cloud` relative to the build root).
- [ ] Serve `/cloud.html`, or configure an explicit `/` redirect to it. Preserve
  the `assets/` directory. Hash routes need no additional per-route server rewrites.
- [ ] Enable HTTPS and check asset loading, fonts, refresh, deep links and clipboard
  behavior on the deployed URL. Add your own favicon/metadata if branding changes.
- [ ] If this is published before live integrations exist, retain all demo and
  sample labels. Do not present sample test results as real execution evidence.

No external accounts, DNS records, credentials, mail sends, or deployment settings
were changed by this frontend work. None of these setup tasks is required to
review the local UI or the draft PR.
