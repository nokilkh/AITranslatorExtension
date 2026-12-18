import test from 'node:test';
import assert from 'node:assert/strict';
import {worker,begin,sender,origin,uid,base,submit} from './helpers.mjs';

const store=(w,s,text='__proto__',from)=>w.send({...s,action:'storeCachedTranslations',entries:[{text,translation:'synthetic'}]},from);
const read=async(w,s,text='__proto__',from)=>(await w.send({...s,action:'getCachedTranslations',texts:[text]},from)).translations;
const payload=(translationCache,version=2)=>({format:'ai-translator-cache',version,translationCache});
const merge=(w,cache)=>w.ui({action:'importCachedTranslations',payload:payload(cache)});
const clear=(w,scope='all')=>w.ui({action:'clearTranslationCache',scope,origin,confirmed:true});
test('M20 H05 canonical namespace separates origins, bridges, revisions and engines',async()=>{
  const w=worker(); const s=await w.send(begin());
  w.data.sync.cliEngine='gpt';
  await store(w,s);
  assert.equal((await read(w,s))['__proto__'],'synthetic');
  const tuple=JSON.parse(Object.keys(w.data.local.translationCacheV2)[0]);
  assert.equal(tuple.length,10);assert.equal(tuple[4],'grok');assert.equal(tuple[2],2);
  assert.equal(Object.keys(await read(w,await w.send(begin()))).length,0);
  w.data.sync.cliEngine='grok';
  const from={...sender,documentId:uid(),origin:'https://else.test',url:'https://else.test'};
  assert.equal(Object.keys(await read(w,await w.send(begin(),from),undefined,from)).length,0);
  const p=await w.ui({action:'probeBridgeCandidate',url:'http://localhost:9999'});
  await w.ui({action:'commitBridgeCandidate',validationId:p.validationId});
  assert.equal(Object.keys(await read(w,await w.send(begin()))).length,0);
});
test('M21 generation prevents pending and late writes, disable uses no-store, retention prunes',async()=>{
  const w=worker();const s=await w.send(begin());
  const pending=Array.from({length:20},(_,i)=>store(w,s,'entry '+i));
  await clear(w);await Promise.all(pending);
  await store(w,s);
  assert.equal(Object.keys(w.data.local.translationCacheV2).length,0);
  const next=await w.send(begin());await store(w,next); w.advance(31*86400000);
  assert.equal(Object.keys(await read(w,next)).length,0);
  const e=await w.ui({action:'exportCachedTranslations',confirmed:true});
  assert.equal(Object.keys(e.payload.translationCache).length,0);
  await w.ui({action:'savePrivacySettings',persistentCacheEnabled:false,cacheRetentionDays:7});
  await store(w,next);
  const priv=await w.send(begin());await store(w,priv);await w.send(submit(priv));
  assert.equal(w.calls.at(-1).body.cache_policy,'no-store');
  assert.equal(Object.keys(w.data.local.translationCacheV2).length,0);
  assert.equal((await w.ui({action:'exportCachedTranslations'})).success,false);
});
test('L06 L07 M21 canonical merge picks newest valid duplicate, rejects unsafe records, clips future, zero additions',async()=>{
  const w=worker();const s=await w.send(begin());
  await store(w,s); const [key]=Object.keys(w.data.local.translationCacheV2);
  const now=Date.now();w.advance(5000);
  const entry=(translation,ts=now)=>({translation,ts});
  const tuple=JSON.parse(key);
  const cache={[' '+key]:entry('new',now+90000),[key]:entry('old',now+10)};
  for(const [i,v] of [entry(' '),entry('text',-1),entry('text','1'),entry('text',0),entry('字'.repeat(8000)),
    entry('<<<1>>broken')].entries())cache[JSON.stringify([...tuple.slice(0,-1),'bad'+i])]=v;
  const r=await merge(w,cache);
  assert.deepEqual([r.received,r.added,r.updated,r.skipped,r.evicted,r.retainedTotal],[8,0,1,7,0,1]);
  assert.equal((await read(w,s))['__proto__'],'new');
  assert.ok(w.data.local.translationCacheV2[key].ts<now+90000);
  const zero=await merge(w,w.data.local.translationCacheV2);
  assert.equal(zero.added+zero.updated,0);
});
test('L07 quota reports retained inputs separately from existing data',async()=>{
  const w=worker({},{limit:25});
  const cache={};
  for(let i=0;i<100;i++)cache[JSON.stringify([2,'a'.repeat(64),2,'b'.repeat(64),'gpt','gpt-x','low',false,'English','item'+i])]={translation:'ok',ts:Date.now()};
  const r=await merge(w,cache);
  assert.ok(r.added>0&&r.added<=25);
  assert.equal(r.added+r.evicted,100);assert.equal(r.existingEvicted,0);
  assert.equal(r.retainedTotal,Object.keys(w.data.local.translationCacheV2).length);
});
test('L06 M21 legacy data requires explicit ownership, migration retains user defaults',async()=>{
  const old={[JSON.stringify(['grok','grok-4.7-low-fast','low',true,'Traditional Chinese','test'])]:{translation:'legacy',ts:Date.now()}};
  const w=worker({local:{translationCache:old},sync:{executionSettings:{parallelRequests:3,batchSize:25}}});
  const s=await w.send(begin());
  assert.deepEqual(w.data.sync.executionSettings,{parallelRequests:5,batchSize:40});
  assert.equal(Object.keys(await read(w,s,'test')).length,0);
  const req={action:'importCachedTranslations',payload:payload(old,1),origin};
  assert.equal((await w.ui(req)).success,false);
  assert.equal((await w.ui({...req,confirmed:true})).added,1);
  assert.equal((await read(w,s,'test')).test,'legacy');
  assert.ok(w.data.local.translationCache);
  const b=worker({sync:{perfDefaultsVersion:2,executionSettings:{parallelRequests:3,batchSize:25}}});
  await b.send(begin());
  assert.deepEqual(b.data.sync.executionSettings,{parallelRequests:3,batchSize:25});
});

