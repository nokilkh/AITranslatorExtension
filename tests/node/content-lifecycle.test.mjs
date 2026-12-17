import test from 'node:test';
import assert from 'node:assert/strict';
import {page} from './dom.mjs';
import {deferred,tick} from './helpers.mjs';

const failed={success:false,httpStatus:400,errorCode:'invalid_request'};
test('H02 all failures disconnect even after new nodes, no observer for empty manual',async()=>{
  const p=page(['source sample'],{send:r=>r.action==='submitTranslationJob'?failed:undefined});
  await p.start();assert.equal(p.status().state,'failed');assert.equal(p.status().isWatching,false);
  p.mutate([p.add('source extra')]);await p.advance(800);assert.equal(p.posts().length,1);
  const b=page();await b.start();assert.equal(b.status().state,'idle');
});
test('H02 M06 failed dynamic pass terminates watching and keeps prior results',async()=>{
  const gate=deferred();let first=true;
  const p=page(['source initial'],{send:r=>{
    if(r.action!=='submitTranslationJob')return;
    if(first){first=false;return}
    return gate.promise;
  }});
  await p.start();assert.equal(p.status().state,'watching');
  p.mutate([p.add('source next')]);await p.advance(800);
  assert.equal(p.status().state,'translatingDynamic');assert.ok(p.status().canStop);
  gate.resolve(failed);await tick();assert.equal(p.status().state,'failed');
  assert.equal(p.status().isWatching,false);assert.equal(p.status().hasTranslations,true);
});
test('M02 fatal aborts limiter and further batches, M24 untrusted text not displayed',async()=>{
  for (const errorCode of ['rate_limit','auth_error','invalid_model']){
    const p=page(Array.from({length:20},(_,i)=>'source '+i),{snapshot:{parallelRequests:2,batchSize:1},
      send:r=>r.action==='submitTranslationJob'?{success:false,errorCode,message:'<unsafe>'}:undefined});
    await p.start();await p.advance(1000);
    assert.ok(p.posts().length<=2);assert.equal(p.status().errorCode,errorCode);assert.ok(!p.body.textContent.includes('unsafe'));
    assert.ok(p.calls.some(c=>c.action==='cancelTranslationSession'));
  }
});
test('M03 M04 M05 late poll, cancellation and old revocation cannot affect new run',async()=>{
  let wait=true;
  const p=page(['source text'],{send:r=>wait&&r.action==='submitTranslationJob'?{success:true,state:'queued',pollAfterMs:500}:undefined});
  await p.start();const old=p.status();p.message('stopTranslation');wait=false;
  await p.start();
  p.message('sessionRevoked',{sessionId:old.sessionId,runId:old.runId});await p.advance(2000);
  assert.equal(p.status().state,'watching');assert.equal(p.status().translatedCount,1);
  assert.ok(!p.calls.some(c=>c.action==='pollTranslationJob'));
  assert.ok(p.calls.some(c=>c.action==='cancelTranslationSession'&&c.runId===old.runId));
});
test('M05 short IPC polls and releases without resending text',async()=>{
  const p=page(['source sample'],{send:r=>{
    if(r.action==='submitTranslationJob')return {success:true,state:'queued',pollAfterMs:500};
    if(r.action==='pollTranslationJob')return {success:true,state:'succeeded',translation:'ok'};
  }});
  await p.start();await p.advance(499);assert.equal(p.status().state,'translating');
  await p.advance(500);assert.equal(p.status().state,'watching');assert.equal(p.posts().length,1);
  for(const action of ['pollTranslationJob','releaseTranslationJob']){
    const op=p.calls.find(c=>c.action===action);assert.equal(op.operationId,p.posts()[0].operationId);assert.equal(op.text,undefined);
  }
});
test('L08 L09 H05 cache stats reset, retranslate from original, no nested spans',async()=>{
  const p=page(['source cached'],{cache:{'source cached':'cached'}});
  await p.start();assert.equal(p.status().restoredCount,1);
  p.message('retranslatePage');await tick();
  assert.ok(p.calls.filter(c=>c.action==='beginTranslationSession').at(-1).retranslate);
  assert.equal(p.posts().length,1);assert.ok(p.posts()[0].text.includes('source cached'));
  assert.equal(p.body.querySelectorAll('.lm-translated').length,1);
  assert.equal(p.status().restoredCount,0);
  p.message('restoreTranslation');
  for(const k of ['translatedCount','restoredCount','completedBatches','totalBatches','failedCount'])assert.equal(p.status()[k],0);
});
test('M22 auto watching can stop before content arrives, pagehide cancels',async()=>{
  const p=page([],{send:r=>r.action==='getAutoTranslationPolicy'?{success:true,auto:true}:undefined});
  await tick();assert.ok(p.status().isWatching && p.status().canStop);p.events.pagehide();
  assert.ok(!p.status().isWatching);assert.ok(p.calls.some(c=>c.action==='cancelTranslationSession'));
});

