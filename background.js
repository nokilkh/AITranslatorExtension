// Background service worker for CLI 網頁翻譯 (AITranslatorExtension).
// All destinations, session state and credentials stay in trusted extension contexts.

const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:8787';
const DEFAULT_CLI_ENGINE = 'grok';
const DEFAULT_TARGET_LANGUAGE = 'Traditional Chinese';

const HEALTH_TIMEOUT_MS = 15000;
const SINGLE_TIMEOUT_MS = 120000;
const BATCH_TIMEOUT_MS = 135000;

async function setupContextMenu() {
  try {
    await chrome.contextMenus.removeAll();
  } catch {
    // ignore
  }
  try {
    chrome.contextMenus.create({
      id: 'translatePage',
      title: '翻譯此網頁（CLI 可能傳至雲端）',
      contexts: ['page', 'selection']
    });
  } catch {}
}


importScripts('bridge-contract.js');
importScripts('sensitive-text.js');
const C = BridgeContract;
const {ensure, isUuid, isObject} = C;
const {local, sync, session} = chrome.storage;
const PROMPT_REVISION = 2;
const CACHE_STORAGE_KEY = 'translationCacheV2';
const MAX_CACHE_ENTRIES = 10000;
const MAX_SINGLE_CACHE_ENTRY_BYTES = 16384;
const UTF8_ENCODER = new TextEncoder();
const DAY = 86400000;
const defaults = {cliEngine:DEFAULT_CLI_ENGINE, cliConfigs:{}, targetLanguage:DEFAULT_TARGET_LANGUAGE,
  skipChinese:true, bilingualMode:false, executionSettings:{parallelRequests:5,batchSize:40}, perfDefaultsVersion:2};
const validToken = value => typeof value === 'string' && /^[A-Za-z0-9._~-]{32,256}$/.test(value);
const uuid = () => crypto.randomUUID();
const failure = code => C.normalizeBridgeError(0,{code});
const safeError = e => e?.success === false ? C.normalizeBridgeError(e.httpStatus,{code:e.errorCode,retryable:e.retryable}) : failure('internal_error');
const digest = async text => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',UTF8_ENCODER.encode(text))),
  n=>n.toString(16).padStart(2,'0')).join('');
