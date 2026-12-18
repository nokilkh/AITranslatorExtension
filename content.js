// Content script for CLI 網頁翻譯 (AITranslatorExtension).
// Preserves in-place DOM replacement, hover original tooltip, one-click restore,
// site auto-translate, dynamic SPA observation, and translation caching.

const FIRST_BATCH_MAX_CHARS = 1800;
const FIRST_BATCH_MAX_ITEMS = 18;
const BATCH_MAX_CHARS = 3500;
const BATCH_DELAY_MS = 20;
const MAX_SPLIT_RETRY_BATCH_SIZE = 8;
const OVERLOAD_RETRY_DELAY_MS = 500;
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

const TOAST_DISMISS_DELAY_MS = 4000;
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


const translationRecords = new Set(); // WeakRefs avoid pinning detached subtrees after Stop.
const recordBySpan = new WeakMap();
const fatalCodes = new Set(['auth_rate_limited','agy_stream_unsupported','cli_output_too_large','response_too_large','authentication_required','origin_denied','origin_required','auth_error','invalid_model',
  'invalid_effort','invalid_fast','rate_limit','cli_not_found','unsafe_cli_capability','bridge_identity_mismatch',
  'bridge_profile_revoked','cancelled','job_expired','job_not_found','request_id_conflict','uncertain_job',
  'excluded_origin','no_store_unsupported','permission_required','auto_revoked','invalid_catalog']);
const messages = {
  agy_stream_unsupported:'請更新 AGY 至支援 stream-json 輸入、輸出及 --print-timeout 的版本。',
  unsafe_cli_capability:'CLI 隔離檢查未通過。請檢查沙箱權限或改用已驗證的引擎。',
  auth_rate_limited:'配對失敗次數過多，請稍候一分鐘再核對配對設定。',
  permission_required:'橋接主機權限已移除，請在進階設定重新驗證並授權。',
  invalid_catalog:'模型清單無可用組合，請重新偵測或切換引擎。',
  response_too_large:'橋接回應過大，請減少每批段落數。',
  cli_output_too_large:'CLI 輸出過大，請減少每批段落數。',
  authentication_required:'請在進階設定輸入配對 Token。',origin_denied:'請檢查 Bridge 允許嘅擴充功能 ID。',
  auth_error:'請先登入所選 CLI。',invalid_model:'請重新偵測模型並選擇可用組合。',rate_limit:'已達用量上限，請稍後再試。',
  cli_not_found:'請檢查所選 CLI 是否已安裝。',excluded_origin:'呢個網站已排除，請先喺進階設定解除。',
  no_store_unsupported:'請更新 Bridge 以支援停用快取。',prompt_too_large:'內容太長，未能完整翻譯。',
  bridge_profile_revoked:'橋接或私隱設定已更改，請重新翻譯。',auto_revoked:'已停止自動翻譯。',
  bridge_identity_mismatch:'橋接服務已變更，請重新驗證。',uncertain_job:'未能確認工作狀態，已停止以免重複提交。'
};
let activeRun=null;
let activeBilingualMode=false;
let revision=0;
let hoverTooltip=null, tooltipTarget=null, tooltipTimer=null;
const emptyStats=()=>({completedBatches:0,totalBatches:0,restoredCount:0,translatedCount:0,failedCount:0,
  sensitiveSkipped:0,attempted:0,succeeded:0,unchanged:0,staleNodes:0});