test('M20 M21 clearing one origin preserves others, stale prompt versions miss, no legacy deletion',async()=>{
  const w=worker();const s=await w.send(begin());await store(w,s,'same');
  const other={...sender,tab:{id:8},documentId:uid(),origin:'https://second.test',url:'https://second.test'};
  const next=await w.send(begin(),other);await store(w,next,'same',other);
  const keys=Object.keys(w.data.local.translationCacheV2);assert.equal(keys.length,2);
  const tuple=JSON.parse(keys[0]);tuple[2]=1;tuple[9]='old revision';
  await merge(w,{[JSON.stringify(tuple)]:{ts:Date.now(),translation:'old'}});
  assert.equal((await read(w,s,'old revision'))['old revision'],undefined);
  assert.equal((await clear(w,'origin')).clearedCount,2);
  const otherNew=await w.send(begin(),other);assert.equal((await read(w,otherNew,'same',other)).same,'synthetic');
  assert.equal(Object.keys(w.data.local.translationCacheV2).length,1);
});
test('M21 L09 explicit refresh skips local cache and sends a tagged job refresh',async()=>{
  const w=worker();const s=await w.send(begin());await store(w,s,'sample');
  const fresh=await w.send({...begin('retranslate'),retranslate:true});
  assert.equal(Object.keys(await read(w,fresh,'sample')).length,0);
  await w.send({...submit(fresh,'<<<0>>>sample<<</0>>>'),inputFormat:'tagged_v1',segmentCount:1});
  const body=w.calls.at(-1).body;
  assert.equal(body.cache_policy,'refresh');assert.equal(body.input_format,'tagged_v1');assert.equal(body.segment_count,1);
});

test('Sensitive content is blocked in direct submissions, both cache fields and imports',async()=>{
  const w=worker();const s=await w.send(begin());
  const text='client_secret='+'x'.repeat(30);
  assert.equal((await w.send(submit(s,text))).errorCode,'sensitive_content');
  assert.ok(!w.calls.some(c=>c.body));
  await store(w,s,text);
  await w.send({...s,action:'storeCachedTranslations',entries:[{text:'article',translation:text}]});
  assert.equal(Object.keys(w.data.local.translationCacheV2||{}).length,0);
  await store(w,s,'normal text');
  const [k]=Object.keys(w.data.local.translationCacheV2);
  const tuple=JSON.parse(k);tuple[9]=text;
  const imported=await merge(w,{[JSON.stringify(tuple)]:{ts:Date.now(),translation:'test'}});
  assert.equal(imported.skipped,1);
  assert.ok(!JSON.stringify(w.data).includes(text));
});
test('Pairing, re-pairing and forgetting partition both caches without storing credential material',async()=>{
  const w=worker();const first=await w.send(begin());
  await store(w,first,'shared');
  const scopes=new Set([w.data.local.bridgeProfile.namespace]);
  for (const token of [uid(),uid(),null]) {
    if (token) {
      const v=await w.ui({action:'probeBridgeCandidate',url:base,token});
      assert.ok((await w.ui({action:'commitBridgeCandidate',validationId:v.validationId})).success);
      assert.ok(!JSON.stringify([w.data.sync,w.data.local]).includes(token));
    } else await w.ui({action:'forgetBridgeToken'});
    const s=await w.send(begin());
    assert.deepEqual(Object.keys(await read(w,s,'shared')),[]);
    await store(w,s,'shared'); await w.send(submit(s));
    const scope=w.calls.at(-1).body.cache_scope;
    assert.equal(scope,w.data.local.bridgeProfile.namespace);
    assert.ok(!scopes.has(scope));scopes.add(scope);
  }
  assert.equal(scopes.size,4);
});

test('A browser restart without session credentials cannot reuse the paired namespace',async()=>{
  const w=worker();
  const pair=await w.ui({action:'probeBridgeCandidate',url:base,token:uid()});
  assert.ok((await w.ui({action:'commitBridgeCandidate',validationId:pair.validationId})).success);
  await store(w,await w.send(begin()),'paired');
  const prior=w.data.local.bridgeProfile.namespace;
  const fresh=worker({local:w.data.local,sync:w.data.sync});
  assert.equal((await fresh.send(begin())).errorCode,'authentication_required');
  const probe=await fresh.ui({action:'probeBridgeCandidate',url:base});
  assert.ok((await fresh.ui({action:'commitBridgeCandidate',validationId:probe.validationId})).success);
  assert.notEqual(fresh.data.local.bridgeProfile.namespace,prior);
  assert.deepEqual(Object.keys(await read(fresh,await fresh.send(begin()),'paired')),[]);
});