const authScope = auth => [auth.mode,auth.token_required,auth.allow_no_origin].join('/');
const bridgeNamespace = p => digest(JSON.stringify([p.baseUrl,C.service,p.protocolVersion,p.authScope,p.pairingVersion]));
const MAX_RESPONSE_BYTES = 4*1024*1024;
let profile, credentials, privacy, migration, candidateUrl, validation, ready;
let origins, hosts, legacySites, generation, legacyCount, probeSequence = 0;
let refreshScopes;
const sessions = new Map(), jobs = new Map(), controllers = new Map(), preparing = new Map();
let registryQueue = Promise.resolve();
function serialize(task) {
  const next = registryQueue.then(task);
  registryQueue = next.catch(()=>{});
  return next;
}
function persistRegistry() {
  return session.set({translationSessions:Object.fromEntries(sessions), activeJobs:Object.fromEntries(jobs),
    bridgeCredentials:credentials || null});
}
function pageOrigin(url) {
  try {
    const u = new URL(url);
    if (['http:','https:'].includes(u.protocol) &&
        !['chrome.google.com','chromewebstore.google.com'].includes(u.hostname)) return u.origin;
  } catch {}
  return '';
}
function policy(origin) {
  if (!origin) return {auto:false,excluded:false};
  const hostname = new URL(origin).hostname;
  const excluded = privacy.excludedOrigins.includes(origin);
  const broad = hosts.includes(hostname) && !privacy.autoOptOut?.includes(origin);
  const auto = !excluded && (origins.includes(origin) || broad);
  return {auto,excluded,broad,legacyAuto:!auto && legacySites.includes(hostname)};
}
function execution(settings, upgrade = false) {
  function number(value, old, fallback, max) {
    if (!Number.isInteger(value) || (upgrade && value === old)) return fallback;
    return Math.max(1, Math.min(max,value));
  }
  return {parallelRequests:number(settings?.parallelRequests,3,5,10),batchSize:number(settings?.batchSize,25,40,80)};
}
async function migrateSettingsV3() {
  await Promise.all([local,sync,session].map(area=>area.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'})));
  const prev = await sync.get([...Object.keys(defaults),'bridgeUrl','autoTranslateSites']);
  const state = await local.get(['bridgeProfile','privacySettings','autoTranslateOrigins','autoTranslateHostRules',
    'settingsSchemaVersion','cacheGeneration','cacheRefreshScopes','migrationState','bridgeCandidate','lastCachePurge']);
  const settings = {};
  for (const [key,value] of Object.entries(defaults)) if (prev[key] === undefined) settings[key] = value;
  if ((prev.perfDefaultsVersion || 1)<2) {
    settings.executionSettings = execution(prev.executionSettings,true);
    settings.perfDefaultsVersion = 2;
  }
  if (Object.keys(settings).length) await sync.set(settings);
  profile = state.bridgeProfile;
  const legacy = C.normalizeBridgeUrl(prev.bridgeUrl ?? DEFAULT_BRIDGE_URL);
  candidateUrl = state.bridgeCandidate ?? (legacy.valid ? legacy.baseUrl : '');
  privacy = state.privacySettings || {persistentCacheEnabled:true,cacheRetentionDays:30,excludedOrigins:[],revision:1};
  origins = state.autoTranslateOrigins || [];
  hosts = state.autoTranslateHostRules || [];
  generation = state.cacheGeneration || 1;
  refreshScopes = state.cacheRefreshScopes || [];
  legacySites = Array.isArray(prev.autoTranslateSites) ? prev.autoTranslateSites : [];
  migration = state.migrationState;
  if (state.settingsSchemaVersion !== 3) {
    const old = (await local.get('translationCache')).translationCache;
    migration = {version:3,legacyBridgePending:!profile && (!legacy.valid || legacy.isRemote),
      legacyAutoRulesPending:!!legacySites.length, legacyCachePending:!!old, legacyCount:old ? Object.keys(old).length : 0};
    await local.set({settingsSchemaVersion:3,bridgeCandidate:candidateUrl,migrationState:migration,
      privacySettings:privacy, autoTranslateOrigins:origins, autoTranslateHostRules:hosts, cacheGeneration:generation});
  }
  legacyCount = migration?.legacyCount || 0;
  const saved = await session.get(['translationSessions','activeJobs','bridgeCredentials']);
  const auth = saved.bridgeCredentials;
  credentials = auth?.url === profile?.baseUrl && validToken(auth?.token) && auth.revision === profile?.revision ? auth : null;
  const base=C.normalizeBridgeUrl(profile?.baseUrl);
  const profileValid=base.valid && base.baseUrl===profile.baseUrl && profile.service===C.service &&
    profile.schemaVersion===1 && (!base.isRemote || profile.remoteConfirmed===true) &&
    typeof profile.authScope==='string' && isUuid(profile.pairingVersion) && (!profile.paired || !!credentials) &&
    profile.namespace===await bridgeNamespace(profile);
  for (const [id,s] of Object.entries(saved.translationSessions || {})) {
    const x = s?.snapshot;
    if (!profileValid || !isUuid(id) || id !== s?.sessionId || !isUuid(s.runId) || !Number.isInteger(s.tabId) ||
        !s.documentId || !s.origin || pageOrigin(s.origin)!==s.origin || !profile || !x ||
        x.bridgeUrl!==profile.baseUrl || x.bridgeRevision!==profile.revision || x.bridgeNamespace!==profile.namespace ||
        !['manual','auto','context','retranslate'].includes(s.trigger) || !Number.isSafeInteger(s.verifiedAt) ||
        !['','low','medium','high'].includes(x.effort) || typeof x.fast!=='boolean' || (x.engine==='agy' && x.fast) ||
        typeof x.skipChinese!=='boolean' || !Number.isSafeInteger(x.cacheGeneration) || x.cacheGeneration>generation ||
        typeof x.targetLanguage!=='string' || !x.targetLanguage.trim() || x.targetLanguage.length>128 ||
        !Number.isInteger(x.parallelRequests) || x.parallelRequests<1 || x.parallelRequests>10 ||
        !Number.isInteger(x.batchSize) || x.batchSize<1 || x.batchSize>80 ||
        x.originNamespace!==await digest(s.origin) ||
        !C.engines.includes(x.engine) || !C.isModel(x.engine,x.model) || !C.isModel(x.engine,x.baseModel) ||
        !['jobs-v1','sync'].includes(x.protocol) || (x.protocol==='jobs-v1' && !isUuid(x.bridgeInstanceId)) ||
        !['default','refresh','no-store'].includes(x.cachePolicy) || x.promptRevision!==PROMPT_REVISION ||
        policy(s.origin).excluded || (s.trigger==='auto' && !policy(s.origin).auto) ||
        (!privacy.persistentCacheEnabled && x.cachePolicy!=='no-store')) continue;
    sessions.set(id,{...s,snapshot:Object.freeze(x)});
  }
  for (const [id,j] of Object.entries(saved.activeJobs || {})) {
    if (isUuid(id) && Number.isSafeInteger(j?.expiresAt) && sessions.has(j?.sessionId) && isUuid(j.requestId) && validToken(j.key)) jobs.set(id,j);
  }
  if (privacy.persistentCacheEnabled && Date.now()-(state.lastCachePurge || 0)>=DAY) {
    await purgeExpiredCache();
    await local.set({lastCachePurge:Date.now()});
  }
}
function ensureStorageReady() {
  return ready ||= migrateSettingsV3().catch(()=>{ready=null; throw failure('storage_error');});
}

async function permission(base, confirmed) {
  ensure(base.valid,'invalid_url');
  if (base.isRemote) ensure(confirmed === true,'permission_required');
  ensure(await chrome.permissions.contains({origins:[base.permission]}),'permission_required');
}
async function readResponse(res) {
  const length=Number(res.headers?.get('Content-Length'));
  if (length>MAX_RESPONSE_BYTES) {
    await res.body?.cancel().catch(()=>{});
    throw failure('response_too_large');
  }
  if (!res.body) return null;
  const reader=res.body.getReader(), decoder=new TextDecoder('utf-8',{fatal:true});
  let size=0, text='';
  try {
    while (true) {
      const {value,done}=await reader.read();
      if (done) break;
      size+=value.byteLength;
      if (size>MAX_RESPONSE_BYTES) throw failure('response_too_large');
      text+=decoder.decode(value,{stream:true});
    }
    return JSON.parse(text+decoder.decode());
  } catch(error) {
    await reader.cancel().catch(()=>{});
    if (error?.errorCode==='response_too_large') throw error;
    return null;
  } finally { reader.releaseLock(); }
}
async function request(url, route, {method='GET',body,token,job,timeout=HEALTH_TIMEOUT_MS,refresh=false,s}={}) {
  const endpoint = C.buildEndpoint(url,route,job?.requestId) + (refresh ? '?refresh=1' : '');
  const headers = {};
  if (body) headers['Content-Type']='application/json';
  if (token) headers.Authorization='Bearer '+token;
  if (job) headers['X-Job-Key']=job.key;
  const controller = new AbortController();
  const base=C.normalizeBridgeUrl(url);
  if (s) checkActive(s);
  controllers.set(controller,{s,base});
  const timer = setTimeout(()=>controller.abort(),timeout);
  try {
    ensure(await chrome.permissions.contains({origins:[base.permission]}) && !controller.signal.aborted,'permission_required');
    if (s) checkActive(s);
    const res=await fetch(endpoint,{method,headers,signal:controller.signal,body:body && JSON.stringify(body),
      redirect:'error',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer'});
    const data = res.status===204 ? null : await readResponse(res);
    if (!res.ok) throw C.normalizeBridgeError(res.status,data?.error);
    if (route==='jobs') ensure(res.status===202 && isObject(data),'uncertain_job');
    if (method!=='DELETE') ensure(data !== null,route==='jobs'?'uncertain_job':'invalid_response');
    return data;
  } catch (e) {
    if (s && !sessions.has(s.sessionId)) throw failure('cancelled');
    if (e?.success===false) throw safeError(e);
    throw failure('offline');
  } finally { clearTimeout(timer); controllers.delete(controller); }
}
async function probeBridgeCandidate(req) {
  const seq=++probeSequence;
  validation=null;
  const base=C.normalizeBridgeUrl(req.url);
  const revision=profile?.revision || 0;
  await permission(base,req.remoteConfirmed);
  const token=req.token || (credentials?.url===base.baseUrl ? credentials.token : '');
  ensure(!token || validToken(token),'authentication_required');
  const health=C.validateHealth(await request(base.baseUrl,'health',{token,refresh:req.refresh===true}));
  ensure(!health.auth.token_required || token,'authentication_required');
  const sameEndpoint=profile?.baseUrl===base.baseUrl;
  const reusePairing=sameEndpoint && !req.token && profile.paired===!!token && isUuid(profile.pairingVersion);
  const pairingVersion=reusePairing ? profile.pairingVersion : uuid();
  const next={baseUrl:base.baseUrl,remoteConfirmed:base.isRemote,schemaVersion:1,verifiedAt:Date.now(),
    protocolVersion:health.protocol_version,service:C.service,revision:revision+1,
    authScope:authScope(health.auth),pairingVersion,paired:!!token};
  next.namespace=await bridgeNamespace(next);
  const autoRuleCount=(profile?.baseUrl || candidateUrl)!==base.baseUrl ? origins.length+hosts.length : 0;
  ensure(seq===probeSequence && revision===(profile?.revision || 0),'validation_expired');
  const validationId=uuid();
  validation={validationId,revision,token,expires:Date.now()+60000,seq,next,autoRuleCount,policyRevision:privacy.revision};
  return {validationId,health,autoRuleCount};
}
async function commitBridgeCandidate(req) {
  const v=validation;
  ensure(v && v.validationId===req.validationId && v.revision===(profile?.revision||0)
    && Date.now()<v.expires && v.seq===probeSequence,'validation_expired');
  ensure(v.policyRevision===privacy.revision,'validation_expired');
  ensure(!v.autoRuleCount || req.confirmAutoRules===true,'permission_required');
  validation=null;
  const next=v.next;
  await permission(C.normalizeBridgeUrl(next.baseUrl),next.remoteConfirmed);
  ensure(v.seq===probeSequence,'validation_expired');
  const changed=next.namespace!==profile?.namespace || next.baseUrl!==profile?.baseUrl;
  if (!changed) next.revision=profile.revision;
  const migrated={...migration,legacyBridgePending:false};
  await local.set({bridgeProfile:next,migrationState:migrated,bridgeCandidate:next.baseUrl});
  if (changed) revokeWhere(()=>true,'bridge_profile_revoked');
  migration=migrated;
  profile=next;
  candidateUrl=profile.baseUrl;
  credentials=v.token ? {url:next.baseUrl,token:v.token,revision:next.revision} : null;
  await persistRegistry();
  return {profile,paired:!!credentials};
}
async function forgetToken() {
  ++probeSequence;
  validation=null;
  revokeWhere(()=>true,'bridge_profile_revoked');
  credentials=null;
  await persistRegistry();
  if (profile) {
    const next={...profile,revision:profile.revision+1,pairingVersion:uuid(),paired:false};
    next.namespace=await bridgeNamespace(next);
    await local.set({bridgeProfile:next});
    profile=next;
  }
}
function checkActive(s) {
  ensure(s && sessions.get(s.sessionId)===s,'cancelled');
  ensure(profile?.revision===s.snapshot.bridgeRevision,'bridge_profile_revoked');
  const p=policy(s.origin);
  ensure(!p.excluded,'excluded_origin');
  ensure(s.trigger!=='auto' || p.auto,'auto_revoked');
}
function lookup(req,source) {
  const s=sessions.get(req.sessionId);
  ensure(s && s.runId===req.runId && s.tabId===source.tabId && s.documentId===source.documentId
    && s.origin===source.origin,'cancelled');
  checkActive(s);
  return s;
}
function release(s,op,canContact=true) {
  const job=jobs.get(op);
  if (job?.sessionId!==s.sessionId) return;
  jobs.delete(op);
  if (canContact && s.snapshot.cancelSupported) {
    request(s.snapshot.bridgeUrl,'jobCancel',{method:'DELETE',token:credentials?.token,job,timeout:5000}).catch(()=>{});
  }
}
function revokeWhere(match,reason,notify=true) {
  for (const [id,s] of sessions) {
    if (!match(s)) continue;
    sessions.delete(id);
    for (const [controller,owner] of controllers) if (owner.s===s) controller.abort();
    for (const op of jobs.keys()) release(s,op,reason!=='permission_required');
    if (notify) chrome.tabs.sendMessage(s.tabId,{action:'sessionRevoked',sessionId:id,runId:s.runId,errorCode:reason},
      {documentId:s.documentId}).catch(()=>{});
  }
}
async function verifyProfile(p,refresh=false) {
  ensure(p && p.service===C.service && p.schemaVersion===1,'bridge_profile_revoked');
  const base=C.normalizeBridgeUrl(p.baseUrl);
  ensure(base.valid && base.baseUrl===p.baseUrl,'invalid_url');
  await permission(base,p.remoteConfirmed);
  ensure(profile===p,'bridge_profile_revoked');
  ensure(!p.paired || credentials,'authentication_required');
  const h=C.validateHealth(await request(p.baseUrl,'health',{token:credentials?.token,refresh}));
  if (!p.authScope && p.namespace===await digest(JSON.stringify([p.baseUrl,C.service,p.protocolVersion])) &&
      p.protocolVersion===h.protocol_version && profile===p && (!h.auth.token_required || credentials)) {
    // Upgrade a verified v2 namespace without reusing its unscoped cache.
    const upgraded={...p,authScope:authScope(h.auth),pairingVersion:uuid(),paired:!!credentials};
    upgraded.namespace=await bridgeNamespace(upgraded);
    await serialize(async()=>{
      ensure(profile===p,'bridge_profile_revoked');
      await local.set({bridgeProfile:upgraded});
      Object.assign(p,upgraded);
    });
  }
  ensure(h.protocol_version===p.protocolVersion && p.authScope===authScope(h.auth) && p.namespace===await bridgeNamespace(p)
    && (!h.auth.token_required || credentials) && profile===p,'bridge_identity_mismatch');
  return h;
}
async function beginTranslationSession(req,source) {
  ensure(isUuid(req.runId) && ['auto','manual','context','retranslate'].includes(req.trigger),'invalid_request');
  const checkPolicy=()=>{
    const p=policy(source.origin);
    ensure(!p.excluded,'excluded_origin');
    ensure(req.trigger!=='auto' || p.auto,'auto_revoked');
  };
  checkPolicy();
  preparing.set(source.tabId,req.runId);
  try {
    if (!profile) {
      const base=C.normalizeBridgeUrl(candidateUrl);
      ensure(base.valid && base.isLoopback && !migration.legacyBridgePending,'permission_required');
      const v=await probeBridgeCandidate({url:candidateUrl});
      await serialize(()=>commitBridgeCandidate(v));
    }
    const p=profile;
    const [prefs,h,originNamespace]=await Promise.all([sync.get(Object.keys(defaults)),verifyProfile(p),digest(source.origin)]);
    const engine=prefs.cliEngine;
    ensure(C.engines.includes(engine) && h.clis[engine].available,h.clis[engine]?.availability_code || 'cli_not_found');
    const cfg=C.normalizeConfig(h.clis[engine],prefs.cliConfigs?.[engine] || h.clis[engine].default_config,true);
    ensure(typeof prefs.targetLanguage==='string' && prefs.targetLanguage.length>0 && prefs.targetLanguage.length<=128,'invalid_request');
    return await serialize(async()=>{
      checkPolicy();
      ensure(preparing.get(source.tabId)===req.runId && profile===p,'cancelled');
      const caps=h.capabilities;
      const cachePolicy=!privacy.persistentCacheEnabled?'no-store':req.retranslate || req.trigger==='retranslate'?'refresh':'default';
      ensure(cachePolicy!=='no-store' || caps.cache_no_store,'no_store_unsupported');
      const snapshot=Object.freeze({bridgeUrl:p.baseUrl,bridgeRevision:p.revision,bridgeNamespace:p.namespace,
        bridgeInstanceId:h.instance_id, originNamespace, engine,baseModel:cfg.model,model:cfg.effectiveModel,
        effort:cfg.effort, fast:cfg.fast, targetLanguage:prefs.targetLanguage,skipChinese:prefs.skipChinese!==false,
        ...execution(prefs.executionSettings),protocol:caps.jobs_v1?'jobs-v1':'sync',cachePolicy,cacheGeneration:generation,
        promptRevision:PROMPT_REVISION, cancelSupported:caps.job_cancel, refreshSupported:caps.cache_refresh,
        taggedSupported:caps.tagged_batch_v1, timeoutMs:Math.min(600000,(h.timeout_sec || 120)*1000),
        maxBytes:engine==='agy'?h.limits?.agy_max_prompt_bytes:h.limits?.max_body_bytes});
      const sessionId=uuid();
      const s={...source,sessionId,runId:req.runId,trigger:req.trigger,snapshot,verifiedAt:Date.now()};
      revokeWhere(old=>old.tabId===source.tabId,'cancelled',false);
      sessions.set(sessionId,s);
      await persistRegistry();
      const {parallelRequests,batchSize,skipChinese,targetLanguage,maxBytes}=snapshot;
      return {sessionId,runId:req.runId,snapshot:{parallelRequests,batchSize,skipChinese,targetLanguage,
        bilingualMode:!!prefs.bilingualMode,cachePolicy,maxBytes,refreshSupported:caps.cache_refresh}};
    });
  } finally {
    if (preparing.get(source.tabId)===req.runId) preparing.delete(source.tabId);
  }
}

function utf8ByteLength(str) {
  return UTF8_ENCODER.encode(str).length;
}

function isOversizedCacheItem(key, translation) {
  return utf8ByteLength(key) + utf8ByteLength(translation) > MAX_SINGLE_CACHE_ENTRY_BYTES;
}

function trimCacheEntries(cache, limit) {
  const keys = Object.keys(cache);
  if (keys.length <= limit) return;
  keys.sort((a, b) => ((cache[a] && cache[a].ts) || 0) - ((cache[b] && cache[b].ts) || 0));
  for (const key of keys.slice(0, keys.length - limit)) {
    delete cache[key];
  }
}

async function persistCacheWithQuotaFallback(cache) {
  trimCacheEntries(cache, MAX_CACHE_ENTRIES);
  while (true) {
    try {
      await chrome.storage.local.set({ [CACHE_STORAGE_KEY]: cache });
      return Object.keys(cache).length;
    } catch (error) {
      const msg = String((error && error.message) || error || '');
      const keys = Object.keys(cache);
      if (/quota/i.test(msg) && keys.length > 0) {
        const nextLimit = keys.length === 1 ? 0 : Math.floor(keys.length * 0.75);
        trimCacheEntries(cache, nextLimit);
        continue;
      }
      throw error;
    }
  }
}


async function recheck(s) {
  const x=s.snapshot;
  await permission(C.normalizeBridgeUrl(x.bridgeUrl),profile.remoteConfirmed);
  checkActive(s);
  if (Date.now()-s.verifiedAt<60000) return;
  const h=await verifyProfile(profile);
  checkActive(s);
  ensure(h.instance_id===x.bridgeInstanceId && (x.cachePolicy!=='no-store'||h.capabilities.cache_no_store),
    'bridge_identity_mismatch');
  ensure(h.clis[x.engine].available,h.clis[x.engine].availability_code || 'cli_not_found');
  const cfg=C.normalizeConfig(h.clis[x.engine],{model:x.baseModel,effort:x.effort,fast:x.fast},true);
  ensure(cfg.effectiveModel===x.model,'invalid_model');
  s.verifiedAt=Date.now();
}

function completionBody(x,req) {
  const tagged=req.inputFormat==='tagged_v1';
  ensure((tagged || req.inputFormat==='plain') && typeof req.text==='string' && req.text.trim(),'invalid_request');
  ensure(!hasSensitiveText(req.text) && !hasSensitiveText(x.targetLanguage),'sensitive_content');
  if (tagged) ensure(Number.isInteger(req.segmentCount) && req.segmentCount>0 && req.segmentCount<=80,'invalid_request');
  const instruction=tagged ?
    'Translate each <<<id>>>text<<</id>>> segment to '+x.targetLanguage+'. Output ONLY the matching <<<id>>>translation<<</id>>> segments.' :
    'Translate to '+x.targetLanguage+'. Output ONLY the translation.';
  const body={cache_scope:x.bridgeNamespace,engine:x.engine,model:x.engine+'/'+x.model,reasoning_effort:x.effort,fast:x.fast,stream:false,
    messages:[{role:'system',content:instruction},{role:'user',content:req.text}],temperature:0.3};
  if (x.taggedSupported && tagged) Object.assign(body,{input_format:'tagged_v1',segment_count:req.segmentCount});
  if (x.cachePolicy==='no-store') body.cache_policy='no-store';
  else if (x.refreshSupported && (x.cachePolicy==='refresh' || refreshScopes.includes('*') || refreshScopes.includes(x.originNamespace)))
    body.cache_policy='refresh';
  return body;
}
function ownedJob(s,op) {
  const job=jobs.get(op);
  ensure(job && job.sessionId===s.sessionId,'job_not_found');
  return job;
}
async function pollJob(s,op) {
  const job=ownedJob(s,op);
  ensure(Date.now()<job.expiresAt,'uncertain_job');
  let data;
  try {
    data=await request(s.snapshot.bridgeUrl,'jobStatus',{job,timeout:8000,s,token:credentials?.token});
  } catch (error) {
    checkActive(s);
    // Only an explicit failed terminal state can authorize a new operation.
    // Transient GET failures keep polling the original job up to its deadline.
    if (['offline','overloaded','timeout','request_timeout','network_error'].includes(error.errorCode))
      return {state:'running',pollAfterMs:1500};
    throw error.scope==='session' ? error : failure('uncertain_job');
  }
  checkActive(s);
  return C.validateJobResponse(data,job.requestId,s.snapshot.bridgeInstanceId);
}
async function submitJob(s,req) {
  const x=s.snapshot, op=req.operationId;
  ensure(isUuid(op),'invalid_request');
  if (jobs.has(op)) return pollJob(s,op);
  await recheck(s);
  checkActive(s);
  const body=completionBody(x,req);
  if (x.protocol==='jobs-v1' && !s.legacy) {
    const key=btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))))
      .replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');
    const job={key,requestId:uuid(),sessionId:s.sessionId,expiresAt:Date.now()+x.timeoutMs+15000};
    await serialize(async()=>{
      checkActive(s);
      ensure(!jobs.has(op),'request_id_conflict');
      jobs.set(op,job);
      await persistRegistry();
    });
    checkActive(s);
    let data;
    try {
      data=await request(x.bridgeUrl,'jobs',{method:'POST',body:{...body,request_id:job.requestId},job,
        timeout:10000,token:credentials?.token,s});
    } catch(e) {
      checkActive(s);
      if (['offline','uncertain_job'].includes(e.errorCode)) {
        // Never replay an ambiguous POST. GET by the persisted ID, even after a worker restart.
        return pollJob(s,op);
      }
      if (![404,405,501].includes(e.httpStatus) || e.errorCode!=='not_found') throw e;
      await serialize(()=>{
        checkActive(s);
        jobs.delete(op);
        s.legacy=true;
        return persistRegistry();
      });
    }
    if (data!==undefined) {
      checkActive(s);
      return C.validateJobResponse(data,job.requestId,x.bridgeInstanceId);
    }
  }
  checkActive(s);
  const data=await request(x.bridgeUrl,'completion',{method:'POST',body,s,token:credentials?.token,
    timeout:req.inputFormat==='plain'?SINGLE_TIMEOUT_MS:BATCH_TIMEOUT_MS});
  checkActive(s);
  return {state:'succeeded',translation:C.validateCompletionResponse(data)};
}

