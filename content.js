// Content script for CLI 網頁翻譯 (AITranslatorExtension).
// Preserves in-place DOM replacement, hover original tooltip, one-click restore,
// site auto-translate, dynamic SPA observation, and translation caching.

const DEFAULT_TARGET_LANGUAGE = 'Traditional Chinese';
const FALLBACK_EXECUTION_DEFAULTS = { parallelRequests: 5, batchSize: 40 };
const MIN_BATCH_SIZE = 1;
const MAX_BATCH_SIZE = 80;
const MIN_PARALLEL_REQUESTS = 1;
const MAX_PARALLEL_REQUESTS = 10;
const FIRST_BATCH_MAX_CHARS = 1800;
const FIRST_BATCH_MAX_ITEMS = 18;
const BATCH_MAX_CHARS = 3500;
const BATCH_DELAY_MS = 20;
const SKIP_TAG_NAMES = new Set([
  'SCRIPT',
  'STYLE',
  'NOSCRIPT',
  'TEXTAREA',
  'CODE',
  'PRE',
  'KBD',
  'SAMP',
  'SVG',
  'MATH',
  'IFRAME',
  'OPTION',
  'TEMPLATE'
]);
const COMPLETION_NOTICE_DURATION_MS = 3000;
const DYNAMIC_SCAN_DEBOUNCE_MS = 800;
const OWN_UI_SELECTOR = '.lm-translated, .lm-progress-container, .lm-hover-tooltip, .lm-toast';

let isTranslating = false;
let shouldStopTranslation = false;
let stopActionMode = 'stop'; // 'stop' (keep translated) | 'restore' (revert all)
let originalTexts = new Map();
let translatedTexts = new Map();
let cacheStats = { restored: 0, translated: 0 };
let progressState = { completedBatches: 0, totalBatches: 0 };
let nextEntryIndex = 0;

let mutationObserver = null;
let pendingDynamicNodes = new Set();
let dynamicScanTimer = null;
let activeTargetLanguage = null;
let activeBilingualMode = false;
let activeSkipChinese = true;

function getStatusSnapshot() {
  return {
    isTranslating,
    hasTranslations: translatedTexts.size > 0,
    completedBatches: progressState.completedBatches,
    totalBatches: progressState.totalBatches,
    restoredCount: cacheStats.restored,
    translatedCount: cacheStats.translated
  };
}

function notifyPopupProgress() {
  try {
    chrome.runtime.sendMessage(
      { action: 'translationProgress', ...getStatusSnapshot() },
      () => {
        // Ignore when popup is closed
        void chrome.runtime.lastError;
      }
    );
  } catch {
    // ignore
  }
}

async function maybeAutoTranslate() {
  try {
    const settings = await chrome.storage.sync.get([
      'autoTranslateSites',
      'targetLanguage',
      'skipChinese',
      'bilingualMode'
    ]);
    const sites = settings.autoTranslateSites || [];
    if (!sites.includes(location.hostname) || isTranslating) {
      return;
    }
    shouldStopTranslation = false;
    stopActionMode = 'stop';
    activeBilingualMode = Boolean(settings.bilingualMode);
    activeSkipChinese = settings.skipChinese !== undefined ? Boolean(settings.skipChinese) : true;
    translatePage(settings.targetLanguage || DEFAULT_TARGET_LANGUAGE, true, activeBilingualMode, activeSkipChinese);
  } catch (error) {
    console.warn('Auto-translate check failed:', error);
  }
}

maybeAutoTranslate();

const TOAST_DISMISS_DELAY_MS = 4000;
const TOOLTIP_OFFSET_PX = 6;
const TOOLTIP_VIEWPORT_MARGIN_PX = 8;

