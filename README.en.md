# AI Translator Extension — CLI Web Translator

<div align="center">
  <img src="icons/icon128.png" alt="CLI Web Translator Logo" width="128" height="128">

  **Translate web pages using local GPT CLI, AGY CLI, or Grok CLI through a unified local bridge**

  [繁體中文](README.md) | **English**

  [![License MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-blue)](LICENSE)
  [![Manifest V3](https://img.shields.io/badge/Manifest-V3-FF007F.svg)](https://developer.chrome.com/docs/extensions/mv3/)
  [![Python 3 Stdlib](https://img.shields.io/badge/Bridge-Python%203%20Stdlib-3776AB.svg)](bridge/server.py)
  [![No Build Step](https://img.shields.io/badge/Build-Zero%20Dependencies-2EA043.svg)](#project-structure)
</div>

---

## Overview

**Data flow** — Page text goes to the validated bridge. The selected CLI may send it to a cloud model provider. Translations return through the same services. A remote bridge can also see both texts. Review origin exclusions and cache settings before translating sensitive pages.

**AITranslatorExtension (CLI Web Translator)** is a pure native HTML / CSS / JavaScript Chrome Manifest V3 extension paired with a zero-dependency Python 3 local HTTP bridge. It sends page text to the selected, locally authenticated CLI.

- **GPT CLI** (Codex CLI: `codex`)
- **AGY CLI** (Antigravity CLI: `agy`)
- **Grok CLI** (Cursor CLI: `cursor-agent`, strictly limited to xAI Grok models)

No cloud API keys to paste, no bundler, and no build step. The popup features a macOS-inspired Catppuccin Dark UI (`#1E1E2E` / `#CDD6F4` / `#FF007F`), with viewport-first prioritization, character-budget dynamic batching, and two-tier caching for fast translation on long pages.

---

## Key Features

### 1. Three Local CLI Engines with Fine-Grained Controls
- Switch seamlessly between `GPT CLI`, `AGY CLI`, and `Grok CLI` using a 3-way **Segmented Control**, with independent saved settings per engine and **automatic local CLI model discovery** (plus a manual refresh button beside the model label):
  - **GPT CLI (3 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`) + `Fast` mode toggle
  - **AGY CLI (2 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`; standalone models without effort suffixes automatically disable the effort slot)
  - **Grok CLI (3 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`) + `Fast` mode toggle
- Real-time connection status pill (`● Connected` / `● Translating XX%` / `● Disconnected`), with clear offline startup instructions and a one-click reconnect button.

### 2. Reading Modes & Smart Filtering
- **Traditional Chinese by Default**: Source language is auto-detected; target language defaults to Traditional Chinese, with 15 languages supported (including Hong Kong Cantonese, Simplified Chinese, English, Japanese, Korean, and more).
- **Original text** — Hover or use Tab to focus a translation. Move the pointer onto the tooltip to read it. Escape dismisses it. Bilingual mode shows both lines with the page’s text color.
- **Line-by-line bilingual mode** *(off by default)*: Displays one line of original text followed by one line of translation per segment. Toggles live on already-translated pages without re-calling the CLI.
- **Auto-Skip Traditional / Simplified Chinese** *(on by default)*: Skips Chinese and Chinese-dominant segments to save time and quota while still translating English, Japanese (with Kana), Korean, and other foreign text.
- **Stop, restore and retranslate** — Stop cancels pending work and observation while keeping translated text. Restore preserves later site edits. Retranslate starts from the original, skips the extension cache and requests a bridge refresh when supported.
- **Per-Site Auto-Translate & SPA Support**: Opt any site into automatic translation on every visit, with live DOM observation for dynamically loaded content.

### 3. Speed Optimizations & Two-Tier Caching
- **Viewport first** — Visible text has priority. The scanner skips hidden or editable content, elements such as `code`, `pre`, `svg`, `kbd` and `samp`, standalone HTTP(S) URLs and standalone email addresses. Ordinary URLs inside prose can still be sent.
- **Character-Budget Dynamic Batching**: Fast first-screen budget (~1,800 chars / 18 segments) for quick initial render, followed by ~3,500-char batches (defaults: up to 40 segments per batch, shared pool of 5 concurrent requests; oversized single paragraphs split only when required by the byte limit).
- **Indexed Tag Alignment & Partial Retry**: Uses `<<<id>>>...<<</id>>>` numbered tags so aligned segments apply immediately and only missing IDs are retried.
- **Two-Tier Cache**:
  - The bridge keeps 500 LRU entries by default, keyed by authorization scope, request Origin, format, segment count, engine, model, effort, Fast and a digest of the full prompt.
  - Extension persistent cache in `chrome.storage.local` (up to 10,000 entries), with **Export (匯出快取)** and **Import (匯入快取)** under **Advanced settings (進階設定)**.

---

## Architecture

```text
Popup (popup.html + popup.js)  ↔  background.js (MV3)  ↔  content.js + content.css
       ↳ bridge-contract.js  ↗           │
                         GET /health  ·  GET /v1/models
                         Job API v1  ·  POST /v1/chat/completions
                                        ↓
                      bridge/server.py  ↔  jobs.py  ↔  cli_runtime.py
                                codex  /  agy  /  cursor-agent
                                        ↓
                               Cloud model providers
```

---

## Prerequisites

- **Browser**: Chrome 116+, Edge, Brave, or any Chromium browser supporting Manifest V3 (Firefox is not supported).
- **Python**: Python 3.10+ (the bridge uses only the Python standard library; no `pip install` needed).
- **Local CLI** (at least one installed and signed in):
  - `codex` (GPT CLI / Codex CLI)
  - `agy` (AGY CLI / Antigravity CLI)
  - `cursor-agent` (Grok CLI / Cursor CLI)

---

## Quick Start

### 1. Clone the Repository

```bash
git clone https://github.com/nokilkh/AITranslatorExtension.git
cd AITranslatorExtension
```

### 2. Start the Local CLI Bridge

Choose either foreground mode or the macOS login service. To run in the foreground, use the following command.

```bash
./bridge/start.sh
```


**The default compatible mode requires no pairing.** Other local applications and extensions may consume your model quota. For regular use, enable `strict`, list your Extension ID and require token pairing as described below.
The foreground bridge listens on `http://127.0.0.1:8787` by default and reports its port and CLI availability. Before switching to a background service, press Ctrl+C in the terminal running your own foreground instance.

**Optional macOS login service**

Run `./bridge/launchagent.sh install` from the project root to install and start it. Use the following commands individually as needed.

| Command | Purpose |
|---|---|
| `./bridge/launchagent.sh status` | Check the service, listener and readiness |
| `./bridge/launchagent.sh restart` | Restart with the installed settings |
| `./bridge/launchagent.sh logs` | Read the latest 50 sanitized lines. Add `-f` to follow |
| `./bridge/launchagent.sh uninstall` | Remove the plist after confirming shutdown. A failed shutdown preserves the file |

The manager checks the label, owner, plist, executable and listener. It refuses unknown services. Installation runs preflight checks and replaces the plist atomically. If startup or the five-second readiness check fails, it attempts to restore the prior configuration and service state. Exit code 2 indicates failed recovery. Keep the backup and inspect the service state first.

New v3 plists launch Python with `-E -s`. The manager requires mode 0600 and version-specific arguments for v2 and v3 plists. Editing the source leaves installed plists unchanged.

### 3. Load the Chrome Extension

1. Open `chrome://extensions/` in Chrome (or `edge://extensions/` in Edge).
2. Enable **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select this repository's root folder.
4. Pin **CLI 網頁翻譯 (AI Translator)** to your toolbar for quick access.

### 4. Start Translating

1. Open a supported HTTP(S) page and click the extension icon.
2. Check for **Connected (已連線)** and review the cloud, pairing and tool warnings.
3. Pick your CLI engine, model, reasoning effort (and Fast toggle), and target language.
4. Select **Translate page (翻譯此網頁)** or the context menu command **翻譯此網頁（CLI 可能傳至雲端）**. Use **Stop (停止翻譯)**, **Restore (還原原文)** or **Retranslate (重新翻譯)**.

---

## Supported CLI Engines & Models

| Engine | Underlying CLI | Default Lookup / Env Var | Default Config | Model Discovery Source | Notes |
|---|---|---|---|---|---|
| **GPT CLI** | `codex` | `~/.local/bin/codex`<br>`CODEX_BIN` | `gpt-6.3-astra` (built-in)<br>`low` / `fast: false` | Reads `$CODEX_HOME/models_cache.json`, filtering hidden models and models without a compatible effort | Prefers the highest numbered available Astra release. Fast sets `service_tier="fast"` |
| **AGY CLI** | `agy` | `~/.local/bin/agy`<br>`AGY_BIN` | `gemini-4-neon`<br>`low` | Runs `agy models` and groups by `-low`/`-medium`/`-high` | 2-slot control (Model + Effort); standalone models without effort suffixes automatically disable the effort selector |
| **Grok CLI** | `cursor-agent` | `~/.local/bin/cursor-agent`<br>`CURSOR_AGENT_BIN` | `grok-4.7`<br>`low` / `fast: true` | Runs `cursor-agent models` sorted newest-first by version | **Strictly restricted to xAI Grok models** (`^(?:cursor-)?grok-`); discovery filters other models and routing rejects unlisted variants (`400`) |

---

## Supported Target Languages

| Primary & Common | Asian Languages | European & Other Languages |
|---|---|---|
| **Traditional Chinese (Default)** | Japanese | Spanish / French / German |
| Cantonese (Hong Kong, Traditional Chinese) | Korean | Italian / Portuguese / Russian |
| Simplified Chinese | Vietnamese / Thai | Arabic |
| English | — | — |

---

## Bridge HTTP API

`protocol_version=2` on `GET /health` identifies the bridge protocol. Check `capabilities.jobs_v1` for Job API v1 support. Also validate `service`, `instance_id`, `clis`, `auth` and `limits`. Each translation run pins the tab, document, bridge instance, model and target language.

Send a single `Host` header with `localhost`, `127.0.0.1` or `[::1]` and the actual listening port (optional for port 80). Reverse proxies must rewrite Host. POST requires `Content-Type: application/json`, optionally with a UTF-8 charset, or returns 415. Send 1–64 `messages` with an explicit `system`, `user` or `assistant` role. Content arrays allow up to 256 text parts. The extension stops reading streamed HTTP responses above 4 MiB.

| Method and path | Behavior |
|---|---|
| `GET /health` | Service and CLI capabilities. Use `?refresh=1` to refresh discovery |
| `GET /v1/models` | Available combinations and `engine/model` IDs. Also accepts `?refresh=1` |
| `POST /v1/jobs` | Submit a non-streaming job. HTTP 202 returns `job_id`, `state` and the polling interval |
| `GET /v1/jobs/{job_id}` | Check `state` and the result even on HTTP 200 |
| `DELETE /v1/jobs/{job_id}` | 200 for cancellation or repeat cancellation, 202 for early cancellation, 204 to release a success or failure |
| `POST /v1/chat/completions` | OpenAI-compatible synchronous JSON or `stream:true` SSE. Chunks and `[DONE]` are sent after completion |

### Job API v1

1. Generate a UUID v4 `request_id` and a separate unpadded Base64URL value from 32 random bytes per job. Send the same value in the `X-Job-Key` header on all three calls. Keep it out of URLs and logs. The bridge stores only its digest. Use the `messages` and model fields in the example below, add `request_id`, and omit `stream` or set it to `false`. Tagged batches add `input_format="tagged_v1"` and `segment_count` (1–80).
2. Repeating the same ID, key and JSON content returns the existing state. Changed content returns 409, a wrong key returns 404 and a released or expired job returns 410 while its expiry marker remains. The defaults allow 64 jobs and retain terminal results for 60 seconds unless released earlier.
3. Poll `queued` or `running` jobs according to `poll_after_ms`. Read `result.choices[0].message.content` on `succeeded`, inspect `error.code` and `retryable` on `failed`, and stop on `cancelled`. The extension allows 10, 8 and 5 seconds per submit, poll and release respectively. After worker recreation or an uncertain submission it queries the original ID. It never automatically resubmits across instance changes.
4. Cancelling removes queued work and detaches a waiter from a shared result. A CLI already launched by `subprocess.run` may continue until completion or timeout. Cancellation of the last waiter prevents publication and caching of that result.

Validated older bridges without Jobs can use the synchronous fallback (120 seconds for plain input, 135 for batches). Long requests remain vulnerable to MV3 worker interruption. With caching disabled, the extension refuses translation if the service lacks `no-store`. The synchronous API retains the `/models` and `/chat/completions` aliases and the `X-Bridge-Cache` and `Server-Timing` response headers.

### Synchronous example

These commands assume default compatible mode. The second call invokes an authenticated CLI and may use cloud quota. Check that the model combination is available first.

```bash
# Check bridge and local CLI status
curl -s http://127.0.0.1:8787/health | python3 -m json.tool

# Run a single translation request
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "engine": "grok",
    "model": "grok-4.7",
    "reasoning_effort": "low",
    "fast": true,
    "messages": [
      {"role": "system", "content": "Translate into Traditional Chinese. Output only the translation."},
      {"role": "user", "content": "Hello world!"}
    ]
  }'
```

## Security, connection and privacy settings

### Verify and pair a bridge

- In Advanced Settings, enter a URL and select **驗證並套用** (Verify and apply). An invalid draft leaves the current profile intact. The background worker validates health and the model catalog, rejecting redirects, embedded credentials, queries and fragments. Remote endpoints require HTTPS, explicit trust confirmation and a host permission grant. Only enter pairing data for a trusted destination. The health probe already sends the pairing header.
- Persistent HTTP host permissions cover only `localhost` and `127.0.0.1`. The `https://*/*` permission is optional and requested per host. The content script matches ordinary HTTP(S) pages and excludes the Chrome stores. The parser and server support IPv6 loopback, but the manifest has no IPv6 HTTP host permission.
- Static content scripts check automatic rules on page load and support dynamic pages. They can access ordinary page DOMs. Dynamic registration would require separate checks for upgrades, revocation, open tabs and first visits. Removing a bridge host permission aborts affected requests and clears local jobs and session pairing. No polling or DELETE follows revocation. Already submitted server work may finish or time out.
- `BRIDGE_AUTH_MODE=compatible` accepts valid Chrome extension origins and requests without Origin by default. Restrict extensions with `BRIDGE_EXTENSION_IDS` or add exact HTTP(S) origins with `BRIDGE_ALLOWED_ORIGINS`. Lists are comma-separated.
- **Strict Origin** — Find the Extension ID at `chrome://extensions/`. Set `BRIDGE_AUTH_MODE=strict`, list at least one 32-character lowercase a–p ID in `BRIDGE_EXTENSION_IDS` and leave `BRIDGE_ALLOWED_ORIGINS` empty. This rejects origin-less requests by default, including the curl examples above. `BRIDGE_ALLOW_NO_ORIGIN` overrides this behavior in either mode. Only accepted origins receive CORS and PNA headers.
- **Bearer Token** — Origin cannot authenticate local processes. Either mode can require pairing via `BRIDGE_TOKEN_FILE`. Use an absolute path outside the repository to a regular file owned by the current user, mode 0600, with no symlink or extra hard links. Use 32–256 alphanumeric or `._~-` characters. All endpoints including health then require an Authorization header using the Bearer scheme except for OPTIONS preflight. The server checks origin first (403), then pairing (401). Enter the value in the popup and apply. Pairing and job keys stay in trusted contexts of `chrome.storage.session`. Use **解除配對** to forget pairing. Pair again after the browser session ends.
- `/health` reports `auth.unpaired_compatible`. Origin denials and pairing failures each have a shared local budget of 10 per rolling 60 seconds. Further failures return `429 auth_rate_limited`. Even correct credentials must wait when the pairing budget is exhausted. Keep tokens out of URLs, examples and logs.

### CLI isolation and AGY transport

- All three CLIs receive translation text through stdin only, never argv. The bridge uses `subprocess.run(..., shell=False)`, a fixed PATH, account HOME and a minimal environment without inherited proxy, shell or runtime injection variables. Each execution or probe gets a private 0700 empty workspace. Codex uses `-s read-only --ephemeral --ignore-user-config --ignore-rules` and requests disabled search, empty MCP configuration and no escalation prompts. Only a valid, nonempty 0600 reply file is accepted.
- **Grok CLI** accepts only listed xAI Grok variants. For translations, `cursor-agent` keeps `--mode ask --sandbox enabled` and uses `--trust --workspace <empty_dir>` to skip the trust prompt. The bridge creates a fresh directory in the system temp area and checks its path, owner, 0700 permissions and emptiness before using it as both the working directory (cwd) and `--workspace`. Model probes and other engines never receive `--trust`. The `/health` response describes this restriction as `trust_empty_workspace_only` in `clis.grok.capability_notes`.
- `available` reports local capability checks. Login, model responses and tool restrictions require separate verification. All three engines currently report `tools_disabled_verified=false`. Setting `BRIDGE_REQUIRE_VERIFIED_NO_TOOLS=1` blocks all unverified engines. Failed workspace checks also yield `unsafe_cli_capability`. Logs use fixed event fields and managed logs rotate.
- The verified-no-tools switch defaults to off. Sandboxes, prompts and flags cannot establish a complete block on tools, file access, MCP or network activity. AGY events are checked after execution and cannot undo actions. CLI stdout and the Codex reply file are each limited to 4 MiB, stderr to 256 KiB. Explicit failure diagnostics can reject an exit-zero response.
- `BRIDGE_AGY_INPUT_MODE` accepts only `auto` (default) and `stream-json`. Both check help for stream input, output and `--print-timeout`. Missing support returns `503 agy_stream_unsupported` with no alternate transport or replay. AGY uses `--sandbox --disable-slash-commands`, a base model, separate effort and CLI and Python timeouts tied to the remaining deadline. Events must share a `conversation_id`. The parser accepts the `init.tools` inventory, rejects tool steps and takes `result.response` only for `result.status=SUCCESS`. The full UTF-8 prompt defaults to 128 KiB. Overflow or E2BIG returns 413. The extension tries splitting and applies only a complete paragraph.
- Each engine validates its own catalog. Model sources are capped at 2 MiB and 512 entries or CLI lines. Only listed models and combinations are accepted. GPT exposes supported Low, Medium, High and Fast options. An empty, corrupt or incompatible list disables only its engine. If a source is missing or a probe fails, a matching catalog verified within 24 hours can be reused. Otherwise `model_source=fallback` identifies built-in candidates with unverified account support. Unavailable preferences are preserved. Refresh or manually choose a replacement.

### Site scope and caches

- **Sensitive text** — Before batching, `sensitive-text.js` checks text nodes and combined text in paragraphs, list items, table cells, headings, captions and definition entries. It skips common inline email addresses, credential URLs, selected provider keys, Bearer values, HTTP Basic headers, common JWTs, private key markers and blocks, cookie headers and explicit password, key or token assignments. Only a skip count is shown. The worker rechecks submissions, cache entries and imports. The bridge rejects matching input. Matching translations bypass both cache writes. Patterns can overmatch or miss split, encoded or unfamiliar formats, names, payment details and other private content. Avoid sensitive pages and select **Exclude this origin (排除此來源)** in **Advanced settings (進階設定)**.
- **Changing destinations** — Enabling automatic translation shows a cloud notice. Changing the bridge URL requires confirmation of the existing rule count and destination. Cancelling keeps the prior settings. Pairing again or unpairing rotates a random version. Both caches use a non-secret `cache_scope` digest incorporating authentication mode and pairing version. The digest partitions caches and grants no access. Older bridges may ignore it.

- **Automatic translation** defaults to exact origin (scheme, host and effective port). Expanding to HTTP, HTTPS and all ports on the same hostname requires confirmation and excludes subdomains. Grants stay on this device. Reconfirm legacy hostname rules. Revocation stops affected automatic runs. Excluding an origin blocks both manual and automatic translation.
- **Save and clear** — `chrome.storage.local` stores originals and translations for 30 days by default. Choose 1, 7, 30 or 90 days, or unlimited retention. V2 keys separate bridge, origin, prompt revision, model settings and target language. Expired entries miss and are removed on subsequent use. Clear one origin, all V2 data or legacy data separately. Clearing affects only the extension. The bridge memory LRU can still contain data. Misses in cleared scopes request refresh from capable bridges.
- **Disable and export** — Disabling storage stops cache-using runs and preserves existing data. New translations require `cache_policy=no-store` to bypass both translation caches. Jobs still hold temporary results for retrieval. `default` reads and writes the LRU. `refresh` skips reading and updates it. Exported JSON contains full originals and translations. Keep it private and out of Git. Imports are limited to 10 MiB. Confirm the current origin and bridge before claiming legacy data.

## Bridge configuration

Configure before startup. Use integers within the listed ranges and `1`/`0` or `true`/`false` for booleans. Invalid numeric, origin or pairing settings prevent startup or installation.

| Variable | Default | Range | Purpose |
|---|---|---|---|
| `BRIDGE_PORT` | `8787` | 1–65535 | Listening port |
| `BRIDGE_MAX_CONCURRENCY` | `6` | 1–32 | Shared translation and discovery slots, at most two probes |
| `BRIDGE_TIMEOUT_SEC` | `120` | 15–600 | Total seconds for body, discovery, queue and CLI. Expiry returns 504 |
| `BRIDGE_QUEUE_WAIT_SEC` | `15` | 1–120 | Seconds to wait for a slot. Overload returns 503 |
| `BRIDGE_SOCKET_TIMEOUT_SEC` | `15` | 5–120 | Socket read timeout in seconds |
| `BRIDGE_MAX_HTTP_INFLIGHT` | `24` | 1–256 | Shared by POST, full health and model queries. Must cover CLI concurrency, raised automatically if omitted |
| `BRIDGE_CACHE_SIZE` | `500` | 0–10000 | Memory LRU entries, 0 disables it |
| `BRIDGE_MODEL_CACHE_TTL_SEC` | `300` | 0–86400 | Catalog refresh interval in seconds |
| `BRIDGE_DISCOVERY_TIMEOUT_SEC` | `10` | 1–60 | Seconds per CLI probe |
| `BRIDGE_MAX_BODY_BYTES` | `2097152` | 1024–8388608 | POST body size in bytes |
| `BRIDGE_MAX_JOBS` | `64` | 1–256 | Job records including unreleased results |
| `BRIDGE_JOB_RESULT_TTL_SEC` | `60` | 15–300 | Terminal retention in seconds |
| `BRIDGE_AGY_MAX_PROMPT_BYTES` | `131072` | 4096–1048576 | Full UTF-8 prompt budget, capped by the body limit |

- `BRIDGE_HOST` defaults to `127.0.0.1`. It accepts only that address, `localhost` (normalized to IPv4) or `::1`. `BRIDGE_DEFAULT_ENGINE` accepts `gpt`, `agy` or `grok` and defaults to `grok` when omitted or invalid.
- `CODEX_BIN`, `AGY_BIN` and `CURSOR_AGENT_BIN` require absolute paths to trusted executables. Invalid overrides disable the engine. Otherwise lookup uses `~/.local/bin/`, the AGY application directory and fixed system directories. Targets inside the project or temporary tree, executables owned by anyone except the current user or root, and group- or world-writable binaries are rejected. `CODEX_HOME` accepts an absolute path and defaults to `~/.codex`. `BRIDGE_GPT_DEFAULT_MODEL`, `BRIDGE_AGY_DEFAULT_MODEL` and `BRIDGE_GROK_DEFAULT_MODEL` must name listed base models.
- `BRIDGE_SANDBOX_DIR` defaults to `ai-translator-cli-sandbox-v2-<uid>` under system temp. A custom absolute path must stay below system temp and outside the project and home directories. Use private 0700 directories owned by the current user.
- `BRIDGE_PYTHON` selects an absolute Python 3.10+ executable path. Otherwise the scripts find `python3` on PATH. `BRIDGE_LAUNCHAGENT_LABEL` defaults to `com.ai-translator.bridge`. It accepts one optional dot-separated suffix of up to 32 lowercase letters, digits and hyphens, starting with a letter or digit.

## Project Structure

```text
AITranslatorExtension/
├── manifest.json
├── _locales/en/messages.json
├── icons/                 (icon.svg, icon16.png, icon48.png, icon128.png)
├── popup.html
├── popup.js
├── background.js
├── bridge-contract.js
├── sensitive-text.js
├── content.js
├── content.css
├── bridge/
│   ├── start.sh
│   ├── launchagent.sh
│   ├── python.sh
│   ├── server.py
│   ├── runtime_config.py
│   ├── cli_runtime.py
│   ├── jobs.py
│   ├── safe_log.py
│   ├── agent_manager.py
│   └── management_health.py
├── tests/
│   ├── run-offline.py
│   ├── python/
│   └── node/
├── README.md
├── README.en.md
└── LICENSE
```

## Development and troubleshooting

### Applying changes

| Change | How to apply |
|---|---|
| `popup.html`, `popup.js` | Click Reload at `chrome://extensions/` and reopen the popup |
| `background.js`, `bridge-contract.js`, `manifest.json`, locale | Click Reload and check permissions and pairing |
| `content.js`, `content.css`, `sensitive-text.js` | Click Reload and refresh the target tab |
| `bridge/server.py` or other bridge Python modules | For foreground use Ctrl+C in its terminal, then `./bridge/start.sh`. For a managed service run `./bridge/launchagent.sh restart` |
| `bridge/launchagent.sh`, startup scripts, plist, interpreter or managed configuration | Reinstall with `./bridge/launchagent.sh install` and verify with `./bridge/launchagent.sh status`. Restart reuses installed settings |

- **Port busy** — Identify your own foreground server or check the installed LaunchAgent first. Leave an unknown listener alone. You can use `BRIDGE_PORT=8788 ./bridge/start.sh`, then verify and apply the new URL in Advanced Settings.
- **Offline or CLI unavailable** — Check service status, URL, Extension ID and pairing, then select **Reconnect (重新連線)**. Inspect `availability_code`, `input_transport` and `capability_notes`. Check executable paths, login and model combinations. Try smaller batches for 413, less parallelism for 503 and check the total deadline for 504.
- **No changes on the page** — Check for a restricted page, store URL, excluded origin or Chinese filtering. Inspect the service worker from the extensions page, the content script in tab DevTools or the popup from its toolbar context menu. Keep page text and pairing details out of shared diagnostics.

### Offline checks

Run from the repository root with Python 3.10+, Node.js with built-in `node:test` (tested here on Node 22), Bash and Git. No package installation is required. The full contract suite needs a development checkout with `tests/` and the local `.cursorignore`, `REQUIREMENTS.md` and `PROGRESS.md` files. Runtime-only distributions can run the individual syntax checks below.

```bash
python3 -B tests/run-offline.py
git diff --check
git diff --cached --check
```

The suite uses synthetic CLIs, isolated HTTP, simulated Chrome APIs and mock launchd. A passing run covers offline behavior and document contracts. Live browser, cloud and managed service checks remain separate. Individual syntax checks follow.

```bash
python3 -B -c 'import ast, pathlib; [ast.parse(p.read_text(encoding="utf-8")) for p in pathlib.Path("bridge").glob("*.py")]'
python3 -B -m json.tool manifest.json >/dev/null
python3 -B -m json.tool _locales/en/messages.json >/dev/null
bash -n bridge/start.sh
bash -n bridge/launchagent.sh
bash -n bridge/python.sh
node --check bridge-contract.js
node --check sensitive-text.js
node --check background.js
node --check content.js
node --check popup.js
```

## License & Credits

[MITNC-1.0](LICENSE) (MIT + NO CLAUDE) covers this project's original additions and modifications. This source-available license excludes Anthropic and the related parties it defines. Other users may use the work commercially under its terms. The exclusion falls outside the OSI definition of open source. Earlier MIT versions retain their original terms.

This project is adapted from [chrome-translator-extension](https://github.com/rennerdo30/chrome-translator-extension). Upstream code stays under the MIT License, and Lucide and Feather icons stay under their original ISC and MIT licenses.
