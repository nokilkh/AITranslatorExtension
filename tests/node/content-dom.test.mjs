import test from 'node:test';
import assert from 'node:assert/strict';
import {page,Element} from './dom.mjs';
import {deferred,tick} from './helpers.mjs';

test('M09 raw whitespace and exact node preserved in both display modes',async()=>{
  const p=page([' \nsource text\t\u00a0']);await p.start();
  const span=p.body.querySelector('.lm-translated');
  assert.equal(span.textContent,' \n譯文 text\t\u00a0');
  p.message('setBilingualMode',{bilingualMode:true});
  assert.equal(span.textContent,' \nsource text譯文 text\t\u00a0');
  p.message('restoreTranslation');
  assert.ok(p.body.childNodes[0]===p.originals[0]);assert.equal(p.originals[0].textContent,' \nsource text\t\u00a0');
});
test('M08 edits and replaced bilingual children revoke ownership even with identical text',async()=>{
  const p=page(['source one','source two']);await p.start();
  const [a,b]=p.body.querySelectorAll('.lm-translated');
  a.textContent='site edit';
  p.message('setBilingualMode',{bilingualMode:true});
  assert.equal(a.textContent,'site edit');
  const replacement=new Element('span');replacement.textContent=b.childNodes[1].textContent;
  b.replaceChild(replacement,b.childNodes[1]);
  p.message('restoreTranslation');assert.ok(replacement.isConnected);assert.equal(a.textContent,'site edit');
  assert.equal(p.status().hasTranslations,false);
});
test('M07 1000 records shrink to 100 after subtree removal, moves remain reversible',async()=>{
  const p=page();const group=p.body.appendChild(new Element());
  for(let i=0;i<1000;i++)p.add('source same',i<900?group:p.body);
  await p.start();assert.equal(p.run('translationRecords.size'),1000);
  group.remove(); const moved=p.body.querySelector('.lm-translated');p.body.appendChild(moved);
  p.mutate([moved],[group,moved]);await tick();
  assert.equal(p.run('translationRecords.size'),100);
  assert.equal(group.childNodes[0].listeners.mouseenter,undefined);
  p.message('restoreTranslation');assert.equal(p.body.querySelectorAll('.lm-translated').length,0);
});
test('M10 nested exclusions, opacity, display:contents, geometry after string checks only',async()=>{
  const p=page();
  for(const name of ['kbd','samp','pre','code','svg','template','textarea','script','option']){
    const outer=p.body.appendChild(new Element(name));p.add('forbidden',outer.appendChild(new Element()));
  }
  for(const style of [{opacity:'0'},{display:'none'},{visibility:'collapse'},{contentVisibility:'hidden'}]){
    const outer=p.body.appendChild(new Element());outer.style=style;p.add('forbidden',outer.appendChild(new Element()));
  }
  const cheap=p.body.appendChild(new Element());cheap.getBoundingClientRect=()=>assert.fail('unnecessary geometry');
  p.add('https://example.test',cheap);p.add('中文文字',cheap);
  const visible=p.body.appendChild(new Element());visible.style.display='contents';visible.rect={width:0,height:0};
  p.add('source visible',visible);await p.start();
  assert.equal(p.posts().length,1);assert.ok(!p.posts()[0].text.includes('forbidden'));
  assert.equal(visible.textContent,'譯文 visible');
});
test('M08 M09 M10 changed whitespace and newly hidden ancestor block late paint',async()=>{
  const gate=deferred();
  const p=page(['source same'],{send:r=>r.action==='submitTranslationJob'?gate.promise:undefined});
  const outer=p.body.appendChild(new Element());const inner=p.add('source same',outer);
  await p.start();p.originals[0].textContent+=' ';outer.style.opacity='0';
  gate.resolve({success:true,state:'succeeded',translation:'translated'});await tick();
  assert.ok(inner.isConnected&&p.originals[0].isConnected);
});

test('Sensitive paragraphs stay out of every cache and translation message, including dynamic text',async()=>{
  const marker='Q'.repeat(36);
  const samples=['API_KEY='+marker,'token: '+marker,'Bearer '+marker,'sk-'+marker,'xai-'+marker,
    'eyJ'+marker+'.eyJ'+marker+'.'+marker,'-----BEGIN '+'PRIVATE KEY-----\n'+marker+'\n-----END '+'PRIVATE KEY-----',
    'Contact user'+'@example.test for details','https:'+'//test:'+marker+'@example.test',
    'Cookie: sid='+marker,'password='+marker];
  const p=page([...samples,'source article on basic '+'understanding of API keys and password policies']);
  const parent=p.body.appendChild(new Element('p'));
  p.add('Email us at test',parent);
  p.add('@example.test now',parent.appendChild(new Element('b')));
  await p.start();
  assert.equal(p.status().sensitiveSkipped,samples.length+2);
  assert.equal(p.posts().length,1);
  assert.ok(p.posts()[0].text.includes('source article'));
  p.mutate([p.add('client_secret='+marker)]); await p.advance(810);
  assert.equal(p.status().sensitiveSkipped,samples.length+3);
  assert.equal(p.posts().length,1);
  const messages=JSON.stringify(p.calls);
  assert.ok(!messages.includes(marker) && !messages.includes('@example.test'));
});
test('Keyboard and pointer can read, dismiss and reopen the original tooltip without stale ARIA',async()=>{
  const p=page(['source article']);await p.start();
  const span=p.body.querySelector('.lm-translated');
  assert.equal(span.getAttribute('tabindex'),'0');
  await span.fire('focusin');
  const tip=p.body.querySelector('.lm-hover-tooltip');
  assert.equal(tip.getAttribute('role'),'tooltip');
  assert.equal(tip.textContent,'source article');
  assert.equal(span.getAttribute('aria-describedby'),tip.id);
  p.events.keydown({key:'Escape'});
  assert.equal(span.getAttribute('aria-describedby'),null);
  assert.equal(tip.isConnected,false);
  await span.fire('mouseenter');await span.fire('mouseleave');
  const next=p.body.querySelector('.lm-hover-tooltip');
  await next.fire('mouseenter');await p.advance(200);
  assert.ok(next.isConnected);
  await next.fire('mouseleave');await p.advance(200);
  assert.equal(next.isConnected,false);
  await span.fire('focusin');await span.fire('focusout');await p.advance(200);
  assert.equal(span.getAttribute('aria-describedby'),null);
  p.message('setBilingualMode',{bilingualMode:true});
  assert.equal(span.getAttribute('tabindex'),null);
  p.message('restoreTranslation');
  assert.equal(span.listeners.focusin,undefined);
  assert.equal(p.body.childNodes[0],p.originals[0]);
});

test('Private key boundaries protect separate text nodes and leave the next article alone',async()=>{
  const body='X'.repeat(60);
  const p=page(['-----BEGIN '+'PRIVATE KEY-----', body, '-----END '+'PRIVATE KEY-----','source article']);
  await p.start();
  assert.equal(p.status().sensitiveSkipped,3);
  assert.equal(p.posts().length,1);
  assert.ok(!JSON.stringify(p.calls).includes(body));
});
