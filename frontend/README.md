# BranchVoice product UI

A separate, frontend-only product preview. Open the landing page, enter a local
profile or continue as a guest, and explore a clearly labeled sample handoff.
No authentication, mail sending, transcription, repository access, job submission,
test execution, or GitHub publishing is performed by this UI.

## Run locally

From `frontend/`, using Node 22.6+ (the UI test runner uses type stripping):

```sh
npm ci
npm run dev:cloud
```

Open http://127.0.0.1:5174/cloud.html. The optional read-only readiness check
proxies `/api/v1/ready` to `127.0.0.1:8800`. Offline status does not block the demo.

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
| `#/workspace` | Editable intent, explicit sample approval/rejection, pass/fail receipt, four editable PR blocks |
| `#/history` | Explicitly saved sample drafts, reopened from this browser's local storage |
| `#/integrations` | Honest GitHub, voice, Resend and API configuration states |

The studio navigation contains exactly Workspace, History and Integrations.
The sample's approved commit and scenario stay fixed when the example HEAD moves.
Copied Markdown always includes the sample disclosure. Saving retains up to 25
sample records in this browser; a storage failure falls back to memory with a notice.
These records are editable demonstrations, not an audit log or trusted execution evidence.

The lazy-loaded R3F globe uses procedural land dots, GLSL displacement and GSAP
state transitions. Reduced motion and WebGL loss use a static SVG fallback.
Rendering pauses off-screen and when the document is hidden. Microphone amplitude
is opt-in, processed locally, and stops on hide, unmount, or leaving Workspace.
No audio is recorded, stored, uploaded or transcribed. The development-only State
Lab changes visual states and can move the sample HEAD; it is absent in production.

## Validation

- Five reducer/serialization tests cover approval, rejection, pinned context,
  truthful copied Markdown, and corrupted saved data.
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

See [manual setup and acceptance tasks](MANUAL_SETUP.md) for Resend, auth, voice,
deployment, and the backend integration work that this UI does not implement.
See [design references](DESIGN_NOTES.md) for the visual direction.
