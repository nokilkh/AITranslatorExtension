import test from 'node:test';
import assert from 'node:assert/strict';
import {sandbox,source,sender,origin,base,id,health,tick,deferred,uid} from './helpers.mjs';
import {Element} from './dom.mjs';

async function popup(options={}){
  const nodes={},events={},calls=[],saved=[],permissions=[],downloads=[];
  const html=source('popup.html');
  for(const [,tag,name] of html.matchAll(/<([a-z]+)[^>]*\bid="([^"]+)"/g))nodes[name]=new Element(tag);
  const buttons=['gpt','agy','grok'].map(engine=>Object.assign(new Element('button'),{dataset:{engine}}));
  nodes.engineControl.querySelectorAll=()=>buttons;
  const document={getElementById:key=>nodes[key],querySelectorAll:()=>buttons,
    createElement:t=>Object.assign(new Element(t),{click(){downloads.push(t)}}),
    addEventListener:(k,fn)=>events[k]=fn};
  const profile={baseUrl:base,revision:1};
  const chrome={runtime:{id,onMessage:{addListener:fn=>events.message=fn},async sendMessage(r){
    calls.push(r);
    const override=await options.send?.(r);if(override!==undefined)return override;
    if(r.action==='getPopupSettings')return {success:true,profile,privacy:{persistentCacheEnabled:true,cacheRetentionDays:30},
      prefs:{cliEngine:'grok',targetLanguage:'Traditional Chinese',executionSettings:{parallelRequests:5,batchSize:40},
        cliConfigs:Object.fromEntries(Object.entries(health().clis).map(([k,c])=>[k,c.default_config]))}};
    if(r.action==='probeBridgeCandidate')return {success:true,health:health(),validationId:uid()};
    if(r.action==='commitBridgeCandidate')return {success:true,profile:{baseUrl:'https://b.test/api'},paired:true};
    return {success:true,health:health()};
  }},storage:{sync:{async set(patch){saved.push(structuredClone(patch))}}},
    permissions:{request:async p=>{permissions.push(p);return options.granted!==false}},
    tabs:{query:async()=>[{id:7,url:origin}],async sendMessage(tabId,msg,target){
      calls.push({...msg,target});return options.status||{state:'idle',revision:1};
    }},scripting:{executeScript:async()=>[{documentId:sender.documentId}]}};
  const box=sandbox({chrome,document,window:{confirm:()=>options.confirm!==false},Blob,
    setTimeout:()=>0,clearTimeout(){}});
  box.load('bridge-contract.js');box.load('popup.js');
  await events.DOMContentLoaded?.();await tick();
  return {nodes,events,calls,saved,permissions,downloads,buttons};
}
test('H01 M14 gesture-only permission, draft validation failure preserves active destination',async()=>{
  const opts={granted:false};
  const p=await popup(opts);const n=p.nodes;
  n.bridgeUrl.value='https://b.test:9443/api';await n.bridgeUrl.fire('input');
  assert.equal(p.permissions.length,0);assert.equal(n.translateBtn.disabled,true);
  await n.applyBridgeBtn.fire('click');
  assert.equal(p.permissions[0].origins[0],'https://b.test/*');
  assert.ok(!p.calls.some(r=>r.action==='commitBridgeCandidate'));
  await p.buttons[0].fire('click');
  assert.ok(p.saved.length>0 && p.saved.every(patch=>!('bridgeUrl' in patch)));
  assert.ok(n.footerEndpoint.textContent.includes('127.0.0.1'));
  opts.granted=true;n.bridgeUrl.value='https://b.test/api';await n.bridgeUrl.fire('input');
  n.bridgeAuthToken.value=uid();await n.bridgeAuthToken.fire('input');await n.applyBridgeBtn.fire('click');
  assert.equal(n.bridgeAuthToken.value,'');assert.ok(n.footerEndpoint.textContent.includes('遠端'));
  assert.equal(n.translateBtn.disabled,false);
});
test('M12 mixed Grok standalone and forced Fast, AGY two controls, GPT independent Fast',async()=>{
  const p=await popup();const n=p.nodes;
  assert.deepEqual(n.effortSelect.childNodes.map(n=>n.value),['','low','high']);
  assert.equal(n.fastToggle.disabled,true);assert.equal(n.fastToggle.getAttribute('aria-checked'),'true');
  n.effortSelect.value='high';await n.effortSelect.fire('change');assert.equal(n.fastToggle.getAttribute('aria-checked'),'false');
  n.effortSelect.value='';await n.effortSelect.fire('change');assert.equal(n.fastToggle.disabled,false);
  await p.buttons[1].fire('click');assert.ok(n.fastToggle.classList.contains('hidden'));
  await p.buttons[0].fire('click');assert.equal(n.fastToggle.disabled,false);
});
test('M23 M24 corrupted catalog or stale health resets spinner, keeps last valid selection',async()=>{
  const opts={};const p=await popup(opts);const n=p.nodes;
  const h=health();h.clis.grok.models=[null];
  opts.send=()=>({success:true,health:h,message:'<unsafe>'});
  await n.refreshModelsBtn.fire('click');
  assert.equal(n.refreshModelsBtn.disabled,false);assert.equal(n.reconnectBtn.disabled,false);
  assert.equal(n.modelSelect.value,'');assert.equal(n.translateBtn.disabled,true);
  assert.equal(n.modelSelect.title,'grok-4.7');assert.equal(n.statusText.textContent,'已連線');
  assert.ok(Object.values(n).every(v=>!v.textContent.includes('unsafe')));
  const gate=deferred();opts.send=r=>r.action==='checkBridgeHealth'?gate.promise:undefined;
  const pending=n.reconnectBtn.fire('click');await tick();
  n.bridgeUrl.value='https://new.test';await n.bridgeUrl.fire('input');
  gate.resolve({success:true,health:health()});await pending;
  assert.equal(n.translateBtn.disabled,true);
  assert.equal(n.refreshModelsBtn.classList.contains('is-spinning'),false);
});
test('M06 L09 watching, dynamic progress and retranslation scoped by document and revision',async()=>{
  const status={state:'watching',revision:10,isWatching:true,canStop:true,hasTranslations:true,runId:uid(),sessionId:uid()};
  const p=await popup({status});const n=p.nodes;
  assert.ok(!n.translatedActions.classList.contains('hidden'));
  assert.ok(n.stopBtn.textContent.includes('監聽'));
  await n.retranslateBtn.fire('click');
  assert.ok(p.calls.some(r=>r.action==='retranslatePage'&&r.target.documentId===sender.documentId));
  const progress={...status,action:'translationProgress',revision:11,state:'translatingDynamic',isTranslating:true,totalBatches:4,completedBatches:1};
  p.events.message(progress,sender);
  assert.equal(n.progressBar.getAttribute('aria-valuenow'),'25');
  for(const [patch,src] of [[{revision:9},sender],[{revision:12,sessionId:uid()},sender],[{revision:12},{...sender,documentId:uid()}]])
    p.events.message({...progress,...patch,completedBatches:4},src);
  assert.equal(n.progressBar.getAttribute('aria-valuenow'),'25');
});
test('M21 M22 cancellation of export, destructive operations and broad grants makes no changes',async()=>{
  const p=await popup({confirm:false});const n=p.nodes;
  await n.exportCache.fire('click');await n.clearAllCache.fire('click');
  n.autoTranslateScope.value='host';n.autoTranslateSite.checked=true;await n.autoTranslateSite.fire('change');
  assert.equal(p.downloads.length,0);
  assert.ok(!p.calls.some(r=>['exportCachedTranslations','clearTranslationCache','updateOriginPolicy'].includes(r.action)));
  n.persistentCacheEnabled.checked=false;await n.persistentCacheEnabled.fire('change');assert.ok(n.cacheRetentionDays.disabled);
});
test('L07 import with zero additions does not report retained total as imported',async()=>{
  const p=await popup({send:r=>r.action==='importCachedTranslations'?{success:true,added:0,updated:0,skipped:3,evicted:0,retainedTotal:900}:undefined});
  const n=p.nodes;n.importCacheFile.files=[{size:30,text:async()=>'{"version":2,"format":"ai-translator-cache","translationCache":{}}'}];
  await n.importCacheFile.fire('change');
  assert.ok(n.status.textContent.includes('沒有新增或更新'));
});