const IN_PAGE_TEXT = {
  noTranslatableText: '此網頁沒有可翻譯嘅文字內容。',
  translating: '正在翻譯網頁…',
  done: '翻譯完成',
  complete: '翻譯已完成！',
  stopTranslation: '停止翻譯',
  translatingNewContent: '正在翻譯新載入內容…',
  batchProgress: (completed, total) => `${completed} / ${total} 批`,
  batchProgressWithCache: (completed, total, restored) =>
    `${completed} / ${total} 批 · 快取命中 ${restored} 段`,
  completeWithCache: (restored, translated) =>
    `完成 — 快取 ${restored} 段，新翻譯 ${translated} 段`,
  restoredFromCache: (restored) => `已從快取即時載入 ${restored} 段`
};

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.action === 'startTranslation') {
    if (!isTranslating) {
      if (translatedTexts.size > 0) {
        restoreOriginalText();
      }
      shouldStopTranslation = false;
      stopActionMode = 'stop';
      const bilingual =
        typeof request.bilingualMode === 'boolean' ? request.bilingualMode : undefined;
      const skipZh =
        typeof request.skipChinese === 'boolean' ? request.skipChinese : undefined;
      translatePage(request.targetLanguage || DEFAULT_TARGET_LANGUAGE, false, bilingual, skipZh);
    }
    sendResponse({ success: true, ...getStatusSnapshot() });
  } else if (request.action === 'toggleTranslation') {
    const bilingual =
      typeof request.bilingualMode === 'boolean' ? request.bilingualMode : undefined;
    const skipZh =
      typeof request.skipChinese === 'boolean' ? request.skipChinese : undefined;
    toggleTranslation(request.targetLanguage || DEFAULT_TARGET_LANGUAGE, bilingual, skipZh);
    sendResponse({ success: true, ...getStatusSnapshot() });
  } else if (request.action === 'setBilingualMode') {
    activeBilingualMode = Boolean(request.bilingualMode);
    refreshAllTranslatedNodesDisplay();
    sendResponse({ success: true, bilingualMode: activeBilingualMode });
  } else if (request.action === 'stopTranslation') {
    stopActionMode = 'stop';
    shouldStopTranslation = true;
    stopDynamicObserver();
    isTranslating = false;
    removeProgressUI();
    notifyPopupProgress();
    sendResponse({ success: true, ...getStatusSnapshot() });
  } else if (request.action === 'restoreTranslation') {
    stopActionMode = 'restore';
    shouldStopTranslation = true;
    restoreOriginalText();
    notifyPopupProgress();
    sendResponse({ success: true, ...getStatusSnapshot() });
  } else if (request.action === 'getTranslationStatus') {
    sendResponse(getStatusSnapshot());
  } else if (request.action === 'ping') {
    sendResponse({ pong: true });
  }
  return true;
});

function toggleTranslation(targetLanguage, bilingualMode, skipChinese) {
  if (isTranslating || translatedTexts.size > 0) {
    stopActionMode = 'restore';
    shouldStopTranslation = true;
    stopDynamicObserver();
    restoreOriginalText();
    notifyPopupProgress();
  } else {
    shouldStopTranslation = false;
    stopActionMode = 'stop';
    translatePage(targetLanguage, false, bilingualMode, skipChinese);
  }
}

// --- Dynamic content observation -------------------------------------------

function startDynamicObserver() {
  if (mutationObserver) return;

  mutationObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      if (mutation.type === 'characterData') {
        const parent = mutation.target.parentElement;
        if (parent && parent.closest(OWN_UI_SELECTOR)) continue;
        pendingDynamicNodes.add(mutation.target);
        continue;
      }
      for (const node of mutation.addedNodes) {
        const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
        if (element && element.closest(OWN_UI_SELECTOR)) continue;
        pendingDynamicNodes.add(node);
      }
    }
    if (pendingDynamicNodes.size > 0) {
      scheduleDynamicScan();
    }
  });

  mutationObserver.observe(document.body, { childList: true, subtree: true, characterData: true });
}

function stopDynamicObserver() {
  if (mutationObserver) {
    mutationObserver.disconnect();
    mutationObserver = null;
  }
  pendingDynamicNodes.clear();
  if (dynamicScanTimer) {
    clearTimeout(dynamicScanTimer);
    dynamicScanTimer = null;
  }
}

function scheduleDynamicScan() {
  if (dynamicScanTimer) return;
  dynamicScanTimer = setTimeout(() => {
    dynamicScanTimer = null;
    processDynamicNodes();
  }, DYNAMIC_SCAN_DEBOUNCE_MS);
}

async function processDynamicNodes() {
  if (shouldStopTranslation || !mutationObserver) {
    pendingDynamicNodes.clear();
    return;
  }
  if (isTranslating) {
    scheduleDynamicScan();
    return;
  }

  const nodes = [...pendingDynamicNodes];
  pendingDynamicNodes.clear();

  const seenTextNodes = new Set();
  const textNodes = [];
  for (const node of nodes) {
    if (!node.isConnected) continue;
    const candidates = node.nodeType === Node.TEXT_NODE ? [node] : getTextNodes(node);
    for (const textNode of candidates) {
      if (seenTextNodes.has(textNode)) continue;
      seenTextNodes.add(textNode);
      const parent = textNode.parentElement;
      if (!parent || parent.closest(OWN_UI_SELECTOR)) continue;
      textNodes.push(textNode);
    }
  }

  const textEntries = collectTextEntries(textNodes, activeTargetLanguage);
  if (textEntries.length === 0) return;

  await translateEntries(textEntries, activeTargetLanguage, true);
}

const MIN_TEXT_LENGTH = 4;
const MIN_TEXT_LENGTH_CJK = 1;
const CJK_CHAR_REGEX = /[぀-ヿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ가-힯]/;

