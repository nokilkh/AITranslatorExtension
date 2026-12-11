/* Popup UI logic for CLI 網頁翻譯 (AITranslatorExtension). */

const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:8787';
const DEFAULT_ENGINE = 'grok';
const DEFAULT_TARGET_LANGUAGE = 'Traditional Chinese';
const DEFAULT_EXECUTION = { parallelRequests: 5, batchSize: 40 };

const MIN_PARALLEL_REQUESTS = 1;
const MAX_PARALLEL_REQUESTS = 10;
const MIN_BATCH_SIZE = 1;
const MAX_BATCH_SIZE = 80;
const PERF_DEFAULTS_VERSION = 2;

const CACHE_EXPORT_FORMAT = 'ai-translator-cache';
const CACHE_EXPORT_VERSION = 1;

const UNSUPPORTED_URL_PREFIXES = [
  'chrome://',
  'chrome-extension://',
  'edge://',
  'about:',
  'moz-extension://',
  'view-source:',
  'https://chrome.google.com/webstore',
  'https://chromewebstore.google.com'
];

const DEFAULT_CLI_CATALOG = {
  gpt: {
    id: 'gpt',
    label: 'GPT CLI',
    subtitle: 'Codex CLI',
    available: true,
    supports_fast: true,
    efforts: ['low', 'medium', 'high'],
    default_config: { model: 'gpt-6.2-astra', effort: 'low', fast: false },
    base_models: [
      { id: 'gpt-6.2-astra', label: 'gpt-6.2-astra' },
      { id: 'gpt-6.2-sol', label: 'gpt-6.2-sol' },
      { id: 'gpt-6.1-terra', label: 'gpt-6.1-terra' },
      { id: 'gpt-6.1-sol', label: 'gpt-6.1-sol' },
      { id: 'gpt-6-astra', label: 'gpt-6-astra' },
      { id: 'gpt-6-sol', label: 'gpt-6-sol' },
      { id: 'gpt-6-luna', label: 'gpt-6-luna' },
      { id: 'gpt-5.6-luna', label: 'gpt-5.6-luna' }
    ]
  },
  agy: {
    id: 'agy',
    label: 'AGY CLI',
    subtitle: 'Antigravity CLI',
    available: true,
    supports_fast: false,
    efforts: ['low', 'medium', 'high'],
    default_config: { model: 'gemini-4-neon', effort: 'low', fast: false },
    base_models: [
      { id: 'gemini-4-neon', label: 'gemini-4-neon' },
      { id: 'gemini-4-carbon', label: 'gemini-4-carbon' },
      { id: 'gemini-4-hydrogen', label: 'gemini-4-hydrogen' },
      { id: 'claude-sonnet-5-5', label: 'claude-sonnet-5-5' },
      { id: 'claude-opus-5-5', label: 'claude-opus-5-5' }
    ]
  },
  grok: {
    id: 'grok',
    label: 'Grok CLI',
    subtitle: 'Cursor CLI',
    available: true,
    supports_fast: true,
    efforts: ['low', 'medium', 'high'],
    default_config: { model: 'grok-4.7', effort: 'low', fast: true },
    base_models: [
      { id: 'grok-4.7', label: 'grok-4.7' },
      { id: 'cursor-grok-4.6', label: 'grok-4.6' },
      { id: 'cursor-grok-4.5', label: 'grok-4.5' }
    ]
  }
};

function cloneDefaultCatalog() {
  return JSON.parse(JSON.stringify(DEFAULT_CLI_CATALOG));
}

function defaultConfigsMap() {
  return {
    gpt: { ...DEFAULT_CLI_CATALOG.gpt.default_config },
    agy: { ...DEFAULT_CLI_CATALOG.agy.default_config },
    grok: { ...DEFAULT_CLI_CATALOG.grok.default_config }
  };
}

const EFFORT_LABELS = {
  low: 'Low',
  medium: 'Medium',
  high: 'High'
};

function isStandaloneModel(modelInfo) {
  if (!modelInfo || modelInfo.has_effort_suffix !== false) return false;
  return !Array.isArray(modelInfo.efforts) || modelInfo.efforts.length === 0;
}

function modelEffortOptions(modelInfo) {
  if (isStandaloneModel(modelInfo)) return [];
  const raw = modelInfo && Array.isArray(modelInfo.efforts) && modelInfo.efforts.length > 0
    ? modelInfo.efforts
    : ['low', 'medium', 'high'];
  const options = [];
  for (const entry of raw) {
    const value = String(entry || '').trim();
    if (!value || options.some((opt) => opt.value === value)) continue;
    options.push({ value, label: EFFORT_LABELS[value] || value });
  }
  if (options.length > 0) return options;
  return ['low', 'medium', 'high'].map((value) => ({ value, label: EFFORT_LABELS[value] }));
}

