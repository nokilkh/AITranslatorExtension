// Background service worker for CLI 網頁翻譯 (AITranslatorExtension).
// Connects to the unified local 3-CLI OpenAI-compatible HTTP Bridge (127.0.0.1:8787).

const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:8787';
const DEFAULT_CLI_ENGINE = 'grok';
const DEFAULT_TARGET_LANGUAGE = 'Traditional Chinese';

const CLI_DEFAULT_CONFIGS = {
  gpt: { model: 'gpt-6.2-astra', effort: 'low', fast: false },
  agy: { model: 'gemini-4-neon', effort: 'low', fast: false },
  grok: { model: 'grok-4.7', effort: 'low', fast: true }
};

function composeEffectiveModel(engine, baseModel, effort, fast) {
  if (!effort) return baseModel;
  if (engine === 'agy') return `${baseModel}-${effort}`;
  if (engine === 'grok') return `${baseModel}-${effort}${fast ? '-fast' : ''}`;
  return baseModel;
}

// Local CLI invocations commonly take 10-25s per batch; keep generous timeouts
// above the Bridge's 120s CLI timeout so long pages never abort prematurely.
const HEALTH_TIMEOUT_MS = 15000;
const SINGLE_TIMEOUT_MS = 120000;
const BATCH_TIMEOUT_MS = 135000;

// Translation cache (chrome.storage.local). Entries are keyed by
// engine/model/effort/fast/targetLanguage/exact source text.
const CACHE_STORAGE_KEY = 'translationCache';
const MAX_CACHE_ENTRIES = 10000;

function normalizeBaseUrl(rawUrl) {
  let url = (rawUrl || DEFAULT_BRIDGE_URL).trim();
  if (!url) url = DEFAULT_BRIDGE_URL;
  return url.replace(/\/+$/, '');
}

async function setupContextMenu() {
  try {
    await chrome.contextMenus.removeAll();
  } catch {
    // ignore
  }
  try {
    chrome.contextMenus.create({
      id: 'translatePage',
      title: '使用 CLI 翻譯此網頁',
      contexts: ['page', 'selection']
    });
  } catch (e) {
    console.warn('Context menu setup warning:', e);
  }
}

