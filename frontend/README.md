# BranchVoice product UI

A product frontend for the BranchVoice cloud workflow. Open the landing page,
enter a local profile or continue as a guest, then use the workspace for voice
transcription, durable job submission, immutable approvals, SSE events, and
SHA-pinned execution receipts. Authentication, mail, native repository access,
and GitHub publishing still require their trusted connectors.

## Run locally

From `frontend/`, using Node 22.6+ (the UI test runner uses type stripping):

```sh
npm ci
npm run dev:cloud
```

Open http://127.0.0.1:5174/cloud.html. Vite proxies the Cloud API routes to
`127.0.0.1:8800`; start the Compose stack before exercising the real workflow.

```sh
npm run test:ui
npm run build:cloud
npm run preview:cloud
```

The cloud build writes `dist-cloud/`; preview is at
http://127.0.0.1:4174/cloud.html. The original local entry, Vite config, backend,
and `dist/` remain separate. Hosting must serve `cloud.html` as the entry or
explicitly redirect `/` there; there is no generated `dist-cloud/index.html`.

## Screens and behavior

| Route | Purpose |
| --- | --- |
| `#/` | Voice-focused landing, English/Hinglish example, workflow and sample receipt |
| `#/login` | Optional browser-session display name; guest access, no account sign-in |
| `#/workspace` | Real Cloud API job, immutable approval, durable SSE terminal, execution receipt, and evidence-only PR draft |
| `#/history` | Explicitly saved sample drafts, reopened from this browser's local storage |
| `#/integrations` | Honest GitHub, voice, Resend and API configuration states |

The studio navigation contains exactly Workspace, History and Integrations. The
approval card pins the exact command and commit returned by the backend. The UI
warns when the selected SHA differs or the receipt is `STALE`. Until a trusted
worker claims an approved job, the receipt says `Check not run`.

The lazy-loaded R3F globe uses procedural land dots, GLSL displacement and GSAP
state transitions. Reduced motion and WebGL loss use a static SVG fallback.
Rendering pauses off-screen and when the document is hidden. The workspace records
audio only after microphone permission, uploads the completed blob to
`/api/voice/transcribe`, and does not retain audio in browser storage. Text commands
work without microphone permission.

## Validation

- Eight tests cover approval, rejection, pinned context, truthful copied Markdown,
  corrupted saved data, event rendering, and receipt evidence.
- TypeScript and the cloud production build pass.
- The original local frontend also builds into a temporary validation directory.
- Browser checks cover the approval and rejection flows, pass/fail receipt views,
  editable draft, save, history, and persistence after reload. Landing, workspace
  and integrations were inspected at 390 px without page-wide horizontal overflow;
  keyboard skip navigation preserved the active route.
- The copy control reports success in the browser; clipboard round-trip inspection
  is unavailable in this browser session. Check pasting into an editor manually.
- Microphone permission and real device performance remain manual checks.

The lazy WebGL chunk is approximately 1.13 MB before gzip (319 KB compressed).
Vite reports the large-chunk warning and ignored Framer Motion `use client`
directives. A 60 fps target has not been verified on real mobile hardware.

See [manual setup and acceptance tasks](MANUAL_SETUP.md) for Resend, auth,
deployment, and trusted native connector work.
See [design references](DESIGN_NOTES.md) for the visual direction.
