import {sandbox,uid,id,tick} from './helpers.mjs';

export class Element {
  constructor(name='div',value=''){
    this.tagName=name.toUpperCase();this.nodeType=name==='#text'?3:1;
    this.childNodes=[];this.style={};this.dataset={};this.listeners={};this.attrs={};this.value=value;
    this.className='';this.data=value;
    const list=()=>this.className.split(/\s+/).filter(Boolean);
    this.classList={contains:c=>list().includes(c),add:c=>this.className=[...new Set([...list(),c])].join(' '),
      remove:c=>this.className=list().filter(k=>k!==c).join(' '),
      toggle:(c,v)=>this.classList[(v??!this.classList.contains(c))?'add':'remove'](c)};
  }
  get parentElement(){return this.parentNode}
  get isConnected(){return this.root||!!this.parentNode?.isConnected}
  get textContent(){return this.nodeType===3?this.data:this.childNodes.map(n=>n.textContent).join('')}
  set textContent(t){if(this.nodeType===3)this.data=t;else this.replaceChildren(...(t?[new Element('#text',String(t))]:[]))}
  setAttribute(k,v){this.attrs[k]=String(v)}
  getAttribute(k){return this.attrs[k]??null}
  removeAttribute(k){delete this.attrs[k]}
  addEventListener(ev,fn){this.listeners[ev]=fn}
  removeEventListener(ev){delete this.listeners[ev]}
  async fire(ev){await this.listeners[ev]?.({currentTarget:this,target:this,preventDefault(){}});await tick()}
  appendChild(n){n.remove();n.parentNode=this;this.childNodes.push(n);return n}
  append(...nodes){for(const n of nodes)this.appendChild(n)}
  replaceChildren(...nodes){for(const n of [...this.childNodes])n.remove();this.append(...nodes)}
  replaceChild(next,prev){const i=this.childNodes.indexOf(prev);if(i<0)throw Error('missing');prev.parentNode=null;this.childNodes[i]=next;next.parentNode=this}
  remove(){if(this.parentNode)this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this),1);this.parentNode=null}
  *walk(){for(const n of this.childNodes){yield n;yield* n.walk()}}
  matches(sel){return sel.split(/,\s*/).some(s=>s[0]==='.'?this.classList.contains(s.slice(1)):
    s==='[hidden]'?this.hidden:s==='[aria-hidden="true"]'?this.attrs['aria-hidden']==='true':this.tagName===s.toUpperCase())}
  closest(sel){return this.matches(sel)?this:this.parentElement?.closest(sel)}
  querySelectorAll(sel){return [...this.walk()].filter(n=>n.matches(sel))}
  querySelector(sel){return this.querySelectorAll(sel)[0]||new Element()}
  getBoundingClientRect(){return this.rect||{top:1,bottom:2,width:20,height:10}}
}
export function page(texts=[],options={}){
  const calls=[],observers=[],timers=new Map(),events={};
  const body=new Element('body');body.root=true;
  const add=(text,parent=body)=>parent.appendChild(new Element('#text',text));
  const originals=texts.map(t=>add(t));
  const document={body,createElement:t=>new Element(t),createElementNS:(_,t)=>new Element(t),
    createRange:()=>({selectNodeContents(){},getClientRects:()=>[{width:10,height:10}]}),
    createTreeWalker:root=>{const nodes=[...root.walk()].filter(n=>n.nodeType===3);return {nextNode:()=>nodes.shift()}}};
  class MutationObserver{
    constructor(fn){this.fn=fn;observers.push(this)}
    observe(){this.active=true}
    disconnect(){this.active=false}
  }
  let serial=0;
  const setTimeout=(fn,ms)=>{timers.set(++serial,{fn,ms});return serial};
  const clearTimeout=n=>timers.delete(n);
  const advance=async ms=>{for(const [k,t] of [...timers])if(t.ms<=ms){timers.delete(k);t.fn()}await tick()};
  async function sendMessage(r) {
    calls.push(r);
    const override=await options.send?.(r);
    if(override!==undefined)return override;
    if(r.action==='beginTranslationSession')return {success:true,sessionId:uid(),snapshot:{parallelRequests:5,batchSize:40,
      targetLanguage:'Traditional Chinese',skipChinese:true,...options.snapshot}};
    if(r.action==='getCachedTranslations')return {success:true,translations:options.cache||{}};
    if(r.action==='submitTranslationJob') return {success:true,state:'succeeded',translation:r.text.replace(/source/g,'譯文')};
    return {success:true};
  }
  const window={innerWidth:1024,innerHeight:800,removeEventListener:k=>delete events[k],setTimeout,clearTimeout,addEventListener:(k,fn)=>events[k]=fn};
  const chrome={runtime:{id,sendMessage,onMessage:{addListener:fn=>events.message=fn}}};
  const box=sandbox({chrome,document,window,MutationObserver,Node:{TEXT_NODE:3,ELEMENT_NODE:1},NodeFilter:{SHOW_TEXT:4},
    getComputedStyle:n=>({opacity:'1',getPropertyValue:k=>n.style[k]||'',...n.style}),setTimeout,clearTimeout});
  box.load('sensitive-text.js');
  box.load('content.js');
  const message=(action,extra={})=>{let result;events.message({action,...extra},{id},r=>result=r);return result};
  const mutate=(addedNodes=[],removedNodes=[])=>observers.filter(o=>o.active).forEach(o=>o.fn([{type:'childList',target:body,addedNodes,removedNodes}]));
  const posts=()=>calls.filter(c=>c.action==='submitTranslationJob');
  return {...box,document,originals,body,add,calls,posts,message,mutate,advance,observers,timers,events,
    start:async()=>{message('startTranslation');await tick()},status:()=>message('getTranslationStatus')};
}