const canDispatch=r=>!!r && r===activeRun && !r.cancelled;
const busy=r=>['preparing','translating','translatingDynamic'].includes(r?.state);
// Ordinary HTTP pages can expose getRandomValues without randomUUID.
function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes=crypto.getRandomValues(new Uint8Array(16));
  bytes[6]=(bytes[6] & 15) | 64;
  bytes[8]=(bytes[8] & 63) | 128;
  const hex=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
}
const send=async msg=>chrome.runtime.sendMessage(msg);
const ipc=(r,action,extra={})=>send({action,runId:r.runId,sessionId:r.sessionId,...extra});
function getStatusSnapshot(prune=true) {
  if (prune) pruneDisconnectedRecords();
  const r=activeRun;
  const hasTranslations=translationRecords.size>0;
  return {state:r?.state || 'idle',revision,runId:r?.runId || null,sessionId:r?.sessionId || null,
    isTranslating:busy(r),isWatching:!!r?.observer,hasTranslations,canStop:canDispatch(r),
    canRestore:hasTranslations,canRetranslate:hasTranslations && !busy(r),
    errorCode:r?.errorCode || null,...(r?.stats || emptyStats())};
}
function notifyPopupProgress(resumedFrom=null) {
  revision++;
  send({action:'translationProgress',resumedFrom,...getStatusSnapshot(false)}).catch(()=>{});
}
function disposeRun(r,reason,notify) {
  if (!r || r.cancelled) return;
  r.cancelled=true;
  r.observer?.disconnect();
  r.observer=null;
  r.pending.clear();
  clearTimeout(r.dynamicTimer);
  for (const [timer,resolve] of r.timers) {clearTimeout(timer);resolve(false);}
  r.timers.clear();
  r.limiter?.cancel();
  if (r.sessionId && notify) ipc(r,'cancelTranslationSession',{reason}).catch(()=>{});
}
function terminateRun(r,state='stopped',code=null,notify=true) {
  if (!canDispatch(r)) return;
  disposeRun(r.previous,code || state,true);
  r.previous=null;
  disposeRun(r,code || state,notify);
  r.state=state;
  r.errorCode=code;
  removeProgressUI();
  if (code && code!=='cancelled') showToast(Object.hasOwn(messages,code)?messages[code]:'翻譯失敗，請檢查橋接服務及模型設定。');
  notifyPopupProgress();
}
function stop(restore=false) {
  revision++; // Invalidate an auto-policy response still pending during pagehide.
  terminateRun(activeRun);
  if (restore) {
    restoreOriginalText();
    activeRun=null;
    hideToast();
    notifyPopupProgress();
  }
}
window.addEventListener('pagehide',()=>{hideOriginalText();stop();});
chrome.runtime.onMessage.addListener((req,sender,respond)=>{
  if (sender.id!==chrome.runtime.id) return false;
  switch (req.action) {
    case 'startTranslation': if (!busy(activeRun)) startRun('manual'); break;
    case 'retranslatePage': if (!busy(activeRun)) startRun('retranslate'); break;
    case 'toggleTranslation':
      if (canDispatch(activeRun)||translationRecords.size) stop(true);
      else startRun('context');
      break;
    case 'setBilingualMode':
      activeBilingualMode=!!req.bilingualMode;
      refreshAllTranslatedNodesDisplay();
      notifyPopupProgress();
      break;
    case 'stopTranslation': stop(); break;
    case 'restoreTranslation': stop(true); break;
    case 'sessionRevoked':
      if (activeRun?.previous && req.sessionId===activeRun.previous.sessionId && req.runId===activeRun.previous.runId)
        disposeRun(activeRun.previous,'cancelled',false);
      if (activeRun && req.sessionId===activeRun.sessionId && req.runId===activeRun.runId) {
        const code=fatalCodes.has(req.errorCode)?req.errorCode:'cancelled';
        terminateRun(activeRun,['auto_revoked','cancelled','excluded_origin','bridge_profile_revoked'].includes(code)?'stopped':'failed',code,false);
      }
      break;
    case 'getTranslationStatus': break;
    case 'ping': respond({pong:true});return false;
    default:return false;
  }
  respond({success:true,...getStatusSnapshot()});
  return false;
});