function meetsMinimumLength(text) {
  const minLength = CJK_CHAR_REGEX.test(text) ? MIN_TEXT_LENGTH_CJK : MIN_TEXT_LENGTH;
  return text.length >= minLength;
}

function collectTextEntries(textNodes, targetLanguage) {
  const textEntries = [];
  for (const node of textNodes) {
    const text = node.textContent.trim();
    if (
      meetsMinimumLength(text) &&
      !isIgnoredText(text) &&
      !(activeSkipChinese && isChineseText(text)) &&
      !isLikelyTargetLanguage(text, targetLanguage)
    ) {
      const index = nextEntryIndex++;
      originalTexts.set(index, { node, text });
      textEntries.push({ index, text, node });
    }
  }
  return textEntries;
}

async function translatePage(targetLanguage, isAuto = false, bilingualMode, skipChinese) {
  isTranslating = true;
  activeTargetLanguage = targetLanguage;
  if (typeof bilingualMode === 'boolean' && typeof skipChinese === 'boolean') {
    activeBilingualMode = bilingualMode;
    activeSkipChinese = skipChinese;
  } else {
    try {
      const stored = await chrome.storage.sync.get(['bilingualMode', 'skipChinese']);
      activeBilingualMode = typeof bilingualMode === 'boolean' ? bilingualMode : Boolean(stored.bilingualMode);
      activeSkipChinese =
        typeof skipChinese === 'boolean'
          ? skipChinese
          : stored.skipChinese !== undefined
            ? Boolean(stored.skipChinese)
            : true;
    } catch {
      activeBilingualMode = typeof bilingualMode === 'boolean' ? bilingualMode : false;
      activeSkipChinese = typeof skipChinese === 'boolean' ? skipChinese : true;
    }
  }
  progressState = { completedBatches: 0, totalBatches: 0 };
  notifyPopupProgress();

  const textEntries = collectTextEntries(getTextNodes(document.body), targetLanguage);

  if (textEntries.length === 0) {
    if (isAuto) {
      startDynamicObserver();
    } else {
      showToast(IN_PAGE_TEXT.noTranslatableText);
    }
    isTranslating = false;
    notifyPopupProgress();
    return;
  }

  startDynamicObserver();

  cacheStats = { restored: 0, translated: 0 };
  await translateEntries(textEntries, targetLanguage, false);
}

async function translateEntries(textEntries, targetLanguage, isDynamic) {
  const entriesByText = new Map();
  for (const entry of textEntries) {
    if (!entriesByText.has(entry.text)) {
      entriesByText.set(entry.text, []);
    }
    entriesByText.get(entry.text).push(entry);
  }
  const uniqueTexts = [...entriesByText.keys()];

  let cached = {};
  try {
    cached = await requestCachedTranslations(uniqueTexts, targetLanguage);
  } catch (error) {
    console.warn('Cache lookup failed, translating everything:', error);
  }

  const workItems = [];

  for (const text of uniqueTexts) {
    if (cached[text]) {
      entriesByText.get(text).forEach((entry) => applyTranslation(entry, cached[text]));
      cacheStats.restored++;
    } else {
      workItems.push({ text, entries: entriesByText.get(text) });
    }
  }

  if (shouldStopTranslation) {
    if (!isDynamic && stopActionMode === 'restore') {
      restoreOriginalText();
    } else if (!isDynamic) {
      isTranslating = false;
    }
    notifyPopupProgress();
    return;
  }

  if (workItems.length === 0) {
    if (!isDynamic) {
      showCompletionNotice(IN_PAGE_TEXT.restoredFromCache(cacheStats.restored));
      isTranslating = false;
    }
    notifyPopupProgress();
    return;
  }

  await processBatches(workItems, targetLanguage, isDynamic);
}

function restoreOriginalText() {
  isTranslating = false;
  progressState = { completedBatches: 0, totalBatches: 0 };
  stopDynamicObserver();
  removeProgressUI();

  originalTexts.forEach(({ node, text, originalNode }) => {
    if (node && node.parentNode) {
      try {
        if (originalNode) {
          node.parentNode.replaceChild(originalNode, node);
        } else {
          node.textContent = text;
          node.classList.remove('lm-translated');
        }
      } catch (error) {
        console.warn('Failed to restore node:', error);
      }
    }
  });

  removeHoverListeners();
  originalTexts.clear();
  translatedTexts.clear();
}

function isElementHidden(el) {
  if (!el || !el.isConnected) return true;
  if (el.closest('[hidden], [aria-hidden="true"], template, code, pre, svg, math')) {
    return true;
  }
  if (el.getClientRects().length === 0) {
    return true;
  }
  const style = window.getComputedStyle(el);
  return (
    style.display === 'none' ||
    style.visibility === 'hidden' ||
    style.opacity === '0'
  );
}

