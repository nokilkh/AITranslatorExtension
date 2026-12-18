import test from 'node:test';
import assert from 'node:assert/strict';
import {worker,health,instance,uid,base,origin,sender,begin,submit,response,completion,deferred,tick} from './helpers.mjs';

test('H01 M23 L05 invalid candidate cannot replace A even after preference changes or auto start',async()=>{
  const options={granted:true};
  const w=worker({},options);
  assert.ok((await w.send(begin())).success);
  const h=health(); h.service='other'; options.health=h;
  const draft='https://remote.test/api';
  assert.equal((await w.ui({action:'probeBridgeCandidate',url:draft,remoteConfirmed:true})).success,false);
  options.health=health();
  w.data.sync.cliEngine='gpt';
  await w.ui({action:'updateOriginPolicy',origin,auto:true});
  const session=await w.send(begin('auto'));
  await w.send(submit(session));
  assert.equal(w.data.local.bridgeProfile.baseUrl,base);
  assert.equal(w.data.sync.bridgeUrl,undefined);
  assert.deepEqual(w.calls.filter(c=>c.body).map(c=>c.url),[base+'/v1/jobs']);
  for(const {init} of w.calls){
    assert.equal(init.credentials,'omit'); assert.equal(init.redirect,'error');
    assert.equal(init.cache,'no-store'); assert.equal(init.referrerPolicy,'no-referrer');
  }
  assert.equal(w.access.filter(([,v])=>v==='TRUSTED_CONTEXTS').length,3);
});
test('H01 rejects spoofed senders, pending remote migration, revoked host and stale validation',async()=>{
  const url='https://remote.test';
  const options={};const w=worker({sync:{bridgeUrl:url}},options);
  assert.equal((await w.send(begin())).success,false);
  const probe={action:'probeBridgeCandidate',url,remoteConfirmed:true};
  assert.equal((await w.send(probe)).success,false);
  assert.equal((await w.ui(probe)).success,false);
  assert.equal((await w.send(begin(),{...sender,id:'foreign'})).success,false);
  assert.equal(w.calls.length,0);
  options.granted=true;
  const p=await w.ui(probe);
  w.advance(61000);
  const commit=validationId=>w.ui({action:'commitBridgeCandidate',validationId});
  assert.equal((await commit(p.validationId)).success,false);
  const next=await w.ui(probe);
  assert.ok((await commit(next.validationId)).success);
  assert.equal((await commit(next.validationId)).success,false);
  options.granted=false;
  assert.equal((await w.send(begin())).success,false);
});
test('H05 M14 profile switch revokes previous jobs and never transfers a credential',async()=>{
  const w=worker({},{granted:true});
  const apply=async(url,token)=>{
    const p=await w.ui({action:'probeBridgeCandidate',url,token,remoteConfirmed:true});
    assert.ok(p.success);
    return w.ui({action:'commitBridgeCandidate',validationId:p.validationId});
  };
  const key=uid();
  assert.ok((await apply(base,key)).success);
  const s=await w.send(begin());
  w.data.sync.cliEngine='gpt'; w.data.sync.targetLanguage='English';
  await w.send(submit(s));
  assert.equal(w.calls.at(-1).body.model,'grok/grok-4.7-low-fast');
  assert.ok(w.calls.at(-1).body.messages[0].content.includes('Traditional Chinese'));
  assert.ok(Boolean(w.calls.at(-1).init.headers.Authorization));
  assert.ok((await apply('https://other.test')).success);
  assert.equal((await w.send(submit(s))).success,false);
  assert.ok((await w.send(submit(await w.send(begin())))).success);
  assert.equal(w.calls.at(-1).body.engine,'gpt');
  assert.ok(w.calls.filter(c=>c.url.startsWith('https:')).every(c=>!c.init.headers.Authorization));
  assert.ok(!JSON.stringify([s,w.data.local,w.data.sync]).includes(key));
});
test('M03 M04 cancellation is document and run specific, repeated stop does not cancel new work',async()=>{
  const w=worker();const first=await w.send(begin());
  const op=submit(first);await w.send(op);
  const cancel={...first,action:'cancelTranslationSession'};
  assert.equal((await w.send(cancel,{...sender,documentId:uid()})).success,false);
  assert.equal((await w.send({...cancel,runId:uid()})).success,false);
  assert.equal(w.calls.filter(c=>c.init.method==='DELETE').length,0);
  await w.send(cancel);
  const second=await w.send(begin());
  await w.send(cancel); assert.ok((await w.send(submit(second))).success);
  const deletes=w.calls.filter(c=>c.init.method==='DELETE');
  assert.equal(deletes.length,1);
  assert.ok(deletes[0].url.endsWith(w.calls.find(c=>c.body).body.request_id));
  w.events.updated(sender.tab.id,{status:'loading'}); await tick();
  assert.equal((await w.send(submit(second))).success,false);
  const from={...sender,documentId:uid()};
  const third=await w.send(begin(),from);
  await w.send({...second,action:'cancelTranslationSession'});
  assert.ok((await w.send(submit(third),from)).success);
});
test('M05 H05 90s job survives worker rebuild, same key, one POST, no text in registry',async()=>{
  const data={}; const a=worker(data); const op=submit(await a.send(begin()));
  const q=await a.send(op); assert.equal(q.state,'queued');
  const post=a.calls.at(-1);
  assert.equal(post.init.headers['X-Job-Key'].length,43);
  assert.ok(!JSON.stringify([data.session,q]).includes(op.text));
  data.sync.cliEngine='agy';
  const b=worker(data); b.advance(90000);
  const result=await b.send({...op,action:'pollTranslationJob',text:undefined});
  assert.equal(result.translation,'translated');
  assert.equal(b.calls.filter(c=>c.body).length,0);
  assert.ok(b.calls[0].url.endsWith(post.body.request_id));
  assert.ok(b.calls[0].init.headers['X-Job-Key']===post.init.headers['X-Job-Key']);
  await b.send({...op,action:'releaseTranslationJob'});
  assert.equal(Object.keys(data.session.activeJobs).length,0);
});
test('M05 M21 legacy sync requires cache consent, unsupported jobs only fall back on definite rejection',async()=>{
  const h=health(); for(const key of ['protocol_version','capabilities','instance_id','auth','limits'])delete h[key];
  const w=worker({},{health:h});
  assert.equal((await w.send(submit(await w.send(begin())))).translation,'translated');
  assert.ok(w.calls.at(-1).url.endsWith('/v1/chat/completions'));
  await w.ui({action:'savePrivacySettings',persistentCacheEnabled:false,cacheRetentionDays:30});
  assert.equal((await w.send(begin())).errorCode,'no_store_unsupported');
  const b=worker({},{fetch:async url=>url.endsWith('health')?response(health()):url.endsWith('jobs')?
    response({error:{code:'not_found'}},404):response(completion('fallback'))});
  const s=await b.send(begin());
  assert.equal((await b.send(submit(s))).translation,'fallback');
  assert.equal((await b.send(submit(s))).translation,'fallback');
  assert.equal(b.calls.filter(c=>c.url.endsWith('jobs')).length,1);
});
test('M05 uncertain POST queries original job, mismatched instance never replays',async()=>{
  const w=worker({},{fetch:async(url,init)=>{
    if(url.endsWith('health'))return response(health());
    if(init.method==='POST')throw Error('synthetic');
    return response({job_id:url.split('/').pop(),instance_id:uid(),state:'running'});
  }});
  const result=await w.send(submit(await w.send(begin())));
  assert.equal(result.errorCode,'bridge_identity_mismatch');
  assert.equal(w.calls.filter(c=>c.body).length,1);
  const post=w.calls.find(c=>c.body);
  assert.equal(w.calls.find(c=>c.init.method==='GET'&&c.url.includes('/jobs/')).url,base+'/v1/jobs/'+post.body.request_id);
});
test('M02 M24 fatal failed state on HTTP 200 cancels siblings, stops dispatch, redacts errors',async()=>{
  for(const code of ['auth_error','rate_limit','invalid_model']){
    const options={};const w=worker({},options);const s=await w.send(begin());const op=submit(s);
    await w.send(op);await w.send(submit(s));
    options.fetch=async url=>response({job_id:url.split('/').pop(),instance_id:instance,state:'failed',
      error:{http_status:502,code,message:'<unsafe>'}});
    const r=await w.send({...op,action:'pollTranslationJob'});
    assert.equal(r.errorCode,code); assert.ok(!JSON.stringify(r).includes('<unsafe>'));
    await w.send(submit(s));assert.equal(w.calls.filter(c=>c.body).length,2);
    assert.ok(w.calls.some(c=>c.init.method==='DELETE'));
  }
});
test('M22 M21 origin grant never expands implicitly, revocation only stops auto, exclusion also stops manual',async()=>{
  const w=worker({sync:{autoTranslateSites:['page.test']}});
  const policy=async url=>w.send({action:'getAutoTranslationPolicy'},{...sender,url,origin:url});
  assert.equal((await policy(origin)).auto,false);
  const update=patch=>w.ui({action:'updateOriginPolicy',origin,...patch});
  await update({auto:true});
  assert.equal((await policy(origin)).auto,true);
  for(const other of ['http://page.test','https://page.test:8443','https://sub.page.test'])assert.equal((await policy(other)).auto,false);
  const a=await w.send(begin('auto'));await update({auto:false});
  assert.equal((await w.send(submit(a))).success,false);
  const m=await w.send(begin());await update({auto:false});
  assert.ok((await w.send(submit(m))).success);
  await update({excluded:true});
  assert.equal((await w.send(submit(m))).success,false);
  assert.equal((await w.send(begin())).errorCode,'excluded_origin');
});

