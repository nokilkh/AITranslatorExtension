import test from 'node:test';
import assert from 'node:assert/strict';
import {health,sandbox,uid,instance} from './helpers.mjs';

const {context,load}=sandbox();
load('bridge-contract.js');
const c=context.BridgeContract;
test('L05 H01 canonical route construction and unsafe forms',()=>{
  for(const [input,out] of [['http://localhost:8787/v1','http://localhost:8787'],['http://[::1]:8787','http://[::1]:8787'],
    ['https://example.test/api/v1/chat/completions/','https://example.test/api'],['https://example.test/v10','https://example.test/v10']]){
    assert.equal(c.normalizeBridgeUrl(input).baseUrl,out);
    assert.equal(c.buildEndpoint(input,'jobs'),out+'/v1/jobs');
  }
  for(const input of ['http://example.test','file:///temp','http://127.1','http://2130706433','https://user@example.test',
    'https://x/?','https://x/#','https://x/%2e./y','https://x/a%2fb','https://x/v1/v1','https://x\\y','https://x\ny'])
    assert.equal(c.normalizeBridgeUrl(input).valid,false);
  assert.throws(()=>c.buildEndpoint('https://x','constructor'));
  assert.throws(()=>c.buildEndpoint('https://x','jobStatus','../../'));
});
test('M23 malformed nested catalogs fail closed',()=>{
  for(const corrupt of [h=>h.service='other',h=>h.clis=[],h=>h.clis.grok.available=null,h=>h.clis.gpt.models.push(null),
    h=>h.clis.grok.models.push(h.clis.grok.models[0]),h=>h.clis.agy.default_config.fast=true,
    h=>h.clis.grok.models[0].base_model='gpt',h=>h.clis.gpt.default_config.model='unknown',
    h=>h.clis.grok.base_models[0].efforts=['max'],h=>h.clis.grok.models[0].id='gpt',
    h=>h.capabilities.jobs_v1='yes',h=>h.instance_id=null]){
    const h=health(); corrupt(h);
    if(h.service!=='ai-translator-cli-bridge' || Array.isArray(h.clis) || h.capabilities.jobs_v1==='yes' || !h.instance_id)
      assert.throws(()=>c.validateHealth(h));
    else {
      const {clis}=c.validateHealth(h);
      assert.equal(Object.values(clis).filter(x=>x.available).length,2);
      const invalid=Object.values(clis).find(x=>!x.available);
      assert.equal(invalid.availability_code,'invalid_catalog');
      assert.throws(()=>c.normalizeConfig(invalid,invalid.default_config,true));
    }
  }
});
test('M12 mixed exact variant policy and GPT Fast controls',()=>{
  const {clis}=c.validateHealth(health());
  for(const v of clis.grok.models){
    const cfg=c.normalizeConfig(clis.grok,{model:v.base_model,effort:v.effort||'',fast:v.fast});
    assert.equal(cfg.effectiveModel,v.id);
  }
  assert.equal(c.normalizeConfig(clis.grok,{model:'grok-4.7',effort:'high',fast:true}).fast,false);
  assert.equal(c.normalizeConfig(clis.gpt,{model:'gpt-6.3-astra',effort:'high',fast:true}).fast,true);
});
test('M24 M05 errors and mismatched jobs never expose untrusted diagnostics',()=>{
  for (const status of [401,403,429,502]){
    const e=c.normalizeBridgeError(status,{code:'<unsafe>',message:'unsafe'});
    assert.equal(JSON.stringify(e).includes('unsafe'),false);
    if(status!==502) assert.equal(e.scope,'session');
  }
  assert.throws(()=>c.validateJobResponse({job_id:uid(),instance_id:instance,state:'running'},uid(),instance));
  assert.throws(()=>c.validateCompletionResponse({choices:[{message:{content:[]}}]}));
});

test('M23 v2 malformed counters, engine flags, and unrelated base IDs are rejected',()=>{
  for(const bad of [{port:-1},{cache_size:'500'},{max_concurrency:0},{timeout_sec:null},{default_engine:'x'}])
    assert.throws(()=>c.validateHealth({...health(),...bad}));
  for(const patch of [{label:'<unsafe>'},{efforts:['max']},{models:[{}]}]){
    const h=health();Object.assign(h.clis.agy,patch);assert.equal(c.validateHealth(h).clis.agy.available,false);
  }
});
test('M12 sparse Grok selection resolves listed aliases, exact IDs and default',()=>{
  const h=health();const g=h.clis.grok;
  const base='cursor-grok-4.6';
  Object.assign(g.base_models[0],{id:base,label:'grok-4.6'});
  g.models=[{id:base+'-low',base_model:base,effort:'low',fast:false},
    {id:base+'-high-fast',base_model:base,effort:'high',fast:true}];
  g.default_config={model:base,effort:'low',fast:false};
  const cli=c.validateHealth(h).clis.grok;
  for(const model of ['default',base,'grok-4.6',base+'-low'])assert.equal(c.normalizeConfig(cli,{model}).effectiveModel,base+'-low');
  assert.equal(c.normalizeConfig(cli,{model:base+'-high-fast'}).fast,true);
  assert.throws(()=>c.normalizeConfig(cli,{model:base+'-high-fast',effort:'low'}));
});