function getTextNodes(element) {
  const textNodes = [];
  const hiddenCache = new WeakMap();

  const checkHidden = (el) => {
    if (hiddenCache.has(el)) return hiddenCache.get(el);
    const hidden = isElementHidden(el);
    hiddenCache.set(el, hidden);
    return hidden;
  };

  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => {
      const parent = node.parentElement;
      if (
        !parent ||
        SKIP_TAG_NAMES.has(parent.tagName) ||
        parent.isContentEditable ||
        parent.closest(OWN_UI_SELECTOR)
      ) {
        return NodeFilter.FILTER_REJECT;
      }
      const trimmed = node.textContent && node.textContent.trim();
      if (!trimmed) {
        return NodeFilter.FILTER_REJECT;
      }
      if (checkHidden(parent)) {
        return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    }
  });

  let node;
  while ((node = walker.nextNode())) {
    textNodes.push(node);
  }
  return textNodes;
}

function isIgnoredText(text) {
  return (
    /^[\s\n\r]*$/.test(text) ||
    /^[0-9\s\-\.\/\(\):,%$€£¥+*=<>!?@#&~|`'"\[\]{};]+$/.test(text) ||
    /^https?:\/\/\S+$/i.test(text) ||
    /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(text)
  );
}

// Detect Traditional or Simplified Chinese text (excluding Japanese Kana / Korean Hangul
// and excluding mostly-English sentences that merely contain 1-2 Chinese words).
const HAN_CHAR_GLOBAL_RE = /[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]/g;
const NON_CHINESE_SCRIPT_RE = /[\u3040-\u309F\u30A0-\u30FF\uFF66-\uFF9F\uAC00-\uD7AF\u1100-\u11FF\u0400-\u04FF\u0600-\u06FF\u0E00-\u0E7F]/;

function isChineseText(text) {
  if (!text || NON_CHINESE_SCRIPT_RE.test(text)) {
    return false;
  }
  const hanMatches = text.match(HAN_CHAR_GLOBAL_RE);
  if (!hanMatches || hanMatches.length === 0) {
    return false;
  }
  const hanCount = hanMatches.length;
  const latinMatches = text.match(/[A-Za-z]/g);
  const latinCount = latinMatches ? latinMatches.length : 0;

  if (latinCount === 0) {
    return true;
  }
  // Mixed Chinese + English tech/brand words (e.g. "使用 GPT CLI 翻譯網頁")
  return hanCount >= 2 && hanCount >= latinCount * 0.4;
}

function isLikelyTargetLanguage(text, targetLanguage) {
  const lang = (targetLanguage || '').toLowerCase();

  if (lang === 'english') {
    const englishWords = [
      'the', 'and', 'for', 'are', 'but', 'not', 'you', 'all', 'can', 'had', 'her',
      'was', 'one', 'our', 'out', 'day', 'get', 'has', 'him', 'his', 'how', 'its',
      'may', 'new', 'now', 'old', 'see', 'two', 'who', 'did', 'she', 'use', 'way',
      'many', 'come', 'could', 'time', 'very', 'when', 'much', 'know', 'take', 'than',
      'only', 'think', 'also', 'back', 'after', 'first', 'well', 'year', 'work', 'such',
      'make', 'even', 'here', 'good', 'this', 'give', 'most', 'us'
    ];
    const words = text.toLowerCase().split(/[\s,.]+/);
    const englishWordCount = words.filter((word) => englishWords.includes(word)).length;
    return englishWordCount > words.length * 0.4;
  }

  return false;
}

function clampSetting(value, min, max, fallback) {
  const parsed = parseInt(value, 10);
  if (Number.isNaN(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

async function getExecutionSettings() {
  try {
    const stored = await chrome.storage.sync.get([
      'executionSettings',
      'perfDefaultsVersion'
    ]);
    const raw = stored.executionSettings || {};
    let parallelRaw = raw.parallelRequests;
    let batchRaw = raw.batchSize;
    if ((stored.perfDefaultsVersion || 1) < 2) {
      if (parallelRaw === 3) parallelRaw = FALLBACK_EXECUTION_DEFAULTS.parallelRequests;
      if (batchRaw === 25) batchRaw = FALLBACK_EXECUTION_DEFAULTS.batchSize;
    }
    return {
      parallelRequests: clampSetting(
        parallelRaw,
        MIN_PARALLEL_REQUESTS,
        MAX_PARALLEL_REQUESTS,
        FALLBACK_EXECUTION_DEFAULTS.parallelRequests
      ),
      batchSize: clampSetting(
        batchRaw,
        MIN_BATCH_SIZE,
        MAX_BATCH_SIZE,
        FALLBACK_EXECUTION_DEFAULTS.batchSize
      )
    };
  } catch (error) {
    console.warn('Failed to read execution settings, using defaults:', error);
    return { ...FALLBACK_EXECUTION_DEFAULTS };
  }
}

// Sort work items so currently visible viewport text is always translated first,
// followed by content just below the viewport, and finally content scrolled above.
function sortWorkItemsByViewport(workItems) {
  const vh = window.innerHeight || 800;
  const scored = workItems.map((item, origIdx) => {
    let bucket = 3;
    let dist = origIdx;
    for (const entry of item.entries) {
      const el = entry.node && entry.node.parentElement;
      if (el && el.isConnected) {
        const rect = el.getBoundingClientRect();
        if (rect.width > 0 || rect.height > 0) {
          if (rect.bottom >= 0 && rect.top <= vh) {
            bucket = 0; // visible right now
            dist = rect.top;
          } else if (rect.top > vh) {
            bucket = 1; // below fold
            dist = rect.top - vh;
          } else {
            bucket = 2; // above viewport
            dist = -rect.bottom;
          }
          break;
        }
      }
    }
    return { item, bucket, dist, origIdx };
  });

  scored.sort((a, b) => a.bucket - b.bucket || a.dist - b.dist || a.origIdx - b.origIdx);
  return scored.map((s) => s.item);
}

// Character-budget dynamic batching:
// - Batch #1 uses a tighter cap when there are many segments so visible text paints fast.
// - Subsequent batches pack up to maxItems OR BATCH_MAX_CHARS to minimize CLI cold-starts.
function buildSmartBatches(workItems, maxItems, isDynamic) {
  const ordered = isDynamic ? workItems : sortWorkItemsByViewport(workItems);
  const batches = [];
  let cursor = 0;

  while (cursor < ordered.length) {
    const isFirstFastBatch = !isDynamic && batches.length === 0 && ordered.length > FIRST_BATCH_MAX_ITEMS;
    const itemCap = isFirstFastBatch ? Math.min(maxItems, FIRST_BATCH_MAX_ITEMS) : maxItems;
    const charCap = isFirstFastBatch ? FIRST_BATCH_MAX_CHARS : BATCH_MAX_CHARS;

    const batch = [];
    let chars = 0;
    while (cursor < ordered.length && batch.length < itemCap) {
      const nextItem = ordered[cursor];
      const nextLen = nextItem.text.length + 18; // account for <<<id>>> tags
      if (batch.length > 0 && chars + nextLen > charCap) {
        break;
      }
      batch.push(nextItem);
      chars += nextLen;
      cursor++;
    }
    batches.push(batch);
  }
  return batches;
}

async function processBatches(workItems, targetLanguage, isDynamic = false) {
  const { parallelRequests, batchSize } = await getExecutionSettings();
  const batches = buildSmartBatches(workItems, batchSize, isDynamic);

  progressState = { completedBatches: 0, totalBatches: batches.length };
  notifyPopupProgress();

  createProgressUI(
    batches.length,
    isDynamic ? IN_PAGE_TEXT.translatingNewContent : IN_PAGE_TEXT.translating
  );

  let completedBatches = 0;
  let nextBatchIndex = 0;
  let firstBatchError = null;

  const worker = async () => {
    while (!shouldStopTranslation) {
      const index = nextBatchIndex++;
      if (index >= batches.length) return;

      try {
        await processBatch(batches[index], targetLanguage, index);
      } catch (error) {
        if (!firstBatchError) firstBatchError = error;
        console.error(`Batch ${index} failed even after retry`, error);
      }

      completedBatches++;
      progressState = { completedBatches, totalBatches: batches.length };
      updateProgressUI(completedBatches, batches.length);
      notifyPopupProgress();

      await new Promise((resolve) => setTimeout(resolve, BATCH_DELAY_MS));
    }
  };

  const workerCount = Math.min(parallelRequests, batches.length);
  await Promise.all(Array.from({ length: workerCount }, () => worker()));

  if (isDynamic) {
    if (shouldStopTranslation) {
      removeProgressUI();
    } else {
      updateProgressUI(batches.length, batches.length, true);
      scheduleProgressRemoval();
    }
    notifyPopupProgress();
    return;
  }

  if (shouldStopTranslation) {
    if (stopActionMode === 'restore') {
      restoreOriginalText();
    } else {
      removeProgressUI();
      isTranslating = false;
    }
  } else {
    if (translatedTexts.size === 0 && firstBatchError) {
      removeProgressUI();
      showToast(`翻譯失敗：${firstBatchError.message}`);
    } else {
      updateProgressUI(batches.length, batches.length, true);
      scheduleProgressRemoval();
    }
    isTranslating = false;
  }

  notifyPopupProgress();
}

function encodeTaggedBatch(batch) {
  return batch.map((item, i) => `<<<${i}>>>${item.text}<<<\/${i}>>>`).join('\n');
}

function parseTaggedBatch(rawOutput, expectedCount) {
  const byIndex = new Map();
  const text = (rawOutput || '').trim();
  const tagRegex = /<<<(\d+)>>>([\s\S]*?)<<<\/\1>>>/g;
  let match;
  while ((match = tagRegex.exec(text)) !== null) {
    const idx = parseInt(match[1], 10);
    if (idx >= 0 && idx < expectedCount && !byIndex.has(idx)) {
      byIndex.set(idx, match[2].trim());
    }
  }

  if (byIndex.size === 0 && expectedCount === 1 && text) {
    byIndex.set(0, text);
  }

  return byIndex;
}

function applyIndexedTranslations(batch, translatedByIndex, targetLanguage) {
  if (shouldStopTranslation && stopActionMode === 'restore') return [];
  const cacheEntries = [];
  const missingItems = [];

  batch.forEach((item, i) => {
    const translation = translatedByIndex.get(i);
    if (translation) {
      if (translation !== item.text) {
        item.entries.forEach((entry) => applyTranslation(entry, translation));
        cacheEntries.push({ text: item.text, translation });
        cacheStats.translated++;
      }
    } else {
      missingItems.push(item);
    }
  });

  storeCachedTranslationsInBackground(cacheEntries, targetLanguage);
  return missingItems;
}

async function processBatch(batch, targetLanguage, batchIndex, isRetry = false) {
  const combinedText = encodeTaggedBatch(batch);

  try {
    const translatedBatch = await translateBatchText(combinedText, targetLanguage);
    if (shouldStopTranslation && stopActionMode === 'restore') return;

    const parsed = parseTaggedBatch(translatedBatch, batch.length);
    const missing = applyIndexedTranslations(batch, parsed, targetLanguage);

    if (missing.length === 0 || shouldStopTranslation) return;

    // Only retry the exact missing segment(s) instead of exploding the entire batch
    console.warn(
      `Batch ${batchIndex}: ${batch.length - missing.length}/${batch.length} matched; retrying ${missing.length} missing segment(s).`
    );
    if (!isRetry && missing.length > 1 && missing.length < batch.length) {
      await processBatch(missing, targetLanguage, batchIndex, true);
    } else {
      await fallbackIndividualTranslation(missing, targetLanguage);
    }
  } catch (error) {
    if (shouldStopTranslation) return;
    console.error(`Translation error for batch ${batchIndex}:`, error);
    if (!isRetry) {
      await processBatch(batch, targetLanguage, batchIndex, true);
    } else if (batch.length <= 4) {
      await fallbackIndividualTranslation(batch, targetLanguage);
    } else {
      throw error;
    }
  }
}

function renderTranslatedSpanContent(span, originalText, translation, bilingual) {
  span.setAttribute('data-original', originalText);
  span.setAttribute('data-translation', translation);

  if (bilingual) {
    span.classList.add('lm-bilingual');
    span.removeAttribute('title');
    span.textContent = '';

    const origEl = document.createElement('span');
    origEl.className = 'lm-bilingual-original';
    origEl.textContent = originalText;

    const transEl = document.createElement('span');
    transEl.className = 'lm-bilingual-translation';
    transEl.textContent = translation;

    span.appendChild(origEl);
    span.appendChild(transEl);
  } else {
    span.classList.remove('lm-bilingual');
    span.setAttribute('title', `原文：${originalText}`);
    span.textContent = translation;
  }
}

function refreshAllTranslatedNodesDisplay() {
  hideOriginalText();
  originalTexts.forEach((entry, index) => {
    const translation = translatedTexts.get(index);
    if (entry && entry.node && entry.node.classList && entry.node.classList.contains('lm-translated') && translation) {
      renderTranslatedSpanContent(entry.node, entry.text, translation, activeBilingualMode);
    }
  });
}

function applyTranslation(entry, translation) {
  const originalEntry = originalTexts.get(entry.index);
  if (originalEntry && originalEntry.node && originalEntry.node.parentNode) {
    translatedTexts.set(entry.index, translation);

    const span = document.createElement('span');
    span.classList.add('lm-translated');
    renderTranslatedSpanContent(span, entry.text, translation, activeBilingualMode);

    try {
      originalEntry.node.parentNode.replaceChild(span, originalEntry.node);
      span.addEventListener('mouseenter', showOriginalText);
      span.addEventListener('mouseleave', hideOriginalText);
      originalTexts.set(entry.index, {
        node: span,
        text: entry.text,
        originalNode: originalEntry.node
      });
    } catch (error) {
      console.warn('Failed to replace node:', error);
    }
  }
}

function fallbackIndividualTranslation(batch, targetLanguage) {
  const promises = batch.map((item) =>
    translateText(item.text, targetLanguage)
      .then((translation) => ({ item, translation }))
      .catch((error) => {
        console.error('Individual translation failed:', error);
        return null;
      })
  );

  return Promise.all(promises).then((results) => {
    if (shouldStopTranslation && stopActionMode === 'restore') return;
    const cacheEntries = [];
    results
      .filter((result) => result)
      .forEach(({ item, translation }) => {
        if (translation && translation !== item.text) {
          item.entries.forEach((entry) => applyTranslation(entry, translation));
          cacheEntries.push({ text: item.text, translation });
          cacheStats.translated++;
        }
      });
    storeCachedTranslationsInBackground(cacheEntries, targetLanguage);
  });
}

async function translateBatchText(combinedText, targetLanguage) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(
      {
        action: 'translateBatch',
        text: combinedText,
        targetLanguage
      },
      (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message || 'Message sending failed'));
          return;
        }
        if (!response) {
          reject(new Error('No response from background script'));
          return;
        }
        if (response.success) {
          resolve(response.translation);
        } else {
          reject(new Error(response.error || 'Unknown translation error'));
        }
      }
    );
  });
}

