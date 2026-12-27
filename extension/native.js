import {boot} from './native-core.js';
import {openClip,joinClips,exportCut} from './native-codec.js';
import {draw3d} from './native-space.js';

const $=id=>document.getElementById(id);
const screen=$('screen'), strip=$('strip'), proof=$('proof');
let core,clip,parts=[],state,ops=[],past=[],future=[],pos=0,busy=false,playing=false;
let previewJob=0,stripJob=0,rendered=null,liveGrade=null,previewRunning=false;
let tab='cut',url,playJob=0,openRequest=0;
const limits={exposure:['Exposición',-3,3,0,.05],contrast:['Contraste',0,2,1,.01],
  saturation:['Saturación',0,2.5,1,.01],warmth:['Temperatura',-1,1,0,.01],
  vignette:['Viñeta',0,1,0,.01],grain:['Grano',0,45,0,1]};
const instructions=[
  'Cuadro inicial 0. Rango [start,end). HH:MM:SS:FF o HH:MM:SS;FF en 29.97 y 59.94.',
  'delete admite audioOffset en cuadros. Negativo adelanta el corte de audio. Positivo lo retrasa.',
  'split {at} · trim · delete · reverse · duplicate · freeze · replace {source} · speed {rate}',
  'grade {exposure,contrast,saturation,warmth,vignette,grain,cdl,lut}',
  'cdl: {slope:[1,1,1],offset:[0,0,0],power:[1,1,1],saturation:1}. lut acepta el texto de un archivo .cube 3D.',
  'grade admite enabled, qualifier, wheels, log_wheels, curves, bloom y halation. Usa scopes:true para medir el resultado en esta guía.',
  'move {x,y,scale,rotation}',
  'text {text,x,y,size,color,opacity,rotation}',
  'space {shape: ring|orb|prism,x,y,size,color,turns,wire,opacity}',
  'En efectos, [valorInicial,valorFinal] anima. x e y van de 0 a 1. Los efectos se aplican al tiempo final.',
  'Ejemplo de formato en el botón superior.'
];
$('syntax').textContent=instructions.join('\n\n');
function msg(text,err=false){ $('status').textContent=text; $('status').dataset.error=String(err); }
function fail(err){msg(err.message||String(err),true);}
const listen=(id,evt,fn)=>$(id).addEventListener(evt, e=>{try{Promise.resolve(fn(e)).catch(fail);}catch(error){fail(error);}});
const click=(id,fn)=>listen(id,'click',fn);
const pad=(n,k=2)=>String(n).padStart(k,'0');
const count=()=>state?.order.length??0;
const clamp=(i)=>Math.min(Math.max(0,Math.round(i)||0),count()-1);
const range=()=>({start:+$('start').value,end:1+(+$('end').value)});
async function asset(name) {
  const embedded=globalThis.CF_EMBED?.[name];
  if(embedded) return Uint8Array.from(atob(embedded),c=>c.charCodeAt(0));
  const response=await fetch('./'+name);
  if(!response.ok) throw new Error('Falta '+name);
  return new Uint8Array(await response.arrayBuffer());
}
function updateButtons() {
  for(const b of document.querySelectorAll('button,input,select,textarea'))
    b.disabled=busy||(!clip&&!['open','file','demo'].includes(b.id));
  $('undo').disabled=busy||!past.length;
  $('redo').disabled=busy||!future.length;
}
function stop(){playing=false;playJob++;$('play').textContent='▶';}
function back() {
  proof.pause(); proof.hidden=true; screen.hidden=false; $('back').hidden=true;
}
function clearOutput() {
  back();
  if(url) {proof.removeAttribute('src');URL.revokeObjectURL(url);url=null;}
  $('save').hidden=true;
}
function clock(n){
  return core.timecode(n,clip.fps);
}
function selection(a,b){
  if(!state)return;
  const start=clamp(a),end=Math.max(start,clamp(b));
  $('start').value=start;$('end').value=end;
  $('length').textContent=(end-start+1)+' cuadros'; paintRail();
}
function sync(){
  $('goto').value=pos;$('seek').value=pos;
  $('time').textContent=clock(pos);$('total').textContent=' / '+(count()-1);
  $('source').textContent='ORIG. '+pad(state.order[pos],5);
  paintRail();
}
function paintRail(){
  if(!state)return;
  const ctx=strip.getContext('2d'), w=strip.width,h=strip.height;
  const {start,end}=range(),unit=w/count();
  ctx.fillStyle='#262b31';ctx.fillRect(0,0,w,h);
  if(rendered)ctx.drawImage(rendered,0,0,w,h);
  ctx.fillStyle='rgba(10,12,15,.8)';
  ctx.fillRect(0,0,unit*start,h);ctx.fillRect(unit*end,0,w-unit*end,h);
  ctx.strokeStyle='#ffbc5b';ctx.lineWidth=4;
  ctx.strokeRect(unit*start+2,2,Math.max(1,unit*(end-start)-4),h-4);
  for(const at of state.splits){
    ctx.fillStyle='#0d0e11';ctx.fillRect(unit*at-4,0,8,h);
    ctx.fillStyle='#ffbc5b';ctx.fillRect(unit*at,0,2,h);
  }
  const x=(pos+.5)*unit;
  ctx.fillStyle='#fff';ctx.fillRect(x-2,0,4,h);
  ctx.beginPath();ctx.moveTo(x-11,0);ctx.lineTo(x+11,0);ctx.lineTo(x,16);ctx.fill();
}
async function thumbnails() {
  const id=++stripJob;
  const c=document.createElement('canvas'),cols=innerWidth<680?6:11;
  c.width=cols*144;c.height=86;
  const ctx=c.getContext('2d');
  for(let i=0;i<cols;i++){
    if(id!==stripJob||busy||playing)return;
    const idx=state.order[Math.floor(count()*(i+.5)/cols)];
    const b=await clip.frame(idx);
    if(id!==stripJob){b.close();return;}
    const k=Math.max(144/b.width,86/b.height),w=b.width*k,h=b.height*k;
    ctx.save();ctx.beginPath();ctx.rect(i*144,0,144,86);ctx.clip();
    ctx.drawImage(b,i*144+(144-w)/2,(86-h)/2,w,h);
    ctx.restore(); b.close();rendered=c; paintRail();
  }
}
// Ink is rendered separately so that a title between grades does not flatten
// the source. Float16 rasterization is requested where supported by Canvas2D.
let ink;
function surface(width,height) {
  if(!ink) {
    const c=document.createElement('canvas');
    ink=c.getContext('2d',{willReadFrequently:true,alpha:true,colorType:'float16'});
  }
  if(ink.canvas.width!==width||ink.canvas.height!==height) {
    ink.canvas.width=width;ink.canvas.height=height;
  }
  ink.clearRect(0,0,width,height);
  return ink;
}
function pixels(ctx,w,h) {
  if(typeof Float16Array!=='undefined') {
    try {return ctx.getImageData(0,0,w,h,{pixelFormat:'rgba-float16'});}catch{}
  }
  return ctx.getImageData(0,0,w,h);
}
function paint(target,bitmap,i,preview){
  const output=target.getContext('2d',{willReadFrequently:true,alpha:false});
  const w=target.width,h=target.height;
  const fx=core.animate(state.fx,i,count());
  let plate;
  if(bitmap.cfPlanes) {
    plate=core.readPlanes(bitmap.cfPlanes);
  } else {
    const src=surface(w,h);
    src.fillStyle='#000';src.fillRect(0,0,w,h);src.drawImage(bitmap,0,0,w,h);
    plate=core.toFloat(pixels(src,w,h));
  }
  if(plate.width!==w||plate.height!==h)throw new Error('La fuente cambió de tamaño.');
  if(preview){
    const route=bitmap.cfPlanes?bitmap.cfPlanes.format:'Canvas';
    $('source').textContent='ORIG. '+pad(state.order[i],5)+' · '+route+' → F32';
  }
  plate=core.warp(plate,fx.filter(s=>s.op==='move'));
  if(preview && liveGrade && i>=range().start && i<range().end)fx.push(liveGrade);
  for(const f of fx){
    if(f.op==='move')continue;
    if(f.op==='grade'){
      core.gradeFloat(plate,f,i);
    } else {
      const ctx=surface(w,h);
      ctx.save();
      try {
        if(f.op==='text'){
          ctx.translate((f.x??.5)*w,(f.y??.5)*h);ctx.rotate((f.rotation??0)*Math.PI/180);
          ctx.font='500 '+Math.round((f.size??.062)*h)+'px system-ui,sans-serif';
          ctx.fillStyle=f.color||'#ffffff';ctx.textAlign='center';ctx.textBaseline='middle';
          ctx.shadowBlur=h*.012;ctx.shadowColor='#0009';ctx.fillText(f.text,0,0,w*.96);
        } else if(f.op==='space')draw3d(ctx,f,f.progress);
      } finally {ctx.restore();}
      core.overlay(plate,pixels(ctx,w,h),f.opacity??1);
    }
  }
  if(preview) {
    const active=fx.some(f=>f.op==='grade'&&f.enabled!==false&&f.scopes===true);
    if(active) showScopes(core.scopes(plate),i);
    else if(screen.cutforgeScopes) {
      delete screen.cutforgeScopes;
      $('syntax').textContent=instructions.join('\n\n');
    }
  }
  output.putImageData(core.writeDisplay(plate,output.createImageData(w,h)),0,0);
  return target;
}
async function preview(){
  previewJob++;
  if(previewRunning||!state||busy)return;
  previewRunning=true;
  try{
    while(!busy){
      const token=previewJob,i=pos,sequence=state,player=playJob;
      const bitmap=await clip.frame(sequence.order[i]);
      // During playback the cursor can advance while decoding. Keep presenting
      // completed frames instead of discarding every one on slower devices.
      try{
        if(!busy && sequence===state && (token===previewJob || (playing&&player===playJob)))
          paint(screen,bitmap,i,true);
      }
      finally{bitmap.close();}
      if(token===previewJob)return;
    }
  } catch(e){if(!busy)fail(e);} finally{previewRunning=false;}
}
function seek(n){if(!clip||busy)return;back();pos=clamp(n);sync();preview();}
function resetSliders(){
  liveGrade=null;
  for(const [name,arr] of Object.entries(limits)){
    $('f_'+name).value=arr[3];$('v_'+name).textContent=arr[3];
  }
}
function commit(next,at=pos,remember=true,checked=null){
  const compiled=checked||core.plan(clip.frames,next,clip.fps);
  stop();clearOutput();
  if(remember){past.push(ops);if(past.length>80)past.shift();future=[];}
  ops=next;state=compiled;pos=clamp(at);resetSliders();rendered=null;
  $('json').value=JSON.stringify(ops,null,2);
  for(const key of ['seek','goto','start','end'])$(key).max=count()-1;
  $('replacement').max=clip.frames-1;
  selection(0,count()-1);sync();updateButtons();preview();
  msg(count()+' cuadros · '+(count()/clip.fps).toFixed(2)+' s · '+ops.length+' cambios');
  thumbnails().catch(e=>{if(!busy)fail(e);});
}
function append(step,at=pos){commit([...ops,step],at);}
async function load(files,demo=false){
  if(!core||busy||!files.length)return;
  busy=true;stop();updateButtons();stripJob++;previewJob++;msg('Abriendo material…');
  const temp=[];
  try{
    if(files.length>501)throw new Error('Demasiadas fuentes para una sola secuencia.');
    if(files.reduce((sum,f)=>sum+f.size,0)>512*1024*1024)throw new Error('El conjunto supera 512 MB.');
    for(const file of files)temp.push(await openClip(file));
    const next=joinClips(temp);
    if(next.width*next.height>core.capacity||next.frames>core.capacity)throw new Error('Resolución o duración superior al límite del editor.');
    const initial=demo?Math.floor(.71*next.frames):0;
    let boundary=0;
    const cuts=demo?[72,120].filter(at=>at<next.frames).map(at=>({op:'split',at})):
      temp.slice(0,-1).map(c=>({op:'split',at:boundary+=c.frames}));
    // Validate every initial boundary before releasing the user's open project.
    const initialPlan=core.plan(next.frames,cuts,next.fps);
    const check=await next.frame(initial);check.close();
    clip?.close();parts.forEach(c=>c.close());clip=next;parts=temp;
    $('filename').textContent=demo?'UMBRA  /  Demo':files.map(f=>f.name).join(' + ');
    $('meta').textContent=clip.width+' × '+clip.height+'  ·  '+(+clip.fps.toFixed(2))+' FPS  ·  '+(clip.hasAudio?'AUDIO':'MUDO');
    screen.width=clip.width;screen.height=clip.height;
    past=[];future=[];busy=false;
    commit(cuts,initial,false,initialPlan);
    msg((demo?'Demo UMBRA · ':'')+(clip.precision==='sample'?'Cuadros por índice':'Posición aproximada por tiempo')+' · Vista rápida sin audio');
  }catch(e){if(parts!==temp)temp.forEach(c=>c.close());throw e;}
  finally{busy=false;updateButtons();}
}
async function demo(){
  if($('demo').hidden){msg('Abre un archivo local para comenzar.');return;}
  const ticket=++openRequest;
  const bytes=await asset('demo.mp4');
  if(ticket===openRequest)await load([new File([bytes],'Umbra.mp4',{type:'video/mp4'})],true);
}
function saveBlob(blob,name){
  const path=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=path;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(path),60000);
}
async function exportMovie(){
  if(liveGrade)throw new Error('Aplica o restablece el color antes de exportar.');
  stop();clearOutput();stripJob++;previewJob++;busy=true;updateButtons();
  try{
    const target=document.createElement('canvas');
    target.width=clip.width;target.height=clip.height;
    const movie=await exportCut(clip,state.order,(b,i)=>paint(target,b,i,false),
      p=>msg('Exportando · '+Math.round(p*100)+' %'));
    url=URL.createObjectURL(movie);
    const format=movie.type.includes('mp4')?'mp4':'webm';
    proof.src=url;proof.hidden=false;screen.hidden=true;
    $('save').href=url;$('save').download='CutForge.'+format;$('save').hidden=false;$('back').hidden=false;
    msg(format.toUpperCase()+' · '+(movie.size/1e6).toFixed(2)+' MB · '+(clip.hasAudio?'con audio':'sin audio'));
  }finally{busy=false;updateButtons();}
}
for(const [k,[label,min,max,value,step]] of Object.entries(limits)){
  const box=document.createElement('label');
  box.innerHTML='<span class="between">'+label+'<output id="v_'+k+'">'+value+'</output></span><input id="f_'+k+'" type="range" min="'+min+'" max="'+max+'" step="'+step+'" value="'+value+'">';
  $('sliders').append(box);
  listen('f_'+k,'input',()=>{
    back();$('v_'+k).textContent=$('f_'+k).value;
    liveGrade={op:'grade'};
    for(const name of Object.keys(limits))liveGrade[name]=+$('f_'+name).value;
    msg('Previsualizando color · Aplica para guardar');preview();
  });
}
for(const b of document.querySelectorAll('[data-tab]')) b.onclick=()=>{
  tab=b.dataset.tab;
  for(const t of document.querySelectorAll('[data-tab]')){
    const active=tab===t.dataset.tab;
    t.setAttribute('aria-pressed',String(active));$(t.dataset.tab).hidden=!active;
  }
  $('selection').hidden=tab==='agent';
  if(tab==='agent'&&screen.cutforgeScopes)showScopes(screen.cutforgeScopes,screen.cutforgeScopes.frame);
  if(tab!=='grade'&&liveGrade){resetSliders();preview();msg('Vista previa de color descartada.');}
};
for(const b of document.querySelectorAll('[data-op]'))clickOnTool(b);
function clickOnTool(b){
  b.onclick=()=>{
    const op=b.dataset.op,s={op,...range()};
    if(op==='speed')s.rate=+$('speed').value;
    try{append(s,op==='trim'?0:s.start);}catch(e){fail(e);}
  };
}
click('colorApply',()=>{if(liveGrade)append({...liveGrade,...range()});else msg('Ajusta el color para aplicarlo.');});
click('resetGrade',()=>{resetSliders();preview();msg('Controles restablecidos.');});
click('addText',()=>append({op:'text',...range(),text:$('title').value,y:+$('position').value,color:$('ink').value,size:[.05,.064],opacity:[.18,1]}));
click('addSpace',()=>append({op:'space',...range(),shape:$('shape').value,x:.5,y:+$('position').value,color:$('ink').value,size:.28,turns:1}));
click('zoom',()=>append({op:'move',...range(),scale:[1,1.12]}));
click('demo',demo);
click('open',()=>$('file').click());
$('file').accept+=',.cube';
listen('file','change',async()=>{
  const files=Array.from($('file').files);$('file').value='';
  if(!files.length)return;
  const ticket=++openRequest;
  if(files.some(f=>/\.cube$/i.test(f.name))){
    if(!clip||files.length!==1)throw new Error('Abre un solo .cube con un montaje activo.');
    const selection=range(),initial=state;
    const lut=await core.loadCube(files[0]);
    if(ticket!==openRequest||initial!==state||busy)throw new Error('El montaje cambió mientras se cargaba la LUT.');
    append({op:'grade',...selection,lut});
    msg('LUT aplicada a la selección · '+files[0].name);
  }else await load(files);
});
click('export',exportMovie);click('back',back);
click('undo',()=>{if(past.length){future.push(ops);commit(past.pop(),pos,false);}});
click('redo',()=>{if(future.length){past.push(ops);commit(future.pop(),pos,false);}});
click('split',()=>{
  if(state.splits.includes(pos))throw new Error('Ya hay un corte en ese cuadro.');
  append({op:'split',at:pos});$('piece').click();
});
click('piece',()=>{
  const next=state.splits.find(x=>x>pos)??count();
  const prev=state.splits.filter(x=>x<=pos).pop()??0;
  selection(prev,next-1);msg('Plano '+prev+' – '+(next-1));
});
click('swap',()=>append({op:'replace',start:pos,end:pos+1,source:+$('replacement').value}));
click('all',()=>selection(0,count()-1));
click('markIn',()=>selection(pos,+$('end').value));
click('markOut',()=>selection(Math.min(pos,+$('start').value),pos));
for(const id of ['start','end'])listen(id,'change',()=>selection(+$('start').value,+$('end').value));
listen('goto','change',()=>{stop();seek(+$('goto').value);});
listen('seek','input',()=>{stop();seek(+$('seek').value);});
click('prev',()=>{stop();seek(pos-1);});click('next',()=>{stop();seek(pos+1);});
click('play',()=>{
  back();if(playing){stop();return;}
  const job=++playJob;playing=true;$('play').textContent='Ⅱ';stripJob++;
  const origin=performance.now(),start=pos>=count()-1?0:pos;
  msg('Vista rápida sin audio · Revisa la mezcla al exportar');
  const step=()=>{
    if(!playing||job!==playJob)return;
    const t=start+Math.floor((performance.now()-origin)*clip.fps/1000);
    if(t!==pos)seek(t);
    if(t>=count()-1){stop();preview();}else requestAnimationFrame(step);
  };step();
});
click('png',async()=>{
  stop();const t=pos,sequence=state;
  const b=await clip.frame(sequence.order[t]);
  try{
    if(sequence!==state||pos!==t||busy)throw new Error('El cuadro cambió antes de guardar el PNG.');
    paint(screen,b,t,true);
  }finally{b.close();}
  screen.toBlob(blob=>blob?saveBlob(blob,'Frame-'+pad(t,6)+'.png'):fail(new Error('PNG no disponible')));
});
click('apply',()=>commit(JSON.parse($('json').value)));
click('recipe',()=>saveBlob(new Blob([JSON.stringify(ops,null,2)],{type:'application/json'}),'CutForge.json'));
click('schema',()=>{
  $('syntax').hidden=!$('syntax').hidden;
  if(!$('syntax').hidden&&screen.cutforgeScopes)showScopes(screen.cutforgeScopes,screen.cutforgeScopes.frame);
});
click('example',()=>{
  $('json').value=JSON.stringify([{op:'grade',contrast:1.08,warmth:-.22,saturation:.82},
    {op:'move',scale:[1,1.12]},{op:'text',text:'UMBRA',y:.82,opacity:[0,1]}],null,2);
});
document.addEventListener('keydown',e=>{
  if(busy||!clip||e.target.matches('input,textarea,select,button')||e.metaKey||e.ctrlKey||e.altKey)return;
  const key={ArrowRight:'next',ArrowLeft:'prev',' ':'play',i:'markIn',o:'markOut',s:'split'}[e.key];
  if(key){e.preventDefault();$(key).click();}
});
(async()=>{
  busy=true;updateButtons();
  try{core=await boot(await asset('core.wasm'));busy=false;updateButtons();await demo();}
  catch(e){busy=false;updateButtons();fail(e);}
})();