test('M05 M23 worker-normalized legacy catalog is usable in popup',async()=>{
  const {worker}=await import('./helpers.mjs');
  const legacy=health();
  for(const key of ['instance_id','protocol_version','auth','capabilities','limits']) delete legacy[key];
  const w=worker({},{health:legacy});
  const p=await popup({send:r=>w.ui(r)});
  assert.equal(p.nodes.translateBtn.disabled,false);
  assert.equal(p.nodes.modelSelect.value,'grok-4.7');
});
test('H01 M14 first install commits validated loopback through worker with no permission request',async()=>{
  const {worker}=await import('./helpers.mjs');
  const w=worker();
  const p=await popup({send:r=>w.ui(r)});
  assert.equal(p.nodes.translateBtn.disabled,false);
  assert.equal(p.permissions.length,0);
  assert.equal(w.data.local.bridgeProfile.baseUrl,base);
});

test('M06 L09 a rejected preflight explicitly resumes the prior watching state',async()=>{
  const status={state:'watching',revision:1,isWatching:true,canStop:true,hasTranslations:true,runId:uid(),sessionId:uid()};
  const p=await popup({status});
  const send=data=>p.events.message({action:'translationProgress',...data},sender);
  const runId=uid();
  send({...status,runId,sessionId:null,state:'preparing',revision:2,isTranslating:true,isWatching:false});
  send({...status,revision:3,resumedFrom:runId});
  assert.equal(p.nodes.progressCard.classList.contains('hidden'),true);
});