function requestCachedTranslations(texts, targetLanguage) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(
      {
        action: 'getCachedTranslations',
        texts,
        targetLanguage
      },
      (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message || 'Message sending failed'));
          return;
        }
        if (!response || !response.success) {
          reject(new Error((response && response.error) || 'Cache lookup failed'));
          return;
        }
        resolve(response.translations || {});
      }
    );
  });
}

function storeCachedTranslationsInBackground(entries, targetLanguage) {
  if (!entries || entries.length === 0) return;
  try {
    chrome.runtime.sendMessage(
      {
        action: 'storeCachedTranslations',
        entries,
        targetLanguage
      },
      () => {
        void chrome.runtime.lastError;
      }
    );
  } catch {
    // ignore
  }
}

async function translateText(text, targetLanguage) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage(
      {
        action: 'translate',
        text,
        targetLanguage
      },
      (response) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message || 'Message sending failed'));
          return;
        }
        if (!response) {
          reject(new Error('No response from background script'));
          return;
        }
        if (response.success) {
          resolve(response.translation);
        } else {
          reject(new Error(response.error || 'Unknown translation error'));
        }
      }
    );
  });
}

// --- Hover Original Tooltip ------------------------------------------------

let hoverTooltip = null;

function removeHoverListeners() {
  document.querySelectorAll('.lm-translated').forEach((element) => {
    if (element && element.removeEventListener) {
      element.removeEventListener('mouseenter', showOriginalText);
      element.removeEventListener('mouseleave', hideOriginalText);
    }
  });
  if (hoverTooltip && hoverTooltip.parentNode) {
    hoverTooltip.remove();
    hoverTooltip = null;
  }
}

