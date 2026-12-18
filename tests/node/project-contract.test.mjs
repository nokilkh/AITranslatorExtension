import test from 'node:test';
import assert from 'node:assert/strict';
import {existsSync, lstatSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

const read = file => readFileSync(new URL('../../' + file, import.meta.url), 'utf8');

test('H01 M22 L14 manifest permissions, paths and cloud disclosure', () => {
  const m = JSON.parse(read('manifest.json'));
  const locale = JSON.parse(read('_locales/en/messages.json'));
  assert.equal(m.manifest_version, 3);
  assert.equal(m.minimum_chrome_version, '116');
  assert.deepEqual(m.permissions, ['activeTab','storage','scripting','contextMenus']);
  assert.deepEqual(m.host_permissions, ['http://localhost/*','http://127.0.0.1/*']);
  assert.deepEqual(m.optional_host_permissions, ['https://*/*']);
  const [content] = m.content_scripts;
  assert.deepEqual(content.matches, ['http://*/*','https://*/*']);
  for (const host of ['chrome.google.com','chromewebstore.google.com'])
    assert.ok(content.exclude_matches.includes('https://' + host + '/*'));
  for (const [,key] of JSON.stringify(m).matchAll(/__MSG_(\w+)__/g)) assert.ok(locale[key].message);
  assert.match(locale.extDescription.message, /cloud/i);
  assert.ok(locale.extDescription.message.length <= 132);
  for (const file of [...Object.values(m.icons), ...Object.values(m.action.default_icon),
    ...content.js, ...content.css, m.background.service_worker, m.action.default_popup, 'bridge-contract.js'])
    assert.ok(existsSync(new URL('../../' + file, import.meta.url)));
});

test('L03 L04 motion, CSS variables and theme', () => {
  for (const css of [read('popup.html').split('<style>')[1].split('</style>')[0], read('content.css')]) {
    const vars = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(m=>m[1]));
    for (const [,v] of css.matchAll(/var\((--[\w-]+)/g)) assert.ok(vars.has(v), v);
    for (const color of ['#1E1E2E','#CDD6F4','#FF007F']) assert.ok(css.toUpperCase().includes(color));
    const reduced = css.split('prefers-reduced-motion: reduce')[1];
    assert.match(reduced, /animation:\s*none/);
    assert.match(reduced, /transition:\s*none/);
    assert.doesNotMatch(css, /animation-iteration-count:\s*\d+ms/);
  }
});

test('L04 L09 M14 M21 M22 popup controls scoped to advanced settings with unique DOM IDs', () => {
  const html = read('popup.html');
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(ids.length, new Set(ids).size);
  const references = [...read('popup.js').matchAll(/(?:getElementById|\$)\(['"]([\w-]+)['"]\)/g)];
  assert.ok(references.length > 15);
  for (const [,id] of references) assert.ok(ids.includes(id), id);
  const advanced = html.match(/<details\s+id="advancedSettings"(?![^>]*\bopen\b)[^>]*>([\s\S]+?)<\/details>/)?.[1];
  for (const id of ['applyBridgeBtn','bridgeAuthToken','forgetBridgeToken','cacheRetentionDays','clearOriginCache',
    'clearAllCache','persistentCacheEnabled','excludeCurrentOrigin','autoTranslateScope','cachePrivacyNotice'])
    assert.ok(advanced?.includes('id="' + id + '"'), id);
  assert.ok(ids.includes('retranslateBtn'));
  assert.deepEqual([...html.matchAll(/<script src="([^"]+)"/g)].map(m=>m[1]), ['bridge-contract.js','popup.js']);
  assert.match(html,/350px/);
});

test('M24 content and popup do not route diagnostics into UI or console',()=>{
  for (const file of ['background.js','popup.js','content.js','bridge-contract.js']) {
    const source=read(file);
    assert.equal(/\bconsole\.(error|log|warn|debug|info)\s*\(/.test(source),false,file);
    if (file==='content.js' || file==='popup.js') assert.equal(/\b\w+\.message\b/.test(source),false,file);
  }
});
test('L04 dynamic layout values are tokenized and popup label targets resolve',()=>{
  const html=read('popup.html');
  const ids=new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]));
  for(const [,name] of html.matchAll(/\b(?:for|aria-labelledby)="([^"]+)"/g))assert.ok(ids.has(name),name);
  for(const source of [html.split('<style>')[1].split('</style>')[0],read('content.css')]){
    const rules=source.replace(/:root\s*\{[^}]*\}/g,'').replace(/\/\*[\s\S]*?\*\//g,'');
    assert.equal(/(?:^|[ :,(])(?:\d*\.?\d+(?:px|em|ms|s)\b|rgba?\(|#[0-9a-f]{6}\b)/im.test(rules),false);
  }
});

const root = fileURLToPath(new URL('../../', import.meta.url));
const scripts = ['bridge/start.sh', 'bridge/launchagent.sh', 'bridge/python.sh', 'bridge/server.py'];
const runtime = [...scripts, 'manifest.json', '_locales/en/messages.json', 'bridge-contract.js',
  'popup.html', 'popup.js', 'background.js', 'sensitive-text.js', 'content.js', 'content.css',
  'icons/icon16.png', 'icons/icon48.png', 'icons/icon128.png', 'icons/icon.svg',
  ...['agent_manager', 'cli_runtime', 'jobs', 'management_health', 'runtime_config', 'safe_log']
    .map(name => 'bridge/' + name + '.py')];
const readmes = ['README.md', 'README.en.md'];

function git(args, cwd = root, input = '', allowed = [0]) {
  const proc = spawnSync('git', args, {cwd, input, encoding:'utf8', env:{}, timeout:5000});
  assert.ok(allowed.includes(proc.status), 'Git check failed');
  return proc.stdout;
}

test('L10 current requirements match runtime defaults and later acceptance criteria', () => {
  assert.match(read('bridge/runtime_config.py'), /"max_concurrency":\s*\(6,/);
  assert.match(read('background.js'), /executionSettings:\s*\{parallelRequests:\s*5,\s*batchSize:\s*40\}/);
  if (!existsSync(join(root, 'REQUIREMENTS.md'))) return;
  const current = read('REQUIREMENTS.md').split('\n## 2. 目前有效要求\n')[1];
  const spec = current.split('\n## 3.')[0];
  const rule = id => spec.split('\n').find(line => line.startsWith('- **' + id + '**'));
  assert.match(rule('R004'), /BRIDGE_MAX_CONCURRENCY=6\b/);
  assert.match(rule('R015'), /parallelRequests:\s*5,\s*batchSize:\s*40\b/);
  assert.match(rule('R013'), /並行預設 5（1–10）.*預設 40 段/);
  assert.match(rule('R017'), /Bridge 預設 6，前端預設並行 5、每批最多 40 段/);
  assert.doesNotMatch(spec, /MAX_CONCURRENCY=3\b|parallelRequests:\s*3\b|batchSize:\s*25\b/);
  for (let n = 21; n <= 28; n++) {
    assert.ok(rule('R0' + n));
    assert.ok(current.includes('**AC' + (n - 13) + '**'));
  }
  for (const key of ['jobs_v1','BRIDGE_EXTENSION_IDS','BRIDGE_TOKEN_FILE','BRIDGE_AGY_INPUT_MODE',
    'agy_max_prompt_bytes','no-store','exact origin','subprocess.run']) assert.ok(spec.includes(key), key);
});

test('L11 Git and Cursor exclude local artifacts and retain all release files', () => {
  const local = ['.plans/review.md','.codex/settings.json','.cursor/settings.json','.gemini/settings.json',
    '.agents/config.json','.vscode/settings.json','.env.local','.envrc','private.key','client.p12','client.pfx',
    'signing.pem','plan.md','fix-plan.md','review.md','draft-full-review.md','notes-review-notes.md',
    'project-implementation-plan.md','draft.local.md','implementation_plan.md','notes.review.md',
    'debug-request.json','test-output.json','popup-screenshot.png','output.tmp.txt','logs/server.txt','worker.log','trace.log.1',
    'debug/request.json','tmp/output.json','temp/dump.txt','.cache/response','test-results/run.json',
    'playwright-report/index.html','screenshots/popup.png','screenshot-1.png','recordings/sample.mov',
    'artifacts/run.txt','coverage/summary.json','ai-translator-cache-example.json','bridge/test.local.json',
    'bridge/config.local.plist','bridge/.empty-workspace/file','node_modules/pkg/index.js','dist/build.zip',
    'build/manifest.json','bridge/__pycache__/jobs.pyc','test-output/run.txt'];
  const docs = ['AGENTS.md','GEMINI.md','CLAUDE.md','REQUIREMENTS.md','PROGRESS.md'];
  const keep = new Set([...runtime, ...readmes, 'LICENSE', 'tests/run-offline.py',
    'tests/node/project-contract.test.mjs', 'tests/python/test_jobs.py',
    ...readdirSync(join(root,'bridge')).filter(f=>/\.(py|sh)$/.test(f)).map(f=>'bridge/'+f)]);
  for (const file of keep) assert.ok(lstatSync(join(root,file)).isFile(), file);

  function check(cwd, args, excluded, included) {
    const input = [...excluded, ...included].join('\0') + '\0';
    const output = git([...args,'check-ignore','--no-index','--stdin','-z'],cwd,input,[0,1]);
    assert.deepEqual(output.split('\0').filter(Boolean).sort(), [...excluded].sort());
  }
  check(root, [], [...local, ...docs], keep);
  // Test each file independently using Git's matcher. Leave the real index untouched.
  const dir = mkdtempSync(join(root, '.translator-ignore-'));
  try {
    const args = ['--git-dir=' + git(['rev-parse','--absolute-git-dir']).trim(), '--work-tree=' + dir];
    const ignoreFiles = ['.gitignore', ...(existsSync(join(root, '.cursorignore')) ? ['.cursorignore'] : [])];
    for (const file of ignoreFiles) {
      writeFileSync(join(dir,'.gitignore'), read(file));
      if (file === '.gitignore') check(dir, args, [...local, ...docs], keep);
      else check(dir, args, local, [...keep, ...docs]);
    }
  } finally {
    rmSync(dir, {recursive:true, force:true});
  }
});

test('L12 release entrypoints have executable worktree and Git modes', () => {
  for (const file of scripts) {
    const info = lstatSync(join(root,file));
    assert.ok(info.isFile() && (info.mode & 0o7777) === 0o755, file);
    const index = git(['ls-files','--stage','--',file]);
    if (index) assert.match(index, /^100755 [a-f0-9]+ 0\t/);
    else {
      assert.equal(git(['ls-files','--others','--exclude-standard','--',file]).trim(),file);
      const mode = git(['diff','--no-index','--summary','--','/dev/null',file],root,'',[1]);
      assert.match(mode, /create mode 100755 /);
    }
  }
});

test('L13 L14 M29 bilingual API, settings, reload and offline checks stay aligned', () => {
  const settings = [...read('bridge/runtime_config.py').matchAll(/"(\w+)": \((\d+), (\d+), (\d+)\)/g)];
  assert.ok(settings.length >= 12);
  const docs = readmes.map(read);
  const keys = doc => [...new Set(doc.match(/\bBRIDGE_[A-Z_]+\b/g))].sort();
  assert.deepEqual(keys(docs[0]), keys(docs[1]));
  for (const doc of docs) {
    for (const path of runtime.filter(p=>!p.startsWith('icons/'))) assert.ok(doc.includes(path.split('/').pop()),path);
    for (const [_,name,value,min,max] of settings) {
      const key = 'BRIDGE_' + name.toUpperCase();
      assert.ok(doc.includes('| `' + key + '` | `' + value + '` | ' + min + '–' + max + ' |'),key);
    }
    for (const term of ['GET /health','GET /v1/models','POST /v1/chat/completions','SSE',
      'Job API v1','POST /v1/jobs','GET /v1/jobs/{job_id}','DELETE /v1/jobs/{job_id}',
      'X-Job-Key','BRIDGE_AUTH_MODE','BRIDGE_EXTENSION_IDS','BRIDGE_ALLOW_NO_ORIGIN',
      'BRIDGE_TOKEN_FILE','BRIDGE_AGY_INPUT_MODE','BRIDGE_REQUIRE_VERIFIED_NO_TOOLS',
      'BRIDGE_AUTH_MODE=strict','auth_rate_limited','--print-timeout','agy_stream_unsupported',
      'gpt-6.3-astra','sensitive-text.js','cache_scope','驗證並套用','重新連線',
      'stream-json','argv','UTF-8','subprocess.run','no-store','exact origin','chrome.storage.session',
      'chrome://extensions/','Reload','./bridge/start.sh','./bridge/launchagent.sh restart',
      './bridge/launchagent.sh install','python3 -B tests/run-offline.py','git diff --check',
      'tests/','node --check bridge-contract.js','bash -n bridge/python.sh']) assert.ok(doc.includes(term),term);
    assert.match(doc, /\| `BRIDGE_PORT` \| `8787` \| 1–65535 \|/);
    assert.match(doc, /\| `content\.js`.*Reload.*(?:分頁|target tab)/);
    assert.match(doc, /\| `bridge\/server\.py`.*start\.sh.*launchagent\.sh restart/);
    assert.match(doc, /\| `bridge\/launchagent\.sh`.*launchagent\.sh install/);
    assert.ok(/雲端|cloud/i.test(doc));
    assert.doesNotMatch(doc,/\b(?:kill|pkill|killall)\b/i);
  }
});

test('L15 evidence distinguishes integration boundaries and maps each ID to a named test file', () => {
  const expected = [['H',6],['M',29],['L',15]].flatMap(([level,size]) =>
    Array.from({length:size}, (_,n)=>level+String(n+1).padStart(2,'0')));
  if (!existsSync(join(root, 'PROGRESS.md'))) {
    const found = new Set();
    for (const [sub, re] of [['python', /^\s*def test_([A-Za-z0-9_]+)\(/gm], ['node', /^\s*test\(['"]([^'"]+)/gm]]) {
      for (const file of readdirSync(join(root, 'tests', sub)).filter(f => /\.(py|test\.mjs)$/.test(f))) {
        for (const [, title] of read('tests/' + sub + '/' + file).matchAll(re)) {
          for (const tok of title.split(/[_ ]/)) if (/^[HML]\d\d$/.test(tok)) found.add(tok);
        }
      }
    }
    assert.deepEqual([...found].sort(), [...expected].sort());
    return;
  }
  const report = read('PROGRESS.md').split('## 第 2 波記錄')[0];
  for (const label of ['Phase 6','靜態檢查','離線模擬測試','本機實機驗證','尚待驗證邊界',
    'Chrome','雲端 CLI','stream-json','LaunchAgent','50/50']) assert.ok(report.includes(label),label);
  const rows = [...report.matchAll(/^\| ([HML]\d\d) \| .+? \| `([\w.-]+)` \|/gm)];
  assert.deepEqual(rows.map(row=>row[1]).sort(),expected.sort());
  for (const [,id,file] of rows) {
    const python = file.endsWith('.py');
    const source = read('tests/' + (python?'python/':'node/') + file);
    const titles = python ? /^\s*def test_([A-Za-z0-9_]+)\(/gm : /^\s*test\(['"]([^'"]+)/gm;
    assert.ok([...source.matchAll(titles)].some(m=>m[1].split(/[_ ]/).includes(id)),id);
  }
});

test('WCAG AA for normal, hover, pressed, selected, footer and body colors',()=>{
  const css=read('popup.html').split('<style>')[1].split('</style>')[0];
  const palette=new Map([...css.matchAll(/(--[\w-]+):\s*#([a-f\d]{6});/gi)].map(m=>[m[1],m[2]]));
  const rule=selector=>css.split(selector+' {')[1].split('}')[0];
  const color=(rules,key)=>{
    const token=rules.match(new RegExp('\\b'+key+':\\s*var\\((--[\\w-]+)\\)'))?.[1];
    assert.ok(palette.has(token),key);
    const [r,g,b]=palette.get(token).match(/../g).map(h=>parseInt(h,16)/255)
      .map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4);
    return .2126*r+.7152*g+.0722*b;
  };
  const body=rule('body'), primary=rule('.btn-primary');
  assert.equal(palette.get('--accent-contrast'),'000000');
  assert.match(rule('.footer'),/color:\s*var\(--text-label\)/);
  for(const [label,rules] of [['normal',primary],['hover',rule('.btn-primary:hover:not(:disabled)')+primary],
    ['pressed',rule('.btn-primary:active:not(:disabled)')+primary],['selected',rule('.segment-btn[aria-checked="true"]')],
    ['footer',rule('.footer')+body],['body',body]]){
    const a=color(rules,'color'),b=color(rules,'background');
    const ratio=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
    assert.ok(ratio>=4.5,label+' '+ratio.toFixed(2));
  }
});