test('H01 M04 stale health after navigation cannot create a new session or post body',async()=>{
  const gate=deferred();const w=worker({},{fetch:()=>gate.promise});
  const start=w.send(begin());await tick();
  w.events.updated(sender.tab.id,{status:'loading'});
  gate.resolve(response(health()));
  assert.equal((await start).success,false);
  assert.equal(w.calls.filter(c=>c.body).length,0);
});
test('H01 H05 long-running SPA rechecks identity before new text',async()=>{
  const options={}; const w=worker({},options);
  const s=await w.send(begin());w.advance(61000);
  options.health={...health(),instance_id:uid()};
  assert.equal((await w.send(submit(s))).errorCode,'bridge_identity_mismatch');
  assert.equal(w.calls.filter(c=>c.body).length,0);
});
test('M14 M24 HTTP 401/403, wrong service, HTML and thrown redirect never leak or trigger POST',async()=>{
  for(const probe of [()=>response({error:{message:'<unsafe>'}},401),()=>response({error:{message:'<unsafe>'}},403),
    ()=>response({status:'ok',service:'<unsafe>'}),()=>{throw Error('<unsafe>')},
    ()=>({status:502,ok:false,json:async()=>{throw Error('<unsafe>')}})]){
    const w=worker({},{fetch:probe});
    const result=await w.send(begin());
    assert.equal(result.success,false);assert.ok(!JSON.stringify(result).includes('unsafe'));
    assert.ok(!w.calls.some(c=>c.body));
  }
});
test('M22 approved hostname scope excludes subdomains, local exact rule wins when selected',async()=>{
  const w=worker();const update={action:'updateOriginPolicy',origin,scope:'host',auto:true};
  assert.equal((await w.ui(update)).success,false);
  await w.ui({...update,confirmed:true});
  const auto=async url=>(await w.send({action:'getAutoTranslationPolicy'},{...sender,origin:url,url})).auto;
  assert.equal(await auto('http://page.test:8080'),true);
  assert.equal(await auto('https://sub.page.test'),false);
  await w.ui({...update,scope:'origin'});assert.equal(await auto('http://page.test:8080'),false);
});