function showOriginalText(event) {
  const target = event.currentTarget || event.target;
  if (!target || target.classList.contains('lm-bilingual')) return;
  const originalText = target.getAttribute('data-original');
  if (!originalText) return;

  hideOriginalText();

  hoverTooltip = document.createElement('div');
  hoverTooltip.className = 'lm-hover-tooltip';
  hoverTooltip.textContent = originalText;
  document.body.appendChild(hoverTooltip);

  const rect = target.getBoundingClientRect();
  const tooltipRect = hoverTooltip.getBoundingClientRect();
  const margin = TOOLTIP_VIEWPORT_MARGIN_PX;

  const fitsBelow =
    rect.bottom + TOOLTIP_OFFSET_PX + tooltipRect.height + margin <= window.innerHeight;
  const top = fitsBelow
    ? rect.bottom + TOOLTIP_OFFSET_PX
    : Math.max(margin, rect.top - TOOLTIP_OFFSET_PX - tooltipRect.height);

  const maxLeft = Math.max(margin, window.innerWidth - tooltipRect.width - margin);
  const left = Math.min(Math.max(margin, rect.left), maxLeft);

  hoverTooltip.style.left = `${left}px`;
  hoverTooltip.style.top = `${top}px`;
}

function hideOriginalText() {
  if (hoverTooltip) {
    hoverTooltip.remove();
    hoverTooltip = null;
  }
}

