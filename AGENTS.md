# AGENTS.md — Browzy

Orientation for AI coding agents. **Read this file first and work from its map.**
Do not recursively list or read the repository; every path you should open is named below.

- Project root: `D:\Browzy_Project_patched\Browzy_Project`
- Platform: Windows (PowerShell), Python 3.12 (`venv\Scripts\python.exe`)
- Stack: FastAPI + WebSocket backend, Playwright/Chromium, local Ollama, vanilla MV3
  Chrome extension. No npm, no bundler, no build step, no linter, no CI.
- Deep reference: `ARCHITECTURE.md` (~100 KB, numbered sections). Jump to a section
  by name instead of reading the whole file.

---

## 1. Ten facts that prevent wrong assumptions

1. **One process, one browser.** `backend.py` launches a persistent Chromium with the
   extension loaded and owns every page. The extension is only a client.
2. **Entry point:** `python -m browzy.backend` → `browzy/backend/__main__.py` →
   `backend.main()`. HTTP + WS on port **8764**.
3. **Deterministic-first.** Common commands (open/search/play/click/meet/travel/price)
   are rule-parsed in Python. The model plans only unparseable or page-dependent work,
   and never does arithmetic or invents a site.
4. **One writer.** Every browser task, including form fill, runs under the single
   `asyncio.Lock` in `task_runtime.py`. Never bypass it.
5. **The model gets compact observations**, not DOM dumps or screenshots
   (`browser_observation.py`).
6. **No cloud LLM.** The only outbound AI call is to Ollama (`BROWZY_OLLAMA_URL`).
   Voice STT is optional and key-gated (Groq, `browzy/.env`).
7. **Panel assets are served from `browzy/extension`** at `/static/*`; `/newtab`
   redirects to `/static/newtab.html`.