test('Popup shows pairing, cloud and isolation risks and requires an explicit auto opt-in',async()=>{
  const h=health();
  h.clis.grok.model_source='fallback';
  h.clis.agy={available:false,availability_code:'agy_stream_unsupported'};
  const p=await popup({confirm:false,send:r=>r.action==='checkBridgeHealth'?{success:true,health:h}:undefined});
  const n=p.nodes;
  assert.match(n.securityNotice.textContent,/相容.*配對.*strict.*工具/);
  assert.match(n.modelNotice.textContent,/內建/);
  assert.ok(source('popup.html').includes('所選 CLI 可能再傳送到雲端 AI'));
  n.autoTranslateSite.checked=true;
  await n.autoTranslateSite.fire('change');
  assert.equal(n.autoTranslateSite.checked,false);
  assert.ok(!p.calls.some(x=>x.action==='updateOriginPolicy'));
  await p.buttons[1].fire('click');
  assert.match(n.cliUnavailableHint.textContent,/stream-json/);
  assert.equal(n.translateBtn.disabled,true);
  await p.buttons[0].fire('click');assert.equal(n.translateBtn.disabled,false);
});
test('Temporary model loss cannot overwrite stored preferences or silently change Fast',async()=>{
  const h=health();
  h.clis.grok.models.find(m=>m.effort==='low').fast=false;
  h.clis.grok.models.find(m=>m.effort==='low').id='grok-4.7-low';
  h.clis.grok.default_config.fast=false;
  const p=await popup({send:r=>r.action==='checkBridgeHealth'?{success:true,health:h}:undefined});
  const n=p.nodes;
  assert.equal(n.translateBtn.disabled,true);
  assert.match(n.cliUnavailableHint.textContent,/保留/);
  assert.equal(p.saved.length,0);
  await p.buttons[0].fire('click');await n.fastToggle.fire('click');
  assert.equal(p.saved.at(-1).cliConfigs.grok.fast,true);
  await p.buttons[2].fire('click');
  n.modelSelect.value='grok-4.7';await n.modelSelect.fire('change');
  assert.equal(p.saved.at(-1).cliConfigs.grok.fast,false);
  assert.equal(n.translateBtn.disabled,false);
});

test('Fresh settings use a verified live combination without persisting a guessed preference',async()=>{
  const {worker}=await import('./helpers.mjs');
  const h=health();
  h.clis.grok.default_config={model:'grok-4.7',effort:'high',fast:false};
  const w=worker({},{health:h});
  const p=await popup({send:r=>w.ui(r)});
  assert.equal(p.nodes.effortSelect.value,'high');
  assert.deepEqual(w.data.sync.cliConfigs,{});
  assert.equal(p.saved.length,0);
});

test('Isolation failures identify an unavailable workspace or a strict no-tools policy',async()=>{
  for(const [note,expected] of [['workspace_unavailable',/0700/],['verification_required',/已驗證.*工具/]]){
    const h=health();
    h.clis.grok={available:false,availability_code:'unsafe_cli_capability',capability_notes:[note]};
    const p=await popup({send:r=>r.action==='checkBridgeHealth'?{success:true,health:h}:undefined});
    assert.match(p.nodes.cliUnavailableHint.textContent,expected);
    assert.equal(p.nodes.translateBtn.disabled,true);
  }
});

test('Declining the website rule transfer discards the draft destination',async()=>{
  const p=await popup({confirm:false,send:r=>r.action==='probeBridgeCandidate'?
    {success:true,health:health(),validationId:uid(),autoRuleCount:2}:undefined});
  p.nodes.bridgeUrl.value='http://localhost:8877';
  await p.nodes.bridgeUrl.fire('input');
  await p.nodes.applyBridgeBtn.fire('click');
  assert.ok(!p.calls.some(r=>r.action==='commitBridgeCandidate'));
  assert.equal(p.calls.at(-1).action,'discardBridgeDraft');
  assert.match(p.nodes.bridgeFeedback.textContent,/已取消切換/);
  assert.ok(p.nodes.footerEndpoint.textContent.includes('127.0.0.1'));
  assert.equal(p.nodes.bridgeUrl.disabled,false);
});
