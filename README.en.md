# AI Translator Extension — CLI Web Translator

<div align="center">
  <img src="icons/icon128.png" alt="CLI Web Translator Logo" width="128" height="128">

  **Translate any web page using local GPT CLI, AGY CLI, or Grok CLI through a unified local bridge**

  [繁體中文](README.md) | **English**

  [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
  [![Manifest V3](https://img.shields.io/badge/Manifest-V3-FF007F.svg)](https://developer.chrome.com/docs/extensions/mv3/)
  [![Python 3 Stdlib](https://img.shields.io/badge/Bridge-Python%203%20Stdlib-3776AB.svg)](bridge/server.py)
  [![No Build Step](https://img.shields.io/badge/Build-Zero%20Dependencies-2EA043.svg)](#project-structure)
</div>

---

## Overview

**AITranslatorExtension (CLI Web Translator)** is a pure native HTML / CSS / JavaScript Chrome Manifest V3 extension paired with a zero-dependency Python 3 local HTTP bridge. It routes page text safely to three locally authenticated AI CLIs for full-page translation:

- **GPT CLI** (Codex CLI: `codex`)
- **AGY CLI** (Antigravity CLI: `agy`)
- **Grok CLI** (Cursor CLI: `cursor-agent`, strictly limited to xAI Grok models)

No cloud API keys to paste, no bundler, and no build step. The popup features a macOS-inspired Catppuccin Dark UI (`#1E1E2E` / `#CDD6F4` / `#FF007F`), with viewport-first prioritization, character-budget dynamic batching, and two-tier caching for fast translation on long pages.

---

## Key Features

### 1. Three Local CLI Engines with Fine-Grained Controls
- Switch seamlessly between `GPT CLI`, `AGY CLI`, and `Grok CLI` using a 3-way **Segmented Control**, with independent saved settings per engine:
  - **GPT CLI (3 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`) + `Fast` mode toggle
  - **AGY CLI (2 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`)
  - **Grok CLI (3 slots)**: Base Model + Reasoning Effort (`Low` / `Medium` / `High`) + `Fast` mode toggle
- Real-time connection status pill (`● Connected` / `● Translating XX%` / `● Disconnected`), with clear offline startup instructions and a one-click reconnect button.

### 2. Reading Modes & Smart Filtering
- **Traditional Chinese by Default**: Source language is auto-detected; target language defaults to Traditional Chinese, with 15 languages supported (including Hong Kong Cantonese, Simplified Chinese, English, Japanese, Korean, and more).
- **In-Place Replacement + Hover Original**: Translates text nodes in place by default; hover over any translated segment to inspect the original text in a tooltip.
- **Bilingual Side-by-Side (Line-by-Line) Mode** *(off by default)*: Displays one line of original text followed by one line of translation per segment. Toggles live on already-translated pages without re-calling the CLI.
- **Auto-Skip Traditional / Simplified Chinese** *(on by default)*: Skips Chinese and Chinese-dominant segments to save time and quota while still translating English, Japanese (with Kana), Korean, and other foreign text.
- **Separate Stop & Restore Actions**: Stopping translation halts remaining batches while keeping completed translations; restoring reverts the entire page in one click.
- **Per-Site Auto-Translate & SPA Support**: Opt any site into automatic translation on every visit, with live DOM observation for dynamically loaded content.

### 3. Speed Optimizations & Two-Tier Caching
- **Viewport-First Sorting**: Translates visible on-screen paragraphs first and filters out hidden nodes, `<code>` / `<pre>` / `<svg>` / `<kbd>` / `<samp>`, URLs, and email addresses.
- **Character-Budget Dynamic Batching**: Fast first-screen batching (up to 1,800 chars / 18 segments) for quick initial render, followed by larger batches up to 3,500 chars (defaults: up to 40 segments per batch, 5 parallel requests).
- **Indexed Tag Alignment & Partial Retry**: Uses `<<<id>>>...<<</id>>>` numbered tags so aligned segments apply immediately and only missing IDs are retried.
- **Two-Tier Cache**:
  - Bridge in-memory LRU cache (default: 500 entries, keyed by engine, model, effort, fast flag, and full prompt)
  - Extension persistent cache in `chrome.storage.local` (up to 10,000 entries), with JSON Export / Import under Advanced Settings.

---

## Architecture

```text
┌───────────────────────────────────────────┐
│            popup.html / popup.js          │  Catppuccin Dark UI
│  - Engine / Model / Effort / Fast picker  │  - Live bridge health & progress
│  - Bilingual / Skip-ZH / Auto / Advanced  │
└─────────────────────┬─────────────────────┘
                      │ chrome.runtime.sendMessage()
                      ▼
┌───────────────────────────────────────────┐      ┌────────────────────────────────┐
│               background.js               │─────▶│       content.js / css         │
│  - Manifest V3 Service Worker             │      │  - Viewport-first DOM scan     │
│  - Local Bridge client (120s-135s timeout)│      │  - Dynamic batching / bilingual│
│  - Tag parsing & persistent cache         │      │  - Hover tooltip / SPA / reset │
└─────────────────────┬─────────────────────┘      └────────────────────────────────┘
                      │ HTTP (127.0.0.1:8787)
                      ▼
┌───────────────────────────────────────────┐
│          bridge/server.py (Python 3)      │  OpenAI-compatible local bridge
│  - GET /health  |  GET /v1/models         │  - Loopback-only + CORS / PNA
│  - POST /v1/chat/completions (w/ SSE)     │  - Max concurrency 6 / LRU 500
└──────┬──────────────────┬─────────────────┘
       │                  │                  │
       ▼                  ▼                  ▼
  GPT CLI (codex)    AGY CLI (agy)    Grok CLI (cursor-agent)
   └──── Executed in isolated OS temp-dir read-only sandbox (shell=False) ────┘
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

```bash
./bridge/start.sh
```

The bridge listens on `http://127.0.0.1:8787` by default and prints detected CLI availability and default models in the terminal.

### 3. Load the Chrome Extension

1. Open `chrome://extensions/` in Chrome (or `edge://extensions/` in Edge).
2. Enable **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select this repository's root folder.
4. Pin **CLI 網頁翻譯 (AI Translator)** to your toolbar for quick access.

### 4. Start Translating

1. Open any foreign-language web page and click the extension icon.
2. Confirm the top-right status pill is green (**Connected**).
3. Pick your CLI engine, model, reasoning effort (and Fast toggle), and target language.
4. Click **Translate Page** (or right-click anywhere on the page and choose the CLI translate context menu item).

---

## Supported CLI Engines & Models

| Engine | Underlying CLI | Default Lookup / Env Var | Default Config | Supported Models | Notes |
|---|---|---|---|---|---|
| **GPT CLI** | `codex` | `~/.local/bin/codex`<br>`CODEX_BIN` | `gpt-6.2-astra`<br>`low` / `fast: false` | `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-luna` | `Fast` sets `service_tier="fast"`; passes `--ignore-user-config --ignore-rules` for faster startup |
| **AGY CLI** | `agy` | `~/.local/bin/agy`<br>`AGY_BIN` | `gemini-4-neon`<br>`low` | `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-hydrogen`, `claude-sonnet-5-5`, `claude-opus-5-5` | 2-slot control (Model + Effort), composed as `<model>-<effort>` |
| **Grok CLI** | `cursor-agent` | `~/.local/bin/cursor-agent`<br>`CURSOR_AGENT_BIN` | `grok-4.7`<br>`low` / `fast: true` | `grok-4.7`, `grok-4.6` (`cursor-grok-4.6`), `grok-4.5` (`cursor-grok-4.5`) | **Strictly restricted to xAI Grok models** (`^(?:cursor-)?grok-`); non-Grok models are rejected with HTTP `400` |

---

## Supported Target Languages

| Primary & Common | Asian Languages | European & Other Languages |
|---|---|---|
| **Traditional Chinese (Default)** | Japanese | Spanish / French / German |
| Cantonese (Hong Kong, Traditional Chinese) | Korean | Italian / Portuguese / Russian |
| Simplified Chinese | Vietnamese / Thai | Arabic |
| English | — | — |

---

## Bridge HTTP API & Environment Variables

The local bridge exposes OpenAI Chat Completions-compatible endpoints that can also be tested directly via `curl` or other local tools:

| Method & Path | Description |
|---|---|
| `GET /health` | Returns bridge status, concurrency limit, timeout settings, and availability/models for `gpt`, `agy`, and `grok` |
| `GET /v1/models` | Lists expanded models across all three CLIs (grouped, with `engine/model` prefixed IDs) |
| `POST /v1/chat/completions` | Runs translation/completion; supports `stream: false` and `stream: true` (SSE), plus `engine`, `reasoning_effort`, and `fast` fields |

Example requests:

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

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `BRIDGE_HOST` | `127.0.0.1` | Bind host, strictly restricted to loopback (`127.0.0.1`, `localhost`, `::1`) |
| `BRIDGE_PORT` | `8787` | Listening port |
| `BRIDGE_MAX_CONCURRENCY` | `6` | Maximum concurrent CLI subprocesses |
| `BRIDGE_TIMEOUT_SEC` | `120` | Per-request CLI timeout in seconds (minimum 15) |
| `BRIDGE_CACHE_SIZE` | `500` | Bridge in-memory LRU cache capacity (`0` disables caching) |
| `BRIDGE_DEFAULT_ENGINE` | `grok` | Default engine (`gpt`, `agy`, or `grok`) |
| `BRIDGE_SANDBOX_DIR` | `<tempdir>/ai-translator-cli-sandbox` | Isolated empty read-only working directory |
| `CODEX_BIN` / `AGY_BIN` / `CURSOR_AGENT_BIN` | Auto-detected | Explicit override path for each CLI binary |
| `BRIDGE_GPT_DEFAULT_MODEL` / `BRIDGE_AGY_DEFAULT_MODEL` / `BRIDGE_GROK_DEFAULT_MODEL` | See table above | Override default base model per engine |

---

## Security & Privacy

- **Loopback-Only Binding**: The bridge binds strictly to loopback interfaces (default `127.0.0.1:8787`) and never exposes itself to LAN or public networks.
- **Isolated OS Temp-Dir Sandbox**: Every CLI process is launched via `subprocess.run(..., shell=False)` inside an empty directory under the OS temp folder (`<tempdir>/ai-translator-cli-sandbox`), outside the project tree so CLIs cannot walk upward to ingest local project rules or files.
- **Read-Only Execution & Tool Guardrails**: GPT CLI runs with `-s read-only --ephemeral`, AGY CLI runs with `--sandbox --disable-slash-commands`, and Grok CLI runs with `--mode ask`, combined with a plain-text-only guardrail forbidding file edits or tool calls.
- **Zero Telemetry & Minimal Permissions**: No analytics, no tracking, and no hardcoded credentials. The extension requests only the minimum required permissions (`activeTab`, `storage`, `scripting`, `contextMenus`) and sends translation traffic solely to your local loopback bridge (`127.0.0.1:8787`).

---

## Project Structure

```text
AITranslatorExtension/
├── manifest.json          # Chrome Extension Manifest V3 configuration
├── popup.html             # Popup UI (Catppuccin Dark design system & CSS variables)
├── popup.js               # Popup state, engine switcher, health check, cache import/export
├── background.js          # Service worker (bridge client, cache manager, context menu)
├── content.js             # Content script (viewport sorting, batching, bilingual, hover)
├── content.css            # In-page translation styles, bilingual layout, progress & tooltip
├── bridge/
│   ├── server.py          # Zero-dependency Python 3 unified 3-CLI OpenAI-compatible bridge
│   └── start.sh           # Local bridge startup script
├── icons/                 # Extension icons (icon.svg and 16/48/128px PNGs)
├── _locales/en/           # Extension name and description strings
├── README.md              # Documentation (Traditional Chinese)
├── README.en.md           # Documentation (English)
└── LICENSE                # MIT License
```

---

## Troubleshooting

| Issue | Resolution |
|---|---|
| **Popup shows "Disconnected" / Bridge unreachable** | Make sure `./bridge/start.sh` is running in Terminal, verify the bridge URL in Advanced Settings is `http://127.0.0.1:8787`, and click Reconnect. |
| **Port 8787 is already in use** | Stop the existing process (`kill <PID>`) as suggested by `start.sh`, or launch on another port (`BRIDGE_PORT=8788 ./bridge/start.sh`) and update the Bridge URL in Advanced Settings. |
| **A CLI shows as unavailable** | Verify the binary exists in `~/.local/bin/` or your `PATH`, or pass `CODEX_BIN` / `AGY_BIN` / `CURSOR_AGENT_BIN` before starting the bridge. |
| **Translation does not work on certain pages** | Chrome blocks extensions from injecting into restricted URLs such as `chrome://`, `edge://`, `about:`, and the Chrome Web Store. |
| **Slow translation or timeouts on long pages** | Prefer `Low` reasoning effort with `Fast` enabled (GPT / Grok) and keep "Skip Chinese" checked. You can also increase `BRIDGE_TIMEOUT_SEC`. |

---

## Development & Debugging

- **No build step**: Edit source files directly and click the reload button for the extension on `chrome://extensions/`.
- **Syntax checks**:
  ```bash
  python3 -m py_compile bridge/server.py && bash -n bridge/start.sh
  node --check popup.js && node --check background.js && node --check content.js
  ```
- **DevTools entry points**:
  - Service Worker: `chrome://extensions/` → Details → Inspect views (Service Worker)
  - Content Script: Open DevTools (`F12`) on the target page
  - Popup: Right-click the extension toolbar icon → **Inspect popup**

---

## License & Credits

Licensed under the [MIT License](LICENSE). Adapted and redesigned from the open-source [chrome-translator-extension](https://github.com/rennerdo30/chrome-translator-extension) project.
