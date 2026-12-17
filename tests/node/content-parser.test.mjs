import test from 'node:test';
import assert from 'node:assert/strict';
import {page} from './dom.mjs';
const lines=count=>Array.from({length:count},(_,i)=>'source '+i);
test('M11 canonical tags only, no duplicate, orphan, nesting, crossing, decoration or residual content',()=>{
  const p=page();
  const parse=p.run('parseTaggedBatch');
  for(const raw of ['<<<0>>>A<<</0>>>more<<</0>>>','<<<0>>incomplete<</0>>','<<<0>>>A<<</1>>>',
    '<<< 0 >>>A<<</0>>>','<<<0>>>A<<</0>>><<<0>>>B<<</0>>>','<<<0>>> <<<1>>>B<<</1>>><<</0>>>',
    '<<<0>>>A<<<1>>>B<<</0>>><<</1>>>','<<<01>>>A<<</01>>>','<<<-1>>>A<<</-1>>>','<<<0>>> \n<<</0>>>',
    '<<<0>>>A<<</0>>> extra','preface <<<0>>>A<<</0>>>','<<<0>>>A<<</0>>>>','<<<1>>>A<<</1>>>','<<<0.0>>>A<<</0.0>>>'])
    assert.equal(parse(raw,1).translations.size,0,raw);
  const parsed=parse('<<<2>>>C<<</2>>> \n<<<0>>>A<<</0>>>',3);
  assert.deepEqual([...parsed.missingIds],[1]);assert.equal(parsed.translations.get(2),'C');
  assert.equal(parse('plain',1).translations.get(0),'plain');
  assert.equal(parse('plain',2).translations.size,0);
  assert.equal(parse('<<<0>>>A<<</0>>>',1).formatValid,true);
});
for(const [count,want] of [[1,[1]],[2,[1,1]],[3,[1,1,1]],[4,[1,1,1,1]],[5,[3,2]],[6,[3,3]],[7,[4,3]],
  [8,[4,4]],[9,[5,4]],[16,[8,8]],[40,[8,8,8,8,8]],[80,Array(10).fill(8)]]) {
  test('M01 M11 bad prompt cache recovers '+count+' segments without repeating the same prompt',async()=>{
    let first;
    const p=page([], {snapshot:{batchSize:80},send:r=>{
      if(r.action!=='submitTranslationJob')return;
      first??=r.text;
      if(r.text===first)return {success:true,state:'succeeded',translation:'<<<0>>broken'};
    }});
    await p.run("startRun('auto')");
    p.mutate(lines(count).map(t=>p.add(t)));await p.advance(800);
    assert.deepEqual(p.posts().slice(1).map(x=>x.segmentCount||1),want);
    assert.equal(p.status().translatedCount,count);
    assert.equal(p.body.querySelectorAll('.lm-translated').length,count);
  });
}
test('M01 partial missing IDs only, corrupt fallback never cached or rendered',async()=>{
  const p=page(lines(3),{send:r=>r.action==='submitTranslationJob'?{success:true,state:'succeeded',
    translation:r.segmentCount===3?'<<<0>>>ok<<</0>>><<<2>>>good<<</2>>>':'<<<0>>broken'}:undefined});
  await p.start();
  assert.deepEqual(p.posts().slice(1).map(x=>x.text),['source 1']);
  assert.equal(p.status().failedCount,1);assert.equal(p.status().state,'watching');
  assert.ok(!JSON.stringify(p.calls.filter(c=>c.entries)).includes('broken'));
});
test('M15 UTF-8 bounded splitting never cuts code points, preserves text, caps parts',()=>{
  const split=page().run('splitOversizedText');
  const t='Words  \n東京。 😀😀\tend.';
  const parts=split(t,10);
  assert.equal(parts.join(''),t);
  assert.ok(parts.every(x=>x.isWellFormed() && Buffer.byteLength(x)<=10));
  assert.equal(split('字'.repeat(50),4).length,0);
});
test('M15 5000 characters normally stay whole, 413 failed part leaves whole node untouched',async()=>{
  const text='source'.repeat(833)+'ok';
  const p=page([text]);
  await p.start();assert.equal(p.posts().length,1);
  let calls=0;
  const b=page([text],{send:r=>{
    if(r.action!=='submitTranslationJob')return;
    calls++;
    if(calls===1)return {success:false,httpStatus:413,errorCode:'prompt_too_large'};
    if(calls===3)return {success:false,httpStatus:400,errorCode:'invalid_request'};
  }});
  await b.start();assert.ok(calls>=3);
  assert.ok(b.originals[0].isConnected);assert.ok(!b.calls.some(c=>c.entries));
});

test('M01 bounded 503 retry and 504 split do not refetch a successful segment',async()=>{
  let n=0;
  const p=page(lines(6),{send:r=>{
    if(r.action!=='submitTranslationJob')return;
    if (++n===1)return {success:false,errorCode:'overloaded',httpStatus:503,retryable:true};
    if(n===2)return {success:false,errorCode:'timeout',httpStatus:504,retryable:true};
  }});
  await p.start();await p.advance(499);assert.equal(n,1);await p.advance(500);
  assert.deepEqual(p.posts().map(r=>r.segmentCount),[6,6,3,3]);
  assert.equal(p.status().translatedCount,6);
});
test('M01 fallback shares the concurrency budget and stop drains backoff',async()=>{
  let active=0,peak=0;
  const p=page(lines(4),{snapshot:{parallelRequests:2},send:async r=>{
    if(r.action!=='submitTranslationJob')return;
    if(r.segmentCount)return {success:true,translation:'<<<broken>>>'};
    peak=Math.max(peak,++active);await Promise.resolve();active--;
    return {success:true,translation:'ok'};
  }});
  await p.start();assert.equal(peak,2);assert.equal(p.status().translatedCount,4);
  const b=page(lines(1),{send:r=>r.action==='submitTranslationJob'?{success:false,errorCode:'overloaded'}:undefined});
  await b.start();b.message('stopTranslation');await b.advance(500);assert.equal(b.posts().length,1);
});
test('M11 rejects malformed numeric fragments and duplicate closing markers',()=>{
  const parse=page().run('parseTaggedBatch');
  for(const raw of ['<0>broken</0>','<<<0>>>A<<</0>>><<</0>>>','< 0 >broken','<<<00>>>x<<</00>>>','<<<0>>>x<<</0>>>\nextra'])
    assert.equal(parse(raw,1).translations.size,0);
});
test('M15 successful split keeps inline separators and sends one complete cache entry',async()=>{
  const text='source one.\nsource two.';
  const p=page([text],{send:r=>r.action==='submitTranslationJob'&&r.segmentCount?
    {success:false,errorCode:'prompt_too_large',httpStatus:413}:undefined});
  await p.start();assert.equal(p.body.querySelector('.lm-translated').textContent,'譯文 one.\n譯文 two.');
  const entries=p.calls.filter(c=>c.entries).flatMap(c=>c.entries);
  assert.equal(entries.length,1);assert.equal(entries[0].text,text);
});

test('M01 many partially broken sub-batches cannot fan out into unbounded individual calls',async()=>{
  const p=page([],{send:r=>{
    if(r.action==='submitTranslationJob')return {success:true,translation:r.segmentCount===8?
      '<<<0>>>ok<<</0>>><<<1>>>ok<<</1>>><<<2>>>ok<<</2>>><<<3>>>ok<<</3>>>':'<<<broken>>>'};
  }});
  await p.run("startRun('auto')");p.mutate(lines(40).map(t=>p.add(t)));await p.advance(800);
  assert.equal(p.posts().length,6);
  assert.equal(p.status().failedCount,20);
});