async function updateOriginPolicy(req) {
  const {origin}=req;
  ensure(origin && pageOrigin(origin)===origin,'invalid_request');
  const hostname=new URL(origin).hostname;
  const change=(list,value,on)=>on ? [...new Set([...list,value])] : list.filter(x=>x!==value);
  const next={...privacy,revision:privacy.revision+1};
  let exact=origins, broad=hosts;
  if (typeof req.excluded==='boolean') next.excludedOrigins=change(next.excludedOrigins,origin,req.excluded);
  if (req.excluded) {
    exact=change(exact,origin,false);
    if (hosts.includes(hostname)) next.autoOptOut=change(next.autoOptOut || [],origin,true);
  } else if (typeof req.auto==='boolean') {
    next.autoOptOut=change(next.autoOptOut || [],origin,false);
    const enabled=req.auto===true && !next.excludedOrigins.includes(origin);
    const expand=enabled && req.scope==='host';
    ensure(!expand || req.confirmed===true,'permission_required');
    exact=change(exact,origin,enabled && !expand);
    broad=change(broad,hostname,expand);
  }
  await local.set({privacySettings:next,autoTranslateOrigins:exact,autoTranslateHostRules:broad});
  privacy=next;origins=exact;hosts=broad;
  revokeWhere(s=>policy(s.origin).excluded,'excluded_origin');
  revokeWhere(s=>s.trigger==='auto'&&!policy(s.origin).auto,'auto_revoked');
  await persistRegistry();
  return policy(origin);
}
async function savePrivacySettings(req) {
  ensure(typeof req.persistentCacheEnabled==='boolean' && [0,1,7,30,90].includes(req.cacheRetentionDays),'invalid_request');
  const next={...privacy,persistentCacheEnabled:req.persistentCacheEnabled,cacheRetentionDays:req.cacheRetentionDays,
    revision:privacy.revision+1};
  const nextGen=generation+Number(privacy.persistentCacheEnabled!==next.persistentCacheEnabled);
  await local.set({privacySettings:next,cacheGeneration:nextGen});
  generation=nextGen;
  privacy=next;
  if (!privacy.persistentCacheEnabled) {
    revokeWhere(s=>s.snapshot.cachePolicy!=='no-store','bridge_profile_revoked');
    memoryCache=null;
    await persistRegistry();
  } else await purgeExpiredCache();
  return {privacy};
}

