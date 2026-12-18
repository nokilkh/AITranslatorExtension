/* Popup UI logic for CLI 網頁翻譯 (AITranslatorExtension). */

const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:8787';
const DEFAULT_ENGINE = 'grok';
const DEFAULT_TARGET_LANGUAGE = 'Traditional Chinese';
const CLI_NAMES = {gpt:'Codex CLI', agy:'Antigravity CLI', grok:'Cursor CLI'};
const CLOUD_NOTICE = '網頁文字會交給 Bridge，所選 CLI 可能再傳送到雲端 AI。請勿翻譯敏感網頁。';

const EFFORT_LABELS = {
  low: 'Low',
  medium: 'Medium',
  high: 'High'
};


document.addEventListener('DOMContentLoaded',async()=>{
  const C=BridgeContract;
  const $=id=>document.getElementById(id);
  const hide=(el,hidden)=>el.classList.toggle('hidden',!!hidden);
  const segmentButtons=[...$('engineControl').querySelectorAll('[data-engine]')];
  const modelSelect=$('modelSelect'), effortSelect=$('effortSelect'), fastToggle=$('fastToggle');
  const bridgeUrl=$('bridgeUrl'), token=$('bridgeAuthToken'), apply=$('applyBridgeBtn');
  const cacheEnabled=$('persistentCacheEnabled'), ttl=$('cacheRetentionDays');
  const auto=$('autoTranslateSite'), scope=$('autoTranslateScope'), exclude=$('excludeCurrentOrigin');
  const statusToast=$('status');
  let statusToastTimer=null;
  let profile=null, paired=false, health=null, cliConfigs={}, activeEngine=DEFAULT_ENGINE;
  let activeTabId, documentId, origin='', pageState={state:'idle',revision:-1};
  let loading=false, connected=false, dirty=false, sequence=0, settingsRevision=0;
  let legacyAuto=false, broad=false, autoEnabled=false, excluded=false;
  let saveQueue=Promise.resolve();
  const ipc=async(action,params={})=>{
    const response=await chrome.runtime.sendMessage({action,...params});
    if (!response?.success) throw response || {};
    return response;
  };
  const tabMessage=(action,data={})=>chrome.tabs.sendMessage(activeTabId,{action,...data},{documentId});
  const errors={
    agy_stream_unsupported:'請更新 AGY 至支援 stream-json 輸入、輸出及 --print-timeout 的版本，再重新偵測。',
    unsafe_cli_capability:'隔離檢查未通過。請檢查沙箱目錄權限或改用已驗證的引擎。',
    auth_rate_limited:'配對失敗次數過多，請等一分鐘，核對擴充功能 ID 與 Token 後再試。',
    cli_output_too_large:'CLI 輸出過大，請減少每批段落數。',
    response_too_large:'Bridge 回應過大，請檢查服務或減少每批段落數。',
    cli_error:'CLI 探測失敗，請檢查安裝及登入狀態，再重新偵測。',
    timeout:'CLI 探測逾時，請稍後重新偵測。',
    overloaded:'Bridge 正忙，請稍後重新偵測。',
    invalid_url:'請輸入本機 HTTP 或遠端 HTTPS 位址，移除帳密、查詢參數及片段。',
    permission_required:'未獲此主機權限，請確認位址後再驗證。',
    origin_denied:'嚴格模式拒絕連線，請將本擴充功能 ID 加入 Bridge 允許清單。',
    origin_required:'請檢查嚴格模式的來源設定。',
    authentication_required:'請在進階設定輸入有效配對 Token，再按「驗證並套用」。',
    invalid_catalog:'模型清單格式有誤，請更新 Bridge 後重新偵測。',
    invalid_model:'請重新偵測模型並選擇可用組合。',
    invalid_fast:'請重新選擇模型的 Fast 設定。',
    bridge_identity_mismatch:'橋接服務或認證設定有變，請核對位址，再按「驗證並套用」。',
    bridge_profile_revoked:'橋接或私隱設定已更改，請重新翻譯。',
    rate_limit:'用量已達上限，請稍後再試。',
    auth_error:'請先登入所選 CLI。',cli_not_found:'找不到所選 CLI，請檢查安裝。',
    no_store_unsupported:'請更新 Bridge 以支援停用快取。',
    prompt_too_large:'內容太長，已保留原文。',uncertain_job:'工作狀態未明，已停止以免重複提交。',
    excluded_origin:'此來源已排除，請先在進階設定解除排除。'
  };
  const describe=(err,fallback)=>Object.hasOwn(errors,err?.errorCode)?errors[err.errorCode]:fallback;

  function option(value,label) {
    const el=document.createElement('option');
    el.value=value;
    el.textContent=label;
    return el;
  }
  function chooseConfig(cli,preferred) {
    const cfg=cli.base_models.some(m=>m.id===preferred?.model)?preferred:cli.default_config;
    const policy=C.getVariantPolicy(cli,cfg.model,cfg.effort);
    const effort=policy.valid?cfg.effort:policy.efforts[0];
    if (effort===undefined) return {model:cfg.model,effort:'',fast:false};
    const {model,fast}=C.normalizeConfig(cli,{...cfg,effort,fast:!!cfg.fast});
    return {model,effort,fast};
  }
  function preference(engine) {
    const cli=health?.clis[engine];
    return cliConfigs[engine] || (cli?.available && cli.default_config) || C.defaults[engine];
  }
  function usable(cli,cfg) {
    if (!cli?.available || !cfg) return false;
    try { C.normalizeConfig(cli,cfg,true); return true; }
    catch { return false; }
  }
  function renderModelControls() {
    const engine=activeEngine;
    const cli=health?.clis[engine];
    const cfg=preference(engine);
    const valid=usable(cli,cfg);
    const policy=cli && C.getVariantPolicy(cli,cfg.model,cfg.effort);
    for (const btn of segmentButtons) {
      const key=btn.dataset.engine;
      const selected=key===engine;
      btn.setAttribute('aria-checked',String(selected));
      btn.tabIndex=selected?0:-1;
      btn.classList.toggle('cli-missing',connected && !health?.clis[key].available);
      btn.title=CLI_NAMES[key];
    }
    $('modelLabel').textContent='模型（'+CLI_NAMES[engine]+'）';
    $('modelControls').className='model-controls '+(engine==='agy'?'cols-2':'cols-3');
    const models=cli?.base_models || [];
    const choices=models.map(m=>option(m.id,m.label));
    if (!valid) {
      const placeholder=option('',cli?.available?'請重新選擇':'暫時無法使用');
      placeholder.disabled=true;
      choices.unshift(placeholder);
    }
    modelSelect.replaceChildren(...choices);
    modelSelect.value=valid?cfg.model:'';
    modelSelect.title=cfg.model;
    modelSelect.disabled=!cli?.available;
    const efforts=policy?.efforts || [cfg.effort];
    effortSelect.replaceChildren(...efforts.map(e=>option(e,EFFORT_LABELS[e] || '—')));
    effortSelect.value=cfg.effort;
    effortSelect.disabled=!valid || efforts.length<2;
    hide(fastToggle,engine==='agy');
    fastToggle.disabled=!valid || !policy?.canToggle;
    fastToggle.setAttribute('aria-checked',String(cfg.fast));
    fastToggle.title=policy?.canToggle?'切換 Fast 模式':cfg.fast?'此組合只支援 Fast':'此組合不支援 Fast';
    const effective=valid?C.normalizeConfig(cli,cfg,true).effectiveModel:cfg.model;
    const badge=$('modelBadge');
    badge.textContent=!valid?'—':engine==='gpt'?cfg.effort+(cfg.fast?' · Fast':''):effective.replace(/^cursor-/,'');
    badge.title=effective;
    const unavailable=$('cliUnavailableHint');
    if (cli?.available) unavailable.textContent='已保留原有偏好。這個組合暫時不可用，請重新偵測或另選模型。';
    else if (cli?.workspace_unavailable) unavailable.textContent='無法建立隔離工作區。請檢查暫存目錄下的沙箱是否由目前帳戶擁有，權限須為 0700。';
    else if (cli?.verification_required) unavailable.textContent='Bridge 只允許已驗證停用工具的引擎。目前三款 CLI 均未通過這項驗證。';
    else unavailable.textContent=describe({errorCode:cli?.availability_code},errors.cli_not_found);
    hide(unavailable,!connected || valid);
    $('modelNotice').textContent=connected && cli?.model_source==='fallback'?'正使用內建清單，未確認帳戶支援。':'';
    const warnings=[];
    if (connected && health.auth.mode==='compatible' && !health.auth.token_required)
      warnings.push('相容模式未要求配對，其他本機程式可能使用你的額度。建議在進階設定查看 strict 配對方法。');
    if (connected && !cli?.tools_disabled_verified)
      warnings.push('未能確認 CLI 已完全停用工具。');
    if (cli?.tool_event_rejected) warnings.push('曾偵測到工具操作，已拒收該回應。');
    $('securityNotice').textContent=warnings.join(' ');
  }

  function renderActionState() {
    const p=pageState, busy=p.isTranslating, watching=p.isWatching && !busy;
    const cli=health?.clis[activeEngine], cfg=preference(activeEngine);
    const unsupported=!cacheEnabled.checked && health && !health.capabilities.cache_no_store;
    const enabled=documentId && !excluded && connected && !loading && !dirty && usable(cli,cfg) && !unsupported;
    const percent=p.totalBatches?Math.min(100,Math.round(100*p.completedBatches/p.totalBatches)):0;
    $('connectionStatus').className='status-pill '+(busy?'translating':loading?'checking':connected?'connected':'error');
    $('statusText').textContent=busy?'翻譯中 '+percent+'%':loading?'連線中…':connected?'已連線':'未連線';
    hide($('offlineBanner'),connected || loading);
    hide($('progressCard'),!busy);
    $('progressTitle').textContent=p.state==='preparing'?'準備翻譯…':p.state==='translatingDynamic'?'正在翻譯新內容…':'正在翻譯網頁內容…';
    $('progressCount').textContent=(p.completedBatches||0)+' / '+(p.totalBatches||0)+' 批';
    $('progressBar').setAttribute('aria-valuenow',String(percent));
    $('progressBarFill').style.width=percent+'%';
    $('progressSubtext').textContent='快取 '+(p.restoredCount||0)+' 段 · 新譯 '+(p.translatedCount||0)+' 段';
    $('sensitiveNotice').textContent=p.sensitiveSkipped?'已略過 '+p.sensitiveSkipped+' 段可能含敏感資料的文字。':'';
    $('watchingNotice').textContent=watching?((p.hasTranslations?'正在監聽新內容':'等待新內容')+
      (p.failedCount?' · '+p.failedCount+' 段未能翻譯':'')):'';
    hide($('translateBtn'),p.hasTranslations || busy || watching);
    $('translateBtn').disabled=!enabled;
    $('translateBtn').textContent=p.state==='failed'?'重新嘗試':'翻譯此網頁';
    hide($('translatingActions'),!p.canStop);
    $('translatingActions').classList.toggle('single-action',!busy);
    $('stopBtn').textContent=watching?'停止監聽':'停止翻譯';
    hide($('restoreDuringBtn'),!busy);
    hide($('translatedActions'),busy || !p.hasTranslations);
    $('retranslateBtn').disabled=!enabled;
    const notice=!documentId?'此頁面無法翻譯，請開啟一般網頁或重新整理。':
      excluded?errors.excluded_origin:unsupported?errors.no_store_unsupported:
      dirty?'橋接設定尚未套用，請先驗證或重新開啟面板。':
      p.state==='failed'?describe(p,'翻譯失敗，請檢查連線後重試。'):
      p.errorCode==='bridge_profile_revoked'?errors.bridge_profile_revoked:
      p.hasTranslations && health && !health.capabilities.cache_refresh?'舊版 Bridge 重新翻譯時仍可能使用記憶體快取。':'';
    $('pageNoticeText').textContent=notice;
    hide($('pageNotice'),!notice);
    if (!p.canStop) $('activeSessionHint').textContent='';
  }
  function applyPageState(next,progress=false) {
    if (!next || !Number.isInteger(next.revision) || next.revision<pageState.revision) return;
    const resumed=pageState.state==='preparing' && next.resumedFrom===pageState.runId;
    if (progress && !resumed && pageState.runId && next.state!=='idle' && next.state!=='preparing' &&
        (pageState.runId!==next.runId || (pageState.sessionId && next.sessionId!==pageState.sessionId))) return;
    if (next.runId!==pageState.runId) $('activeSessionHint').textContent='';
    pageState=next;
    renderActionState();
  }
  chrome.runtime.onMessage.addListener((msg,sender)=>{
    if (msg?.action==='translationProgress' && sender.id===chrome.runtime.id && documentId &&
        sender.tab?.id===activeTabId && sender.documentId===documentId) applyPageState(msg,true);
  });
  function renderConnection() {
    const base=C.normalizeBridgeUrl(profile?.baseUrl);
    $('footerEndpoint').textContent=base.valid?base.hostLabel+base.basePath+(base.isRemote?' · 遠端 Bridge':' · 本機 Bridge'):'尚未驗證橋接服務';
    $('footerEndpoint').title=profile?.baseUrl || '';
    $('pairingStatus').textContent=connected?
      (health.auth.mode==='strict'?'嚴格模式。':'相容模式。')+
      (health.auth.token_required && paired?'本次瀏覽器工作階段已配對。':'Bridge 未要求 Token，來源限制無法驗證本機程式身份。'):'';
    $('forgetBridgeToken').disabled=!paired || loading;
    const draft=C.normalizeBridgeUrl(bridgeUrl.value);
    bridgeUrl.setAttribute('aria-invalid',String(!draft.valid));
    $('remoteBridgeNotice').textContent=!draft.valid?errors.invalid_url:draft.isRemote?
      '網頁文字將傳送至 '+draft.baseUrl+'。請確認你信任這個遠端服務。':'';
    apply.disabled=loading || !draft.valid;
    $('refreshModelsBtn').disabled=$('testConnection').disabled=$('reconnectBtn').disabled=loading;
    $('refreshModelsBtn').classList.toggle('is-spinning',loading);
    renderModelControls();
    renderActionState();
  }
  function onEdit(event) {
    sequence++;
    dirty=true;
    loading=false;
    if (event.currentTarget===bridgeUrl) token.value='';
    $('bridgeFeedback').textContent='';
    ipc('discardBridgeDraft').catch(()=>{});
    renderConnection();
  }
  function savePreferences(patch,nextRun=true) {
    if (nextRun && pageState.canStop) $('activeSessionHint').textContent='新設定會於下一輪翻譯生效。';
    const prefs=structuredClone(patch);
    saveQueue=saveQueue.then(()=>chrome.storage.sync.set(prefs)).catch(()=>{
      connected=false;
      renderActionState();
      showToast('無法儲存設定，請重新開啟面板。','error');
    });
    return saveQueue;
  }
  async function checkConnection({commit=false,refresh=false,feedback=false}={}) {
    const seq=++sequence;
    const candidate=C.normalizeBridgeUrl(bridgeUrl.value);
    loading=true;
    renderConnection();
    try {
      let result;
      if (commit) {
        C.ensure(candidate.valid,'invalid_url');
        if (candidate.isRemote && !window.confirm('網頁文字將傳送至 '+candidate.baseUrl+'，再由該服務處理。確認信任並允許連線？'))
          throw {errorCode:'permission_required'};
        if (candidate.baseUrl.startsWith('https:')) {
          const allowed=await chrome.permissions.request({origins:[candidate.permission]});
          C.ensure(allowed,'permission_required');
        }
        if (seq!==sequence) return;
        result=await ipc('probeBridgeCandidate',{url:candidate.baseUrl,remoteConfirmed:candidate.isRemote,token:token.value,refresh});
      } else result=await ipc('checkBridgeHealth',{refresh});
      if (seq!==sequence) return;
      const validated=C.validateHealth(result.health);
      if (commit) {
        bridgeUrl.disabled=token.disabled=true;
        const confirmAutoRules=!!result.autoRuleCount && window.confirm('現有 '+result.autoRuleCount+
          ' 條網站自動翻譯規則會將文字傳至 '+candidate.baseUrl+'，並可能交給雲端 AI。確認套用到這些網站？');
        if (result.autoRuleCount && !confirmAutoRules) {
          await ipc('discardBridgeDraft');
          $('bridgeFeedback').textContent='已取消切換，網站規則仍沿用原有 Bridge。';
          return;
        }
        const saved=await ipc('commitBridgeCandidate',{validationId:result.validationId,confirmAutoRules});
        if (seq!==sequence) return;
        profile=saved.profile;
        paired=saved.paired;
        bridgeUrl.value=profile.baseUrl;
        token.value='';
        dirty=false;
      }
      health=validated;
      connected=true;
      $('bridgeFeedback').className='settings-note';
      $('bridgeFeedback').textContent=commit?'已驗證並套用。':'';
      if (feedback && seq===sequence) showToast(refresh?'已更新模型清單。':'已驗證現用連線。','success');
    } catch(error) {
      if (seq!==sequence) return;
      if (!commit || !profile) connected=false;
      const message=describe(error,'未能連接，請檢查橋接位址及服務。');
      $('bridgeFeedback').className='settings-note error';
      $('bridgeFeedback').textContent=message+(commit && profile?' 仍沿用 '+profile.baseUrl+'。':'');
      $('offlineHelp').textContent=error?.errorCode==='offline' && !candidate.isRemote?
        '請於 Terminal 執行 bridge/start.sh，再按重新連線。':message;
      if (feedback || commit) showToast(message,'error');
    } finally {
      if (seq===sequence) {
        loading=false;
        token.disabled=bridgeUrl.disabled=false;
        renderConnection();
      }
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

  function selectEngine(key) {
    if (key===activeEngine) return;
    activeEngine=key;
    renderModelControls();
    renderActionState();
    return savePreferences({cliEngine:key});
  }
  function changeConfig(patch) {
    const cli=health?.clis[activeEngine];
    if (!cli?.available) return;
    cliConfigs[activeEngine]=chooseConfig(cli,{...preference(activeEngine),...patch});
    renderModelControls();
    renderActionState();
    return savePreferences({cliConfigs});
  }
  function saveExecutionPreferences() {
    const clamp=(el,max,fallback)=>el.value=String(Math.min(max,Math.max(1,parseInt(el.value,10)||fallback)));
    const parallelRequests=Number(clamp($('parallelRequests'),10,5));
    const batchSize=Number(clamp($('batchSize'),80,40));
    return savePreferences({executionSettings:{parallelRequests,batchSize}});
  }
  async function operation(action) {
    try {
      await saveQueue;
      if (['startTranslation','retranslatePage'].includes(action) && (!connected || dirty || loading || excluded)) return;
      applyPageState(await tabMessage(action));
    } catch { showToast('無法連接此分頁，請重新整理網頁。','error'); }
  }
  function renderPolicy() {
    auto.checked=autoEnabled;
    auto.disabled=scope.disabled=!origin || excluded;
    scope.value=broad?'host':'origin';
    exclude.disabled=$('clearOriginCache').disabled=!origin;
    exclude.checked=excluded;
    $('legacyAutoNotice').textContent=legacyAuto?'舊版自動翻譯設定需要重新確認，請重新勾選。':'';
    ttl.disabled=$('importCache').disabled=!cacheEnabled.checked;
    $('claimLegacy').disabled=!origin || excluded || !profile || !cacheEnabled.checked;
    renderActionState();
  }
  async function updatePolicy(change) {
    let confirmed=false;
    if (change.auto) {
      const site=scope.value==='host'?new URL(origin).hostname+' 所有 HTTP、HTTPS 及連接埠（不包括其他子網域）':origin;
      confirmed=window.confirm(CLOUD_NOTICE+' 每次瀏覽 '+site+' 時都自動傳送文字作翻譯？');
      if (!confirmed) return renderPolicy();
    }
    try {
      const result=await ipc('updateOriginPolicy',{origin,...change,scope:scope.value,confirmed});
      autoEnabled=result.auto;
      excluded=result.excluded;
      broad=result.broad;
      legacyAuto=result.legacyAuto;
    } catch { showToast('無法更新網站設定，請重試。','error'); }
    renderPolicy();
  }
  async function savePrivacy() {
    const seq=++settingsRevision;
    ttl.disabled=!cacheEnabled.checked;
    try {
      await ipc('savePrivacySettings',{persistentCacheEnabled:cacheEnabled.checked,cacheRetentionDays:Number(ttl.value)});
      if (seq===settingsRevision) renderPolicy();
    } catch {
      if (seq!==settingsRevision) return;
      connected=false;
      renderActionState();
      showToast('私隱設定未能儲存，請重新開啟面板。','error');
    }
  }
  async function clearCache(scope) {
    const range={all:'全部網站的新版',origin:origin+' 的',legacy:'全部舊版'}[scope];
    if (!window.confirm('清除'+range+'擴充功能快取？此操作無法復原。')) return;
    try {
      const r=await ipc('clearTranslationCache',{origin,scope,confirmed:true});
      if (scope==='legacy') hide($('legacyCacheControls'),true);
      showToast('已清除 '+r.clearedCount+' 條快取。','success');
    } catch { showToast('未能清除快取，請重試。','error'); }
  }
  async function exportCache(legacy=false) {
    if (!window.confirm('匯出檔案包含完整網頁原文及譯文，可能含有私人內容。請勿隨意分享。確認匯出？')) return;
    try {
      const {payload}=await ipc('exportCachedTranslations',{confirmed:true,legacy});
      const url=URL.createObjectURL(new Blob([JSON.stringify(payload)],{type:'application/json'}));
      try {
        const link=document.createElement('a');
        link.href=url;
        link.download='ai-translator-cache-'+new Date().toISOString().slice(0,10)+'.json';
        link.click();
      } finally { URL.revokeObjectURL(url); }
    } catch { showToast('匯出失敗，請重試。','error'); }
  }
  async function importCache(file,claimLegacy=false) {
    try {
      if (!claimLegacy && (!file || file.size>10*1024*1024)) throw new Error();
      const payload=claimLegacy?undefined:JSON.parse(await file.text());
      const legacy=claimLegacy || payload?.version===1;
      if (legacy && (!profile || !origin || excluded)) return showToast('請先驗證橋接服務並開啟未排除的網站。','error');
      if (legacy && !window.confirm('舊快取沒有來源記錄。確認將全部舊譯文歸屬至 '+origin+' 及 '+profile.baseUrl+'？')) return;
      const r=await ipc('importCachedTranslations',{payload,claimLegacy,confirmed:legacy,origin});
      const summary=r.added || r.updated?'新增 '+r.added+' 條，更新 '+r.updated+' 條':'沒有新增或更新快取';
      showToast(summary+'，略過 '+r.skipped+' 條，因容量限制未保留 '+r.evicted+' 條，移除原有 '+r.existingEvicted+
        ' 條，目前共 '+r.retainedTotal+' 條。','success');
    } catch { showToast('匯入失敗，請使用不超過 10 MiB 的有效快取檔。','error'); }
  }

  async function connectDocument(tab) {
    try {
      const [target]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:()=>location.origin});
      if (!target?.documentId || (target.result && target.result!==origin)) return;
      documentId=target.documentId;
      let status;
      try { status=await tabMessage('getTranslationStatus'); }
      catch {
        const target={tabId:tab.id,documentIds:[documentId]};
        await chrome.scripting.insertCSS({target,files:['content.css']});
        await chrome.scripting.executeScript({target,files:['sensitive-text.js','content.js']});
        status=await tabMessage('getTranslationStatus');
      }
      applyPageState(status);
    } catch { documentId=null; }
  }
  $('translateBtn').disabled=true;
  try {
    const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
    if (tab?.url && /^https?:\/\//.test(tab.url)) {
      const url=new URL(tab.url);
      if (!['chrome.google.com','chromewebstore.google.com'].includes(url.hostname)) {
        activeTabId=tab.id;
        origin=url.origin;
      }
    }
    const data=await ipc('getPopupSettings',{origin});
    const prefs=data.prefs;
    activeEngine=C.engines.includes(prefs.cliEngine)?prefs.cliEngine:DEFAULT_ENGINE;
    cliConfigs={...prefs.cliConfigs};
    profile=data.profile;
    paired=data.paired;
    bridgeUrl.value=profile?.baseUrl || data.candidateUrl || DEFAULT_BRIDGE_URL;
    $('targetLanguage').value=prefs.targetLanguage || DEFAULT_TARGET_LANGUAGE;
    $('skipChinese').checked=prefs.skipChinese!==false;
    $('bilingualMode').checked=!!prefs.bilingualMode;
    $('parallelRequests').value=prefs.executionSettings.parallelRequests;
    $('batchSize').value=prefs.executionSettings.batchSize;
    $('currentOrigin').textContent=origin || '未開啟支援的網頁';
    cacheEnabled.checked=data.privacy.persistentCacheEnabled;
    ttl.value=String(data.privacy.cacheRetentionDays);
    excluded=!!data.excluded;
    broad=!!data.broad;
    autoEnabled=!!data.auto;
    legacyAuto=!!data.legacyAuto;
    hide($('legacyCacheControls'),!data.legacyCount);
    $('legacyCacheNotice').textContent='另有 '+(data.legacyCount || 0)+' 條舊版快取，尚未自動套用。';
    dirty=!profile && !!data.legacyPending;
    renderPolicy();
    if (origin) await connectDocument(tab);
  } catch {
    $('statusText').textContent='未連線';
    return showToast('無法載入設定，請重新開啟面板。','error');
  }
  bridgeUrl.addEventListener('input',onEdit);
  token.addEventListener('input',onEdit);
  apply.addEventListener('click',()=>checkConnection({commit:true}));
  $('forgetBridgeToken').addEventListener('click',async()=>{
    try {
      await ipc('forgetBridgeToken');
      paired=false;
      token.value='';
      connected=false;
      await checkConnection();
    } catch { showToast('未能解除配對，請重試。','error'); }
  });
  const reconnect=refresh=>{
    if (!profile && (dirty || !bridgeUrl.value.startsWith('http://'))) {
      $('advancedSettings').open=true;
      return showToast('請先驗證並套用橋接位址。');
    }
    return checkConnection({refresh,commit:!profile,feedback:true});
  };
  $('reconnectBtn').addEventListener('click',()=>reconnect(false));
  $('testConnection').addEventListener('click',()=>reconnect(false));
  $('refreshModelsBtn').addEventListener('click',()=>reconnect(true));
  modelSelect.addEventListener('change',()=>changeConfig({model:modelSelect.value}));
  effortSelect.addEventListener('change',()=>changeConfig({effort:effortSelect.value}));
  fastToggle.addEventListener('click',()=>changeConfig({fast:!preference(activeEngine).fast}));
  $('targetLanguage').addEventListener('change',()=>savePreferences({targetLanguage:$('targetLanguage').value}));
  $('skipChinese').addEventListener('change',()=>savePreferences({skipChinese:$('skipChinese').checked}));
  $('bilingualMode').addEventListener('change',async()=>{
    const bilingualMode=$('bilingualMode').checked;
    await savePreferences({bilingualMode},false);
    if (documentId) tabMessage('setBilingualMode',{bilingualMode}).catch(()=>{});
  });
  $('parallelRequests').addEventListener('change',saveExecutionPreferences);
  $('batchSize').addEventListener('change',saveExecutionPreferences);
  $('translateBtn').addEventListener('click',()=>operation('startTranslation'));
  $('retranslateBtn').addEventListener('click',()=>operation('retranslatePage'));
  $('stopBtn').addEventListener('click',()=>operation('stopTranslation'));
  for (const btn of [$('restoreBtn'),$('restoreDuringBtn')]) btn.addEventListener('click',()=>operation('restoreTranslation'));
  cacheEnabled.addEventListener('change',savePrivacy);
  ttl.addEventListener('change',savePrivacy);
  auto.addEventListener('change',()=>updatePolicy({auto:auto.checked}));
  scope.addEventListener('change',()=>{if (auto.checked) return updatePolicy({auto:true});});
  exclude.addEventListener('change',()=>updatePolicy({excluded:exclude.checked}));
  $('clearOriginCache').addEventListener('click',()=>clearCache('origin'));
  $('clearAllCache').addEventListener('click',()=>clearCache('all'));
  $('clearLegacy').addEventListener('click',()=>clearCache('legacy'));
  $('exportCache').addEventListener('click',()=>exportCache());
  $('exportLegacy').addEventListener('click',()=>exportCache(true));
  $('claimLegacy').addEventListener('click',()=>importCache(null,true));
  const fileInput=$('importCacheFile');
  $('importCache').addEventListener('click',()=>fileInput.click());
  fileInput.addEventListener('change',()=>{
    const file=fileInput.files[0];
    fileInput.value='';
    if (file) return importCache(file);
  });
  if (profile) await checkConnection();
  else if (!dirty && bridgeUrl.value.startsWith('http://') && C.normalizeBridgeUrl(bridgeUrl.value).isLoopback) {
    await checkConnection({commit:true});
  } else {
    dirty=true;
    $('offlineHelp').textContent='請在進階設定確認橋接位址，按「驗證並套用」。';
    renderConnection();
  }
});