test('M05 transient GET overload retries the same job reference, never invites a duplicate POST',async()=>{
  const options={};const w=worker({},options);const s=await w.send(begin());
  const op=submit(s);
  await w.send(op);
  let count=0;
  options.fetch=async url=>++count===1?response({error:{code:'overloaded',retryable:true}},503):
    response({job_id:url.split('/').pop(),instance_id:instance,state:'succeeded',result:completion('ok')});
  const poll={...op,action:'pollTranslationJob'};
  const first=await w.send(poll);
  assert.equal(first.state,'running');
  assert.equal((await w.send(poll)).translation,'ok');
  assert.equal(w.calls.filter(c=>c.body).length,1);
  assert.equal(w.calls.at(-1).url,w.calls.at(-2).url);
});
test('M05 job polling has a finite client deadline even with a stuck bridge',async()=>{
  const w=worker();const s=await w.send(begin());const op=submit(s);
  await w.send(op);
  w.advance(200000);
  const res=await w.send({...op,action:'pollTranslationJob'});
  assert.equal(res.errorCode,'uncertain_job');
});
test('H01 M03 M04 stop during pending POST aborts HTTP and cancels original job',async()=>{
  const options={};const w=worker({},options);const s=await w.send(begin());
  const gate=deferred(), started=deferred();let aborted=false;
  options.fetch=async(url,init)=>{
    if(init.method==='DELETE')return response(null,204);
    started.resolve();init.signal.addEventListener('abort',()=>{aborted=true;gate.reject(Error('abort'))});
    return gate.promise;
  };
  const task=w.send(submit(s));await started.promise;
  await w.send({...s,action:'cancelTranslationSession'});
  assert.equal(aborted,true);assert.equal((await task).success,false);
  assert.equal(w.calls.filter(c=>c.init.method==='DELETE').length,1);
});
test('H05 M04 restored registry rejects modified profile authorization or invalid snapshot',async()=>{
  const data={};const a=worker(data);const s=await a.send(begin());
  data.session.translationSessions[s.sessionId].snapshot.effort='invalid';
  const b=worker(data);assert.equal((await b.send(submit(s))).success,false);
  assert.equal(b.calls.length,0);
});