async function maybeAutoTranslate() {
  const start=revision;
  const p=await send({action:'getAutoTranslationPolicy'}).catch(()=>null);
  if (start===revision && p?.success && p.auto && !p.excluded) startRun('auto');
}
function delay(r,ms) {
  if (!canDispatch(r)) return Promise.resolve(false);
  return new Promise(resolve=>{
    const timer=setTimeout(()=>{r.timers.delete(timer);resolve(canDispatch(r));},ms);
    r.timers.set(timer,resolve);
  });
}
async function startRun(trigger) {
  const retranslate=trigger==='retranslate';
  const previous=activeRun;
  const r={trigger,runId:requestId(),state:'preparing',pending:new Set(),timers:new Map(),stats:emptyStats()};
  // Keep the rendered DOM intact while the replacement session is validated.
  if (retranslate && canDispatch(previous)) r.previous=previous;
  else if (previous) terminateRun(previous);
  activeRun=r;
  hideToast();
  notifyPopupProgress();
  try {
    const result=await ipc(r,'beginTranslationSession',{trigger,retranslate});
    if (!canDispatch(r)) {
      if (result?.success) ipc({...r,sessionId:result.sessionId},'cancelTranslationSession').catch(()=>{});
      return;
    }
    if (!result?.success) {
      if (retranslate && previous && !previous.cancelled) {
        activeRun=previous;
        showToast('未能開始重新翻譯，請檢查橋接服務。');
        notifyPopupProgress(r.runId);
        scheduleDynamicScan(previous);
        return;
      }
      terminateRun(r,'failed',fatalCodes.has(result?.errorCode)?result.errorCode:'offline');
      return;
    }
    r.sessionId=result.sessionId;
    disposeRun(r.previous,'retranslate',false);
    r.previous=null;
    removeProgressUI();
    restoreOriginalText();
    r.snapshot=Object.freeze(result.snapshot);
    activeBilingualMode=r.snapshot.bilingualMode;
    r.limiter=createConcurrencyLimiter(r.snapshot.parallelRequests);
    const entries=collectEntries([document.body],r.snapshot,r.stats);
    if (!entries.length && trigger!=='auto') {
      terminateRun(r,'idle');
      showToast(r.stats.sensitiveSkipped?'已略過 '+r.stats.sensitiveSkipped+' 段可能含敏感資料的文字。':IN_PAGE_TEXT.noTranslatableText);
      return;
    }
    startDynamicObserver(r);
    await translateEntries(r,entries,false);
  } catch { terminateRun(r,'failed','offline'); }
}
function startDynamicObserver(r) {
  let count=0,last=Date.now();
  r.observer=new MutationObserver(mutations=>{
    if (!canDispatch(r)) return;
    let removed=false;
    for (const m of mutations) {
      if (m.removedNodes.length) removed=true;
      for (const n of m.type==='characterData'?[m.target]:m.addedNodes) {
        if (!n.isConnected || ![Node.TEXT_NODE,Node.ELEMENT_NODE].includes(n.nodeType)) continue;
        const el=n.nodeType===Node.TEXT_NODE?n.parentElement:n;
        if (el && !el.closest(OWN_UI_SELECTOR)) r.pending.add(n);
      }
    }
    count+=mutations.length;
    if (removed || count>=128 || Date.now()-last>30000) {
      pruneDisconnectedRecords();
      for (const n of r.pending) if (!n.isConnected) r.pending.delete(n);
      count=0;last=Date.now();
    }
    scheduleDynamicScan(r);
  });
  r.observer.observe(document.body,{subtree:true,childList:true,characterData:true});
}
function scheduleDynamicScan(r) {
  if (!canDispatch(r) || busy(r) || !r.pending.size) return;
  clearTimeout(r.dynamicTimer);
  r.dynamicTimer=setTimeout(async()=>{
    if (!canDispatch(r) || busy(r)) return;
    try {
      const entries=collectEntries(r.pending,r.snapshot,r.stats);
      r.pending.clear();
      if (entries.length) await translateEntries(r,entries,true);
      else notifyPopupProgress();
    } catch { terminateRun(r,'failed','invalid_response'); }
  },DYNAMIC_SCAN_DEBOUNCE_MS);
}

const excludedSelector=[...SKIP_TAG_NAMES].join(',').toLowerCase()+',[hidden],[aria-hidden="true"],'+OWN_UI_SELECTOR;
function createVisibilityChecker() {
  const cache=new WeakMap();
  function visible(el) {
    if (!el) return true;
    if (cache.has(el)) return cache.get(el);
    const style=getComputedStyle(el);
    const ok=!el.isContentEditable && style.display!=='none' && !['hidden','collapse'].includes(style.visibility)
      && style.opacity!=='0' && style.contentVisibility!=='hidden' && visible(el.parentElement);
    cache.set(el,ok);
    return ok;
  }
  return node=>{
    const el=node.parentElement;
    if (!node.isConnected || !el || el.closest(excludedSelector) || !visible(el)) return false;
    if (getComputedStyle(el).display!=='contents') {
      const rect=el.getBoundingClientRect();
      if (rect.width>0 && rect.height>0) return true;
    }
    const range=document.createRange();
    range.selectNodeContents(node);
    return [...range.getClientRects()].some(rect=>rect.width>0 && rect.height>0);
  };
}
function collectEntries(roots,snapshot,stats) {
  const check=createVisibilityChecker(), entries=[], seen=new Set();
  const sensitiveBlocks=new WeakMap();
  const privateKeyNodes=new WeakSet();
  // A PEM block can span siblings separated by line breaks or inline tags.
  if (document.body.textContent.includes('PRIVATE KEY')) {
    const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
    let node,inKey=false;
    while ((node=walker.nextNode())) {
      const value=node.textContent;
      if (/-----BEGIN (?:[A-Z0-9]+ ){0,4}PRIVATE KEY-----/.test(value)) inKey=true;
      if (inKey) privateKeyNodes.add(node);
      if (/-----END (?:[A-Z0-9]+ ){0,4}PRIVATE KEY-----/.test(value)) inKey=false;
    }
  }
  function sensitive(node,text) {
    // Inline markup can split an address or assignment across several nodes.
    const block=node.parentElement?.closest('p,li,td,th,dd,dt,figcaption,h1,h2,h3,h4,h5,h6');
    if (block && !sensitiveBlocks.has(block)) sensitiveBlocks.set(block,hasSensitiveText(block.textContent));
    return sensitiveBlocks.get(block) || hasSensitiveText(text);
  }
  function add(node) {
    if (seen.has(node) || !node.isConnected) return;
    seen.add(node);
    const rawText=node.textContent;
    const text=rawText.trim();
    if (!text) return;
    if (privateKeyNodes.has(node) || sensitive(node,text)) {
      if (stats) stats.sensitiveSkipped++;
      return;
    }
    if (!meetsMinimumLength(text) || isIgnoredText(text) || (snapshot.skipChinese && isChineseText(text))
        || isLikelyTargetLanguage(text,snapshot.targetLanguage) || !check(node)) return;
    const pos=rawText.indexOf(text);
    entries.push({node,rawText,text,prefix:rawText.slice(0,pos),suffix:rawText.slice(pos+text.length)});
  }
  for (const root of roots) {
    if (!root?.isConnected) continue;
    if (root.nodeType===Node.TEXT_NODE) add(root);
    else {
      const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
      let node;
      while ((node=walker.nextNode())) add(node);
    }
  }
  return entries;
}

