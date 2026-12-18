// Shared by the service worker and popup. Never injected into the page.
(() => {
  'use strict';
  const defaults = {
    gpt: { model: 'gpt-6.3-astra', effort: 'low', fast: false },
    agy: { model: 'gemini-4-neon', effort: 'low', fast: false },
    grok: { model: 'grok-4.7', effort: 'low', fast: true }
  };
  const service = 'ai-translator-cli-bridge';
  const engines = Object.freeze(['gpt', 'agy', 'grok']);
  const levels = ['low', 'medium', 'high'];
  const isObject = x => x !== null && typeof x === 'object' && !Array.isArray(x);
  const isUuid = x => typeof x === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(x);
  const isModel = (engine, x) => typeof x === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$/.test(x)
    && (engine !== 'grok' || /^(?:cursor-)?grok-[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(x));
  const isLabel = x => typeof x === 'string' && x.trim().length && x.length <= 128 && !/[\x00-\x1f\x7f<>]/.test(x);
  const isBool = x => typeof x === 'boolean';
  const validLevels = a => Array.isArray(a) && new Set(a).size === a.length && a.every(e => levels.includes(e));
  const fatal = new Set(['auth_rate_limited','agy_stream_unsupported','cli_output_too_large','response_too_large',
    'authentication_required','origin_denied','origin_required','auth_error','invalid_model',
    'invalid_effort','invalid_fast','rate_limit','cli_not_found','unsafe_cli_capability','bridge_identity_mismatch',
    'bridge_profile_revoked','cancelled','job_expired','job_not_found','request_id_conflict','uncertain_job',
    'excluded_origin','no_store_unsupported','permission_required','auto_revoked','invalid_catalog']);
  const retry = new Set(['overloaded','timeout','network_error','request_timeout','empty_output','cli_error']);
  const known = new Set([...fatal, ...retry, 'body_too_large','prompt_too_large','not_found','invalid_request',
    'internal_error','sensitive_content','unsupported_media_type','offline','invalid_response','storage_error','validation_expired','invalid_url','legacy_confirmation']);
  function normalizeBridgeError(status, error) {
    const httpStatus = Number.isInteger(status) && status >= 400 && status < 600 ? status : 0;
    const forced = {401:'authentication_required',403:'origin_denied',429:error?.code==='auth_rate_limited'?'auth_rate_limited':'rate_limit'}[httpStatus];
    const errorCode = forced || (known.has(error?.code) ? error.code :
      ({413:'prompt_too_large',503:'overloaded',504:'timeout'}[httpStatus] || 'invalid_response'));
    return {success:false, errorCode, httpStatus, retryable:retry.has(errorCode) && error?.retryable !== false,
      scope:fatal.has(errorCode) ? 'session' : 'operation', messageKey:errorCode};
  }
  function ensure(condition, code = 'invalid_catalog') {
    if (!condition) throw normalizeBridgeError(0, {code});
  }

  function normalizeBridgeUrl(raw) {
    const invalid = {valid:false};
    if (typeof raw !== 'string' || raw.length > 2048 || /[\s\x00-\x1f\x7f\\?#]/.test(raw)) return invalid;
    const parts = /^https?:\/\/([^/]+)(\/.*)?$/i.exec(raw);
    if (!parts || /[@%]/.test(parts[1]) || parts[1].endsWith(':')) return invalid;
    const path = parts[2] || '';
    if (/\/\/|%(?:2e|2f|5c|25|0[0-9a-f]|1[0-9a-f]|7f)|(?:^|\/)\.{1,2}(?:\/|$)|%(?![a-f\d]{2})/i.test(path)) return invalid;
    try {
      const u = new URL(raw);
      const host = parts[1].replace(/:\d+$/, '').toLowerCase();
      if (!host || host !== u.hostname || host.endsWith('.') || host.includes('..')) return invalid;
      const isLoopback = ['localhost','127.0.0.1','[::1]'].includes(host);
      if (u.protocol === 'http:' && !isLoopback) return invalid;
      const basePath = u.pathname.replace(/\/$/, '').replace(/\/v1(?:\/chat\/completions)?$/, '');
      if (/\/(?:v1|chat\/completions|health)(?:\/|$)/i.test(basePath)) return invalid;
      return {valid:true, baseUrl:u.origin + basePath, origin:u.origin, basePath, hostLabel:u.host,
        isLoopback, isRemote:!isLoopback, permission:u.protocol + '//' + u.hostname + '/*'};
    } catch { return invalid; }
  }

  function buildEndpoint(raw, route, jobId) {
    const base = normalizeBridgeUrl(raw);
    const routes = {health:'/health', models:'/v1/models', completion:'/v1/chat/completions',
      jobs:'/v1/jobs', jobStatus:'/v1/jobs/', jobCancel:'/v1/jobs/'};
    ensure(base.valid && Object.hasOwn(routes, route), 'invalid_url');
    const byId = route === 'jobStatus' || route === 'jobCancel';
    ensure(!byId || isUuid(jobId), 'invalid_request');
    const url = new URL(base.origin);
    url.pathname = base.basePath + routes[route] + (byId ? jobId : '');
    return url.href;
  }

  function getVariantPolicy(cli, model, effort) {
    const base = cli.base_models.find(b => b.id === model);
    const variants = cli.models.filter(m => m.base_model === model);
    const gpt = cli.id === 'gpt';
    const efforts = gpt ? base?.efforts || [] : ['', ...levels].filter(e => variants.some(v => v.effort === e));
    const matching = variants.filter(v => gpt || v.effort === effort);
    const fast = gpt ? base?.supports_fast : matching.some(v => v.fast);
    const normal = gpt || matching.some(v => !v.fast);
    return {efforts, valid:!!base && efforts.includes(effort) && matching.length > 0,
      canToggle:!!fast && normal, forcedFast:!!fast && !normal, matching};
  }

  function normalizeConfig(cli, config, strict = false) {
    ensure(isObject(config), 'invalid_model');
    let {model, effort, fast} = config;
    if (model === 'default') model = cli.default_config.model;
    const base = cli.base_models.find(b=>b.id===model) ||
      (cli.id==='grok' && cli.base_models.find(b=>b.label===model));
    if (base) model = base.id;
    const exact = cli.models.find(m=>m.id===model);
    if (cli.id!=='gpt' && exact && (!base || (effort===undefined && fast===undefined && config.model!=='default'))) {
      ensure((effort===undefined || effort===exact.effort) && (fast===undefined || fast===exact.fast),'invalid_model');
      return {model:exact.base_model,effort:exact.effort,fast:exact.fast,effectiveModel:exact.id};
    }
    const options = getVariantPolicy(cli, model, effort).efforts;
    if (effort===undefined) effort = options.includes(cli.default_config.effort) ? cli.default_config.effort :
      levels.find(level=>options.includes(level)) ?? '';
    const policy = getVariantPolicy(cli, model, effort);
    if (fast===undefined) fast = policy.canToggle ? cli.default_config.fast : policy.forcedFast;
    ensure(policy.valid && isBool(fast), 'invalid_model');
    const actual = policy.canToggle ? fast : policy.forcedFast;
    ensure(!strict || actual === fast, 'invalid_fast');
    const variant = policy.matching.find(v => cli.id === 'gpt' || v.fast === actual);
    ensure(variant, 'invalid_model');
    return {model, effort, fast:actual, effectiveModel:variant.id};
  }

  function engineStatus(c) {
    const allowed=['cli_not_found','unsafe_cli_capability','agy_stream_unsupported','invalid_catalog',
      'timeout','overloaded','cli_error','cli_output_too_large'];
    const flagged=name=>c?.[name]===true || (Array.isArray(c?.capability_notes) && c.capability_notes.includes(name));
    return {availability_code:allowed.includes(c?.availability_code)?c.availability_code:null,
      tools_disabled_verified:c?.tools_disabled_verified===true,
      workspace_unavailable:flagged('workspace_unavailable'), verification_required:flagged('verification_required'),
      tool_event_rejected:flagged('tool_event_rejected')};
  }

  function normalizeEngine(c,id,legacy) {
    ensure(isObject(c) && (c.id === undefined || c.id === id) && isBool(c.available) && isBool(c.supports_fast)
      && (c.label===undefined || isLabel(c.label)) && (c.subtitle===undefined || isLabel(c.subtitle))
      && !(id === 'agy' && c.supports_fast) && (c.efforts === undefined || validLevels(c.efforts))
      && Array.isArray(c.base_models) && c.base_models.length && c.base_models.length<=512
      && Array.isArray(c.models) && c.models.length && c.models.length<=512
      && isObject(c.default_config));
    const bases = new Map();
    for (const b of c.base_models) {
      ensure(isObject(b) && isModel(id,b.id) && !bases.has(b.id) && isLabel(b.label)
        && validLevels(b.efforts) && isBool(b.supports_fast) && (!b.supports_fast || c.supports_fast)
        && (isBool(b.has_effort_suffix) || (legacy && b.has_effort_suffix === undefined)));
      bases.set(b.id, {id:b.id, label:b.label, efforts:[...b.efforts], supports_fast:b.supports_fast,
        has_effort_suffix:b.has_effort_suffix ?? (id !== 'gpt' && b.efforts.length > 0)});
    }
    const seen = new Set();
    const models = c.models.map(m => {
      ensure(isObject(m) && isModel(id,m.id) && !seen.has(m.id) && bases.has(m.base_model)
        && (m.label === undefined || isLabel(m.label)));
      seen.add(m.id);
      const b = bases.get(m.base_model);
      const {effort = '', fast = false} = m;
      ensure(isBool(fast) && (!fast || b.supports_fast) && (!effort ? effort === '' : b.efforts.includes(effort)));
      if (id === 'gpt') ensure(!effort && !fast && m.id === b.id);
      else ensure(m.id === b.id + (effort ? '-' + effort : '') + (fast ? '-fast' : ''));
      return {id:m.id, base_model:b.id, effort, fast};
    });
    const cli = {id, ...engineStatus(c), available:c.available, supports_fast:c.supports_fast, base_models:[...bases.values()], models,
      model_source:['fallback','live','cache'].includes(c.model_source) ? c.model_source : ''};
    for (const b of bases.values()) {
      const policy = getVariantPolicy(cli,b.id,b.efforts[0] || '');
      ensure((id!=='gpt' || b.efforts.length>0) && models.some(m=>m.base_model === b.id) && b.efforts.every(e=>policy.efforts.includes(e)));
    }
    const {model, effort, fast} = c.default_config;
    ensure(bases.has(model) && typeof effort==='string' && isBool(fast));
    cli.default_config = {model,effort,fast};
    normalizeConfig(cli, cli.default_config, true);
    return cli;
  }

  function normalizeCatalog(clis, legacy = false) {
    ensure(isObject(clis) && engines.some(id=>isObject(clis[id])));
    const result = {};
    for (const id of engines) {
      const c=clis[id];
      try { result[id]=normalizeEngine(c,id,legacy); }
      catch {
        const status=engineStatus(c);
        result[id]={id,...status,available:false,supports_fast:false,base_models:[],models:[],
          availability_code:(c?.available===false && status.availability_code) || 'invalid_catalog',
          model_source:'unavailable',default_config:{model:'',effort:'',fast:false}};
      }
    }
    return result;
  }

  function validateHealth(data) {
    ensure(isObject(data) && data.service === service && data.status === 'ok', 'bridge_identity_mismatch');
    const legacy = data.protocol_version === undefined || data.protocol_version === 1;
    ensure(legacy || data.protocol_version === 2, 'bridge_identity_mismatch');
    ensure((legacy && data.instance_id === undefined) || isUuid(data.instance_id), 'bridge_identity_mismatch');
    const details = {};
    if (!legacy) {
      ensure(typeof data.host==='string' && ['127.0.0.1','localhost','::1'].includes(data.host)
        && engines.includes(data.default_engine) && Number.isInteger(data.port) && data.port>0 && data.port<=65535);
      for (const key of ['max_concurrency','timeout_sec','cache_size','cache_entries']) {
        ensure(Number.isSafeInteger(data[key]) && data[key]>=(key.startsWith('cache_') ? 0 : 1));
        details[key]=data[key];
      }
      Object.assign(details,{host:data.host,port:data.port,default_engine:data.default_engine});
    }
    const {capabilities = {}, auth, limits} = data;
    ensure(isObject(capabilities));
    const flags = {};
    for (const key of ['jobs_v1','job_cancel','job_idempotency','cache_no_store','cache_refresh','tagged_batch_v1']) {
      ensure(capabilities[key] === undefined || isBool(capabilities[key]));
      flags[key] = capabilities[key] === true;
    }
    ensure(!flags.jobs_v1 || isUuid(data.instance_id));
    if (!legacy || auth !== undefined) ensure(isObject(auth) && ['compatible','strict'].includes(auth.mode)
      && isBool(auth.token_required) && isBool(auth.allow_no_origin));
    const safeLimits = {};
    if (!legacy || limits !== undefined) {
      ensure(isObject(limits));
      for (const key of ['max_body_bytes','agy_max_prompt_bytes','job_result_ttl_sec','max_jobs']) {
        ensure(Number.isSafeInteger(limits[key]) && limits[key] > 0);
        safeLimits[key] = limits[key];
      }
    }
    return {...details, service, status:'ok', protocol_version:legacy ? 1 : 2, instance_id:data.instance_id,
      capabilities:flags, limits:limits === undefined ? undefined : safeLimits, auth:{mode:auth?.mode || 'compatible', token_required:!!auth?.token_required,
        allow_no_origin:!!auth?.allow_no_origin}, clis:normalizeCatalog(data.clis,legacy)};
  }

  function validateCompletionResponse(data) {
    const content = data?.choices?.[0]?.message?.content;
    ensure(Array.isArray(data?.choices) && typeof content === 'string' && content.trim(), 'empty_output');
    return content.trim();
  }

  function validateJobResponse(data, requestId, instanceId) {
    ensure(isUuid(requestId) && isUuid(instanceId) && data?.job_id === requestId
      && data.instance_id === instanceId, 'bridge_identity_mismatch');
    const {state} = data;
    if (state === 'failed') {
      ensure(isObject(data.error) && Number.isInteger(data.error.http_status), 'uncertain_job');
      throw normalizeBridgeError(data.error.http_status, data.error);
    }
    if (state === 'succeeded') return {state, translation:validateCompletionResponse(data.result)};
    if (state === 'cancelled') throw normalizeBridgeError(0, {code:'cancelled'});
    ensure(['queued','running'].includes(state), 'uncertain_job');
    return {state, pollAfterMs:Math.max(500, Math.min(2000, Number.isInteger(data.poll_after_ms) ? data.poll_after_ms : 1000))};
  }

  globalThis.BridgeContract = Object.freeze({service, engines, defaults, isObject, isUuid, isModel, ensure,
    normalizeBridgeUrl, buildEndpoint, normalizeCatalog, validateHealth, normalizeConfig,
    getVariantPolicy, normalizeBridgeError, validateJobResponse, validateCompletionResponse});
})();