// --- In-page Progress & Toast UI -------------------------------------------

let progressContainer = null;
let progressBarFill = null;
let progressStatus = null;
let progressRemovalTimer = null;

function scheduleProgressRemoval() {
  if (progressRemovalTimer) clearTimeout(progressRemovalTimer);
  progressRemovalTimer = setTimeout(removeProgressUI, COMPLETION_NOTICE_DURATION_MS);
}

function createProgressUI(totalBatches, title) {
  const heading = title || IN_PAGE_TEXT.translating;

  if (progressContainer) removeProgressUI();
  if (progressRemovalTimer) {
    clearTimeout(progressRemovalTimer);
    progressRemovalTimer = null;
  }

  progressContainer = document.createElement('div');
  progressContainer.className = 'lm-progress-container';
  progressContainer.setAttribute('role', 'status');
  progressContainer.setAttribute('aria-live', 'polite');

  progressContainer.innerHTML = `
    <div class="lm-progress-header">
      <span></span>
      <button type="button" class="lm-close-btn" title="${IN_PAGE_TEXT.stopTranslation}" aria-label="${IN_PAGE_TEXT.stopTranslation}">
        <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
      </button>
    </div>
    <div class="lm-progress-bar-bg" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
      <div class="lm-progress-bar-fill"></div>
    </div>
    <div class="lm-progress-status"></div>
  `;

  document.body.appendChild(progressContainer);
  progressContainer.querySelector('.lm-progress-header span').textContent = heading;

  progressBarFill = progressContainer.querySelector('.lm-progress-bar-fill');
  progressStatus = progressContainer.querySelector('.lm-progress-status');
  progressStatus.textContent = IN_PAGE_TEXT.batchProgress(0, totalBatches);

  const closeBtn = progressContainer.querySelector('.lm-close-btn');
  closeBtn.addEventListener('click', () => {
    stopActionMode = 'stop';
    shouldStopTranslation = true;
    stopDynamicObserver();
    isTranslating = false;
    removeProgressUI();
    notifyPopupProgress();
  });
}

