import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {webcrypto as crypto} from 'node:crypto';

export const source = path=>readFileSync(new URL('../../'+path,import.meta.url),'utf8');
export const uid = ()=>crypto.randomUUID();
export const deferred = ()=>Promise.withResolvers();
export const tick = ()=>new Promise(resolve=>setImmediate(resolve));
export const base = 'http://127.0.0.1:8787';
export const origin = 'https://page.test';
export const instance = uid();
export const id = 'a'.repeat(32);
export const popup = {id,url:'chrome-extension://'+id+'/popup.html'};
export const sender = {id,tab:{id:7},frameId:0,documentId:uid(),origin,url:origin+'/article'};
export const completion = content=>({choices:[{message:{content}}]});
export const response = (body,status=200)=>new Response(status===204?null:JSON.stringify(body),{status});
export function health() {
  const clis = {};
  for(const [engine,model] of Object.entries({gpt:'gpt-6.3-astra',agy:'gemini-4-neon',grok:'grok-4.7'})){
    const fast = engine === 'grok';
    const efforts = ['low','high'];
    const models = engine==='gpt' ? [{id:model,base_model:model}] :
      efforts.map(effort=>({id:model+'-'+effort+(fast&&effort==='low'?'-fast':''),base_model:model,effort,
        ...(fast?{fast:effort==='low'}:{})}));
    if (fast) models.unshift({id:model,base_model:model,fast:false},{id:model+'-fast',base_model:model,fast:true});
    clis[engine]={id:engine,available:true,supports_fast:engine!=='agy',efforts,
      default_config:{model,effort:'low',fast},models:models.map(m=>({...m,label:m.id})),
      base_models:[{id:model,label:model,efforts,supports_fast:engine!=='agy',has_effort_suffix:engine!=='gpt'}]};
  }
  return {status:'ok',service:'ai-translator-cli-bridge',protocol_version:2,instance_id:instance,clis,
    host:'127.0.0.1',port:8787,default_engine:'grok',max_concurrency:6,timeout_sec:120,cache_size:500,cache_entries:0,
    capabilities:{jobs_v1:true,job_cancel:true,job_idempotency:true,cache_no_store:true,cache_refresh:true,tagged_batch_v1:true},
    auth:{mode:'compatible',token_required:false,allow_no_origin:true},
    limits:{max_body_bytes:2097152,agy_max_prompt_bytes:131072,job_result_ttl_sec:60,max_jobs:64}};
}
export function sandbox(extra={}) {
  const context=vm.createContext({URL,TextEncoder,TextDecoder,AbortController,crypto,btoa,structuredClone,clearTimeout,setTimeout,
    console:{warn(){throw Error('Unexpected console')},error(){throw Error('Unexpected console')}},...extra});
  const run = script=>vm.runInContext(script,context);
  context.importScripts=file=>run(source(file));
  return {context,run,load:context.importScripts};
}

export const begin = (trigger='manual')=>({action:'beginTranslationSession',runId:uid(),trigger});
export const submit = (session,text='synthetic input')=>({...session,action:'submitTranslationJob',operationId:uid(),text,inputFormat:'plain'});
export function worker(data={}, options={}) {
  const calls=[], notices=[],events={},access=[];
  const storage={};
  for(const name of ['sync','local','session']){
    const values=data[name]??={};
    storage[name]={
      async setAccessLevel({accessLevel}){access.push([name,accessLevel])},
      async get(keys){
        const list=keys==null?Object.keys(values):[keys].flat();
        return structuredClone(Object.fromEntries(list.filter(k=>Object.hasOwn(values,k)).map(k=>[k,values[k]])));
      },
      async set(patch){
        if(options.limit && Object.keys(patch.translationCacheV2||{}).length>options.limit)throw Error('QUOTA');
        Object.assign(values,structuredClone(patch));
      },
      async remove(key){delete values[key]}
    };
  }
  const event=name=>({addListener(fn){events[name]=fn}});
  const chrome={storage,permissions:{onRemoved:event('permissionRemoved'),contains:async({origins})=>origins[0].startsWith('http://')||!!options.granted},
    runtime:{id,getURL:file=>'chrome-extension://'+id+'/'+file,onMessage:event('message'),onInstalled:event('install')},
    contextMenus:{onClicked:event('click'),create(){},async removeAll(){}},
    scripting:{async executeScript(){return [{documentId:sender.documentId}]},async insertCSS(){}},
    tabs:{onRemoved:event('removed'),onUpdated:event('updated'),async sendMessage(tabId,msg,target){notices.push({tabId,msg,target});return {success:true}}}};
  let now=Date.now();
  const clock=class extends Date { static now(){return now} };
  async function fetch(url,init) {
    const body=init.body&&JSON.parse(init.body);
    calls.push({url,init,body});
    if(options.fetch)return options.fetch(url,init,body);
    if(url.includes('/health'))return response(options.health||health());
    if(init.method==='DELETE')return response(null,204);
    if(url.endsWith('/v1/jobs'))return response({state:'queued',job_id:body.request_id,instance_id:instance,poll_after_ms:500},202);
    if(url.includes('/jobs/'))return response({state:'succeeded',job_id:url.split('/').pop(),instance_id:instance,result:completion('translated')});
    return response(completion('translated'));
  }
  const box=sandbox({fetch,chrome,Date:clock});
  box.load('background.js');
  const send=(req,from=sender)=>new Promise(resolve=>{
    if(!events.message(structuredClone(req),from,r=>resolve(structuredClone(r)))) resolve(null);
  });
  const ui=req=>send(req,popup);
  return {data,events,calls,notices,send,ui,access,advance:ms=>now+=ms,...box};
}
