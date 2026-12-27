/* Offline unit harness. No browser, network, hardware decoder or external APIs.
 * The HTML, dependency bundle, WebAssembly and MP4 sample tables are real.
 * Only the DOM, raster and decoded bitmaps are represented by tiny fixtures. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const html=fs.readFileSync(process.argv[2],'utf8');
const page=process.argv[3];
const nodes={};
let painted=0;
const bitmap=()=>({width:64,height:36,close(){}});
class Element {
  constructor(tag='div') {
    this.tag=tag;this.value='';this.dataset={};this.style={};this.attrs={};this.events={};
    this.children=[];this.hidden=false;this.width=64;this.height=36;
  }
  // Keep the synthetic raster small. Source indexing still uses actual sample tables.
  set width(n){this.w=this.id==='screen'?64:n;}
  set height(n){this.h=this.id==='screen'?36:n;}
  get width(){return this.w;}
  get height(){return this.h;}
  append(...values){this.children.push(...values);}
  removeAttribute(name){delete this.attrs[name];}
  setAttribute(name,value){this.attrs[name]=value;}
  addEventListener(event,fn){this.events[event]=fn;}
  removeEventListener(event){delete this.events[event];}
  click(){if(!this.disabled)(this.events.click||this.onclick||(()=>{}))({target:this});}
  set innerHTML(value){parse(value);}
  pause(){}
  load(){}
  getContext(){
    const raster=(w,h)=>({width:w,height:h,data:new Uint8ClampedArray(w*h*4)});
    return new Proxy({canvas:this,createImageData:raster,getImageData:(x,y,w,h)=>raster(w,h),
      putImageData:()=>{if(this===nodes.screen)painted++;}},
    {get:(obj,k)=>obj[k]??(()=>{})});
  }
}
function parse(source){
  for(const m of source.matchAll(/<(\w+)[^>]*\bid="([^"]+)"[^>]*>/g)){
    const [tag,type,id]=m;
    const el=new Element(type);
    el.id=id;el.hidden=/\bhidden\b/.test(tag);
    el.value=tag.match(/value="([^"]+)"/)?.[1]||'';
    nodes[id]=el;
  }
}
parse(html.split('<script>')[0]);
const tabs=['cut','grade','layer','agent'].map(tab=>Object.assign(new Element('button'),{dataset:{tab}}));
const document={
  createElement:t=>new Element(t),getElementById:id=>nodes[id],
  querySelectorAll:q=>q==='[data-tab]'?tabs:q==='[data-op]'?[]:Object.values(nodes).filter(e=>q.includes(e.tag)),
  addEventListener(){}
};
class VideoDecoder{
  static async isConfigSupported(){return {supported:true};}
  constructor(opts){this.output=opts.output;this.state='unconfigured';}
  configure(){this.state='configured';}
  decode(data){this.output({...bitmap(),timestamp:data.timestamp});}
  flush(){return Promise.resolve();}
  close(){this.state='closed';}
}
const sandbox={document,Uint8ClampedArray,innerWidth:980,VideoDecoder,File,URL,Blob,atob,console,performance,setTimeout,clearTimeout,
  createImageBitmap:async()=>bitmap(),EncodedVideoChunk:class{constructor(data){this.timestamp=data.timestamp;}},
  fetch(){throw new Error('Standalone unexpectedly requested the network');}};
vm.createContext(sandbox);
const scripts=Array.from(html.matchAll(/<script(?: type="module")?>([\s\S]*?)<\/script>/g),m=>m[1]);
assert.equal(scripts.length,2);
scripts.forEach(script=>vm.runInContext(script,sandbox,{filename:'embedded.js'}));
async function eventually(check){
  const deadline=Date.now()+9000;
  while(!check()){
    if(Date.now()>deadline)throw new Error('Editor timeout. '+nodes.status.textContent);
    await new Promise(resolve=>setTimeout(resolve,10));
  }
}
async function worker(){
  const scope='https://offline.invalid/tools/cutforge/';
  const prefix='cutforge-'+encodeURIComponent(scope)+'@';
  const old=prefix+'old',events={},cached=new Map();
  let claimed=false,deleted=false;
  const self={registration:{scope},addEventListener:(event,fn)=>{events[event]=fn;},
    clients:{async claim(){claimed=true;}}};
  const caches={
    async keys(){return [old,'unrelated-scope'];},
    async delete(key){assert.equal(key,old);deleted=true;},
    async open(){return {
      async addAll(requests){
        for(const request of requests){
          assert(request.url.startsWith(scope));
          cached.set(request.url,new Response(fs.readFileSync(path.join(page,request.url.slice(scope.length)))));
        }
      },
      async match(url){return cached.get(url)?.clone();}
    };}
  };
  vm.runInNewContext(fs.readFileSync(path.join(page,'sw.js'),'utf8'),{self,caches,Request,Response,URL});
  const run=(type,request)=>new Promise(resolve=>events[type]({request,waitUntil:resolve,respondWith:resolve}));
  await run('install');await run('activate');
  assert(claimed&&deleted);
  const manifest=JSON.parse(fs.readFileSync(path.join(page,'manifest.webmanifest'),'utf8'));
  for(const p of [manifest.start_url,'./','?shortcut=1']){
    const response=await run('fetch',new Request(new URL(p,scope)));
    assert.match(await response.text(),/native\.js/);
  }
  const range=r=>run('fetch',new Request(scope+'demo.mp4',{headers:{Range:r}}));
  const actual=fs.readFileSync(path.join(page,'demo.mp4'));
  for(const [value,slice] of [['bytes=0-1',actual.subarray(0,2)],['bytes=-202',actual.subarray(-202)],
      ['bytes=137-154',actual.subarray(137,155)],['bytes=129-',actual.subarray(129)]]){
    const res=await range(value);
    assert.equal(res.status,206);
    assert.deepEqual(Buffer.from(await res.arrayBuffer()),slice);
  }
  assert.equal((await range('bytes=900000000-')).status,416);
  assert.equal(cached.size,fs.readdirSync(page).length-1);
  for(const {src} of manifest.icons)assert(cached.has(new URL(src,scope).href));
  assert(!cached.has(scope+'app.js'));
}
(async()=>{
  await eventually(()=>painted>0);
  assert.equal(nodes.goto.max,239);
  assert.equal(nodes.status.dataset.error,'false');
  tabs[3].click();
  nodes.json.value='[{"op":"trim","start":0,"end":48},{"op":"grade","scopes":true,"contrast":1.1}]';
  nodes.apply.click();
  await eventually(()=>nodes.screen.cutforgeScopes);
  assert.equal(nodes.goto.max,47);
  assert.equal(nodes.screen.cutforgeScopes.frame,47);
  nodes.undo.click();assert.equal(nodes.goto.max,239);
  nodes.redo.click();assert.equal(nodes.goto.max,47);
  const split=JSON.stringify([{op:'split',at:240}]);
  nodes.json.value=split;nodes.apply.click();
  assert.equal(nodes.status.dataset.error,'true');
  assert.equal(nodes.goto.max,47);
  await worker();
  console.log('Standalone booted without fetch, parsed real MP4, edited and measured synthetic frames. Cached app and byte ranges passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