function updateProgressUI(completed, total, isDone = false) {
  if (!progressContainer) return;

  const percentage = total > 0 ? Math.min(100, (completed / total) * 100) : 0;
  progressBarFill.style.width = `${percentage}%`;

  const progressBar = progressContainer.querySelector('.lm-progress-bar-bg');
  if (progressBar) {
    progressBar.setAttribute('aria-valuenow', String(Math.round(percentage)));
  }

  if (isDone) {
    progressStatus.textContent =
      cacheStats.restored > 0
        ? IN_PAGE_TEXT.completeWithCache(cacheStats.restored, cacheStats.translated)
        : IN_PAGE_TEXT.complete;
    const header = progressContainer.querySelector('.lm-progress-header span');
    if (header) header.textContent = IN_PAGE_TEXT.done;
  } else {
    progressStatus.textContent =
      cacheStats.restored > 0
        ? IN_PAGE_TEXT.batchProgressWithCache(completed, total, cacheStats.restored)
        : IN_PAGE_TEXT.batchProgress(completed, total);
  }
}

function showCompletionNotice(message) {
  createProgressUI(1);
  updateProgressUI(1, 1, true);
  if (progressStatus) progressStatus.textContent = message;
  scheduleProgressRemoval();
}

function removeProgressUI() {
  if (progressRemovalTimer) {
    clearTimeout(progressRemovalTimer);
    progressRemovalTimer = null;
  }
  if (progressContainer && progressContainer.parentNode) {
    progressContainer.remove();
  }
  progressContainer = null;
  progressBarFill = null;
  progressStatus = null;
}

let toastElement = null;
let toastTimer = null;

function showToast(message) {
  hideToast();

  toastElement = document.createElement('div');
  toastElement.className = 'lm-toast';
  toastElement.setAttribute('role', 'status');
  toastElement.setAttribute('aria-live', 'polite');

  const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  icon.setAttribute('class', 'lm-toast-icon');
  icon.setAttribute('viewBox', '0 0 24 24');
  icon.setAttribute('fill', 'none');
  icon.setAttribute('stroke', 'currentColor');
  icon.setAttribute('stroke-width', '2');
  icon.setAttribute('stroke-linecap', 'round');
  icon.setAttribute('stroke-linejoin', 'round');
  icon.setAttribute('aria-hidden', 'true');
  icon.innerHTML =
    '<circle cx="12" cy="12" r="10"></circle><path d="M12 16v-4"></path><path d="M12 8h.01"></path>';

  const text = document.createElement('span');
  text.textContent = message;

  toastElement.appendChild(icon);
  toastElement.appendChild(text);
  document.body.appendChild(toastElement);

  toastTimer = window.setTimeout(hideToast, TOAST_DISMISS_DELAY_MS);
}

function hideToast() {
  if (toastTimer) {
    window.clearTimeout(toastTimer);
    toastTimer = null;
  }
  if (toastElement) {
    toastElement.remove();
    toastElement = null;
  }
}