function render(record) {
  const {span,prefix,text,suffix,translation}=record;
  span.classList.toggle('lm-bilingual',!!activeBilingualMode);
  if (activeBilingualMode) span.removeAttribute('tabindex');
  else span.setAttribute('tabindex','0');
  if (activeBilingualMode) {
    const original=document.createElement('span');
    original.className='lm-bilingual-original';
    original.textContent=prefix+text;
    const translated=document.createElement('span');
    translated.className='lm-bilingual-translation';
    translated.textContent=translation+suffix;
    span.replaceChildren(original,translated);
  } else span.textContent=prefix+translation+suffix;
  record.children=[...span.childNodes].map(child=>({child,text:child.textContent,leaf:child.childNodes[0]}));
  record.mode=!!activeBilingualMode;
}
function owned(record) {
  const {span,node,rawText,children}=record;
  return span.isConnected && recordBySpan.get(span)===record && span.classList.contains('lm-translated')
    && span.classList.contains('lm-bilingual')===record.mode && !node.parentNode && node.textContent===rawText
    && span.childNodes.length===children.length && children.every(({child,text,leaf},i)=>
      span.childNodes[i]===child && child.textContent===text && child.childNodes[0]===leaf &&
      child.childNodes.length===(leaf?1:0));
}
function releaseRecord(ref,record) {
  translationRecords.delete(ref);
  if (!record) return;
  const {span}=record;
  recordBySpan.delete(span);
  span.removeEventListener('mouseenter',showOriginalText);
  span.removeEventListener('mouseleave',deferTooltipClose);
  span.removeEventListener('focusin',showOriginalText);
  span.removeEventListener('focusout',deferTooltipClose);
  if (tooltipTarget===span) hideOriginalText();
  if (span.getAttribute('tabindex')==='0') span.removeAttribute('tabindex');
  span.classList.remove('lm-translated');
  span.classList.remove('lm-bilingual');
}
function pruneDisconnectedRecords() {
  for (const ref of translationRecords) {
    const rec=ref.deref();
    if (!rec || !owned(rec)) releaseRecord(ref,rec);
  }
}
function refreshAllTranslatedNodesDisplay() {
  hideOriginalText();
  pruneDisconnectedRecords();
  for (const ref of translationRecords) render(ref.deref());
}
function restoreOriginalText() {
  hideOriginalText();
  for (const ref of translationRecords) {
    const rec=ref.deref();
    if (rec && owned(rec)) rec.span.parentNode.replaceChild(rec.node,rec.span);
    releaseRecord(ref,rec);
  }
}
function applyTranslationBatch(r,items,cached=false) {
  if (!canDispatch(r)) return;
  const check=createVisibilityChecker(), writes=[];
  for (const item of items) {
    for (const entry of item.entries) {
      if (entry.node.textContent===entry.rawText && check(entry.node)) writes.push({entry,item});
      else r.stats.staleNodes++;
    }
  }
  const applied=new Set();
  for (const {entry,item} of writes) {
    const {node,rawText}=entry;
    if (!node.isConnected || node.textContent!==rawText || !canDispatch(r)) continue;
    if (item.translation===entry.text) {r.stats.unchanged++;applied.add(item);continue;}
    const span=document.createElement('span');
    span.className='lm-translated';
    const record={...entry,span,translation:item.translation};
    render(record);
    try { node.parentNode.replaceChild(span,node); } catch {continue;}
    recordBySpan.set(span,record);
    translationRecords.add(new WeakRef(record));
    span.addEventListener('mouseenter',showOriginalText);
    span.addEventListener('mouseleave',deferTooltipClose);
    span.addEventListener('focusin',showOriginalText);
    span.addEventListener('focusout',deferTooltipClose);
    applied.add(item);
  }
  r.stats[cached?'restoredCount':'translatedCount']+=applied.size;
}