test('M21 M22 excluding one origin leaves explicitly approved sibling ports alone',async()=>{
  const w=worker();
  await w.ui({action:'updateOriginPolicy',origin,scope:'host',auto:true,confirmed:true});
  const other={...sender,tab:{id:8},documentId:uid(),origin:origin+':8443',url:origin+':8443'};
  const otherRun=await w.send(begin('auto'),other);
  await w.ui({action:'updateOriginPolicy',origin,excluded:true});
  assert.equal((await w.send({action:'getAutoTranslationPolicy'})).auto,false);
  assert.equal((await w.send(submit(otherRun),other)).success,true);
  await w.ui({action:'updateOriginPolicy',origin,excluded:false});
  assert.equal((await w.send({action:'getAutoTranslationPolicy'})).auto,false);
});
test('M05 M21 normal sessions reuse bridge LRU after privacy is re-enabled without a cache clear',async()=>{
  const w=worker();
  for(const enabled of [false,true])await w.ui({action:'savePrivacySettings',persistentCacheEnabled:enabled,cacheRetentionDays:30});
  const s=await w.send(begin());await w.send(submit(s));
  assert.equal(w.calls.at(-1).body.cache_policy ?? 'default','default');
});

test('Changing bridge with active exact and broad rules requires explicit confirmation',async()=>{
  const w=worker();await w.send(begin());
  await w.ui({action:'updateOriginPolicy',origin,auto:true});
  await w.ui({action:'updateOriginPolicy',origin:'https://other.test',scope:'host',auto:true,confirmed:true});
  const v=await w.ui({action:'probeBridgeCandidate',url:'http://localhost:8877'});
  assert.equal(v.autoRuleCount,2);
  const commit={action:'commitBridgeCandidate',validationId:v.validationId};
  assert.equal((await w.ui(commit)).errorCode,'permission_required');
  assert.equal(w.data.local.bridgeProfile.baseUrl,base);
  assert.ok((await w.ui({...commit,confirmAutoRules:true})).success);
  const s=await w.send(begin('auto'));await w.send(submit(s));
  assert.equal(w.calls.at(-1).url,'http://localhost:8877/v1/jobs');
});
test('Revocation during a poll aborts HTTP, drops credentials and jobs, never contacts revoked origin',async()=>{
  const options={granted:true},w=worker({},options);
  const url='https://remote.test';
  const v=await w.ui({action:'probeBridgeCandidate',url,token:uid(),remoteConfirmed:true});
  await w.ui({action:'commitBridgeCandidate',validationId:v.validationId});
  const s=await w.send(begin()),op=submit(s);await w.send(op);
  const gate=deferred(),started=deferred();
  options.fetch=async(url,init)=>{
    started.resolve();
    init.signal.addEventListener('abort',()=>gate.reject(Error('aborted')));
    return gate.promise;
  };
  const poll=w.send({...op,action:'pollTranslationJob'});await started.promise;
  await w.events.permissionRemoved({origins:['https://else.test/*']});
  assert.equal(w.calls.at(-1).init.signal.aborted,false);
  options.granted=false;
  await w.events.permissionRemoved({origins:['https://remote.test/*']});
  assert.ok(w.calls.at(-1).init.signal.aborted);
  assert.equal((await poll).success,false);
  assert.deepEqual(w.data.session.activeJobs,{});
  assert.deepEqual(w.data.session.translationSessions,{});
  assert.equal(w.data.session.bridgeCredentials,null);
  assert.ok(!w.calls.some(c=>c.init.method==='DELETE'));
  assert.equal(w.notices.at(-1).msg.errorCode,'permission_required');
});
test('Lost permission blocks poll and release even before an onRemoved notification',async()=>{
  for(const action of ['pollTranslationJob','releaseTranslationJob']){
    const options={granted:true},w=worker({},options);
    const v=await w.ui({action:'probeBridgeCandidate',url:'https://remote.test',remoteConfirmed:true});
    await w.ui({action:'commitBridgeCandidate',validationId:v.validationId});
    const op=submit(await w.send(begin()));await w.send(op);
    const count=w.calls.length;options.granted=false;
    assert.equal((await w.send({...op,action})).errorCode,'permission_required');
    assert.equal(w.calls.length,count);
    assert.deepEqual(w.data.session.activeJobs,{});
  }
});
test('Both declared and streamed oversized HTTP responses are cancelled before parsing',async()=>{
  for(const declared of [true,false]){
    let cancelled=false;
    const w=worker({},{fetch:async()=>new Response(new ReadableStream({
      pull(controller){controller.enqueue(new Uint8Array(1024*1024))},
      cancel(){cancelled=true}
    }),{headers:declared?{'content-length':'9000000'}:{}})});
    assert.equal((await w.send(begin())).errorCode,'response_too_large');
    assert.equal(cancelled,true);
    assert.equal(w.calls.length,1);
  }
});
test('Different authorization modes require revalidation and a fresh cache scope',async()=>{
  const opts={health:health()},w=worker({},opts);
  await w.send(begin());
  const old=w.data.local.bridgeProfile.namespace;
  opts.health.auth.mode='strict';
  assert.equal((await w.send(begin())).errorCode,'bridge_identity_mismatch');
  const v=await w.ui({action:'probeBridgeCandidate',url:base});
  await w.ui({action:'commitBridgeCandidate',validationId:v.validationId});
  assert.notEqual(w.data.local.bridgeProfile.namespace,old);
});

test('Existing site rules also require confirmation before replacing a migrated bridge candidate',async()=>{
  const w=worker({local:{autoTranslateOrigins:[origin],bridgeCandidate:base}});
  const v=await w.ui({action:'probeBridgeCandidate',url:'http://localhost:8844'});
  assert.equal(v.autoRuleCount,1);
  assert.equal((await w.ui({action:'commitBridgeCandidate',validationId:v.validationId})).errorCode,'permission_required');
  assert.equal(w.data.local.bridgeCandidate,base);
});
