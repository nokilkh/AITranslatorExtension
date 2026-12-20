# AI Translator Extension — CLI 網頁翻譯

<div align="center">
  <img src="icons/icon128.png" alt="CLI 網頁翻譯 Logo" width="128" height="128">

  **透過本機統一 CLI Bridge，直接以 GPT CLI、AGY CLI、Grok CLI 翻譯網頁**

  **繁體中文** | [English](README.en.md)

  [![License MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-blue)](LICENSE)
  [![Manifest V3](https://img.shields.io/badge/Manifest-V3-FF007F.svg)](https://developer.chrome.com/docs/extensions/mv3/)
  [![Python 3 Stdlib](https://img.shields.io/badge/Bridge-Python%203%20Stdlib-3776AB.svg)](bridge/server.py)
  [![No Build Step](https://img.shields.io/badge/Build-Zero%20Dependencies-2EA043.svg)](#專案結構)
</div>

---

## 簡介

**資料流向**　網頁原文會送至已驗證的 Bridge，所選 CLI 可能再把內容傳送至上游雲端模型服務，譯文經同一路徑返回。使用遠端 Bridge 時，該服務也能看到原文與譯文。翻譯敏感頁面前，請先檢查下方的來源排除及快取設定。

**CLI 網頁翻譯（AITranslatorExtension）** 是一個純原生 HTML / CSS / JavaScript 打造的 Chrome Manifest V3 網頁翻譯擴充功能，搭配零第三方依賴的 Python 本機 HTTP Bridge，將網頁文字交由已登入的本機 CLI 進行全文翻譯。

- **GPT CLI**（Codex CLI：`codex`）
- **AGY CLI**（Antigravity CLI：`agy`）
- **Grok CLI**（Cursor CLI：`cursor-agent`，嚴格限定 xAI Grok 模型）

無需額外填寫雲端 API Key、無 build step，Popup 介面採用 macOS 原生工具風格搭配 Catppuccin 深色配色（`#1E1E2E` / `#CDD6F4` / `#FF007F`），並針對長網頁做了可視區優先、動態合批與雙層快取最佳化。

---

## 核心功能

### 1. 三款本機 CLI 引擎與精細參數控制
- 頂部三選一 **Segmented Control** 一鍵切換 `GPT CLI` / `AGY CLI` / `Grok CLI`，各引擎獨立記憶模型設定，並**自動偵測本機可用模型**（支援點擊模型列右側重新偵測按鈕即時更新）：
  - **GPT CLI（3 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`）＋ `Fast` 模式開關
  - **AGY CLI（2 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`；無推理強度後綴的獨立模型會自動停用該欄）
  - **Grok CLI（3 欄）**：Base Model ＋ 推理強度（`Low` / `Medium` / `High`）＋ `Fast` 模式開關
- 即時顯示連線狀態膠囊（`● 已連線` / `● 翻譯中 XX%` / `● 未連線`），離線時提供明確啟動指引與一鍵重新連線。

### 2. 閱讀體驗與過濾選項
- **預設繁體中文**：來源自動偵測，目標語言預設「繁體中文」，另支援廣東話口語、簡體中文、英文、日文、韓文等共 15 種語言。
- **原文提示**　預設原地替換文字。懸停或按 Tab 聚焦可查看原文，指標可移入提示。按 Escape 關閉。雙語模式直接顯示兩行，保留網站文字顏色。
- **雙語對照顯示**（預設關閉）：勾選後逐段顯示「一行原文、一行譯文」，已翻譯頁面支援即時切換，無需重新呼叫 CLI。
- **自動略過繁體／簡體中文**（預設開啟）：自動跳過繁／簡中文及中文為主的段落，只翻譯外文內容以節省時間與額度，不影響日文（含假名）、韓文及英文翻譯。
- **停止、還原、重新翻譯**　停止會撤銷剩餘工作和動態監聽，保留已譯內容。還原會保留網站後來的修改。重新翻譯從原文開始，略過擴充快取，並在支援時要求 Bridge 刷新。
- **站點自動翻譯與 SPA 動態監聽**：可針對常用網站啟用「每次打開此網站自動翻譯」，並持續翻譯動態載入的新內容。

### 3. 翻譯加速與雙層快取
- **可視區優先**　先處理可見文字。略過隱藏或可編輯內容、程式碼等元素（如 `code`、`pre`、`svg`、`kbd`、`samp`）、獨立 HTTP(S) 網址及獨立電郵。文章內一般網址仍可能送出。
- **字元預算動態合批**：首屏採用快批預算（約 1,800 字 / 18 段）提早呈現譯文，後續每批預算約 3,500 字（預設上限 40 段、共用 5 並行名額；單一長段優先保持完整，超出位元組上限時分拆）。
- **編號標籤分段與局部重試**：採用 `<<<id>>>...<<</id>>>` 編號標籤對齊段落，已成功段落即時套用，僅針對缺失段落局部重試。
- **雙層快取**：
  - Bridge 記憶體 LRU 預設 500 條，按認證範圍、請求 Origin、輸入格式、段數、引擎、模型、推理強度、Fast 與完整提示摘要區分。
  - 擴充端 `chrome.storage.local` 持久化快取（最多 10,000 條），於「進階設定」支援 JSON 匯出／匯入。

---

## 系統架構

```text
Popup (popup.html + popup.js)  ↔  background.js (MV3)  ↔  content.js + content.css
       ↳ bridge-contract.js  ↗           │
                         GET /health  ·  GET /v1/models
                         Job API v1  ·  POST /v1/chat/completions
                                        ↓
                      bridge/server.py  ↔  jobs.py  ↔  cli_runtime.py
                                codex  /  agy  /  cursor-agent
                                        ↓
                               上游雲端模型服務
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

前景與 macOS 背景服務只選一種。前景啟動指令如下。

```bash
./bridge/start.sh
```


**預設為未配對相容模式。** 其他本機程式及擴充功能可能使用你的模型額度。日常使用建議啟用下方的 `strict`、指定 Extension ID 並設定 Token 配對。
預設監聽 `http://127.0.0.1:8787`，終端機會列出埠號及各 CLI 可用狀態。改用背景服務前，請先在自己啟動的前景視窗按 Ctrl+C。

**macOS 登入時自動啟動（選用）**

在專案根目錄執行 `./bridge/launchagent.sh install` 安裝並啟動。以下管理命令按需要個別使用。

| 命令 | 用途 |
|---|---|
| `./bridge/launchagent.sh status` | 核對服務、監聽程序與就緒狀態 |
| `./bridge/launchagent.sh restart` | 以已安裝的設定重啟 |
| `./bridge/launchagent.sh logs` | 查看最近 50 行受控日誌，可加 `-f` 追蹤 |
| `./bridge/launchagent.sh uninstall` | 確認服務已停止後移除 plist，停止失敗會保留檔案 |

管理器檢查 Label、擁有者、plist、執行程式及監聽程序，拒絕接管不明服務。安裝會先預檢再原子替換，若啟動或 5 秒就緒檢查失敗，會嘗試回復原設定及運行狀態。退出碼 2 表示回復失敗，請保留備份並先核對狀態。

新安裝的 v3 plist 使用 Python `-E -s`。管理器只接受權限 0600 的 v2／v3 plist，並按版本核對完整參數。更新原始碼不會改寫現有 plist。

### 3. 載入 Chrome 擴充功能

1. 於瀏覽器開啟 `chrome://extensions/`（Edge 為 `edge://extensions/`）。
2. 開啟右上角「**開發人員模式（Developer mode）**」。
3. 點擊「**載入未封裝項目（Load unpacked）**」，選擇本專案根目錄。
4. 建議將「CLI 網頁翻譯」釘選到工具列方便使用。

### 4. 開始翻譯

1. 開啟可翻譯的 HTTP(S) 網頁，點擊擴充圖示。
2. 確認右上角狀態為「已連線」，閱讀雲端、配對及工具限制提示。
3. 選擇 CLI 引擎、模型、推理強度（及 Fast 開關）與目標語言。
4. 按「**翻譯此網頁**」，或按右鍵選「**翻譯此網頁（CLI 可能傳至雲端）**」。可按「停止翻譯」、「還原原文」或「重新翻譯」。

---

## 支援的 CLI 引擎與模型

| 引擎 | 底層 CLI | 預設查找位置 / 環境變數 | 預設設定 | 模型清單來源 | 備註 |
|---|---|---|---|---|---|
| **GPT CLI** | `codex` | `~/.local/bin/codex`<br>`CODEX_BIN` | `gpt-6.3-astra`（內建）<br>`low` / `fast: false` | 讀取 `$CODEX_HOME/models_cache.json`，排除隱藏及無相容 effort 的型號 | 優先選可用的最高數字版本 Astra。Fast 對應 `service_tier="fast"` |
| **AGY CLI** | `agy` | `~/.local/bin/agy`<br>`AGY_BIN` | `gemini-4-neon`<br>`low` | 自動執行 `agy models` 並依 `-low`/`-medium`/`-high` 分組 | 2 欄控制（Model + Effort）；無 effort 後綴的獨立模型自動停用推理強度欄 |
| **Grok CLI** | `cursor-agent` | `~/.local/bin/cursor-agent`<br>`CURSOR_AGENT_BIN` | `grok-4.7`<br>`low` / `fast: true` | 自動執行 `cursor-agent models` 並依版本號由新到舊排序 | **嚴格限定 xAI Grok 模型**（`^(?:cursor-)?grok-`），過濾非 Grok 模型，未列出的組合回 `400` |

---

## 支援的目標語言

| 預設與常用 | 亞洲語言 | 歐洲與其他語言 |
|---|---|---|
| **繁體中文（預設）** | 日文 (日本語) | 西班牙文 / 法文 / 德文 |
| 廣東話口語 | 韓文 (한국어) | 義大利文 / 葡萄牙文 / 俄文 |
| 簡體中文 | 越南文 / 泰文 | 阿拉伯文 |
| 英文 (English) | — | — |

---

## Bridge HTTP API

`GET /health` 的 `protocol_version=2` 表示 Bridge 協議版本，`capabilities.jobs_v1` 才表示支援 Job API v1。請同時檢查 `service`、`instance_id`、`clis`、`auth` 與 `limits`。同一輪翻譯固定分頁、文件、Bridge 實例、模型及目標語言。

只接受單一 `Host` 標頭，值為 `localhost`、`127.0.0.1` 或 `[::1]` 加實際監聽埠（80 可省略）。反向代理須重寫 Host。POST 必須提供 `Content-Type: application/json`，可附 UTF-8 charset，否則回 415。`messages` 限 1–64 則，每則須有 `system`、`user` 或 `assistant` 角色，陣列內容最多 256 個文字項目。擴充功能按串流計算回應大小，超過 4 MiB 即停止。

| 方法及路徑 | 行為 |
|---|---|
| `GET /health` | 檢查服務及三款 CLI 能力。`?refresh=1` 重新偵測模型 |
| `GET /v1/models` | 列出實際組合及 `engine/model` 前綴 ID，也支援 `?refresh=1` |
| `POST /v1/jobs` | 提交非串流工作，202 回傳 `job_id`、`state` 及輪詢間隔 |
| `GET /v1/jobs/{job_id}` | 讀取狀態。即使 HTTP 200，也要確認 `state` 及結果 |
| `DELETE /v1/jobs/{job_id}` | 200 撤銷或重複撤銷，202 預先撤銷，204 釋放成功或失敗結果 |
| `POST /v1/chat/completions` | 保留 OpenAI 相容同步 JSON 或 `stream:true` SSE。完成後才送出分塊及 `[DONE]` |

### Job API v1

1. 每項工作產生 UUID v4 作 `request_id`，另用 32 個隨機位元組產生 Base64URL 無填充值。三個請求都透過 `X-Job-Key` header 傳同一值，切勿放入 URL 或日誌。Bridge 只保存其摘要。POST JSON 使用下方同步範例的 `messages` 和模型欄位，加上 `request_id`，省略 `stream` 或設為 `false`。標籤批次另設 `input_format="tagged_v1"` 和 `segment_count`（1–80）。
2. 同一 ID、工作密鑰及相同 JSON 內容會取得既有狀態。內容衝突回 409，密鑰不符回 404，已釋放或過期在保留標記期間回 410。預設最多 64 項工作，終態結果保留 60 秒，可提早釋放。
3. `queued`／`running` 按 `poll_after_ms` 輪詢。`succeeded` 讀取 `result.choices[0].message.content`，`failed` 查看 `error.code` 及 `retryable`，`cancelled` 停止等待。擴充功能提交、查詢及釋放的單次上限分別為 10、8、5 秒。Worker 重建或回應不明時只查原 ID，實例改變不自動重交。
4. 撤銷可移除排隊工作，共用同一結果的其他等待者仍可完成。`subprocess.run` 已啟動的 CLI 可能繼續到完成或逾時，最後一名等待者取消後不再發佈或寫入該結果。

通過驗證但不支援 Jobs 的舊服務可回退同步 API（plain 120 秒，批次 135 秒），長請求仍可能因 MV3 Worker 中斷。若停用快取而服務不支援 `no-store`，擴充功能會拒絕翻譯。同步 API 另保留 `/models`、`/chat/completions` 別名，以及 `X-Bridge-Cache` 和 `Server-Timing` 回應標頭。

### 同步呼叫範例

以下適用於預設相容模式，第二個請求會呼叫已登入的 CLI，可能消耗雲端額度。請先確認模型組合可用。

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

## 安全、連線與進階私隱

### 驗證 Bridge 與配對

- 在 Popup「進階設定」輸入位址，按「驗證並套用」。錯誤草稿不取代現用設定。Background 先驗證健康回應及模型清單，拒絕重新導向、內嵌憑證、查詢字串與片段。遠端僅接受 HTTPS，須先確認信任及授予該主機權限。只向可信任的目的地輸入配對資料，驗證健康狀態時已會送出配對標頭。
- Manifest 的固定 HTTP 主機權限只有 `localhost` 和 `127.0.0.1`。`https://*/*` 是按需授予的選用權限。Content Script 在一般 HTTP(S) 頁面執行，排除 Chrome 商店。解析器及 Bridge 支援 IPv6 loopback，Manifest 未列出 HTTP IPv6 權限。
- 保留靜態 Content Script 以便開頁即核對自動翻譯規則及支援動態頁面。這代表腳本可以接觸一般頁面的 DOM。改成按需註冊需要另驗更新、撤權、舊分頁與首次開頁。移除 Bridge 主機權限會中止相關請求、清除本機工作與工作階段配對。撤權後不再送輪詢或 DELETE，已提交的伺服器工作可能繼續至完成或逾時。
- `BRIDGE_AUTH_MODE=compatible` 預設接受有效的 Chrome Extension Origin 及沒有 Origin 的本機請求。可用 `BRIDGE_EXTENSION_IDS` 限制插件，或在 `BRIDGE_ALLOWED_ORIGINS` 逐一加入完整 HTTP(S) 來源。清單用逗號分隔。
- **Strict Origin**　於 `chrome://extensions/` 取得 Extension ID。設定 `BRIDGE_AUTH_MODE=strict`，`BRIDGE_EXTENSION_IDS` 必須包含至少一個 32 位小寫 a–p ID，`BRIDGE_ALLOWED_ORIGINS` 必須留空。預設拒絕沒有 Origin 的請求，包括上面的 curl。`BRIDGE_ALLOW_NO_ORIGIN` 可明確覆寫兩種模式的行為。只有獲准的 Origin 會收到 CORS／PNA 標頭。
- **Bearer Token**　Origin 無法驗證本機程序身份。兩種模式均可額外指定 `BRIDGE_TOKEN_FILE`，使用專案外絕對路徑、目前帳戶擁有、權限 0600、無符號或額外硬連結的普通檔案。內容為 32–256 個英數或 `._~-` 字元。啟用後，除 OPTIONS 預檢外，所有端點包括 health 均須提供 Bearer 認證。先核對來源（403），再檢查配對（401）。在 Popup 的配對欄輸入並套用，憑證與工作密鑰只存於 `chrome.storage.session` 的受信任環境。可按「解除配對」，瀏覽器工作階段結束後須重新配對。
- `/health` 以 `auth.unpaired_compatible` 標示未配對相容模式。來源拒絕及配對失敗各使用獨立的本機共用限額，每 60 秒各 10 次，其後回 `429 auth_rate_limited`。配對限額用盡後，正確憑證亦要等候。請勿把 Token 加入網址、範例或日誌。

### 執行隔離及 AGY 傳輸

- 三款 CLI 的翻譯正文只經 stdin 傳送，絕不放入 argv。Bridge 使用 `subprocess.run(..., shell=False)`、固定 PATH、帳戶 HOME 與有限環境，移除繼承的代理、Shell 及執行時注入變數。每次執行及探測使用獨立 0700 空 workspace。Codex 使用 `-s read-only --ephemeral --ignore-user-config --ignore-rules`，要求停用搜尋、清空 MCP 設定及禁止申請額外權限。只讀取獨立 0600 回覆檔，檔案無效或空白即失敗。
- **Grok CLI** 只接受清單內的 xAI Grok 組合。翻譯時，`cursor-agent` 保留 `--mode ask --sandbox enabled`，並以 `--trust --workspace <empty_dir>` 略過信任提示。Bridge 每次在系統暫存區新建獨立目錄，確認路徑、擁有人、0700 權限及目錄為空後，才把該目錄同時用作工作目錄（cwd）及 `--workspace`。模型探測和其他引擎都不使用 `--trust`。`/health` 的 `clis.grok.capability_notes` 以 `trust_empty_workspace_only` 標示此限制。
- `available` 表示本機能力檢查結果，登入、模型回應與工具限制仍要另外驗證。三款引擎現時均回報 `tools_disabled_verified=false`。設定 `BRIDGE_REQUIRE_VERIFIED_NO_TOOLS=1` 會拒絕全部未驗證引擎。工作目錄驗證失敗亦會回報 `unsafe_cli_capability`。日誌只記錄固定事件欄位，受管理服務會輪替日誌。
- 預設不啟用嚴格禁工具開關。沙箱、提示及參數無法證明所有工具、檔案、MCP 或網絡操作都已封鎖。AGY 的事件檢查在執行後進行，無法撤回已發生的操作。CLI stdout 及 Codex 回覆檔各限 4 MiB，stderr 限 256 KiB。即使退出碼為 0，明確的錯誤診斷仍會令請求失敗。
- `BRIDGE_AGY_INPUT_MODE` 只接受 `auto`（預設）或 `stream-json`。兩者都會先檢查 help 內的串流輸入、輸出及 `--print-timeout`，缺少能力回 `503 agy_stream_unsupported`，不會改道重送。AGY 使用 `--sandbox --disable-slash-commands`、基礎模型及獨立 effort，按剩餘期限設定 CLI 及 Python timeout。驗證同一 `conversation_id`，容許 `init.tools` 能力清單，拒絕工具步驟，只讀取 `result.status=SUCCESS` 的 `result.response`。完整 UTF-8 prompt 預設上限 128 KiB，超限或 E2BIG 回 413，擴充功能會嘗試分拆並在整段完成後才替換。
- 每款引擎獨立驗證清單。模型來源上限 2 MiB、512 個項目或 CLI 行。只接受列出的模型與組合。GPT 只提供清單支援的 Low、Medium、High 及 Fast。已載入但空白、損壞或全部不相容的清單只停用該引擎。找不到清單或探測失敗時，可沿用指紋相符且驗證未滿 24 小時的清單，否則顯示 `model_source=fallback` 的內建候選。內建組合未經帳戶驗證。失效偏好會保留，請重新偵測或手動另選。

### 網站範圍與快取

- **敏感段落**　`sensitive-text.js` 在分批前檢查文字節點，亦合併檢查同一段落、清單項、表格儲存格、標題、圖說或定義項的文字。略過常見內嵌電郵、帶帳密的網址、部分供應商金鑰、Bearer、Basic 認證標頭、常見 JWT、私鑰標記及區塊、Cookie 標頭與明確的密碼、密鑰或 Token 賦值。只顯示略過數量。Background 在提交、快取及匯入時再檢查。Bridge 拒絕命中的輸入，命中的譯文不寫入兩層快取。這些格式檢查會有誤判，亦可能漏掉拆散、編碼、未知格式、姓名、付款及其他私人內容。請勿翻譯敏感頁面，並在「進階設定」勾選「排除此來源」。
- **更換目的地**　啟用自動翻譯會提示雲端流向。切換 Bridge 位址前須重新確認現有規則數量及目的地，取消則保留原設定。重新配對或解除配對會更新隨機版本。擴充快取及 Bridge LRU 使用包含認證模式與配對版本的非密鑰摘要 `cache_scope`。摘要只分隔快取，無授權作用。舊版 Bridge 可能不支援此欄位。

- **自動翻譯**　預設 exact origin，協定、主機及有效連接埠都須相同。擴至同一主機的 HTTP、HTTPS 及所有埠須另行確認，不包括子網域。授權留在本機，舊 hostname 規則須重新確認。撤銷會停止相關自動工作。「排除此來源」同時阻止手動及自動翻譯。
- **保存與清除**　預設在 `chrome.storage.local` 保存原文及譯文 30 日，可選 1、7、30、90 日或不限期。V2 鍵區分 Bridge、來源、提示版本、模型設定及目標語言。過期項目不命中，後續使用時清理。可清除此來源、全部新版或另行清除舊版。清除只影響擴充功能，Bridge 記憶體 LRU 仍可保有資料。清除範圍內的未命中請求會要求支援的服務刷新。
- **停用及匯出**　停用保存會中止使用快取的工作，保留已有資料。新翻譯要求 `cache_policy=no-store` 跳過兩層翻譯快取，Job 仍須暫存結果供讀取。`default` 讀寫 LRU，`refresh` 略過讀取並更新。JSON 匯出含完整原文及譯文，請勿分享或提交。匯入上限 10 MiB，舊版快取須確認目前來源及 Bridge 才能認領。

## Bridge 設定

在啟動前設定。數值須為範圍內的整數，布林值用 `1`／`0` 或 `true`／`false`。無效數值、來源或配對設定會令啟動或安裝失敗。

| 變數 | 預設 | 範圍 | 用途 |
|---|---|---|---|
| `BRIDGE_PORT` | `8787` | 1–65535 | 監聽埠 |
| `BRIDGE_MAX_CONCURRENCY` | `6` | 1–32 | 翻譯與探索共用名額，探索另限 2 |
| `BRIDGE_TIMEOUT_SEC` | `120` | 15–600 | 總秒數，含讀取正文、探索、排隊及 CLI。超時回 504 |
| `BRIDGE_QUEUE_WAIT_SEC` | `15` | 1–120 | 等待執行名額的秒數，過載回 503 |
| `BRIDGE_SOCKET_TIMEOUT_SEC` | `15` | 5–120 | Socket 讀取逾時秒數 |
| `BRIDGE_MAX_HTTP_INFLIGHT` | `24` | 1–256 | POST、完整 health 及模型查詢共用，不能低於 CLI 並行上限，省略時自動提高 |
| `BRIDGE_CACHE_SIZE` | `500` | 0–10000 | 記憶體 LRU 條數，0 停用 |
| `BRIDGE_MODEL_CACHE_TTL_SEC` | `300` | 0–86400 | 模型清單更新間隔，秒 |
| `BRIDGE_DISCOVERY_TIMEOUT_SEC` | `10` | 1–60 | 單次 CLI 探測秒數 |
| `BRIDGE_MAX_BODY_BYTES` | `2097152` | 1024–8388608 | POST 正文位元組上限 |
| `BRIDGE_MAX_JOBS` | `64` | 1–256 | 工作記錄上限，含未釋放結果 |
| `BRIDGE_JOB_RESULT_TTL_SEC` | `60` | 15–300 | 終態保留秒數 |
| `BRIDGE_AGY_MAX_PROMPT_BYTES` | `131072` | 4096–1048576 | 完整 UTF-8 prompt 上限，實際值不超過正文上限 |

- `BRIDGE_HOST` 預設 `127.0.0.1`，只接受該位址、`localhost`（轉為 IPv4）或 `::1`。`BRIDGE_DEFAULT_ENGINE` 可選 `gpt`、`agy`、`grok`，預設或無效值使用 `grok`。
- `CODEX_BIN`、`AGY_BIN`、`CURSOR_AGENT_BIN` 須為可信任執行檔的絕對路徑。無效覆寫會停用該引擎。未設定時檢查 `~/.local/bin/`、AGY 應用程式目錄及固定系統目錄。拒絕專案或暫存區內的目標、非目前帳戶或 root 擁有、群組或其他人可寫入的執行檔。`CODEX_HOME` 接受絕對路徑，預設 `~/.codex`。`BRIDGE_GPT_DEFAULT_MODEL`、`BRIDGE_AGY_DEFAULT_MODEL`、`BRIDGE_GROK_DEFAULT_MODEL` 指定偏好的基礎模型，必須在清單內。
- `BRIDGE_SANDBOX_DIR` 預設為系統暫存目錄內的 `ai-translator-cli-sandbox-v2-<uid>`。自訂絕對路徑須在該暫存區內、專案及家目錄以外，使用當前帳戶擁有的 0700 私有目錄。
- `BRIDGE_PYTHON` 可指定 Python 3.10+ 執行檔絕對路徑，否則由 PATH 尋找 `python3`。`BRIDGE_LAUNCHAGENT_LABEL` 預設 `com.ai-translator.bridge`，可加一段點號分隔的小寫英數及連字號後綴（首字英數，最多 32 字元）。

## 專案結構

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

## 開發與排解

### 修改後如何生效

| 改動 | 套用方式 |
|---|---|
| `popup.html`、`popup.js` | 在 `chrome://extensions/` 按 Reload，再開 Popup |
| `background.js`、`bridge-contract.js`、`manifest.json`、locale | 按 Reload，核對權限及配對狀態 |
| `content.js`、`content.css`、`sensitive-text.js` | 按 Reload，並重新載入目標分頁 |
| `bridge/server.py` 或其他 Bridge Python 模組 | 前景服務在原視窗按 Ctrl+C，再執行 `./bridge/start.sh`。已由 LaunchAgent 管理則用 `./bridge/launchagent.sh restart` |
| `bridge/launchagent.sh`、啟動腳本、plist、直譯器或受管理環境設定 | 重新執行 `./bridge/launchagent.sh install`，再用 `./bridge/launchagent.sh status` 核對。restart 沿用已安裝設定 |

- **埠已被佔用**　先確認是否自己的前景服務或已安裝的 LaunchAgent。請保留來源不明的程序，可另用 `BRIDGE_PORT=8788 ./bridge/start.sh`，再到進階設定驗證並套用新位址。
- **未連線或 CLI 不可用**　檢查服務狀態、位址、Extension ID 及配對，按「重新連線」。查看 `availability_code`、`input_transport` 及 `capability_notes`，核對 CLI 路徑、登入與模型組合。413 可降低每批段數，503 可降低並行數，504 請檢查總期限。
- **頁面無反應**　檢查是否內建頁面、商店、已排除來源或已略過中文。可在擴充功能管理頁檢查 Service Worker，在目標頁 DevTools 檢查 Content Script，或於工具列圖示按右鍵檢查 Popup。避免分享含正文或配對資料的偵錯輸出。

### 離線檢查

在專案根目錄執行。完整套件使用 Python 3.10+、Node.js 內建 `node:test`（本輪使用 Node 22）、Bash 和 Git，無需安裝套件。完整契約核對需要本機開發工作樹的 `tests/`、`.cursorignore`、`REQUIREMENTS.md` 及 `PROGRESS.md`。只含執行檔的發佈副本可先做下方語法檢查。

```bash
python3 -B tests/run-offline.py
git diff --check
git diff --cached --check
```

測試使用合成 CLI、隔離 HTTP、模擬 Chrome 與 launchd。通過表示離線行為及文件契約符合測試，真實瀏覽器、雲端翻譯及系統服務仍需另驗。以下為分項語法檢查。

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

## 授權與致謝

[MITNC-1.0](LICENSE)（MIT + NO CLAUDE）適用於本專案的原創修改及新增內容。這是原始碼可見（source-available）的授權，排除 Anthropic 及條款列明的關聯方，其他使用者可按條款商用。由於限制特定對象，此授權不符合 OSI 的開源定義。已按 MIT 發佈的版本沿用原有條款。

本專案改編自 [chrome-translator-extension](https://github.com/rennerdo30/chrome-translator-extension)，原有程式碼維持 MIT 授權，Lucide 與 Feather 圖示維持原本的 ISC 與 MIT 授權。