const MIN_TEXT_LENGTH = 4;
const MIN_TEXT_LENGTH_CJK = 1;
const CJK_CHAR_REGEX = /[぀-ヿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ가-힯]/;

function meetsMinimumLength(text) {
  const minLength = CJK_CHAR_REGEX.test(text) ? MIN_TEXT_LENGTH_CJK : MIN_TEXT_LENGTH;
  return text.length >= minLength;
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

function sortWorkItemsByViewport(workItems) {
  const vh = window.innerHeight || 800;
  const scored = workItems.map((item, origIdx) => {
    let bestBucket = 3;
    let bestDist = origIdx;
    let hasGeometry = false;
    for (const entry of item.entries) {
      const el = entry.node && entry.node.parentElement;
      if (!el || !el.isConnected) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 && rect.height <= 0) continue;

      let bucket;
      let dist;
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

      if (!hasGeometry || bucket < bestBucket || (bucket === bestBucket && dist < bestDist)) {
        hasGeometry = true;
        bestBucket = bucket;
        bestDist = dist;
        if (bestBucket === 0 && bestDist <= 0) {
          break;
        }
      }
    }
    return { item, bucket: bestBucket, dist: bestDist, origIdx };
  });

  scored.sort((a, b) => a.bucket - b.bucket || a.dist - b.dist || a.origIdx - b.origIdx);
  return scored.map((s) => s.item);
}