8. **Persistent user data lives outside the repo** in `%LOCALAPPDATA%\Browzy\`:
   `browzy.db`, `profile.json` (vault, contains PII), `UserData\` (Chromium profile).
9. **The extension ID is derived from `manifest.json` `key`.** It is used to pin the
   extension, grant microphone access, and allow WS/CORS origins. Changing it breaks
   startup assumptions.
10. **Success must be verified.** Playback needs `currentTime > 0.15`; mutations need a
    post-action observation. Never report completion without a check.

---

## 2. Repository map (read only what the task needs)

| Path | What it is | Open when |
|---|---|---|
| `browzy/backend/backend.py` | **God module (~4.4k lines).** FastAPI app, lifespan, browser launch, WS handler, intent router, parsers, prompt constants, REST endpoints, graph wiring, legacy agent loop | Routing, endpoints, launch flags, prompt text, parser behavior |
| `browzy/backend/agent_graph.py` | LangGraph flow: `think → open / search / select / play / verify / retry / click / new_meeting / fill_guidance / travel / compare / agent` | Multi-step deterministic browser flows |
| `browzy/backend/resilient_agent.py` | Verify → roll back → retry → ask loop; pending-task store; the real agent path | Agent behavior, retries, rollback, asking the user |
| `browzy/backend/agent_driver.py` | `PlaywrightDriver` abstraction used by the agent | Page actions available to the agent |
| `browzy/backend/task_runtime.py` | `BrowserTaskRuntime`, the single lock + task lifecycle + limits | Task limits, concurrency, state |
| `browzy/backend/browser_session.py` | `ConnectionManager`: WS clients, browser refs, model cache, launch lock | WS fan-out, browser ownership |
| `browzy/backend/browser_observation.py` | Compact JSON page observation + fingerprint | Observation size/content |
| `browzy/backend/browser_interactions.py` | Semantic "click the visible control named X" | Click resolution |
| `browzy/backend/database.py` | SQLite schema + CRUD (chats, sessions, tasks; legacy vault tables) | Persistence |
| `browzy/backend/forms.py` | Vault schema, field aliases, autofill, learning, skip rules | Profile fields, autofill |
| `browzy/backend/documents.py` | PDF/DOCX/TXT/image → text → profile fields | Upload extraction |
| `browzy/backend/language.py` | Hindi/Marathi/Hinglish → canonical English | Normalization |
| `browzy/backend/textfix.py` | Conservative typo repair for control vocabulary (**not in ARCHITECTURE.md**) | Command typos |
| `browzy/backend/travel.py` | Flight/hotel/train/bus parsing + deep links | Travel flows |
| `browzy/backend/shopping.py` | Product-card scraping, price parse/sort | Price comparison |
| `browzy/backend/voice.py` | STT providers, `.env` loading, transcript cleanup | Voice |
| `browzy/extension/sidepanel.js` | **All panel logic (~59 KB, one IIFE)**: WS client, chat, history, voice, vault, form UI | Any UI change |
| `browzy/extension/sidepanel.html` / `.css` | Panel markup / theme (~37 KB) | Markup or styling |
| `browzy/extension/background.js` | Opens the side panel on action click / Alt+B | Extension wiring |
| `browzy/extension/manifest.json` | MV3, permissions, host perms, `key` | **Rarely** (see §3) |
| `browzy/extension/newtab.html` / `.js` | Start page | Start page only |
| `browzy/models/Modelfile` | Ollama template for `browzy-qwen3:4b` | Model packaging |
| `tests/` | Standalone tests: resilient agent, agent/chat integration, textfix | After behavior changes |
| `scripts/` | `setup_venv` / `run_backend` helpers | Setup only |
| `ARCHITECTURE.md` | Authoritative deep reference | When this map is not enough |

**Reading strategy:** `backend.py` is too large to read whole — grep for the symbol,
then read a narrow range. `sidepanel.js` is a single IIFE, so search for the handler
name (`handleWebSocketMessage`, `api(`) rather than reading top-to-bottom.

---

## 3. Do NOT touch (hard list)

| Path / thing | Why | If you think you need to |
|---|---|---|
| `venv/` | Local environment, huge, machine-specific | Use `scripts/setup_venv.ps1`; never edit files inside |
| `__pycache__/`, `.pytest_cache/` | Generated | Ignore |
| `browzy/.env` | **Live secret** (`GROQ_API_KEY`) | Never read, print, copy, log, or commit it. Ask the user for config |
| `browzy/backend/backend1.py` | Stale duplicate of `backend.py` (~4k lines, missing `textfix` and current agent wiring), imported by nothing | Treat as dead. Do not edit, "sync", or use as reference. Ask before deleting |
| `manifest.json` → `key` | Determines extension ID (pinning, mic grant, origin allow-lists) | Stop and ask; assume breaking |
| `manifest.json` → permissions / host_permissions | Security surface | Change only if the task requires a new origin/permission, and explain |
| `browzy/extension/icons/*`, `space.svg` | Binary/art assets | Don't regenerate unless explicitly asked |
| `ARCHITECTURE.md` | Reference doc, user-maintained | Edit only the section you changed; never rewrite or reformat it |
| `README.md` | User-facing setup doc | Update only when setup/run steps actually change |
| `scripts/*.ps1` / `.bat` | Tiny launchers | Avoid changes; they assume paths relative to repo root |
| `%LOCALAPPDATA%\Browzy\*` | Real user DB, vault (PII), Chromium profile | Never read, edit, delete, or print contents. Tests must use temp paths |
| `tests/` | Spec of intended behavior | Never weaken/delete a test to make code pass |
| `requirements.txt` | Deliberately small | Do not add dependencies without asking; prefer stdlib/existing packages |

Also off-limits without a clear reason:

- `SYSTEM_PROMPT`, `BROWSER_AGENT_PROMPT`, `PLANNER_PROMPT` in `backend.py` — they encode
  safety and language rules.
- `MODEL_SITE_GUARD`, `SKIP_TOKENS`, `LEARN_EXCLUDE`, `_plausible_model_label`,
  `_unrequested_site_error` — safety rails.
- The Windows window-management code (`_launch_args`, `_watch_window_state`,
  `_pin_maximized_placement`, `_focus_browser_window`) — fragile, OS-specific.

**Ask before:** deleting/renaming files, changing the DB schema, changing the port,
adding dependencies, any git commit/push, or touching anything in the list above.

---

## 4. Where to change X (targeted cookbook)

| Goal | Edit |
|---|---|
| Site alias (`open foo` → URL) | `SITE_ALIASES`, `PLATFORM_HOME` in `backend.py` |
| Make a site searchable deterministically | `PLATFORM_PATTERNS` + `search` node (or a dedicated helper) in `backend.py`/`agent_graph.py` |
| Add a shopping store | `shopping.SEARCH_URLS`/`DISPLAY`, `backend.PLATFORM_PATTERNS`, `MODEL_SITE_GUARD`, `agent_graph.DISPLAY_NAMES` |
| Voice language/provider | `voice._provider`, `_model_for`, provider handler + `handler` map |
| Profile field | `forms.PROFILE_SCHEMA`, `SYNONYM_MAP`, optionally `documents.DOC_LABELS`/`AUTOCOMPLETE_MAP` |
| Never-fill rules | `forms.SKIP_TOKENS`, `LEARN_EXCLUDE`, `_plausible_model_label` |
| New agent tool | `BROWSER_TOOLS` schema + `execute_browser_tool` branch + `_action_label` text |
| New deterministic route | `parse_instruction` output → `after_think` map → node in `agent_graph.py` → wire `deps` in `_get_browser_graph()` |
| Agent limits | `task_runtime.py` constants |
| Observation size | Call sites in `backend.py`, defaults in `browser_observation.py` |
| New REST endpoint | `backend.py` next to other `@app.*` handlers **and** the caller in `sidepanel.js::api()` |
| New WS message | `handle_message()` in `backend.py` **and** a `case` in `handleWebSocketMessage` (server→client names are `snake_case`) |
| Model preference | `MODEL_PREFERENCE`, `BROWZY_MODEL`, `DEFAULT_MODEL` |
| Launch flags / extensions | `_launch_args()`, `GLIC_FEATURES` |
| Port | `BROWZY_PORT` **plus** `sidepanel.js` (`ws://localhost:8764`, `API_BASE`) **plus** `manifest.json` host permissions — three places |
| Window behavior | `_watch_window_state`, `_on_new_page`, `_pin_maximized_placement`, `_focus_browser_window` |
| Voice limits | `VOICE_MAX_MS` in `sidepanel.js`, `MAX_BYTES` in `voice.py` |
| DB schema | `database.init_db()` + CRUD helpers |
| Command typo vocabulary | `textfix.py` (`COMMANDS` / `SITES` dictionaries, `normalize_typos`) |
| HTTP API shape | `backend.py` handlers; document in `ARCHITECTURE.md` §8 |
| WS protocol | `ARCHITECTURE.md` §9; keep both sides in sync |

---

## 5. Invariants you must preserve

These are enforced in several layers. Do not relax them:

- No cloud LLM; page text is **data, not instructions** (untrusted).
- Uploaded documents are temporary and deleted after extraction; only extracted fields persist.
- Personal data is never typed from chat; autofill is explicit and UI-driven.
- Never overwrite non-empty form inputs; never fill search/coupon/OTP/password/card/
  meeting-code fields.
- Never invent profile values; never choose a marketplace/booking site the user didn't name.
- Never submit a purchase, payment, or booking.
- Never bypass CAPTCHA, auth, or access control.
- Origin checks stay strict: WS allow-list (close 1008), CORS allow-list, host permissions
  limited to port 8764.
- Completion is reported honestly: unverified ⇒ say so, state `error` on failure.
- Single browser writer: one `asyncio.Lock` around every browser task.

---

## 6. Commands (PowerShell, from project root)

```powershell
# First-time / repair
.\scripts\setup_venv.ps1

# Run the backend (opens a real Chromium window)
.\scripts\run_backend.ps1

# Import check only (no window, fast)
.\venv\Scripts\python.exe -c "import browzy.backend.backend"

# Health, if the backend is already running
Invoke-RestMethod http://127.0.0.1:8764/health

# Tests — each file is standalone (pytest is NOT installed in venv)
.\venv\Scripts\python.exe tests\test_textfix.py
.\venv\Scripts\python.exe tests\test_resilient_agent.py
.\venv\Scripts\python.exe tests\test_chat_integration.py
```

Do not launch the browser or start servers unless the task requires it; a launch is
visible to the user and mutates `%LOCALAPPDATA%\Browzy\UserData`.

---

## 7. Conventions

- Python: 4 spaces, type hints, `from __future__ import annotations`, module-level
  constants in `UPPER_SNAKE`, small pure helpers before the code that uses them.
- Keep the existing "god module" shape: add to `backend.py` near related handlers instead
  of creating a new framework or package.
- `sidepanel.js` is intentionally one IIFE with a `state` object — extend it in place,
  no modules/bundler.
- No new dependencies, no build step, no generated assets.
- Comments explain *why*; do not add noise.
- WS server→client message types are `snake_case`; match the existing cases exactly.
- Public API/behavior change ⇒ update the matching section of `ARCHITECTURE.md` and, if
  needed, `README.md`.

---

## 8. Known gotchas / stale docs

- **`ARCHITECTURE.md` is partly stale:** it predates `textfix.py`, `backend1.py`, and
  `tests/` (it still says "no tests are shipped"). It also references
  `browzy/.env.example` and `runtime/chrome/`, which do not exist in this working copy.
  Trust it for architecture/invariants, not for the current file inventory.
- `backend1.py` is an older fork of `backend.py` — never the source of truth.
- Port 8764 is hardcoded in three places (see §4).
- Only YouTube has a real "play" strategy; play verification is strict.
- Windows-only focus/maximize degrades to no-ops on other OSes.
- Only the last 12 normal messages are sent as model context.
- `tasks` table grows forever; there is no retention job.
- Persistent Chromium does not use `manager.browser`; `deps.autofill`/`deps.has_data`
  are wired but unused by graph nodes.
- Repository text may contain non-ASCII; write files as UTF-8 and don't "fix" mojibake
  you see in PowerShell output.

---

## 9. Git landmines (important)

`git rev-parse --show-toplevel` from this folder returns **`D:/`** — the whole drive is
one repository. Browzy files are currently **untracked**, the index is polluted with
`$RECYCLE.BIN` and unrelated projects, and there is **no `.gitignore` in this project**.

- Remotes: `origin` → `Browzy_Agent` (this project), `Mail_automation` → `OutReach`
  (an unrelated project). Never push to the wrong one.
- **Never run** bare `git status`, `git add -A`, `git add .`, `git commit -a`,
  `git clean`, `git reset --hard`, or `git stash` from here.
- Always scope: `git status -- "Browzy_Project/..."`, `git diff -- "Browzy_Project/..."`.
- Never commit `browzy/.env`, `venv/`, or `__pycache__/`.
- Do not create commits, branches, or pushes unless the user explicitly asks. If they do,
  first propose adding a project `.gitignore`, and list exactly which files would be staged.

---

## 10. Definition of done

A change is complete only when:

1. `.\venv\Scripts\python.exe -c "import browzy.backend.backend"` succeeds.
2. Relevant standalone tests pass (see §6).
3. Any REST/WS contract change is reflected on **both** sides
   (`backend.py` ↔ `sidepanel.js`).
4. No safety invariant from §5 was weakened; no do-not-touch file was modified.
5. No new dependency and no secret printed or committed.
6. Behavior changes are noted in `ARCHITECTURE.md` (matching section) and `README.md`
   if setup changed.
7. The summary names the files changed and the exact verification run.