test('M03 H02 stopping during replacement preflight closes the old watcher and the late session',async()=>{
  const gate=deferred();
  const p=page(['source first'],{send:r=>r.action==='beginTranslationSession'&&r.retranslate?gate.promise:undefined});
  await p.start();const old=p.status();
  p.message('retranslatePage');p.message('stopTranslation');
  gate.resolve({success:true,sessionId:'new'});await tick();
  assert.equal(p.observers.filter(o=>o.active).length,0);
  assert.ok(p.calls.some(c=>c.action==='cancelTranslationSession' && c.sessionId===old.sessionId));
  assert.ok(p.calls.some(c=>c.action==='cancelTranslationSession' && c.sessionId==='new'));
  assert.equal(p.status().state,'stopped');
  assert.ok(p.status().hasTranslations);
});
test('M22 late auto policy after pagehide never starts a run',async()=>{
  const gate=deferred();
  const p=page(['source content'],{send:r=>r.action==='getAutoTranslationPolicy'?gate.promise:undefined});
  p.events.pagehide();gate.resolve({success:true,auto:true});await tick();
  assert.equal(p.posts().length,0);
});
test('M01 H05 misses dispatched before cached DOM paint and immutable snapshot reused by SPA',async()=>{
  const seen=[];
  const p=page(['source one','source two'],{cache:{'source one':'hit'},send:r=>{
    if(r.action==='submitTranslationJob')seen.push(p.body.querySelectorAll('.lm-translated').length);
  }});
  await p.start();p.mutate([p.add('source three')]);await p.advance(800);
  assert.deepEqual(seen,[0,2]);
  assert.equal(new Set(p.posts().map(r=>r.sessionId)).size,1);
  assert.equal(p.calls.filter(r=>r.action==='beginTranslationSession').length,1);
});
test('H02 unchanged and cache-only are successful passes',async()=>{
  for(const cache of [{},{'same text':'same text'}]){
    const p=page(['same text'],{cache});await p.start();
    assert.ok(p.status().isWatching);assert.equal(p.status().failedCount,0);
    assert.equal(p.status().unchanged,1);
  }
});
test('M05 content polls the real worker across restart, releases completed job, restores from V2 cache',async()=>{
  const {worker,health,instance,response,completion}=await import('./helpers.mjs');
  const data={}, first=worker(data), submitted=deferred();
  let w=first;
  const p=page(['source item'],{send:async r=>{
    const result=await w.send(r);
    if(r.action==='submitTranslationJob')submitted.resolve();
    return result;
  }});
  const running=p.run("startRun('manual')");
  await submitted.promise;await tick();
  assert.equal(first.calls.filter(c=>c.body).length,1);
  w=worker(data,{fetch:async(url,init)=>init.method==='DELETE'?response(null,204):
    url.endsWith('/health')?response(health()):response({state:'succeeded',instance_id:instance,
      job_id:url.split('/').pop(),result:completion('<<<0>>>譯文<<</0>>>')})});
  await p.advance(500);await running;await tick();
  assert.equal(p.status().translatedCount,1);
  assert.equal(Object.keys(data.session.activeJobs).length,0);
  p.message('restoreTranslation');await tick();await p.run("startRun('manual')");
  assert.equal(p.status().restoredCount,1);assert.equal(p.posts().length,1);
});

test('M04 HTTP documents without randomUUID still create scoped UUIDv4 run and operation IDs',async()=>{
  const p=page(['source content']);
  const crypto=p.context.crypto;
  p.context.crypto={getRandomValues:crypto.getRandomValues.bind(crypto)};
  const run=p.run("startRun('manual')");
  await run;
  for(const key of ['runId','operationId'])assert.match(p.posts()[0][key],/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
});