// Rasterizations below are confined to the existing agent guide, never to
// the output canvas. The full-density arrays stay available to the agent.
function showScopes(measurement,frame) {
  const {width,height,low,high,meanY,histogram,waveform,vectorscope,falseColor}=measurement;
  const guide=$('syntax');
  if(!screen.cutforgeScopes)guide.hidden=false;
  screen.cutforgeScopes={frame,...measurement};
  if(guide.hidden||tab!=='agent')return;
  const pct=v=>(100*v).toFixed(2)+'%';
  guide.textContent='Cuadro '+frame+" · Rec.709 Y′\nMín "+pct(low[3])+' · Media '+pct(meanY)+' · Máx '+pct(high[3])+'\n';
  function graph(name,w,h){
    const surface=document.createElement('canvas');
    surface.width=w;surface.height=h;
    surface.setAttribute('aria-label',name);
    surface.style.width='100%';surface.style.height='auto';
    guide.append('\n'+name+'\n',surface,'\n');
    const ctx=surface.getContext('2d');
    ctx.fillStyle='#101215';ctx.fillRect(0,0,w,h);
    return ctx;
  }
  const wf=graph("Forma de onda Y′ · 1023 arriba",360,154);
  const bins=new Uint32Array(360*154);
  for(let x=0;x<width;x++)for(let y=0;y<1024;y++){
    const n=waveform[y*width+x];
    if(n)bins[Math.floor(x*360/width)+(153-Math.floor(y*154/1024))*360]+=n;
  }
  wf.fillStyle='#ffd18d';
  for(let k=0;k<bins.length;k++)if(bins[k]){
    wf.globalAlpha=Math.min(1,.17+.23*Math.log1p(bins[k]));
    wf.fillRect(k%360,Math.floor(k/360),1,1);
  }
  const hist=graph('Histograma R G B Y′ · 0–1023',360,154);
  for(const [key,ink] of [['r','#ff8278'],['g','#5eda90'],['b','#669de8'],['y','#ffffff']]){
    const values=histogram[key],peak=Math.log1p(Math.max(...values));
    hist.beginPath();hist.strokeStyle=ink;hist.globalAlpha=.78;
    for(let i=0;i<1024;i++)hist.lineTo(i*359/1023,153-151*Math.log1p(values[i])/peak);
    hist.stroke();
  }
  const vec=graph('Vectorscopio · Cb horizontal, Cr vertical',513,513);
  vec.strokeStyle='#515961';vec.beginPath();
  vec.arc(256,256,255,0,2*Math.PI);vec.moveTo(0,256);vec.lineTo(512,256);
  vec.moveTo(256,0);vec.lineTo(256,512);vec.stroke();
  vec.fillStyle='#ffe2b8';
  for(let i=0;i<vectorscope.length;i++)if(vectorscope[i]){
    vec.globalAlpha=Math.min(1,.16+.2*Math.log1p(vectorscope[i]));
    vec.fillRect(i%513,512-Math.floor(i/513),2,2);
  }
  const {palette,bands,counts}=falseColor;
  const w=360,h=Math.max(1,Math.min(960,Math.round(w*height/width)));
  const falseMap=graph('Falso color · niveles de señal',w,h);
  const rgb=palette.map(hex=>[1,3,5].map(j=>parseInt(hex.slice(j,j+2),16)));
  const preview=falseMap.createImageData(w,h);
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){
    const idx=Math.floor(y*height/h)*width+Math.floor(x*width/w),i=(y*w+x)*4;
    const c=rgb[bands[idx]];
    preview.data[i]=c[0];preview.data[i+1]=c[1];preview.data[i+2]=c[2];preview.data[i+3]=255;
  }
  falseMap.putImageData(preview,0,0);
  const levels=['<0','0–5','5–18','18–40','40–55','55–75','75–95','95–100','>100'];
  levels.forEach((level,i)=>{
    const label=document.createElement('span');label.style.color=palette[i];label.textContent='■ ';
    guide.append(label,level+'%   '+pct(counts[i]/bands.length)+'\n');
  });
  guide.append('\n'+instructions.join('\n\n'));
}