// Character-budget dynamic batching:
// - Batch #1 uses a tighter cap when there are many segments OR total chars exceed 1,800
//   so visible text paints fast and multi-paragraph pages utilize parallel workers.
// - Subsequent batches pack up to maxItems OR BATCH_MAX_CHARS to minimize CLI cold-starts.
function buildSmartBatches(workItems, maxItems, isDynamic) {
  const ordered = isDynamic ? workItems : sortWorkItemsByViewport(workItems);
  const batches = [];
  let cursor = 0;
  let estimatedTotalChars = 0;
  if (!isDynamic && ordered.length > 1) {
    for (const item of ordered) {
      estimatedTotalChars += item.text.length + 18;
      if (estimatedTotalChars > FIRST_BATCH_MAX_CHARS) break;
    }
  }

  while (cursor < ordered.length) {
    const isFirstFastBatch =
      !isDynamic &&
      batches.length === 0 &&
      (ordered.length > FIRST_BATCH_MAX_ITEMS ||
        (ordered.length > 1 && estimatedTotalChars > FIRST_BATCH_MAX_CHARS));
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

function createConcurrencyLimiter(limit) {
  const max = Math.max(1, limit);
  let active = 0;
  const queue = [];

  const release = () => {
    if (queue.length > 0) {
      const next = queue.shift();
      next();
    } else {
      active = Math.max(0, active - 1);
    }
  };

  return {
    limit: max,
    cancel() { while (queue.length) queue.shift()(); },
    run(fn) {
      // Fast path: invoke fn() synchronously when a slot is available so initial IPCs
      // are dispatched before any local cached DOM backfill runs.
      if (active < max) {
        active++;
        try {
          return Promise.resolve(fn()).finally(release);
        } catch (error) {
          release();
          return Promise.reject(error);
        }
      }
      return new Promise((resolve) => queue.push(resolve)).then(() => {
        try {
          return Promise.resolve(fn()).finally(release);
        } catch (error) {
          release();
          throw error;
        }
      });
    }
  };
}

function encodeTaggedBatch(batch) {
  return batch.map((item, i) => `<<<${i}>>>${item.text}<<<\/${i}>>>`).join('\n');
}


function scanSegmentTokens(raw) {
  return raw.matchAll(/<<<(\/?)(0|[1-9]\d*)>>>/g);
}
function validatePlainTranslation(text) {
  return typeof text==='string' && !!text.trim() && !/<<|>>|<\s*\/?\s*[-+.\d]+\s*>|^\s*\x60\x60\x60|<\s*$/.test(text);
}
function parseTaggedBatch(raw,expectedCount) {
  const translations=new Map(),invalid=new Set(),opens=new Set(),closes=new Set(),stack=[];
  const text=typeof raw==='string'?raw:'';
  let cursor=0,previous=null,consumed=true,sawToken=false;
  function invalidate(id) {
    consumed=false;
    if (id!==null) {invalid.add(id);translations.delete(id);}
  }
  for (const match of scanSegmentTokens(text)) {
    sawToken=true;
    const id=Number(match[2]), closing=!!match[1], gap=text.slice(cursor,match.index);
    if (id>=expectedCount || !Number.isSafeInteger(id)) invalidate(id);
    const seen=closing?closes:opens;
    if (seen.has(id)) invalidate(id);
    seen.add(id);
    if (!stack.length && gap.trim()) {invalidate(previous);invalidate(id);}
    if (!closing) {
      if (stack.length) {invalidate(stack.at(-1));invalidate(id);}
      stack.push(id);
    } else {
      const open=stack.pop();
      if (open!==id || !validatePlainTranslation(gap)) {
        invalidate(id);
        if (open!==undefined) invalidate(open);
      } else if (!invalid.has(id) && !stack.length) translations.set(id,gap.trim());
    }
    previous=id;
    cursor=match.index+match[0].length;
  }
  for (const id of stack) invalidate(id);
  if (!sawToken && expectedCount===1 && validatePlainTranslation(text)) translations.set(0,text.trim());
  else if (text.slice(cursor).trim()) invalidate(previous);
  const missingIds=Array.from({length:expectedCount},(_,i)=>i).filter(id=>!translations.has(id));
  return {translations,missingIds,invalidIds:[...invalid],formatValid:consumed && !missingIds.length,fullyConsumed:consumed};
}

const encoder=new TextEncoder();
function splitOversizedText(text,budget) {
  const parts=[];
  let start=0;
  while (start<text.length) {
    if (parts.length>=16) return [];
    let end=start,bytes=0,paragraph=0,sentence=0,space=0;
    for (const char of text.slice(start)) {
      bytes+=encoder.encode(char).length;
      if (bytes>budget) break;
      end+=char.length;
      if (char==='\n') paragraph=end;
      else if (/[.!?。！？]/.test(char)) sentence=end;
      else if (/\s/.test(char)) space=end;
    }
    if (end===start) return [];
    if (end<text.length) end=paragraph || sentence || space || end;
    parts.push(text.slice(start,end));
    start=end;
  }
  return parts;
}

async function translateOperation(r,text,segmentCount) {
  if (!canDispatch(r)) return {};
  return r.limiter.run(async()=>{
    if (!canDispatch(r)) return {};
    const operationId=requestId();
    const poll=()=>ipc(r,'pollTranslationJob',{operationId});
    try {
      let result;
      try {
        result=await ipc(r,'submitTranslationJob',{text,operationId,
          inputFormat:segmentCount?'tagged_v1':'plain',...(segmentCount?{segmentCount}:{})});
      } catch {
        if (!canDispatch(r)) return {};
        result=await poll();
      }
      while (canDispatch(r) && result?.success && ['running','queued'].includes(result.state)) {
        if (!await delay(r,Math.max(500,Math.min(2000,result.pollAfterMs || 1000)))) return {};
        result=await poll().catch(()=>canDispatch(r)?poll():null);
      }
      if (!canDispatch(r)) return {};
      if (fatalCodes.has(result?.errorCode) || result?.scope==='session') {
        terminateRun(r,'failed',fatalCodes.has(result.errorCode)?result.errorCode:'invalid_response');
      }
      return result || {};
    } catch {
      terminateRun(r,'failed','uncertain_job');
      return {};
    } finally {
      if (canDispatch(r)) ipc(r,'releaseTranslationJob',{operationId}).catch(()=>{});
    }
  });
}
async function translateOversized(r,item) {
  const length=encoder.encode(item.text).length;
  const budget=Math.min(Math.ceil(length/2),Math.max(1,(r.snapshot.maxBytes || length+1024)-1024));
  const parts=splitOversizedText(item.text,budget);
  if (parts.length<2) return;
  const results=[];
  for (const part of parts) {
    if (!canDispatch(r)) return;
    if (!part.trim()) {results.push(part);continue;}
    const result=await translateOperation(r,part.trim());
    if (!result.success || !validatePlainTranslation(result.translation)) return;
    results.push(part.replace(part.trim(),()=>result.translation.trim()));
  }
  return results.join('');
}
function chunkArray(items,size) {
  const chunks=[];
  for (let i=0;i<items.length;i+=size) chunks.push(items.slice(i,i+size));
  return chunks;
}
function getFormatRetryChunkSize(count) {
  return count<=4?1:Math.min(MAX_SPLIT_RETRY_BATCH_SIZE,Math.ceil(count/2));
}
async function processBatch(r,batch,depth=0,plain=false) {
  if (!canDispatch(r)) return;
  const text=plain?batch[0].text:encodeTaggedBatch(batch);
  const execute=()=>translateOperation(r,text,plain?undefined:batch.length);
  let result=r.snapshot.maxBytes && encoder.encode(text).length>r.snapshot.maxBytes ?
    {httpStatus:413}:await execute();
  if (!canDispatch(r)) return;
  if (result.errorCode==='overloaded' && result.retryable!==false && await delay(r,OVERLOAD_RETRY_DELAY_MS)) result=await execute();
  if (!canDispatch(r)) return;
  if (result.httpStatus===413 || result.errorCode==='prompt_too_large') {
    if (batch.length===1) {
      const translation=await translateOversized(r,batch[0]);
      if (translation) accept(r,[{...batch[0],translation}]);
      else r.lastFailure='prompt_too_large';
    } else if (depth<2) {
      const chunks=chunkArray(batch,Math.ceil(batch.length/2));
      await Promise.all(chunks.map(chunk=>processBatch(r,chunk,depth+1)));
    }
    return;
  }
  const timeout=result.errorCode==='timeout' || result.httpStatus===504;
  if (!result.success && !timeout) return;
  const parsed=plain ? {translations:validatePlainTranslation(result.translation)?new Map([[0,result.translation.trim()]]):new Map()} :
    parseTaggedBatch(result.translation,batch.length);
  const good=[],missing=[];
  for (const [index,item] of batch.entries()) {
    if (parsed.translations.has(index)) good.push({...item,translation:parsed.translations.get(index)});
    else missing.push(item);
  }
  accept(r,good);
  if (!canDispatch(r) || !missing.length || plain || depth>=2 || (timeout && depth)) return;
  if (depth) return missing;
  const size=getFormatRetryChunkSize(missing.length);
  const remaining=await Promise.all(chunkArray(missing,size).map(chunk=>processBatch(r,chunk,depth+1,chunk.length===1)));
  // Limit the final fallback across the whole original batch, not per child.
  const unresolved=remaining.flatMap(items=>items || []);
  if (canDispatch(r) && unresolved.length<=4) {
    await Promise.all(unresolved.map(item=>processBatch(r,[item],2,true)));
  }
}
function accept(r,items) {
  if (!canDispatch(r) || !items.length) return;
  r.stats.succeeded+=items.length;
  applyTranslationBatch(r,items);
  if (canDispatch(r) && r.snapshot.cachePolicy!=='no-store') {
    const entries=items.filter(item=>!hasSensitiveText(item.text) && !hasSensitiveText(item.translation))
      .map(({text,translation})=>({text,translation}));
    if (entries.length) ipc(r,'storeCachedTranslations',{entries}).catch(()=>{});
  }
}

async function translateEntries(r,entries,dynamic) {
  if (!canDispatch(r)) return;
  const stats=r.stats;
  r.state=dynamic?'translatingDynamic':'translating';
  stats.completedBatches=stats.totalBatches=0;
  r.lastFailure=null;
  notifyPopupProgress();
  const groups=new Map();
  for (const entry of entries) {
    if (!groups.has(entry.text)) groups.set(entry.text,[]);
    groups.get(entry.text).push(entry);
  }
  let cached={};
  if (groups.size && r.trigger!=='retranslate' && !['no-store','refresh'].includes(r.snapshot.cachePolicy)) {
    const result=await ipc(r,'getCachedTranslations',{texts:[...groups.keys()]}).catch(()=>null);
    if (fatalCodes.has(result?.errorCode)) return terminateRun(r,'failed',result.errorCode);
    cached=result?.translations || {};
  }
  if (!canDispatch(r)) return;
  const hits=[],work=[];
  for (const [text,entries] of groups) {
    if (Object.hasOwn(cached,text) && validatePlainTranslation(cached[text])) hits.push({text,entries,translation:cached[text]});
    else work.push({text,entries});
  }
  const batches=buildSmartBatches(work,r.snapshot.batchSize,dynamic);
  const ordered=dynamic?hits:sortWorkItemsByViewport(hits);
  stats.totalBatches=batches.length;
  const prior=stats.succeeded;
  stats.attempted+=work.length;
  if (batches.length) createProgressUI(batches.length,dynamic?IN_PAGE_TEXT.translatingNewContent:IN_PAGE_TEXT.translating);
  let cursor=0;
  async function worker() {
    while (canDispatch(r) && cursor<batches.length) {
      const batch=batches[cursor++];
      await processBatch(r,batch);
      if (!canDispatch(r)) return;
      stats.completedBatches++;
      updateProgressUI(stats.completedBatches,batches.length);
      notifyPopupProgress();
      if (cursor<batches.length) await delay(r,BATCH_DELAY_MS);
    }
  }
  // Start cache misses on the untouched layout, before any cached DOM writes.
  const workers=Array.from({length:Math.min(batches.length,r.snapshot.parallelRequests)},worker);
  applyTranslationBatch(r,ordered,true);
  notifyPopupProgress();
  await Promise.all(workers);
  if (!canDispatch(r)) return;
  const success=stats.succeeded-prior;
  stats.failedCount+=work.length-success;
  if (work.length && !success) return terminateRun(r,'failed',r.lastFailure || 'translation_failed');
  r.state='watching';
  if (work.length>success) {
    removeProgressUI();
    showToast('部分段落未能翻譯，已保留原文。');
  } else if (batches.length) {
    updateProgressUI(batches.length,batches.length,true);
    scheduleProgressRemoval();
  } else if (hits.length) showCompletionNotice(IN_PAGE_TEXT.restoredFromCache(stats.restoredCount));
  notifyPopupProgress();
  scheduleDynamicScan(r);
}

function showOriginalText(event) {
  const target = event.currentTarget || event.target;
  if (!target || target.classList.contains('lm-bilingual')) return;
  const originalText = recordBySpan.get(target)?.text;
  if (!originalText) return;

  clearTimeout(tooltipTimer);
  if (tooltipTarget===target) return;
  hideOriginalText();
  tooltipTarget=target;
  hoverTooltip = document.createElement('div');
  hoverTooltip.id='lm-original-'+requestId();
  hoverTooltip.setAttribute('role','tooltip');
  target.setAttribute('aria-describedby',hoverTooltip.id);
  hoverTooltip.addEventListener('mouseenter',()=>clearTimeout(tooltipTimer));
  hoverTooltip.addEventListener('mouseleave',deferTooltipClose);
  window.addEventListener('keydown',dismissTooltip,true);
  hoverTooltip.className = 'lm-hover-tooltip';
  hoverTooltip.textContent = originalText;
  document.body.appendChild(hoverTooltip);

  const rect = target.getBoundingClientRect();
  const tooltipRect = hoverTooltip.getBoundingClientRect();
  const style = getComputedStyle(hoverTooltip);
  const margin = parseFloat(style.getPropertyValue('--lm-tooltip-margin')) || 0;
  const offset = parseFloat(style.getPropertyValue('--lm-tooltip-offset')) || 0;

  const fitsBelow =
    rect.bottom + offset + tooltipRect.height + margin <= window.innerHeight;
  const top = fitsBelow
    ? rect.bottom + offset
    : Math.max(margin, rect.top - offset - tooltipRect.height);

  const maxLeft = Math.max(margin, window.innerWidth - tooltipRect.width - margin);
  const left = Math.min(Math.max(margin, rect.left), maxLeft);

  hoverTooltip.style.left = `${left}px`;
  hoverTooltip.style.top = `${top}px`;
}

function dismissTooltip(event) {
  if (event.key==='Escape') hideOriginalText();
}
function deferTooltipClose() {
  clearTimeout(tooltipTimer);
  tooltipTimer=setTimeout(()=>{
    if (tooltipTarget && (document.activeElement===tooltipTarget || tooltipTarget.matches(':hover') ||
        hoverTooltip.matches(':hover'))) return;
    hideOriginalText();
  },180);
}
function hideOriginalText() {
  clearTimeout(tooltipTimer);
  if (hoverTooltip) {
    window.removeEventListener('keydown',dismissTooltip,true);
    if (tooltipTarget.getAttribute('aria-describedby')===hoverTooltip.id) tooltipTarget.removeAttribute('aria-describedby');
    tooltipTarget=null;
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
    stop();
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
      activeRun.stats.restoredCount > 0
        ? IN_PAGE_TEXT.completeWithCache(activeRun.stats.restoredCount, activeRun.stats.translatedCount)
        : IN_PAGE_TEXT.complete;
    const header = progressContainer.querySelector('.lm-progress-header span');
    if (header) header.textContent = IN_PAGE_TEXT.done;
  } else {
    progressStatus.textContent =
      activeRun.stats.restoredCount > 0
        ? IN_PAGE_TEXT.batchProgressWithCache(completed, total, activeRun.stats.restoredCount)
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

maybeAutoTranslate();
