# AI Translator Extension — CLI 網頁翻譯

<div align="center">
  <img src="icons/icon128.png" alt="CLI 網頁翻譯 Logo" width="128" height="128">

  **透過本機統一 CLI Bridge，直接以 GPT CLI、AGY CLI、Grok CLI 翻譯任意網頁**

  **繁體中文** | [English](README.en.md)

  [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
  [![Manifest V3](https://img.shields.io/badge/Manifest-V3-FF007F.svg)](https://developer.chrome.com/docs/extensions/mv3/)
  [![Python 3 Stdlib](https://img.shields.io/badge/Bridge-Python%203%20Stdlib-3776AB.svg)](bridge/server.py)
  [![No Build Step](https://img.shields.io/badge/Build-Zero%20Dependencies-2EA043.svg)](#專案結構)
</div>

---

## 簡介

**CLI 網頁翻譯（AITranslatorExtension）** 是一個純原生 HTML / CSS / JavaScript 打造的 Chrome Manifest V3 網頁翻譯擴充功能，搭配零第三方依賴的 Python 本機 HTTP Bridge，將網頁文字安全地交由本機已登入的三款 AI CLI 進行全文翻譯：

- **GPT CLI**（Codex CLI：`codex`）
- **AGY CLI**（Antigravity CLI：`agy`）
- **Grok CLI**（Cursor CLI：`cursor-agent`，嚴格限定 xAI Grok 模型）

無需額外填寫雲端 API Key、無 build step，Popup 介面採用 macOS 原生工具風格搭配 Catppuccin 深色配色（`#1E1E2E` / `#CDD6F4` / `#FF007F`），並針對長網頁做了可視區優先、動態合批與雙層快取最佳化。

---

## 核心功能

### 1. 三款本機 CLI 引擎與精細參數控制
- 頂部三選一 **Segmented Control** 一鍵切換 `GPT CLI` / `AGY CLI` / `Grok CLI`，各引擎獨立記憶模型設定：
  - **GPT CLI（3 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`）＋ `Fast` 模式開關
  - **AGY CLI（2 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`）
  - **Grok CLI（3 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`）＋ `Fast` 模式開關
- 即時顯示連線狀態膠囊（`● 已連線` / `● 翻譯中 XX%` / `● 未連線`），離線時提供明確啟動指引與一鍵重新連線。

### 2. 閱讀體驗與過濾選項
- **預設繁體中文**：來源自動偵測，目標語言預設「繁體中文」，另支援廣東話口語、簡體中文、英文、日文、韓文等共 15 種語言。
- **原地替換 ＋ Hover 原文**：預設直接原地替換文字節點，滑鼠懸停即可在 tooltip 查看原文。
- **雙語對照顯示**（預設關閉）：勾選後逐段顯示「一行原文、一行譯文」，已翻譯頁面支援即時切換，無需重新呼叫 CLI。
- **自動略過繁體／簡體中文**（預設開啟）：自動跳過繁／簡中文及中文為主的段落，只翻譯外文內容以節省時間與額度，不影響日文（含假名）、韓文及英文翻譯。
- **停止翻譯與還原原文分離**：「停止翻譯」僅中止剩餘批次並保留已譯內容；「還原原文」一鍵完整回復原始網頁。
- **站點自動翻譯與 SPA 動態監聽**：可針對常用網站啟用「每次打開此網站自動翻譯」，並持續翻譯動態載入的新內容。

### 3. 翻譯加速與雙層快取
- **可視區優先排序**：優先翻譯目前視窗內可見文字，自動過濾隱藏節點、`<code>` / `<pre>` / `<svg>` / `<kbd>` / `<samp>`、URL 與電郵地址。
- **字元上限動態合批**：首屏採用快批策略（上限 1,800 字 / 18 段）提早呈現譯文，後續批次上限 3,500 字（預設每批上限 40 段、並行 5 請求）。
- **編號標籤分段與局部重試**：採用 `<<<id>>>...<<</id>>>` 編號標籤對齊段落，已成功段落即時套用，僅針對缺失段落局部重試。
- **雙層快取**：
  - Bridge 端記憶體 LRU 快取（預設 500 條，快取鍵涵蓋引擎、模型、推理強度、Fast 與完整內容）
  - 擴充端 `chrome.storage.local` 持久化快取（最多 10,000 條），於「進階設定」支援 JSON 匯出／匯入。

---

## 系統架構

```text
┌───────────────────────────────────────────┐
│            popup.html / popup.js          │  Catppuccin 深色 UI
│  - CLI 引擎 / 模型 / Effort / Fast 切換    │  - 連線狀態與進度同步
│  - 雙語模式 / 略過中文 / 自動翻譯 / 進階設定 │
└─────────────────────┬─────────────────────┘
                      │ chrome.runtime.sendMessage()
                      ▼
┌───────────────────────────────────────────┐      ┌────────────────────────────────┐
│               background.js               │─────▶│       content.js / css         │
│  - Manifest V3 Service Worker             │      │  - 可視區優先 DOM 掃描與過濾    │
│  - 呼叫本機 Bridge（120s–135s timeout）     │      │  - 動態合批 / 原地替換 / 雙語    │
│  - 編號標籤解析與快取管理                   │      │  - Hover 原文 / SPA 監聽 / 還原 │
└─────────────────────┬─────────────────────┘      └────────────────────────────────┘
                      │ HTTP (127.0.0.1:8787)
                      ▼
┌───────────────────────────────────────────┐
│          bridge/server.py (Python 3)      │  OpenAI-compatible 本機代理
│  - GET /health  |  GET /v1/models         │  - 嚴格綁定 loopback + CORS / PNA
│  - POST /v1/chat/completions (含 SSE)     │  - 並發上限 6 / LRU 快取 500 條
└──────┬──────────────────┬─────────────────┘
       │                  │                  │
       ▼                  ▼                  ▼
  GPT CLI (codex)    AGY CLI (agy)    Grok CLI (cursor-agent)
   └─────────── 全部於系統暫存目錄唯讀空沙箱 (shell=False) 執行 ───────────┘
```

---

## 環境需求

- **瀏覽器**：Chrome 116+、Edge、Brave 或其他支援 Manifest V3 的 Chromium 瀏覽器（不支援 Firefox）。
- **Python**：Python 3.10+（Bridge 僅使用標準庫，無需 `pip install`）。
- **本機 CLI**（至少安裝並完成登入其中一款）：
  - `codex`（GPT CLI / Codex CLI）
  - `agy`（AGY CLI / Antigravity CLI）
  - `cursor-agent`（Grok CLI / Cursor CLI）

---

## 快速開始

### 1. 取得專案

```bash
git clone https://github.com/nokilkh/AITranslatorExtension.git
cd AITranslatorExtension
```

### 2. 啟動本機 CLI Bridge

```bash
./bridge/start.sh
```

啟動後預設監聽 `http://127.0.0.1:8787`，終端機將會列出偵測到的本機 CLI 可用狀態與預設模型。

### 3. 載入 Chrome 擴充功能

1. 於瀏覽器開啟 `chrome://extensions/`（Edge 為 `edge://extensions/`）。
2. 開啟右上角「**開發人員模式（Developer mode）**」。
3. 點擊「**載入未封裝項目（Load unpacked）**」，選擇本專案根目錄。
4. 建議將「CLI 網頁翻譯」釘選到工具列方便使用。

### 4. 開始翻譯

1. 開啟任意外文網頁，點擊擴充圖示。
2. 確認右上角狀態膠囊顯示綠燈 **`● 已連線`**。
3. 選擇 CLI 引擎、模型、推理強度（及 Fast 開關）與目標語言。
4. 點擊「**翻譯此網頁**」，或於網頁按右鍵選擇「**使用 CLI 翻譯此網頁**」。

---

## 支援的 CLI 引擎與模型

| 引擎 | 底層 CLI | 預設查找位置 / 環境變數 | 預設設定 | 支援模型 | 備註 |
|---|---|---|---|---|---|
| **GPT CLI** | `codex` | `~/.local/bin/codex`<br>`CODEX_BIN` | `gpt-6.2-astra`<br>`low` / `fast: false` | `gpt-6.2-astra`、`gpt-6.2-sol`、`gpt-6.1-terra`、`gpt-6.1-sol`、`gpt-6-astra`、`gpt-6-sol`、`gpt-6-luna`、`gpt-5.6-luna` | `Fast` 對應 `service_tier="fast"`；啟用 `--ignore-user-config --ignore-rules` 加速啟動 |
| **AGY CLI** | `agy` | `~/.local/bin/agy`<br>`AGY_BIN` | `gemini-4-neon`<br>`low` | `gemini-4-neon`、`gemini-4-carbon`、`gemini-4-hydrogen`、`claude-sonnet-5-5`、`claude-opus-5-5` | 2 欄控制（Model + Effort），組合為 `<model>-<effort>` |
| **Grok CLI** | `cursor-agent` | `~/.local/bin/cursor-agent`<br>`CURSOR_AGENT_BIN` | `grok-4.7`<br>`low` / `fast: true` | `grok-4.7`、`grok-4.6`（`cursor-grok-4.6`）、`grok-4.5`（`cursor-grok-4.5`） | **嚴格限定 xAI Grok 模型**（`^(?:cursor-)?grok-`），非 Grok 模型一律拒絕回傳 `400` |

---

## 支援的目標語言

| 預設與常用 | 亞洲語言 | 歐洲與其他語言 |
|---|---|---|
| **繁體中文（預設）** | 日文 (日本語) | 西班牙文 / 法文 / 德文 |
| 廣東話口語 | 韓文 (한국어) | 義大利文 / 葡萄牙文 / 俄文 |
| 簡體中文 | 越南文 / 泰文 | 阿拉伯文 |
| 英文 (English) | — | — |

---

## Bridge HTTP API 與環境變數

Bridge 提供相容 OpenAI Chat Completions 規格的本機端點，亦可直接以 `curl` 或其他本機工具呼叫：

| Method & Path | 說明 |
|---|---|
| `GET /health` | 回傳 Bridge 狀態、並發上限、逾時設定，以及 `gpt` / `agy` / `grok` 三款 CLI 可用狀態與模型清單 |
| `GET /v1/models` | 回傳三款 CLI 展開後的模型清單（附分組與 `engine/model` 前綴 ID） |
| `POST /v1/chat/completions` | 執行翻譯／對話補全；支援 `stream: false` 與 `stream: true`（SSE），以及 `engine`、`reasoning_effort`、`fast` 擴充欄位 |

範例測試：

```bash
# 檢查 Bridge 與本機 CLI 狀態
curl -s http://127.0.0.1:8787/health | python3 -m json.tool

# 測試單次翻譯請求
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

### 可用環境變數

| 變數 | 預設值 | 說明 |
|---|---|---|
| `BRIDGE_HOST` | `127.0.0.1` | 監聽位址，強制限制於 loopback（`127.0.0.1` / `localhost` / `::1`） |
| `BRIDGE_PORT` | `8787` | 監聽埠號 |
| `BRIDGE_MAX_CONCURRENCY` | `6` | 最大同時執行 CLI 子進程數 |
| `BRIDGE_TIMEOUT_SEC` | `120` | 單次 CLI 呼叫逾時秒數（最低 15 秒） |
| `BRIDGE_CACHE_SIZE` | `500` | Bridge 記憶體 LRU 快取上限（設 `0` 可停用） |
| `BRIDGE_DEFAULT_ENGINE` | `grok` | 預設引擎（`gpt` / `agy` / `grok`） |
| `BRIDGE_SANDBOX_DIR` | `<tempdir>/ai-translator-cli-sandbox` | 隔離唯讀空工作目錄路徑 |
| `CODEX_BIN` / `AGY_BIN` / `CURSOR_AGENT_BIN` | 自動偵測 | 手動指定各 CLI 執行檔路徑 |
| `BRIDGE_GPT_DEFAULT_MODEL` / `BRIDGE_AGY_DEFAULT_MODEL` / `BRIDGE_GROK_DEFAULT_MODEL` | 依上表預設 | 覆寫各引擎預設模型 |

---

## 安全與私隱設計

- **嚴格本機綁定**：Bridge 僅允許綁定 loopback 介面（預設 `127.0.0.1:8787`），不會對區域網路或公網開放。
- **系統暫存唯讀沙箱**：所有 CLI 子進程均透過 `subprocess.run(..., shell=False)` 執行，且工作目錄固定於系統暫存目錄下的空資料夾（`<tempdir>/ai-translator-cli-sandbox`），完全脫離專案目錄，防止 CLI 向上掃描讀取專案規則檔或存取本地檔案。
- **唯讀與工具禁用**：GPT CLI 以 `-s read-only --ephemeral`、AGY CLI 以 `--sandbox --disable-slash-commands`、Grok CLI 以 `--mode ask` 執行，並附加純文字輸出防護指示，禁止任何檔案改動或工具調用。
- **零追蹤與零寫死憑證**：擴充功能與 Bridge 均無任何遙測、分析腳本或寫死 API Key／Token，僅申請翻譯所需之最小權限（`activeTab`、`storage`、`scripting`、`contextMenus`），所有翻譯請求均只經由本機 loopback（`127.0.0.1:8787`）轉發。

---

## 專案結構

```text
AITranslatorExtension/
├── manifest.json          # Chrome Extension Manifest V3 設定
├── popup.html             # Popup UI（Catppuccin 深色設計系統與 CSS Variables）
├── popup.js               # Popup 狀態管理、引擎切換、連線檢查與快取匯出／匯入
├── background.js          # Service Worker（對接 Bridge、快取管理、右鍵選單）
├── content.js             # Content Script（可視區排序、合批翻譯、雙語切換、Hover 原文）
├── content.css            # 頁內翻譯樣式、雙語對照、進度條與 Hover Tooltip
├── bridge/
│   ├── server.py          # 零依賴 Python 3 統一三 CLI OpenAI-compatible HTTP Bridge
│   └── start.sh           # 本機 Bridge 啟動腳本
├── icons/                 # 擴充功能圖示（icon.svg 及 16/48/128px PNG）
├── _locales/en/           # 擴充功能名稱與描述
├── README.md              # 專案說明文件（繁體中文）
├── README.en.md           # 專案說明文件（English）
└── LICENSE                # MIT License
```

---

## 常見問題排解

| 問題 | 排查方式 |
|---|---|
| **Popup 顯示「未連到本機 CLI 橋接服務」** | 確認已在 Terminal 執行 `./bridge/start.sh`，檢查「進階設定」的橋接位址是否為 `http://127.0.0.1:8787`，再按「重新連線」。 |
| **啟動時提示 8787 埠已被佔用** | 依腳本提示停止舊進程（`kill <PID>`），或改以 `BRIDGE_PORT=8788 ./bridge/start.sh` 啟動並同步修改進階設定中的橋接位址。 |
| **某款 CLI 顯示「未找到」** | 確認該 CLI 已安裝於 `~/.local/bin/` 或系統 `PATH`，或啟動前透過 `CODEX_BIN` / `AGY_BIN` / `CURSOR_AGENT_BIN` 指定執行檔路徑。 |
| **部分頁面無法翻譯** | Chrome 基於安全限制禁止擴充功能注入 `chrome://`、`edge://`、`about:` 及 Chrome Web Store 等內建頁面。 |
| **長網頁翻譯較慢或逾時** | 優先使用 `Low` 推理強度並開啟 `Fast`（GPT / Grok），同時保持「略過繁體／簡體中文」勾選；亦可透過 `BRIDGE_TIMEOUT_SEC` 延長逾時上限。 |

---

## 開發與除錯

- **無需建置**：直接修改原始碼後，到 `chrome://extensions/` 點擊擴充功能的重新載入按鈕即可生效。
- **語法檢查**：
  ```bash
  python3 -m py_compile bridge/server.py && bash -n bridge/start.sh
  node --check popup.js && node --check background.js && node --check content.js
  ```
- **除錯入口**：
  - Service Worker：`chrome://extensions/` → 詳細資料 → 檢查檢視畫面（Service Worker）
  - Content Script：於目標網頁開啟 DevTools（`F12`）
  - Popup：於擴充功能圖示按右鍵 →「檢查彈出式視窗」

---

## 授權與致謝

本專案以 [MIT License](LICENSE) 授權釋出，改版自開源專案 [chrome-translator-extension](https://github.com/rennerdo30/chrome-translator-extension)。