function formatEffectivePreview(engine, cfg, modelInfo) {
  if (isStandaloneModel(modelInfo)) return cfg.model || '';

  const appendEffort = !modelInfo || modelInfo.has_effort_suffix !== false;
  const allowFast = (!modelInfo || modelInfo.supports_fast !== false) && Boolean(cfg.fast);
  const effort = cfg.effort || '';

  if (engine === 'gpt') {
    if (!effort) return cfg.model || '';
    return `${effort}${allowFast ? ' · fast' : ''}`;
  }
  if (engine === 'agy') {
    if (!appendEffort || !effort) return cfg.model || '';
    return `${cfg.model}-${effort}`;
  }
  const shortModel = String(cfg.model || '').replace(/^cursor-/, '');
  if (!appendEffort || !effort) return shortModel;
  return `${shortModel}-${effort}${allowFast ? '-fast' : ''}`;
}

function clampNumber(value, min, max, fallback) {
  const parsed = parseInt(value, 10);
  if (Number.isNaN(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

function isUnsupportedUrl(url) {
  if (!url) return true;
  return UNSUPPORTED_URL_PREFIXES.some((prefix) => url.startsWith(prefix));
}

function validateBridgeUrl(rawUrl) {
  const trimmed = (rawUrl || '').trim().replace(/\/+$/, '');
  if (!trimmed) {
    return { valid: false, error: '請輸入本機橋接位址（例如 http://127.0.0.1:8787）。' };
  }
  if (!trimmed.startsWith('http://') && !trimmed.startsWith('https://')) {
    return { valid: false, error: '橋接位址必須以 http:// 或 https:// 開頭。' };
  }
  try {
    const parsed = new URL(trimmed);
    if (!parsed.hostname) {
      return { valid: false, error: '橋接位址缺少有效主機名稱。' };
    }
    return { valid: true, url: trimmed, hostLabel: parsed.host };
  } catch {
    return { valid: false, error: '橋接位址格式無效。' };
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  // --- DOM Elements --------------------------------------------------------
  const connectionStatus = document.getElementById('connectionStatus');
  const statusText = document.getElementById('statusText');
  const pageNotice = document.getElementById('pageNotice');
  const pageNoticeText = document.getElementById('pageNoticeText');
  const offlineBanner = document.getElementById('offlineBanner');
  const reconnectBtn = document.getElementById('reconnectBtn');

  const engineControl = document.getElementById('engineControl');
  const segmentButtons = Array.from(engineControl.querySelectorAll('.segment-btn'));
  const modelLabel = document.getElementById('modelLabel');
  const modelBadge = document.getElementById('modelBadge');
  const refreshModelsBtn = document.getElementById('refreshModelsBtn');
  const modelControls = document.getElementById('modelControls');
  const modelSelect = document.getElementById('modelSelect');
  const effortSelect = document.getElementById('effortSelect');
  const fastToggle = document.getElementById('fastToggle');
  const cliUnavailableHint = document.getElementById('cliUnavailableHint');

  const targetLanguageSelect = document.getElementById('targetLanguage');
  const skipChineseCheckbox = document.getElementById('skipChinese');
  const bilingualModeCheckbox = document.getElementById('bilingualMode');
  const autoTranslateSiteCheckbox = document.getElementById('autoTranslateSite');

  const progressCard = document.getElementById('progressCard');
  const progressCount = document.getElementById('progressCount');
  const progressBar = document.getElementById('progressBar');
  const progressBarFill = document.getElementById('progressBarFill');
  const progressSubtext = document.getElementById('progressSubtext');

  const translateBtn = document.getElementById('translateBtn');
  const translatingActions = document.getElementById('translatingActions');
  const stopBtn = document.getElementById('stopBtn');
  const restoreDuringBtn = document.getElementById('restoreDuringBtn');
  const restoreBtn = document.getElementById('restoreBtn');

  const bridgeUrlInput = document.getElementById('bridgeUrl');
  const parallelRequestsInput = document.getElementById('parallelRequests');
  const batchSizeInput = document.getElementById('batchSize');
  const testConnectionBtn = document.getElementById('testConnection');
  const exportCacheBtn = document.getElementById('exportCache');
  const importCacheBtn = document.getElementById('importCache');
  const importCacheFileInput = document.getElementById('importCacheFile');

  const statusToast = document.getElementById('status');
  const footerEndpoint = document.getElementById('footerEndpoint');

  // --- State ---------------------------------------------------------------
  let cliCatalog = cloneDefaultCatalog();
  let activeEngine = DEFAULT_ENGINE;
  let cliConfigs = defaultConfigsMap();
  let bridgeState = 'checking'; // 'checking' | 'connected' | 'offline'
  let activeTabId = null;
  let currentHostname = null;
  let pageSupported = true;
  let pageState = {
    isTranslating: false,
    hasTranslations: false,
    completedBatches: 0,
    totalBatches: 0,
    restoredCount: 0,
    translatedCount: 0
  };
  let statusToastTimer = null;

  // --- Load Saved Settings -------------------------------------------------
  const stored = await chrome.storage.sync.get([
    'bridgeUrl',
    'cliEngine',
    'cliConfigs',
    'targetLanguage',
    'skipChinese',
    'bilingualMode',
    'executionSettings',
    'perfDefaultsVersion',
    'autoTranslateSites'
  ]);

  activeEngine = ['gpt', 'agy', 'grok'].includes(stored.cliEngine)
    ? stored.cliEngine
    : DEFAULT_ENGINE;

  for (const eng of ['gpt', 'agy', 'grok']) {
    const def = DEFAULT_CLI_CATALOG[eng].default_config;
    const saved = stored.cliConfigs && stored.cliConfigs[eng];
    if (saved && typeof saved === 'object') {
      cliConfigs[eng] = {
        model: saved.model || def.model,
        effort: typeof saved.effort === 'string' ? saved.effort : def.effort,
        fast: eng === 'agy' ? false : typeof saved.fast === 'boolean' ? saved.fast : def.fast
      };
    }
  }

  bridgeUrlInput.value = stored.bridgeUrl || DEFAULT_BRIDGE_URL;
  updateFooterEndpoint();

  const rawExec = stored.executionSettings || {};
  let execParallel = rawExec.parallelRequests;
  let execBatch = rawExec.batchSize;
  // One-time upgrade from v1 defaults (3, 25) -> v2 faster defaults (5, 40)
  if ((stored.perfDefaultsVersion || 1) < PERF_DEFAULTS_VERSION) {
    if (execParallel === 3 || execParallel === undefined) execParallel = DEFAULT_EXECUTION.parallelRequests;
    if (execBatch === 25 || execBatch === undefined) execBatch = DEFAULT_EXECUTION.batchSize;
    await chrome.storage.sync.set({
      executionSettings: { parallelRequests: execParallel, batchSize: execBatch },
      perfDefaultsVersion: PERF_DEFAULTS_VERSION
    });
  }
  parallelRequestsInput.value = clampNumber(
    execParallel,
    MIN_PARALLEL_REQUESTS,
    MAX_PARALLEL_REQUESTS,
    DEFAULT_EXECUTION.parallelRequests
  );
  batchSizeInput.value = clampNumber(
    execBatch,
    MIN_BATCH_SIZE,
    MAX_BATCH_SIZE,
    DEFAULT_EXECUTION.batchSize
  );

  const savedLang = stored.targetLanguage || DEFAULT_TARGET_LANGUAGE;
  const hasOption = Array.from(targetLanguageSelect.options).some((opt) => opt.value === savedLang);
  targetLanguageSelect.value = hasOption ? savedLang : DEFAULT_TARGET_LANGUAGE;
  skipChineseCheckbox.checked = stored.skipChinese !== undefined ? Boolean(stored.skipChinese) : true;
  bilingualModeCheckbox.checked = Boolean(stored.bilingualMode);

  renderSegmentedControl();
  renderModelControls();

  // --- Active Tab Check ----------------------------------------------------
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.id) {
    activeTabId = tab.id;
  }

  try {
    if (tab && tab.url && (tab.url.startsWith('http://') || tab.url.startsWith('https://'))) {
      currentHostname = new URL(tab.url).hostname;
    }
  } catch {
    currentHostname = null;
  }

  if (currentHostname) {
    autoTranslateSiteCheckbox.checked = (stored.autoTranslateSites || []).includes(currentHostname);
  } else {
    autoTranslateSiteCheckbox.disabled = true;
  }

  if (!tab || !tab.id || isUnsupportedUrl(tab.url)) {
    pageSupported = false;
    pageNoticeText.textContent = '此瀏覽器內部頁面無法翻譯，請切換到一般網站再試。';
    pageNotice.classList.remove('hidden');
  } else {
    try {
      const response = await sendMessageToTab(tab.id, { action: 'getTranslationStatus' });
      if (response) {
        applyPageState(response);
      }
    } catch {
      // Content script might not be injected yet.
    }
  }

  renderActionState();
  renderHeaderStatus();

  chrome.runtime.onMessage.addListener((message, sender) => {
    if (!message || message.action !== 'translationProgress') return;
    if (sender && sender.tab && activeTabId && sender.tab.id !== activeTabId) return;
    applyPageState(message);
  });

  // --- UI Rendering Helpers ------------------------------------------------
  function updateFooterEndpoint() {
    const check = validateBridgeUrl(bridgeUrlInput.value);
    const label = check.valid ? check.hostLabel : '127.0.0.1:8787';
    footerEndpoint.textContent = `${label} · 本機唯讀代理`;
  }

  function renderSegmentedControl() {
    segmentButtons.forEach((btn) => {
      const eng = btn.dataset.engine;
      const selected = eng === activeEngine;
      btn.setAttribute('aria-checked', String(selected));
      btn.tabIndex = selected ? 0 : -1;
      const info = cliCatalog[eng];
      const missing = bridgeState === 'connected' && info && info.available === false;
      btn.classList.toggle('cli-missing', Boolean(missing));
      btn.title = missing ? `${info.label} 未在本機找到` : `${info.label}（${info.subtitle}）`;
    });
  }

  function currentModelInfo() {
    const info = cliCatalog[activeEngine] || DEFAULT_CLI_CATALOG[activeEngine];
    const models = Array.isArray(info.base_models) && info.base_models.length > 0
      ? info.base_models
      : DEFAULT_CLI_CATALOG[activeEngine].base_models;
    return models.find((m) => m.id === cliConfigs[activeEngine].model) || null;
  }

  function updateModelBadge() {
    const text = formatEffectivePreview(activeEngine, cliConfigs[activeEngine], currentModelInfo());
    modelBadge.textContent = text;
    modelBadge.title = text;
  }

  function renderModelControls() {
    const info = cliCatalog[activeEngine] || DEFAULT_CLI_CATALOG[activeEngine];
    const cfg = cliConfigs[activeEngine];
    const supportsFast = Boolean(info.supports_fast);

    modelLabel.textContent = `模型（${info.subtitle}）`;

    // Toggle 3-slot (GPT/Grok) vs 2-slot (AGY)
    modelControls.classList.toggle('cols-3', supportsFast);
    modelControls.classList.toggle('cols-2', !supportsFast);
    fastToggle.classList.toggle('hidden', !supportsFast);

    // Slot 1: Base Model dropdown
    const baseModels = Array.isArray(info.base_models) && info.base_models.length > 0
      ? info.base_models
      : DEFAULT_CLI_CATALOG[activeEngine].base_models;

    modelSelect.innerHTML = '';
    baseModels.forEach((m) => {
      const option = document.createElement('option');
      option.value = m.id;
      option.textContent = m.label || m.id;
      modelSelect.appendChild(option);
    });

    const matchExists = baseModels.some((m) => m.id === cfg.model);
    if (!matchExists) {
      cfg.model = (info.default_config && info.default_config.model) || baseModels[0].id;
    }
    modelSelect.value = cfg.model;

    const modelInfo = baseModels.find((m) => m.id === cfg.model) || null;
    const effortOptions = modelEffortOptions(modelInfo);

    // Slot 2: Effort dropdown follows the selected base model
    effortSelect.innerHTML = '';
    if (effortOptions.length === 0) {
      const option = document.createElement('option');
      option.value = '';
      option.textContent = '—';
      effortSelect.appendChild(option);
      effortSelect.value = '';
      effortSelect.disabled = true;
      cfg.effort = '';
    } else {
      effortOptions.forEach((choice) => {
        const option = document.createElement('option');
        option.value = choice.value;
        option.textContent = choice.label;
        effortSelect.appendChild(option);
      });
      const allowed = effortOptions.map((choice) => choice.value);
      if (!allowed.includes(cfg.effort)) cfg.effort = allowed[0];
      effortSelect.disabled = false;
      effortSelect.value = cfg.effort;
    }

    // Slot 3: Fast toggle. Engines without Fast hide it; a model can still opt out.
    const fastBlocked = supportsFast && modelInfo && modelInfo.supports_fast === false;
    if (fastBlocked) {
      fastToggle.disabled = true;
      fastToggle.setAttribute('aria-checked', 'false');
      fastToggle.title = '此模型不支援 Fast 模式';
    } else {
      fastToggle.disabled = false;
      const fastOn = supportsFast ? Boolean(cfg.fast) : false;
      if (!supportsFast) cfg.fast = false;
      fastToggle.setAttribute('aria-checked', String(fastOn));
      fastToggle.title = fastOn ? 'Fast 快速模式：已開啟（點擊關閉）' : 'Fast 快速模式：已關閉（點擊開啟）';
    }

    updateModelBadge();

    if (bridgeState === 'connected' && info.available === false) {
      cliUnavailableHint.textContent = `本機尚未偵測到 ${info.label}（${info.subtitle}）執行檔，請切換其他 CLI 或先安裝。`;
      cliUnavailableHint.classList.remove('hidden');
    } else {
      cliUnavailableHint.classList.add('hidden');
    }
  }

  function renderHeaderStatus() {
    connectionStatus.className = 'status-pill';

    if (pageState.isTranslating) {
      const pct = pageState.totalBatches > 0
        ? Math.min(100, Math.round((pageState.completedBatches / pageState.totalBatches) * 100))
        : 0;
      connectionStatus.classList.add('translating');
      statusText.textContent = `翻譯中 ${pct}%`;
      connectionStatus.title = `正在翻譯：已完成 ${pageState.completedBatches} / ${pageState.totalBatches} 批`;
      return;
    }

    if (bridgeState === 'connected') {
      connectionStatus.classList.add('connected');
      statusText.textContent = '已連線';
      connectionStatus.title = '已連上本機 CLI 橋接服務';
    } else if (bridgeState === 'offline') {
      connectionStatus.classList.add('error');
      statusText.textContent = '未連線';
      connectionStatus.title = '未能連上本機 CLI 橋接服務';
    } else {
      connectionStatus.classList.add('checking');
      statusText.textContent = '連線中…';
      connectionStatus.title = '正在檢查本機 CLI 橋接服務…';
    }
  }

  function applyPageState(next) {
    pageState = {
      isTranslating: Boolean(next.isTranslating),
      hasTranslations: Boolean(next.hasTranslations),
      completedBatches: Number(next.completedBatches || 0),
      totalBatches: Number(next.totalBatches || 0),
      restoredCount: Number(next.restoredCount || 0),
      translatedCount: Number(next.translatedCount || 0)
    };
    renderActionState();
    renderHeaderStatus();
  }

  function renderActionState() {
    const info = cliCatalog[activeEngine] || DEFAULT_CLI_CATALOG[activeEngine];
    const cliAvailable = bridgeState !== 'connected' || info.available !== false;

    offlineBanner.classList.toggle('hidden', bridgeState !== 'offline');

    if (pageState.isTranslating) {
      const total = pageState.totalBatches;
      const done = pageState.completedBatches;
      const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;

      progressCard.classList.remove('hidden');
      progressCount.textContent = total > 0 ? `${done} / ${total} 批` : '準備中…';
      progressBarFill.style.width = `${pct}%`;
      progressBar.setAttribute('aria-valuenow', String(pct));
      progressSubtext.textContent = pageState.restoredCount > 0
        ? `已從快取載入 ${pageState.restoredCount} 段，其餘段落即時替換顯示`
        : '已完成段落會即時替換顯示';

      translateBtn.classList.add('hidden');
      restoreBtn.classList.add('hidden');
      translatingActions.classList.remove('hidden');
      return;
    }

    progressCard.classList.add('hidden');
    translatingActions.classList.add('hidden');

    if (pageState.hasTranslations) {
      translateBtn.classList.add('hidden');
      restoreBtn.classList.remove('hidden');
      restoreBtn.disabled = !pageSupported;
      return;
    }

    restoreBtn.classList.add('hidden');
    translateBtn.classList.remove('hidden');

    if (!pageSupported) {
      translateBtn.disabled = true;
      translateBtn.textContent = '此頁面無法翻譯';
    } else if (bridgeState === 'offline') {
      translateBtn.disabled = true;
      translateBtn.textContent = '翻譯此網頁（請先連線）';
    } else if (bridgeState === 'checking') {
      translateBtn.disabled = true;
      translateBtn.textContent = '連線檢查中…';
    } else if (!cliAvailable) {
      translateBtn.disabled = true;
      translateBtn.textContent = `${info.label} 未安裝`;
    } else {
      translateBtn.disabled = false;
      translateBtn.textContent = '翻譯此網頁';
    }
  }

  function showToast(message, variant = '') {
    if (statusToastTimer) {
      clearTimeout(statusToastTimer);
      statusToastTimer = null;
    }
    statusToast.className = 'status-toast';
    if (variant) statusToast.classList.add(variant);
    statusToast.textContent = message || '';
    if (message) {
      statusToastTimer = setTimeout(() => {
        statusToast.textContent = '';
        statusToast.className = 'status-toast';
      }, 3800);
    }
  }

  // --- Persistence ---------------------------------------------------------
  async function saveSettings() {
    const urlCheck = validateBridgeUrl(bridgeUrlInput.value);
    if (!urlCheck.valid) {
      bridgeUrlInput.setAttribute('aria-invalid', 'true');
      showToast(urlCheck.error, 'error');
      return false;
    }
    bridgeUrlInput.removeAttribute('aria-invalid');
    bridgeUrlInput.value = urlCheck.url;
    updateFooterEndpoint();

    const parallelRequests = clampNumber(
      parallelRequestsInput.value,
      MIN_PARALLEL_REQUESTS,
      MAX_PARALLEL_REQUESTS,
      DEFAULT_EXECUTION.parallelRequests
    );
    const batchSize = clampNumber(
      batchSizeInput.value,
      MIN_BATCH_SIZE,
      MAX_BATCH_SIZE,
      DEFAULT_EXECUTION.batchSize
    );
    parallelRequestsInput.value = parallelRequests;
    batchSizeInput.value = batchSize;

    const info = cliCatalog[activeEngine] || DEFAULT_CLI_CATALOG[activeEngine];
    const modelId = modelSelect.value || cliConfigs[activeEngine].model;
    const modelInfo = currentModelInfo();
    const standalone = isStandaloneModel(modelInfo);
    const fastBlocked = Boolean(info.supports_fast) && modelInfo && modelInfo.supports_fast === false;
    const currentCfg = {
      model: modelId,
      effort: standalone ? '' : (effortSelect.value || 'low'),
      fast: info.supports_fast && !fastBlocked ? Boolean(cliConfigs[activeEngine].fast) : false
    };
    cliConfigs[activeEngine] = currentCfg;

    await chrome.storage.sync.set({
      bridgeUrl: urlCheck.url,
      cliEngine: activeEngine,
      cliConfigs: JSON.parse(JSON.stringify(cliConfigs)),
      targetLanguage: targetLanguageSelect.value,
      skipChinese: skipChineseCheckbox.checked,
      bilingualMode: bilingualModeCheckbox.checked,
      executionSettings: {
        parallelRequests,
        batchSize
      },
      perfDefaultsVersion: PERF_DEFAULTS_VERSION
    });
    return true;
  }

  // --- Bridge Health & Models Check ----------------------------------------
  function formatRefreshSummary() {
    const labels = { gpt: 'GPT', agy: 'AGY', grok: 'Grok' };
    const parts = ['gpt', 'agy', 'grok'].map((engine) => {
      const models = cliCatalog[engine] && cliCatalog[engine].base_models;
      const count = Array.isArray(models) ? models.length : 0;
      return `${labels[engine]} (${count})`;
    });
    return `已更新模型清單：${parts.join(' / ')}`;
  }

  async function checkConnection(showFeedback = false, options = {}) {
    const refresh = Boolean(options && options.refresh);
    const urlCheck = validateBridgeUrl(bridgeUrlInput.value);
    if (!urlCheck.valid) {
      bridgeState = 'offline';
      renderHeaderStatus();
      renderActionState();
      if (showFeedback) showToast(urlCheck.error, 'error');
      return false;
    }

    bridgeState = 'checking';
    reconnectBtn.disabled = true;
    testConnectionBtn.disabled = true;
    refreshModelsBtn.disabled = true;
    refreshModelsBtn.classList.add('is-spinning');
    renderHeaderStatus();
    renderActionState();

    try {
      const response = await chrome.runtime.sendMessage({
        action: 'checkBridgeHealth',
        bridgeUrl: urlCheck.url,
        refresh
      });

      if (!response || !response.success) {
        throw new Error((response && response.error) || '無法連線至本機橋接服務');
      }

      const nextCatalog = cloneDefaultCatalog();
      const liveClis = (response.health && response.health.clis) || {};

      for (const eng of ['gpt', 'agy', 'grok']) {
        const live = liveClis[eng];
        if (live) {
          nextCatalog[eng].available = Boolean(live.available);
          if (typeof live.supports_fast === 'boolean') {
            nextCatalog[eng].supports_fast = live.supports_fast;
          }
          if (Array.isArray(live.efforts)) {
            nextCatalog[eng].efforts = live.efforts;
          }
          if (Array.isArray(live.base_models) && live.base_models.length > 0) {
            nextCatalog[eng].base_models = live.base_models;
          }
          if (live.default_config && typeof live.default_config === 'object') {
            nextCatalog[eng].default_config = live.default_config;
          }
          if (typeof live.model_source === 'string') {
            nextCatalog[eng].model_source = live.model_source;
          }
          if ('models_updated_at' in live) {
            nextCatalog[eng].models_updated_at = live.models_updated_at;
          }
        }
      }

      cliCatalog = nextCatalog;
      bridgeState = 'connected';
      renderSegmentedControl();
      renderModelControls();
      renderHeaderStatus();
      renderActionState();

      if (showFeedback) {
        if (refresh) {
          showToast(formatRefreshSummary(), 'success');
        } else {
          const availableNames = ['gpt', 'agy', 'grok']
            .filter((k) => cliCatalog[k].available)
            .map((k) => cliCatalog[k].label);
          showToast(`已連線，可用引擎：${availableNames.join(' / ') || '無'}`, 'success');
        }
      }
      return true;
    } catch (error) {
      bridgeState = 'offline';
      renderSegmentedControl();
      renderModelControls();
      renderHeaderStatus();
      renderActionState();
      if (showFeedback) {
        showToast(`連線失敗：${(error && error.message) || '請確認已啟動 bridge/start.sh'}`, 'error');
      }
      return false;
    } finally {
      reconnectBtn.disabled = false;
      testConnectionBtn.disabled = false;
      refreshModelsBtn.disabled = false;
      refreshModelsBtn.classList.remove('is-spinning');
    }
  }

  // --- Event Listeners -----------------------------------------------------
  async function selectEngine(engineId) {
    if (!['gpt', 'agy', 'grok'].includes(engineId) || engineId === activeEngine) return;
    activeEngine = engineId;
    renderSegmentedControl();
    renderModelControls();
    renderActionState();
    await saveSettings();
  }

  segmentButtons.forEach((btn, idx) => {
    btn.addEventListener('click', () => selectEngine(btn.dataset.engine));
    btn.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
        event.preventDefault();
        const nextBtn = segmentButtons[(idx + 1) % segmentButtons.length];
        nextBtn.focus();
        selectEngine(nextBtn.dataset.engine);
      } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
        event.preventDefault();
        const prevBtn = segmentButtons[(idx - 1 + segmentButtons.length) % segmentButtons.length];
        prevBtn.focus();
        selectEngine(prevBtn.dataset.engine);
      }
    });
  });

  modelSelect.addEventListener('change', async () => {
    cliConfigs[activeEngine].model = modelSelect.value;
    renderModelControls();
    await saveSettings();
  });

  effortSelect.addEventListener('change', async () => {
    cliConfigs[activeEngine].effort = effortSelect.value;
    updateModelBadge();
    await saveSettings();
  });

  fastToggle.addEventListener('click', async () => {
    const info = cliCatalog[activeEngine] || DEFAULT_CLI_CATALOG[activeEngine];
    const modelInfo = currentModelInfo();
    if (!info.supports_fast || fastToggle.disabled || (modelInfo && modelInfo.supports_fast === false)) return;
    const nextFast = !cliConfigs[activeEngine].fast;
    cliConfigs[activeEngine].fast = nextFast;
    fastToggle.setAttribute('aria-checked', String(nextFast));
    fastToggle.title = nextFast
      ? 'Fast 快速模式：已開啟（點擊關閉）'
      : 'Fast 快速模式：已關閉（點擊開啟）';
    updateModelBadge();
    await saveSettings();
  });

  targetLanguageSelect.addEventListener('change', saveSettings);
  skipChineseCheckbox.addEventListener('change', saveSettings);

  bilingualModeCheckbox.addEventListener('change', async () => {
    await saveSettings();
    if (activeTabId && pageSupported) {
      sendMessageToTab(activeTabId, {
        action: 'setBilingualMode',
        bilingualMode: bilingualModeCheckbox.checked
      }).catch(() => {});
    }
  });

  bridgeUrlInput.addEventListener('change', async () => {
    if (await saveSettings()) {
      await checkConnection(false);
    }
  });

  parallelRequestsInput.addEventListener('change', saveSettings);
  batchSizeInput.addEventListener('change', saveSettings);

  autoTranslateSiteCheckbox.addEventListener('change', async () => {
    if (!currentHostname) return;
    const { autoTranslateSites } = await chrome.storage.sync.get(['autoTranslateSites']);
    const sites = new Set(autoTranslateSites || []);
    if (autoTranslateSiteCheckbox.checked) {
      sites.add(currentHostname);
    } else {
      sites.delete(currentHostname);
    }
    await chrome.storage.sync.set({ autoTranslateSites: [...sites] });
    showToast(
      autoTranslateSiteCheckbox.checked
        ? `已開啟 ${currentHostname} 自動翻譯`
        : `已關閉 ${currentHostname} 自動翻譯`,
      'success'
    );
  });

  refreshModelsBtn.addEventListener('click', () => checkConnection(true, { refresh: true }));
  reconnectBtn.addEventListener('click', () => checkConnection(true, { refresh: true }));
  testConnectionBtn.addEventListener('click', async () => {
    if (await saveSettings()) {
      await checkConnection(true, { refresh: true });
    }
  });

  // --- Translate / Stop / Restore Actions ----------------------------------
  async function ensureContentScriptAndSend(tabId, payload) {
    try {
      return await sendMessageToTab(tabId, payload);
    } catch {
      const injected = await chrome.runtime.sendMessage({
        action: 'injectContentScript',
        tabId
      });
      if (!injected || !injected.success) {
        throw new Error((injected && injected.error) || '請重新整理網頁後再試。');
      }
      return sendMessageToTab(tabId, payload);
    }
  }

  translateBtn.addEventListener('click', async () => {
    if (!pageSupported || !activeTabId) return;
    if (!(await saveSettings())) return;

    try {
      const response = await ensureContentScriptAndSend(activeTabId, {
        action: 'startTranslation',
        targetLanguage: targetLanguageSelect.value,
        skipChinese: skipChineseCheckbox.checked,
        bilingualMode: bilingualModeCheckbox.checked
      });
      applyPageState({
        isTranslating: response ? response.isTranslating : true,
        hasTranslations: response ? response.hasTranslations : false,
        completedBatches: response ? response.completedBatches : 0,
        totalBatches: response ? response.totalBatches : 0,
        restoredCount: response ? response.restoredCount : 0,
        translatedCount: response ? response.translatedCount : 0
      });
    } catch (error) {
      showToast((error && error.message) || '無法連線到此頁面，請重新整理網頁後再試。', 'error');
    }
  });

  stopBtn.addEventListener('click', async () => {
    if (!activeTabId) return;
    try {
      const response = await sendMessageToTab(activeTabId, { action: 'stopTranslation' });
      applyPageState(response || { isTranslating: false, hasTranslations: true });
      showToast('已停止剩餘翻譯，已翻內容保留於頁面。');
    } catch (error) {
      showToast((error && error.message) || '停止翻譯失敗。', 'error');
    }
  });

  async function handleRestore() {
    if (!activeTabId) return;
    try {
      const response = await sendMessageToTab(activeTabId, { action: 'restoreTranslation' });
      applyPageState(response || { isTranslating: false, hasTranslations: false });
      showToast('已還原網頁原文。', 'success');
    } catch (error) {
      showToast((error && error.message) || '還原原文失敗，請重新整理網頁。', 'error');
    }
  }

  restoreBtn.addEventListener('click', handleRestore);
  restoreDuringBtn.addEventListener('click', handleRestore);

  // --- Cache Export / Import -----------------------------------------------
  function mergeCache(existing, imported) {
    const merged = { ...existing };
    for (const [key, entry] of Object.entries(imported || {})) {
      if (!entry || typeof entry !== 'object') continue;
      if (!merged[key] || (entry.ts || 0) > (merged[key].ts || 0)) {
        merged[key] = entry;
      }
    }
    return merged;
  }

  exportCacheBtn.addEventListener('click', async () => {
    const localStored = await chrome.storage.local.get(['translationCache']);
    const translationCache = localStored.translationCache || {};
    const entryCount = Object.keys(translationCache).length;

    const payload = {
      format: CACHE_EXPORT_FORMAT,
      version: CACHE_EXPORT_VERSION,
      exportedAt: new Date().toISOString(),
      translationCache
    };

    const url = URL.createObjectURL(new Blob([JSON.stringify(payload)], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `ai-translator-cache-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    URL.revokeObjectURL(url);

    showToast(`已匯出快取（共 ${entryCount} 條）`, 'success');
  });

  importCacheBtn.addEventListener('click', () => importCacheFileInput.click());

  importCacheFileInput.addEventListener('change', async () => {
    const file = importCacheFileInput.files[0];
    importCacheFileInput.value = '';
    if (!file) return;

    try {
      const payload = JSON.parse(await file.text());
      if (payload.format !== CACHE_EXPORT_FORMAT || typeof payload.translationCache !== 'object') {
        throw new Error('檔案格式不符');
      }

      const localStored = await chrome.storage.local.get(['translationCache']);
      const mergedTranslations = mergeCache(localStored.translationCache || {}, payload.translationCache);
      await chrome.storage.local.set({ translationCache: mergedTranslations });

      const entryCount = Object.keys(mergedTranslations).length;
      showToast(`已匯入快取（共 ${entryCount} 條）`, 'success');
    } catch (error) {
      showToast(`匯入失敗：${(error && error.message) || '未知錯誤'}`, 'error');
    }
  });

  function sendMessageToTab(tabId, message) {
    return new Promise((resolve, reject) => {
      chrome.tabs.sendMessage(tabId, message, (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
        } else {
          resolve(response);
        }
      });
    });
  }

  await checkConnection(false, { refresh: false });
});