// All cache mutations share the registry's write queue. Pending batches from the
// same task are combined, then checked against the generation at flush time.
let memoryCache=null;
const pendingCacheWrites=[];
let pendingCacheFlush=null;
function cacheKey(x,text) {
  return JSON.stringify([2,x.bridgeNamespace,x.promptRevision,x.originNamespace,x.engine,x.model,x.effort,
    x.fast,x.targetLanguage,text]);
}
function expired(ts) {
  return privacy.cacheRetentionDays>0 && ts < Date.now()-privacy.cacheRetentionDays*DAY;
}
function validTranslation(text) {
  return typeof text==='string' && text.trim() && !/<<|>>|<\s*\/?\s*\d+\s*>/.test(text);
}
function canonicalEntry(key,value,legacyPrefix) {
  if (!isObject(value) || !Number.isSafeInteger(value.ts) || value.ts<0 || expired(value.ts) ||
      !validTranslation(value.translation) || isOversizedCacheItem(key,value.translation)) return;
  let t;
  try { t=JSON.parse(key); } catch { return; }
  if (!Array.isArray(t)) return;
  if (legacyPrefix && t.length===6) t=[...legacyPrefix,...t];
  else if (legacyPrefix || t.length!==10) return;
  const [version,bridge,revision,origin,engine,model,effort,fast,language,text]=t;
  if (version!==2 || ![bridge,origin].every(v=>typeof v==='string' && /^[0-9a-f]{64}$/.test(v))
      || !Number.isSafeInteger(revision) || revision<=0 || !C.engines.includes(engine) || !C.isModel(engine,model)
      || !['','low','medium','high'].includes(effort) || typeof fast!=='boolean' || (engine==='agy' && fast)
      || typeof language!=='string' || !language.trim() || language.length>128 || typeof text!=='string' || !text.trim()) return;
  const canonical=JSON.stringify(t);
  if (isOversizedCacheItem(canonical,value.translation) || [text,language,value.translation].some(hasSensitiveText)) return;
  return [canonical,{translation:value.translation,ts:Math.min(Date.now(),value.ts)}];
}
async function loadCache() {
  if (!memoryCache) {
    const data=(await local.get(CACHE_STORAGE_KEY))[CACHE_STORAGE_KEY] || {};
    memoryCache=Object.assign(Object.create(null),data);
  }
  return memoryCache;
}
async function saveCache(data) {
  await persistCacheWithQuotaFallback(data);
  memoryCache=data;
}
async function purgeExpiredCache() {
  const data=await loadCache();
  const clean=Object.create(null);
  for (const [key,value] of Object.entries(data)) {
    const entry=canonicalEntry(key,value);
    if (entry && (!clean[entry[0]] || clean[entry[0]].ts<entry[1].ts)) clean[entry[0]]=entry[1];
  }
  if (Object.keys(data).length!==Object.keys(clean).length || Object.keys(clean).some(k=>clean[k].ts!==data[k]?.ts))
    await saveCache(clean);
  return clean===memoryCache ? Object.assign(Object.create(null),clean) : clean;
}
function cacheAllowed(s) {
  return sessions.has(s.sessionId) && s.snapshot.cacheGeneration===generation && privacy.persistentCacheEnabled
    && !policy(s.origin).excluded && s.snapshot.cachePolicy!=='no-store';
}
async function getCachedTranslations(s,texts) {
  const translations=Object.create(null);
  if (cacheAllowed(s) && s.snapshot.cachePolicy==='default' && Array.isArray(texts)) {
    const data=await loadCache();
    for (const text of texts) {
      const key=cacheKey(s.snapshot,text);
      if (Object.hasOwn(data,key) && canonicalEntry(key,data[key])) translations[text]=data[key].translation;
    }
  }
  return {translations};
}
function storeCachedTranslations(s,entries) {
  if (!cacheAllowed(s) || !Array.isArray(entries)) return;
  pendingCacheWrites.push({s,entries});
  if (!pendingCacheFlush) pendingCacheFlush=serialize(async()=>{
    const writes=pendingCacheWrites.splice(0);
    pendingCacheFlush=null;
    if (!writes.some(w=>cacheAllowed(w.s))) return;
    const merged=await purgeExpiredCache();
    for (const w of writes) if (cacheAllowed(w.s)) {
      for (const item of w.entries) {
        const entry=canonicalEntry(cacheKey(w.s.snapshot,item?.text),{translation:item?.translation,ts:Date.now()});
        if (entry) merged[entry[0]]=entry[1];
      }
    }
    await saveCache(merged);
  });
  return pendingCacheFlush;
}
async function clearTranslationCache(req) {
  ensure(req.confirmed===true && ['origin','all','legacy'].includes(req.scope),'invalid_request');
  if (req.scope==='legacy') {
    const clearedCount=legacyCount;
    await local.remove('translationCache');
    legacyCount=0;
    migration={...migration,legacyCachePending:false,legacyCount};
    await local.set({migrationState:migration});
    return {clearedCount};
  }
  if (req.scope==='origin') ensure(req.origin && req.origin===pageOrigin(req.origin),'invalid_request');
  const namespace=req.scope==='origin'?await digest(req.origin):null;
  const data=await loadCache();
  const next=Object.create(null);
  if (namespace) for (const [k,v] of Object.entries(data)) {
    try { if (JSON.parse(k)[3]!==namespace) next[k]=v; } catch { next[k]=v; }
  }
  // Bridge v2 has no scoped purge. Bypass pre-clear LRU hits only for the cleared scopes.
  const scopes=namespace && !refreshScopes.includes('*') ? [...new Set([...refreshScopes,namespace])] : ['*'];
  await local.set({[CACHE_STORAGE_KEY]:next,cacheGeneration:generation+1,cacheRefreshScopes:scopes});
  refreshScopes=scopes;
  generation++;
  memoryCache=next;
  return {clearedCount:Object.keys(data).length-Object.keys(next).length};
}
async function exportCachedTranslations(req) {
  ensure(req.confirmed===true,'invalid_request');
  const legacy=req.legacy===true;
  const translationCache=legacy?(await local.get('translationCache')).translationCache:await purgeExpiredCache();
  return {payload:{format:'ai-translator-cache',version:legacy?1:2,exportedAt:new Date().toISOString(),translationCache}};
}
async function importCachedTranslations(req) {
  ensure(privacy.persistentCacheEnabled,'invalid_request');
  const data=req.claimLegacy ? (await exportCachedTranslations({...req,legacy:true})).payload : req.payload;
  ensure(data?.format==='ai-translator-cache' && [1,2].includes(data.version) && isObject(data.translationCache)
    && utf8ByteLength(JSON.stringify(data))<=10*1024*1024,'invalid_request');
  let prefix;
  if (data.version===1) {
    ensure(req.confirmed===true && profile && req.origin && req.origin===pageOrigin(req.origin) &&
      !policy(req.origin).excluded,'legacy_confirmation');
    prefix=[2,profile.namespace,PROMPT_REVISION,await digest(req.origin)];
  }
  const previous=await loadCache();
  const merged=await purgeExpiredCache();
  const selected=new Set();
  const excluded=new Set(await Promise.all(privacy.excludedOrigins.map(digest)));
  const inputs=Object.entries(data.translationCache);
  for (const [key,value] of inputs) {
    const entry=canonicalEntry(key,value,prefix);
    if (!entry) continue;
    const [k,v]=entry;
    if (excluded.has(JSON.parse(k)[3]) || merged[k]?.ts>=v.ts) continue;
    merged[k]=v;
    selected.add(k);
  }
  await saveCache(merged);
  let added=0,updated=0,evicted=0;
  for (const k of selected) {
    if (!Object.hasOwn(merged,k)) evicted++;
    else if (Object.hasOwn(previous,k)) updated++;
    else added++;
  }
  return {received:inputs.length,added,updated,evicted,skipped:inputs.length-selected.size,
    existingEvicted:Object.keys(previous).filter(k=>!Object.hasOwn(merged,k) && !expired(previous[k].ts)).length,
    retainedTotal:Object.keys(merged).length};
}