chrome.runtime.onInstalled.addListener(async () => {
  const defaults = {
    bridgeUrl: DEFAULT_BRIDGE_URL,
    cliEngine: DEFAULT_CLI_ENGINE,
    cliConfigs: JSON.parse(JSON.stringify(CLI_DEFAULT_CONFIGS)),
    targetLanguage: DEFAULT_TARGET_LANGUAGE,
    skipChinese: true,
    bilingualMode: false,
    executionSettings: { parallelRequests: 5, batchSize: 40 },
    perfDefaultsVersion: 2,
    autoTranslateSites: []
  };

  const existing = await chrome.storage.sync.get(Object.keys(defaults));
  const toSet = {};

  for (const [key, defaultValue] of Object.entries(defaults)) {
    if (existing[key] === undefined) {
      toSet[key] = defaultValue;
    }
  }

  if (Object.keys(toSet).length > 0) {
    await chrome.storage.sync.set(toSet);
  }

  await setupContextMenu();
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'translatePage') return;
  if (!tab || !tab.id || !tab.url || tab.url.startsWith('chrome://') || tab.url.startsWith('edge://')) {
    console.warn('Cannot translate this page');
    return;
  }

  const settings = await chrome.storage.sync.get(['targetLanguage', 'skipChinese', 'bilingualMode']);
  const targetLanguage = settings.targetLanguage || DEFAULT_TARGET_LANGUAGE;
  const skipChinese = settings.skipChinese !== undefined ? Boolean(settings.skipChinese) : true;
  const bilingualMode = Boolean(settings.bilingualMode);

  try {
    await ensureContentScript(tab.id);
    await chrome.tabs.sendMessage(tab.id, {
      action: 'toggleTranslation',
      targetLanguage,
      skipChinese,
      bilingualMode
    });
  } catch (error) {
    console.error('Failed to trigger page translation:', error);
  }
});

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.action === 'translate') {
    translateText(request.text, request.targetLanguage)
      .then((translation) => sendResponse({ success: true, translation }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  } else if (request.action === 'translateBatch') {
    translateBatchText(request.text, request.targetLanguage)
      .then((translation) => sendResponse({ success: true, translation }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  } else if (request.action === 'checkBridgeHealth') {
    checkBridgeHealth(request.bridgeUrl, { refresh: Boolean(request.refresh) })
      .then((result) => sendResponse({ success: true, ...result }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  } else if (request.action === 'injectContentScript') {
    ensureContentScript(request.tabId)
      .then(() => sendResponse({ success: true }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  } else if (request.action === 'getCachedTranslations') {
    getCachedTranslations(request.texts, request.targetLanguage)
      .then((translations) => sendResponse({ success: true, translations }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  } else if (request.action === 'storeCachedTranslations') {
    storeCachedTranslations(request.entries, request.targetLanguage)
      .then(() => sendResponse({ success: true }))
      .catch((error) => sendResponse({ success: false, error: error.message }));
    return true;
  }
});

// --- Translation Cache -----------------------------------------------------

function buildCacheKey(engine, model, effort, fast, targetLanguage, text) {
  return JSON.stringify([
    engine || DEFAULT_CLI_ENGINE,
    model || '',
    effort == null ? 'low' : effort,
    Boolean(fast),
    targetLanguage || '',
    text
  ]);
}

async function getCachedTranslations(texts, targetLanguage) {
  const { engine, model, effort, fast } = await getProviderSettings();
  const stored = await chrome.storage.local.get(CACHE_STORAGE_KEY);
  const cache = stored[CACHE_STORAGE_KEY] || {};
  const translations = {};

  for (const text of texts || []) {
    const entry = cache[buildCacheKey(engine, model, effort, fast, targetLanguage, text)];
    if (entry && entry.translation) {
      translations[text] = entry.translation;
    }
  }

  return translations;
}

let cacheWriteQueue = Promise.resolve();

function storeCachedTranslations(entries, targetLanguage) {
  const write = cacheWriteQueue.then(async () => {
    if (!entries || entries.length === 0) return;

    const { engine, model, effort, fast } = await getProviderSettings();
    const stored = await chrome.storage.local.get(CACHE_STORAGE_KEY);
    const cache = stored[CACHE_STORAGE_KEY] || {};
    const now = Date.now();

    for (const { text, translation } of entries) {
      if (text && translation) {
        cache[buildCacheKey(engine, model, effort, fast, targetLanguage, text)] = {
          translation,
          ts: now
        };
      }
    }

    const keys = Object.keys(cache);
    if (keys.length > MAX_CACHE_ENTRIES) {
      keys.sort((a, b) => (cache[a].ts || 0) - (cache[b].ts || 0));
      for (const key of keys.slice(0, keys.length - MAX_CACHE_ENTRIES)) {
        delete cache[key];
      }
    }

    await chrome.storage.local.set({ [CACHE_STORAGE_KEY]: cache });
  });

  cacheWriteQueue = write.catch((error) => console.error('Cache write failed:', error));
  return write;
}

// --- Content Script Injection ----------------------------------------------

async function ensureContentScript(tabId) {
  try {
    await chrome.tabs.sendMessage(tabId, { action: 'ping' });
  } catch {
    await chrome.scripting.insertCSS({ target: { tabId }, files: ['content.css'] });
    await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
}

// --- Local CLI Bridge Settings & Endpoints ---------------------------------

async function getProviderSettings() {
  const settings = await chrome.storage.sync.get([
    'bridgeUrl',
    'cliEngine',
    'cliConfigs'
  ]);

  const engine = ['gpt', 'agy', 'grok'].includes(settings.cliEngine)
    ? settings.cliEngine
    : DEFAULT_CLI_ENGINE;

  const fallbackCfg = CLI_DEFAULT_CONFIGS[engine];
  const savedCfg =
    settings.cliConfigs && typeof settings.cliConfigs === 'object' && settings.cliConfigs[engine]
      ? settings.cliConfigs[engine]
      : null;

  const baseModel = (savedCfg && savedCfg.model) || fallbackCfg.model;
  const savedEffort = savedCfg && typeof savedCfg.effort === 'string' ? savedCfg.effort : null;
  const effort =
    savedEffort === '' || (savedEffort && ['low', 'medium', 'high'].includes(savedEffort))
      ? savedEffort
      : fallbackCfg.effort;
  const fast =
    engine === 'agy'
      ? false
      : savedCfg && typeof savedCfg.fast === 'boolean'
        ? savedCfg.fast
        : fallbackCfg.fast;

  const effectiveModel = composeEffectiveModel(engine, baseModel, effort, fast);
  const baseUrl = normalizeBaseUrl(settings.bridgeUrl || DEFAULT_BRIDGE_URL);
  const headers = { 'Content-Type': 'application/json' };

  return {
    baseUrl,
    headers,
    engine,
    baseModel,
    effort,
    fast,
    model: effectiveModel
  };
}

function getApiEndpoint(baseUrl, endpoint = '/v1/chat/completions') {
  const url = normalizeBaseUrl(baseUrl);
  const hasV1Path = /\/v1(\/|$)/.test(url);

  if (hasV1Path) {
    if (url.endsWith('/chat/completions')) return url;
    if (url.endsWith('/v1')) return `${url}/chat/completions`;
    if (!url.includes('/chat/completions')) return `${url}/chat/completions`;
    return url;
  }

  return `${url}${endpoint}`;
}

function getHealthEndpoint(baseUrl) {
  const url = normalizeBaseUrl(baseUrl);
  const v1Index = url.lastIndexOf('/v1');
  if (v1Index !== -1 && /\/v1(\/|$)/.test(url)) {
    return `${url.substring(0, v1Index)}/health`;
  }
  return `${url}/health`;
}

function formatApiError(status, errorText) {
  let detail = '';
  if (errorText) {
    try {
      const parsed = JSON.parse(errorText);
      detail = (parsed && parsed.error && parsed.error.message) || errorText;
    } catch {
      detail = errorText;
    }
    detail = ` - ${String(detail).substring(0, 220)}`;
  }

  switch (status) {
    case 400:
      return `請求參數錯誤 (400)${detail}`;
    case 404:
      return `找不到 Bridge 端點 (404)，請檢查橋接位址${detail}`;
    case 502:
    case 503:
      return `本機 CLI 執行失敗 (${status})${detail}`;
    case 504:
      return `本機 CLI 回應逾時 (504)${detail}`;
    default:
      return `Bridge 錯誤 (${status})${detail}`;
  }
}

async function checkBridgeHealth(overrideUrl, options = {}) {
  const baseUrl = normalizeBaseUrl(overrideUrl || (await getProviderSettings()).baseUrl);
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
  const healthUrl = getHealthEndpoint(baseUrl) + (options && options.refresh ? '?refresh=1' : '');

  try {
    const healthRes = await fetch(healthUrl, { signal: controller.signal });
    clearTimeout(timeoutId);

    if (!healthRes.ok) {
      throw new Error(`HTTP ${healthRes.status}`);
    }

    const health = await healthRes.json();
    return { health };
  } catch (error) {
    clearTimeout(timeoutId);
    if (error.name === 'AbortError') {
      throw new Error('連線逾時，請確認已啟動 bridge/start.sh');
    }
    throw new Error('無法連上本機 CLI Bridge，請先於 Terminal 執行 bridge/start.sh');
  }
}

// --- Translation API Calls -------------------------------------------------

async function translateBatchText(combinedText, targetLanguage) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), BATCH_TIMEOUT_MS);

  try {
    const { baseUrl, headers, engine, baseModel, effort, fast } = await getProviderSettings();
    const response = await fetch(getApiEndpoint(baseUrl), {
      method: 'POST',
      headers,
      signal: controller.signal,
      body: JSON.stringify({
        engine,
        model: `${engine}/${baseModel}`,
        reasoning_effort: effort,
        fast,
        messages: [
          {
            role: 'system',
            content: `Translate each <<<id>>>text<<</id>>> segment to ${targetLanguage}. Output ONLY the matching <<<id>>>translation<<</id>>> segments.`
          },
          { role: 'user', content: combinedText }
        ],
        temperature: 0.3
      })
    });

    clearTimeout(timeoutId);
    if (!response.ok) {
      const errorText = await response.text().catch(() => '');
      throw new Error(formatApiError(response.status, errorText));
    }

    const data = await response.json();
    return data.choices[0].message.content.trim();
  } catch (error) {
    clearTimeout(timeoutId);
    if (error.name === 'AbortError') {
      throw new Error('批次翻譯逾時（超過 135 秒），請稍後再試或調低每批合併段落數。');
    }
    throw new Error(`批次翻譯失敗：${error.message}`);
  }
}

async function translateText(text, targetLanguage) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), SINGLE_TIMEOUT_MS);

  try {
    const { baseUrl, headers, engine, baseModel, effort, fast } = await getProviderSettings();
    const response = await fetch(getApiEndpoint(baseUrl), {
      method: 'POST',
      headers,
      signal: controller.signal,
      body: JSON.stringify({
        engine,
        model: `${engine}/${baseModel}`,
        reasoning_effort: effort,
        fast,
        messages: [
          {
            role: 'system',
            content: `Translate to ${targetLanguage}. Output ONLY the translation.`
          },
          { role: 'user', content: text }
        ],
        temperature: 0.3
      })
    });

    clearTimeout(timeoutId);
    if (!response.ok) {
      const errorText = await response.text().catch(() => '');
      throw new Error(formatApiError(response.status, errorText));
    }

    const data = await response.json();
    return data.choices[0].message.content.trim();
  } catch (error) {
    clearTimeout(timeoutId);
    if (error.name === 'AbortError') {
      throw new Error('翻譯逾時（超過 120 秒），請確認本機 CLI Bridge 正常運作。');
    }
    throw new Error(`翻譯失敗：${error.message}`);
  }
}