async function popupAction(req) {
  switch (req.action) {
    case 'getPopupSettings': return {prefs:await sync.get(Object.keys(defaults)),profile,candidateUrl,privacy,
      paired:!!credentials,legacyCount,legacyPending:migration.legacyBridgePending, ...policy(pageOrigin(req.origin))};
    case 'checkBridgeHealth': return {health:await verifyProfile(profile,req.refresh===true)};
    case 'discardBridgeDraft': ++probeSequence; validation=null; return;
    case 'probeBridgeCandidate': return probeBridgeCandidate(req);
    case 'commitBridgeCandidate': return serialize(()=>commitBridgeCandidate(req));
    case 'forgetBridgeToken': return serialize(forgetToken);
    case 'updateOriginPolicy': return serialize(()=>updateOriginPolicy(req));
    case 'savePrivacySettings': return serialize(()=>savePrivacySettings(req));
    case 'clearTranslationCache': return serialize(()=>clearTranslationCache(req));
    case 'exportCachedTranslations': return serialize(()=>exportCachedTranslations(req));
    case 'importCachedTranslations': return serialize(()=>importCachedTranslations(req));
    default: throw failure('invalid_request');
  }
}
async function handle(req,sender) {
  ensure(sender.id===chrome.runtime.id && isObject(req),'origin_denied');
  await ensureStorageReady();
  if (sender.url===chrome.runtime.getURL('popup.html')) return popupAction(req);
  const origin=pageOrigin(sender.url);
  ensure(origin && (!sender.origin || origin===sender.origin) && Number.isInteger(sender.tab?.id) &&
    sender.tab.id>=0 && sender.frameId===0 && typeof sender.documentId==='string' && sender.documentId,'origin_denied');
  const source={origin,tabId:sender.tab.id,documentId:sender.documentId};
  if (req.action==='getAutoTranslationPolicy') return policy(origin);
  if (req.action==='beginTranslationSession') return beginTranslationSession(req,source);
  const s=lookup(req,source);
  switch(req.action) {
    case 'cancelTranslationSession':
      revokeWhere(old=>old===s,'cancelled',false);
      return serialize(persistRegistry);
    case 'releaseTranslationJob':
      try {
        await permission(C.normalizeBridgeUrl(s.snapshot.bridgeUrl),profile.remoteConfirmed);
        checkActive(s);
        release(s,req.operationId);
      } catch (error) {
        if (error.errorCode==='permission_required') revokeWhere(old=>old===s,'permission_required');
        throw error;
      } finally { await serialize(persistRegistry); }
      return;
    case 'getCachedTranslations': return serialize(()=>getCachedTranslations(s,req.texts));
    case 'storeCachedTranslations': return storeCachedTranslations(s,req.entries);
    case 'submitTranslationJob':
    case 'pollTranslationJob':
      try {
        return await (req.action==='submitTranslationJob'?submitJob(s,req):pollJob(s,req.operationId));
      } catch (e) {
        const error=safeError(e);
        if (error.scope==='session') {
          revokeWhere(old=>old===s,error.errorCode);
          await serialize(persistRegistry);
        }
        throw error;
      }
    default: throw failure('invalid_request');
  }
}
chrome.runtime.onMessage.addListener((req,sender,respond)=>{
  if (req?.action==='translationProgress') return false;
  handle(req,sender).then(data=>respond({success:true,...data}),error=>respond(safeError(error)));
  return true;
});
chrome.runtime.onInstalled.addListener(()=>Promise.all([ensureStorageReady(),setupContextMenu()]).catch(()=>{}));
function cancelTab(tabId) {
  preparing.delete(tabId);
  ensureStorageReady().then(()=>{
    revokeWhere(s=>s.tabId===tabId,'cancelled');
    return serialize(persistRegistry);
  }).catch(()=>{});
}
function coversHost(pattern,base) {
  if (!base?.valid) return false;
  if (pattern==='<all_urls>') return true;
  const match=/^(\*|https?):\/\/([^/]+)\//.exec(pattern);
  if (!match || (match[1]!=='*' && !base.permission.startsWith(match[1]+':'))) return false;
  const host=new URL(base.origin).hostname;
  return match[2]==='*' || match[2]===host || (match[2].startsWith('*.') &&
    (host===match[2].slice(2) || host.endsWith(match[2].slice(1))));
}
chrome.permissions.onRemoved.addListener(({origins:removed=[]})=>{
  if (!removed.length) return;
  const affected=base=>removed.some(pattern=>coversHost(pattern,base));
  for (const [controller,{base}] of controllers) if (affected(base)) controller.abort();
  ++probeSequence;
  validation=null;
  return ensureStorageReady().then(()=>{
    if (!affected(C.normalizeBridgeUrl(profile?.baseUrl))) return;
    preparing.clear();
    revokeWhere(()=>true,'permission_required');
    credentials=null;
    return serialize(persistRegistry);
  }).catch(()=>{});
});
chrome.tabs.onRemoved.addListener(cancelTab);
chrome.tabs.onUpdated.addListener((id,change)=>{ if (change.status==='loading') cancelTab(id); });

chrome.contextMenus.onClicked.addListener(async(info,tab)=>{
  if (info.menuItemId!=='translatePage' || !pageOrigin(tab?.url)) return;
  try {
    const tabId=tab.id;
    const [{documentId}]=await chrome.scripting.executeScript({target:{tabId},func:()=>true});
    const target={tabId,documentIds:[documentId]};
    try { await chrome.tabs.sendMessage(tabId,{action:'ping'},{documentId}); }
    catch {
      await chrome.scripting.insertCSS({target,files:['content.css']});
      await chrome.scripting.executeScript({target,files:['sensitive-text.js','content.js']});
    }
    await chrome.tabs.sendMessage(tabId,{action:'toggleTranslation'},{documentId});
  } catch { /* Restricted or navigated document. */ }
});
