// The WebAssembly module is reusable from any JS runtime without a DOM.
export async function boot(bytes) {
  const {instance:{exports: wasm}} = await WebAssembly.instantiate(bytes, {});
  const base = wasm.scratch(), capacity = wasm.capacity();
  const view = new Uint32Array(wasm.memory.buffer,base,capacity);
  const tile = new Float32Array(wasm.memory.buffer,base,capacity);
  const actions = {delete:1,trim:2,reverse:3,freeze:4,replace:4,duplicate:5,speed:6};
  const params = {
    grade:{exposure:[-5,5],contrast:[0,3],saturation:[0,3],warmth:[-1,1],grain:[0,60],vignette:[0,1]},
    move:{x:[-2,3],y:[-2,3],scale:[.01,12],rotation:[-1080,1080]},
    text:{x:[-2,3],y:[-2,3],size:[.01,1],opacity:[0,1],rotation:[-1080,1080]},
    space:{x:[0,1],y:[0,1],size:[.01,2],turns:[-12,12],opacity:[0,1]}
  };
  const assert = (c,m)=>{ if (!c) throw new Error(m); };
  const integer = (x,min,max)=>Number.isInteger(x)&&x>=min&&x<=max;
  function plan(n,ops,fps=24) {
    assert(integer(n,1,capacity),'Demasiados cuadros o archivo vacío');
    assert(Array.isArray(ops)&&ops.length<=500,'Se requieren hasta 500 operaciones');
    let order = Array.from({length:n},(_,i)=>i), splits = [], fx = [];
    let sound=[{a:0,b:n,duration:n}];
    for (const raw of ops) {
      const step=cfTimeFields(raw,fps);
      assert(step && typeof step==='object','Operación JSON inválida');
      const {op,start=0,end=order.length}=step;
      const allowed = {
        grade:['cdl','lut','enabled','scopes','wheels','log_wheels','curves','qualifier','halation','bloom'],split:['at'],delete:['audioOffset'],speed:['rate'],replace:['source'],text:['text','color'],space:['shape','wire','color']
      };
      assert(typeof op==='string' && (Object.hasOwn(actions,op)||op==='split'||Object.hasOwn(params,op)), 'Operación desconocida: '+op);
      const keys = new Set(['op',...(op==='split'?[]:['start','end']),...(allowed[op]||[]),...Object.keys(params[op]||{})]);
      for(const k of Object.keys(step)) assert(keys.has(k),'Campo desconocido en '+op+': '+k);
      if (op==='split') {
        assert(integer(step.at,1,order.length-1),'Corta entre dos cuadros');
        splits.push(step.at);
        continue;
      }
      assert(integer(start,0,order.length-1)&&integer(end,start+1,order.length),'Rango inválido [inicio, fin) de '+op);
      if (params[op]) {
        if (op==='grade') {
          cfCheckGrade(step);
          if ('cdl' in step) checkCDL(step.cdl);
          if ('lut' in step) parseCube(step.lut);
        }
        if (op==='text') assert(typeof step.text==='string'&&step.text.trim().length&&step.text.length<=512,'Título inválido');
        if ('color' in step) assert(/^#[0-9a-f]{6}$/i.test(step.color),'Color #RRGGBB');
        if (op==='space') {
          assert(['prism','orb','ring'].includes(step.shape),'Forma 3D desconocida');
          if ('wire' in step) assert(typeof step.wire==='boolean','wire debe ser booleano');
        }
        for (const [k,[lo,hi]] of Object.entries(params[op])) {
          if (!(k in step)) continue;
          const values = Array.isArray(step[k]) ? step[k] : [step[k],step[k]];
          assert(values.length===2 && values.every(v=>Number.isFinite(v)&&v>=lo&&v<=hi),k+' fuera de rango, '+lo+' a '+hi);
        }
        // Effects stay at absolute output time. A missing end extends to the last frame.
        fx.push({...step,start,end:step.end??Infinity});
        continue;
      }
      let arg = 0;
      if(op==='speed') {
        assert(Number.isFinite(step.rate)&&step.rate>=.1&&step.rate<=16,'Velocidad de 0.1 a 16');
        arg=Math.round(step.rate*1000);
      } else if(op==='replace') {
        assert(integer(step.source,0,n-1),'Índice de fuente inválido');
        arg=step.source;
      } else if(op==='freeze') arg=order[start];
      view.set(order);
      const length=wasm.splice(order.length,actions[op],start,end,arg);
      assert(length && length<=capacity,'La edición vaciaría el montaje o excedería el límite');
      const diff=length-order.length;
      sound=cfAudioEdit(sound,step,start,end,order.length,diff);
      if(op==='trim') splits=splits.map(t=>t-start);
      else if(op==='reverse') splits=splits.map(t=>t>start&&t<end?end-(t-start):t);
      else if(op==='duplicate') splits=[...splits.map(t=>t>=end?t+diff:t),end,...splits.filter(t=>t>start&&t<end).map(t=>t+diff)];
      else if(diff) splits=splits.map(t=>t>=end?t+diff:t>start?start+Math.round((t-start)*(end-start+diff)/(end-start)):t);
      if(op!=='trim') splits.push(start,end+diff);
      splits=splits.filter(t=>t>0&&t<length);
      order=Array.from(view.subarray(0,length));
    }
    // Non-enumerable metadata keeps the established order array contract for exportCut.
    Object.defineProperty(order,'cutforgeAudio',{value:sound});
    return {order, sound, splits:[...new Set(splits)].sort((a,b)=>a-b), fx};
  }
  function animate(steps,t,total) {
    return steps.filter(s=>t>=s.start && t<s.end).map(s=>{
      const progress=(t-s.start)/Math.max(1,Math.min(s.end,total)-s.start-1);
      const v={...s,progress};
      for(const [k,val] of Object.entries(s)) if(Array.isArray(val)) v[k]=wasm.tween(val[0],val[1],progress,1);
      return v;
    });
  }
  // All intermediate RGBA buffers are normalized, straight float32. Values can
  // be negative or over 1. Only a display/export request packs them as RGBA8.
  function checkImage({width,height,data}) {
    assert(integer(width,1,capacity/4)&&integer(height,1,capacity)&&width*height<=capacity &&
      data && data.length===width*height*4, 'Dimensiones de imagen no válidas');
  }
  function toFloat(image) {
    checkImage(image);
    if (image.data instanceof Float32Array) return image;
    const {width,height,data:source}=image;
    const unit = source instanceof Uint8ClampedArray || source instanceof Uint8Array ? 255 :
      typeof Float16Array!=='undefined' && source instanceof Float16Array ? 1 : 0;
    assert(unit,'Se requieren píxeles RGBA8, float16 o float32');
    const data=new Float32Array(source.length);
    for(let i=0;i<data.length;i++) data[i]=source[i]/unit;
    return {width,height,data};
  }

  // A .cube domain clips the lookup coordinates only, never the output samples.
  const parsed = new Map();
  function parseCube(text) {
    assert(typeof text==='string' && text.length>0 && text.length<=32*1024*1024,'LUT .cube vacía o demasiado grande');
    if(parsed.has(text)) return parsed.get(text);
    let n=0,index=0,table,min=[0,0,0],max=[1,1,1],minSet=false,maxSet=false;
    const triple = parts => {
      const values=parts.map(Number);
      assert(values.length===3&&values.every(n=>Number.isFinite(Math.fround(n))), 'Fila .cube inválida');
      return values;
    };
    for (const raw of text.split(/\r?\n/)) {
      const row=raw.split('#',1)[0].trim();
      if(!row) continue;
      const parts=row.split(/\s+/);
      switch(parts[0]) {
        case 'TITLE': break;
        case 'LUT_3D_SIZE':
          assert(!n&&parts.length===2&&integer(+parts[1],2,65),'La LUT 3D debe tener de 2 a 65 puntos por eje');
          n=+parts[1];table=new Float32Array(n*n*n*3);
          break;
        case 'DOMAIN_MIN':
          assert(!minSet&&!index,'DOMAIN_MIN fuera de lugar');
          min=triple(parts.slice(1));minSet=true;break;
        case 'DOMAIN_MAX':
          assert(!maxSet&&!index,'DOMAIN_MAX fuera de lugar');
          max=triple(parts.slice(1));maxSet=true;break;
        default:
          assert(n&&index<table.length,'Solo archivos .cube 3D sin tablas 1D');
          table.set(triple(parts),index);index+=3;
      }
    }
    assert(n&&index===table.length&&min.every((x,i)=>x<max[i]), 'Dominio o tamaño de LUT inválido');
    const cube={n,table,min,max};
    if(parsed.size>=3) parsed.delete(parsed.keys().next().value);
    parsed.set(text,cube);
    return cube;
  }
  async function loadCube(file) {
    assert(file && typeof file.text==='function' && file.size<=32*1024*1024, 'Archivo LUT no válido');
    const text=await file.text();
    parseCube(text);
    return text;
  }
  function lut(data, {n,table:t,min,max}) {
    const factors=max.map((v,i)=>(n-1)/(v-min[i]));
    const index=(value,c)=>Math.max(0,Math.min(n-1,(value-min[c])*factors[c]));
    const lerp=(a,b,x)=>a+(b-a)*x;
    const stride=3*n, slab=stride*n;
    for(let i=0;i<data.length;i+=4) {
      const r=index(data[i],0),g=index(data[i+1],1),b=index(data[i+2],2);
      const x=Math.min(n-2,Math.floor(r)),y=Math.min(n-2,Math.floor(g)),z=Math.min(n-2,Math.floor(b));
      const u=r-x,v=g-y,w=b-z;
      const base=3*x+stride*y+slab*z;
      for(let c=0;c<3;c++) {
        const a=base+c,d=a+stride,e=a+slab,f=e+stride;
        data[i+c]=lerp(lerp(lerp(t[a],t[a+3],u),lerp(t[d],t[d+3],u),v),
                         lerp(lerp(t[e],t[e+3],u),lerp(t[f],t[f+3],u),v),w);
      }
    }
  }
  function checkCDL(cdl) {
    assert(cdl&&typeof cdl==='object'&&!Array.isArray(cdl)&&Object.keys(cdl).length>0,'CDL inválida');
    for (const [key,value] of Object.entries(cdl)) {
      if(key==='style')assert(['v1.2','no_clamp'].includes(value),'Estilo CDL no válido');
      else if(key==='saturation') assert(Number.isFinite(value)&&value>=0,'Saturación CDL inválida');
      else assert(['slope','offset','power'].includes(key)&&Array.isArray(value)&&value.length===3&&
        value.every(x=>Number.isFinite(x)&&(key==='offset'||(key==='power'?x>0:x>=0))), 'Tripleta CDL inválida: '+key);
    }
  }
  function cdl(data,options) {
    checkCDL(options);
    const {slope=[1,1,1],offset=[0,0,0],power=[1,1,1],saturation=1}=options;
    const clamp=options.style!=='no_clamp';
    // ASC CDL 1.2 clips before power and after saturation, no_clamp preserves negatives.
    const channel=(v,c)=>{
      const base=v*slope[c]+offset[c],value=clamp?cfClamp01(base):base;
      return value<0||power[c]===1?value:Math.pow(value,power[c]);
    };
    for(let i=0;i<data.length;i+=4) {
      const r=channel(data[i],0),g=channel(data[i+1],1),b=channel(data[i+2],2);
      const luma=.2126*r+.7152*g+.0722*b;
      data[i]=luma+saturation*(r-luma);
      data[i+1]=luma+saturation*(g-luma);
      data[i+2]=luma+saturation*(b-luma);
      if(clamp)for(let j=i;j<i+3;j++)data[j]=cfClamp01(data[j]);
    }
  }
  function gradeFloat(image,opts,seed=0) {
    checkImage(image);
    const {data,width,height}=image;
    assert(data instanceof Float32Array,'La corrección requiere float32');
    const rows=Math.floor(tile.length/(width*4));
    for(const op of Array.isArray(opts)?opts:[opts]) {
      if(op.enabled===false)continue;
      const prior=op.qualifier?data.slice():null;
      const {exposure=0,contrast=1,saturation=1,warmth=0,vignette=0,grain=0}=op;
      if(exposure||contrast!==1||saturation!==1||warmth||vignette||grain) {
        let state=(seed+0xA147C1)>>>0;
        const gain=2**(exposure/2.2);
        for(let y=0;y<height;y+=rows) {
          const count=Math.min(rows,height-y), offset=y*width*4,length=count*width*4;
          tile.set(data.subarray(offset,offset+length));
          state=wasm.process_f32(width,height,y,count,gain,contrast,saturation,warmth,vignette,grain,state);
          data.set(tile.subarray(0,length),offset);
        }
      }
      if(op.wheels||op.log_wheels)cfApplyWheels(data,op.wheels,op.log_wheels);
      if(op.curves)cfApplyCurves(data,op.curves);
      if(op.cdl) cdl(data,op.cdl);
      if(op.lut) lut(data,parseCube(op.lut));
      if(op.halation)cfDiffuse(image,op.halation,true);
      if(op.bloom)cfDiffuse(image,op.bloom,false);
      if(prior)for(let i=0;i<data.length;i+=4){
        const mask=cfKey(prior,i,op.qualifier);
        for(let c=0;c<3;c++)data[i+c]=prior[i+c]*(1-mask)+data[i+c]*mask;
      }
    }
    return image;
  }

  let scopeReader=null;
  function setScopeReader(fn) {
    assert(fn===null||typeof fn==='function','Lector de muestras no válido');
    scopeReader=fn;
  }
  function writeDisplay(image,target) {
    checkImage(image);
    assert(image.data instanceof Float32Array && target.width===image.width && target.height===image.height &&
      target.data?.length===image.data.length,'Destino de visualización incorrecto');
    const src=image.data,dst=target.data;
    if(scopeReader)scopeReader(image);
    for(let i=0;i<src.length;i++) {
      if(!Number.isFinite(src[i])) throw new Error('Color fuera del rango de float32');
      dst[i]=Math.min(255,Math.max(0,Math.floor(src[i]*255+.5)));
    }
    return target;
  }
  // Preserve the old grade(ImageData, parameters, seed) contract. A whole
  // operation array on RGBA8 incurs a single final pack.
  function grade(image,opts,seed=0) {
    const result=gradeFloat(toFloat(image),opts,seed);
    if(result===image)return image;
    if(typeof Float16Array!=='undefined' && image.data instanceof Float16Array) {
      image.data.set(result.data);
      return image;
    }
    return writeDisplay(result,image);
  }

  // Visible video planes from WebCodecs. Preserve superwhites and sub-black.
  function readPlanes(raw) {
    const {format,width:w,height:h,bytes,layout,angle=0,matrix,fullRange}=raw;
    const match=/^I(420|422|444)(?:P(10|12))?$/.exec(format);
    const interleaved=format==='NV12';
    assert((match||interleaved)&&integer(w,1,capacity)&&integer(h,1,capacity)&&w*h<=capacity&&integer(angle,0,3),
      'Formato de planos no válido');
    assert(['bt709','smpte170m','bt470bg'].includes(matrix)&&typeof fullRange==='boolean',
      'Matriz YUV o rango desconocido');
    const sub=interleaved?'420':match[1], depth=Number(match?.[2]||8), size=depth>8?2:1;
    const sx=sub==='444'?1:2,sy=sub==='420'?2:1;
    const cw=Math.ceil(w/sx),ch=Math.ceil(h/sy);
    const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    assert(layout.length===(interleaved?2:3),'Planos incompletos');
    for(let i=0;i<layout.length;i++) {
      const {offset,stride}=layout[i];
      const row=(i?cw:w)*size*(i&&interleaved?2:1);
      assert(integer(offset,0,bytes.byteLength)&&integer(stride,row,bytes.byteLength)&&
        offset+stride*((i?ch:h)-1)+row<=bytes.byteLength,'Plano truncado');
    }
    const yp=layout[0],up=layout[1],vp=interleaved?{offset:up.offset+1,stride:up.stride}:layout[2];
    const sample=size===2?i=>view.getUint16(i,true):i=>bytes[i];
    const factor=2**(depth-8), peak=2**depth-1;
    const black=fullRange?0:16*factor, yRange=fullRange?peak:219*factor;
    const cRange=fullRange?peak:224*factor,mid=128*factor;
    const kr=matrix==='bt709'?.2126:.299,kb=matrix==='bt709'?.0722:.114,kg=1-kr-kb;
    const width=angle%2?h:w,height=angle%2?w:h,data=new Float32Array(w*h*4);
    const step=interleaved?2:size;
    for(let y=0;y<h;y++) {
      const y0=yp.offset+y*yp.stride;
      const u0=up.offset+Math.floor(y/sy)*up.stride,v0=vp.offset+Math.floor(y/sy)*vp.stride;
      for(let x=0;x<w;x++) {
        const uv=Math.floor(x/sx)*step;
        const l=(sample(y0+x*size)-black)/yRange;
        const cb=(sample(u0+uv)-mid)/cRange, cr=(sample(v0+uv)-mid)/cRange;
        const r=l+2*(1-kr)*cr,b=l+2*(1-kb)*cb,g=(l-kr*r-kb*b)/kg;
        const j=(angle===0?y*w+x:angle===1?x*h+h-1-y:angle===2?w*h-1-y*w-x:(w-1-x)*h+y)*4;
        data[j]=r;data[j+1]=g;data[j+2]=b;data[j+3]=1;
      }
    }
    return {width,height,data};
  }
  // Bilinear affine resampling in the same float working buffer. Outside the
  // source raster, the editor has an opaque black background.
  function warp(image,moves) {
    if(!moves.length)return image;
    const {width:w,height:h,data:src}=image;
    let a=1,b=0,tx=0,ty=0;
    for(const move of moves) {
      const theta=(move.rotation??0)*Math.PI/180,k=move.scale??1;
      const c=Math.cos(theta)*k,s=Math.sin(theta)*k;
      const dx=(move.x??.5)*w-c*w/2+s*h/2,dy=(move.y??.5)*h-s*w/2-c*h/2;
      tx+=a*dx-b*dy;ty+=b*dx+a*dy;
      [a,b]=[a*c-b*s,b*c+a*s];
    }
    const inv=1/(a*a+b*b);
    assert(Number.isFinite(inv)&&Number.isFinite(tx)&&Number.isFinite(ty)&&inv>0,'Transformación fuera de rango');
    const data=new Float32Array(src.length);
    for(let y=0;y<h;y++)for(let x=0;x<w;x++){
      const dx=x+.5-tx,dy=y+.5-ty;
      const u=(a*dx+b*dy)*inv-.5,v=(a*dy-b*dx)*inv-.5;
      const p=(y*w+x)*4;
      data[p+3]=1;
      if(u<=-1||u>=w||v<=-1||v>=h)continue;
      const xi=Math.floor(u),yi=Math.floor(v),fu=u-xi,fv=v-yi;
      for(let j=0;j<=1;j++)for(let i=0;i<=1;i++){
        if(xi+i<0||xi+i>=w||yi+j<0||yi+j>=h)continue;
        const weight=(i?fu:1-fu)*(j?fv:1-fv);
        const q=((yi+j)*w+xi+i)*4;
        data[p]+=src[q]*weight;data[p+1]+=src[q+1]*weight;data[p+2]+=src[q+2]*weight;
      }
    }
    return {width:w,height:h,data};
  }
  // The base frame is opaque. Only the overlay's coverage and ink come from
  // the browser's rasterizer. The graded plate never goes through that canvas.
  function overlay(image,layer,opacity=1) {
    checkImage(image);checkImage(layer);
    assert(image.data instanceof Float32Array && image.width===layer.width && image.height===layer.height,
      'Capas incompatibles');
    const data=image.data,src=layer.data;
    const unit=src instanceof Uint8Array||src instanceof Uint8ClampedArray ? 1/255 : 1;
    for(let i=0;i<data.length;i+=4) {
      const a=src[i+3]*unit*opacity;
      if(!a)continue;
      for(let c=0;c<3;c++) data[i+c]=data[i+c]*(1-a)+src[i+c]*unit*a;
    }
    return image;
  }
  return {plan,animate,grade,capacity,toFloat,gradeFloat,writeDisplay,readPlanes,warp,overlay,
          parseCube,loadCube,setScopeReader,scopes:cfScopes,parseTime:cfParseTime,timecode:cfTimecode};
}

// Secondary corrections leave the input raster untouched outside the key.
const cfClamp01 = x=>Math.max(0,Math.min(1,x));
const cfSmooth = x=>{const t=cfClamp01(x);return t*t*(3-2*t);};
const cfLuma = (r,g,b)=>.2126*r+.7152*g+.0722*b;
function cfFields(object,allowed,label) {
  if(!object||typeof object!=='object'||Array.isArray(object))throw new Error(label+' debe ser un objeto');
  for(const key of Object.keys(object))if(!allowed.includes(key))throw new Error(label+' no admite '+key);
}
function cfLimits(obj,limits) {
  for(const [key,[lo,hi]] of Object.entries(limits)) {
    if(key in obj&&(!Number.isFinite(obj[key])||obj[key]<lo||obj[key]>hi))
      throw new Error(key+' fuera de rango ['+lo+', '+hi+']');
  }
}
function cfCheckGrade(op) {
  if('scopes' in op && typeof op.scopes!=='boolean')throw new Error('scopes debe ser booleano');
  if('enabled' in op && typeof op.enabled!=='boolean')throw new Error('enabled debe ser booleano');
  if('qualifier' in op) {
    const q=op.qualifier;
    cfFields(q,['hue','width','feather','saturation','luma','softness','invert'],'qualifier');
    cfLimits(q,{hue:[0,360],width:[0,360],feather:[0,180],softness:[0,1]});
    for(const k of ['saturation','luma'])if(k in q) {
      const range=q[k];
      if(!Array.isArray(range)||range.length!==2||!range.every(Number.isFinite)||range[0]>range[1]||
         k==='saturation'&&(range[0]<0||range[1]>1))throw new Error('Rango de '+k+' inválido');
    }
    if('invert' in q&&typeof q.invert!=='boolean')throw new Error('invert debe ser booleano');
  }
  for(const [kind,keys] of [['wheels',['lift','gamma','gain']],['log_wheels',['shadows','mids','highlights']]]) {
    if(!(kind in op))continue;
    const w=op[kind],isLog=kind==='log_wheels';
    cfFields(w,isLog?[...keys,'low','high','softness']:keys,kind);
    if(isLog) {
      cfLimits(w,{low:[-24,24],high:[-24,24],softness:[.01,24]});
      if((w.low??-2)>=(w.high??2))throw new Error('Se requiere low < high');
    }
    for(const key of keys){
      if(!(key in w))continue;
      const bound=key==='lift'?1:key==='gamma'?2:6;
      cfFields(w[key],['hue','strength','master'],kind);
      cfLimits(w[key],{hue:[-36000,36000],strength:[0,1],master:[-bound,bound]});
    }
  }
  if('curves' in op){
    cfFields(op.curves,['master','red','green','blue'],'curves');
    if(!Object.keys(op.curves).length)throw new Error('Faltan curvas');
    for(const points of Object.values(op.curves)){
      if(!Array.isArray(points)||points.length<2||points.length>256)throw new Error('Curva de 2 a 256 puntos');
      let previous=-Infinity;
      for(const p of points){
        if(!Array.isArray(p)||p.length!==2||!p.every(v=>Number.isFinite(v)&&Math.abs(v)<=1e5)||Math.fround(p[0])<=previous)
          throw new Error('Curva con coordenadas X crecientes');
        previous=Math.fround(p[0]);
      }
    }
  }
  for(const key of ['bloom','halation'])if(key in op){
    const effect=op[key];
    cfFields(effect,['amount','radius','threshold','knee'],key);
    cfLimits(effect,{amount:[0,key==='halation'?2:1],radius:[.25,256],threshold:[0,64],knee:[0,1]});
  }
}

function cfKey(data,i,q) {
  const r=Math.max(data[i],0),g=Math.max(data[i+1],0),b=Math.max(data[i+2],0);
  const hi=Math.max(r,g,b),lo=Math.min(r,g,b),delta=hi-lo;
  const width=q.width??(q.hue===undefined?360:30), feather=q.feather??5,soft=q.softness??.02;
  let opacity=1;
  if(q.hue!==undefined||q.width!==undefined) {
    let h=0;
    if(delta<=1e-6*hi)opacity=0;
    else {
      if(hi===r)h=60*((g-b)/delta);
      else if(hi===g)h=60*((b-r)/delta+2);
      else h=60*((r-g)/delta+4);
      const diff=Math.abs(((h-(q.hue??0)+540)%360)-180)-width/2;
      if(diff>0)opacity=feather ? cfSmooth(1-diff/feather) : 0;
    }
  }
  if(opacity && q.saturation){
    const s=hi?delta/hi:0;
    opacity*=cfBand(s,q.saturation,soft);
  }
  if(opacity && q.luma)opacity*=cfBand(cfLuma(data[i],data[i+1],data[i+2]),q.luma,soft);
  return q.invert?1-opacity:opacity;
}
function cfBand(v,range,soft) {
  if(v>=range[0]&&v<=range[1])return 1;
  return soft?cfSmooth(1-Math.max(range[0]-v,v-range[1])/soft):0;
}

function cfWheel({hue=0,strength=0,master=0}={}) {
  const angle=((hue%360)+360)%360;
  const rgb=[0,120,240].map(peak=>cfClamp01(2-Math.abs((angle-peak+540)%360-180)/60));
  const l=cfLuma(...rgb);
  return {master,tint:rgb.map(c=>(c-l)*strength)};
}
function cfApplyWheels(data,wheels,log) {
  if(wheels){
    const l=cfWheel(wheels.lift),g=cfWheel(wheels.gamma),h=cfWheel(wheels.gain);
    const tint=[l,g,h].some(v=>v.tint.some(x=>x!==0));
    const lgg=(lift,gamma,gain)=>{
      const k=2**gain,p=2**(-gamma);
      return x=>{
        const v=x+(1-x)*lift;
        return k*(p===1?v:Math.sign(v)*Math.pow(Math.abs(v),p));
      };
    };
    const neutral=lgg(l.master,g.master,h.master);
    const [red,green,blue]=[0,1,2].map(i=>lgg(l.master+.18*l.tint[i],g.master+.5*g.tint[i],h.master+h.tint[i]));
    for(let i=0;i<data.length;i+=4) {
      const r=data[i],v=data[i+1],b=data[i+2];
      const cr=red(r),cg=green(v),cb=blue(b);
      const drift=tint?cfLuma(cr-neutral(r),cg-neutral(v),cb-neutral(b)):0;
      data[i]=cr-drift;data[i+1]=cg-drift;data[i+2]=cb-drift;
    }
  }
  if(log) {
    const dark=cfWheel(log.shadows),mid=cfWheel(log.mids),bright=cfWheel(log.highlights);
    const {low=-2,high=2,softness=1}=log;
    for(let i=0;i<data.length;i+=4) {
      const l=Math.max(0,cfLuma(data[i],data[i+1],data[i+2]));
      const exposure=Math.log2(Math.max(1e-12,l)/.18);
      const s=1-cfSmooth((exposure-low)/softness+.5),h=cfSmooth((exposure-high)/softness+.5),m=1-s-h;
      const gain=2**(s*dark.master+m*mid.master+h*bright.master);
      for(let c=0;c<3;c++)data[i+c]=gain*(data[i+c]+l*(s*dark.tint[c]+m*mid.tint[c]+h*bright.tint[c]));
    }
  }
}
// Shape-preserving cubic Hermite segments. Extrapolate at the endpoints so a
// default straight line never clips negative samples or extended highlights.
function cfCurve(points) {
  if(!points)return x=>x;
  const n=points.length,x=points.map(p=>p[0]),y=points.map(p=>p[1]);
  const dx=x.slice(1).map((v,i)=>v-x[i]),s=dx.map((h,i)=>(y[i+1]-y[i])/h);
  const slopes=[s[0]];
  for(let i=1;i<n-1;i++){
    const a=s[i-1],b=s[i],w1=2*dx[i]+dx[i-1],w2=2*dx[i-1]+dx[i];
    slopes.push(a*b<=0?0:(w1+w2)/(w1/a+w2/b));
  }
  slopes.push(s[n-2]);
  return v=>{
    if(v<=x[0])return y[0]+slopes[0]*(v-x[0]);
    if(v>=x[n-1])return y[n-1]+slopes[n-1]*(v-x[n-1]);
    let i=0,j=n-1;
    while(j>i+1){const k=(i+j)>>1;if(x[k]>v)j=k;else i=k;}
    const t=(v-x[i])/dx[i],u=1-t;
    return u*u*((1+2*t)*y[i]+t*dx[i]*slopes[i])+
           t*t*((1+2*u)*y[i+1]-u*dx[i]*slopes[i+1]);
  };
}
function cfApplyCurves(data,curves) {
  const master=cfCurve(curves.master);
  const [r,g,b]=['red','green','blue'].map(k=>cfCurve(curves[k]));
  for(let i=0;i<data.length;i+=4){
    data[i]=r(master(data[i]));data[i+1]=g(master(data[i+1]));data[i+2]=b(master(data[i+2]));
  }
}

// Symmetric reflected boundaries keep uniform fields and total energy constant.
// Fractional radii blend separable odd box kernels at adjacent variances.
function cfSpread(src,dst,lines,length,rowStep,step,radius) {
  const norm=1/(radius*2+1);
  const reflect=x=>{
    const k=((x%(length*2))+length*2)%(length*2);
    return (k>=length?length*2-k-1:k)*step;
  };
  const plus=new Int32Array(length),minus=new Int32Array(length);
  for(let i=0;i<length;i++){
    plus[i]=reflect(i+radius+1);
    minus[i]=reflect(i-radius);
  }
  const start=Array.from({length:2*radius+1},(_,i)=>reflect(i-radius));
  for(let y=0;y<lines;y++){
    const offset=y*rowStep;
    let total=0;
    for(let k=0;k<start.length;k++)total+=src[offset+start[k]];
    for(let x=0;x<length;x++){
      dst[offset+x*step]=total*norm;
      total+=src[offset+plus[x]]-src[offset+minus[x]];
    }
  }
}
function cfDiffuse({width:w,height:h,data},params,redOnly) {
  const {amount=redOnly?.22:.18,radius=redOnly?9:15,threshold=redOnly?.6:.65,knee=redOnly?.25:.35}=params;
  if(!amount)return;
  const n=w*h,soft=threshold*knee;
  const gain=new Float32Array(n);
  let lit=false;
  for(let i=0,j=0;i<n;i++,j+=4){
    const y=cfLuma(Math.max(0,data[j])**2.4,Math.max(0,data[j+1])**2.4,Math.max(0,data[j+2])**2.4);
    const z=y-threshold;
    const excess=(soft>1e-10&&z<soft)?Math.max(0,z+soft)**2/(4*soft):Math.max(0,z);
    if(y>0&&excess>0){gain[i]=excess/y;lit=true;}
  }
  if(!lit)return;
  const light=new Float32Array(n),tmp=new Float32Array(n),inner=new Float32Array(n);
  const outer=new Float32Array(n),scatter=new Float32Array(n),plane=new Float32Array(n);
  const box=(size,dst)=>{
    if(!size){dst.set(light);return;}
    cfSpread(light,tmp,h,w,w,1,size);
    cfSpread(tmp,dst,w,h,1,w,size);
  };
  function spread(sigma,ratio) {
    light.set(plane);
    const a=Math.floor((Math.sqrt(1+4*sigma*sigma)-1)/2);
    const weight=(sigma*sigma-a*(a+1))/(2*(a+1));
    for(let pass=0;pass<3;pass++){
      box(a,inner);box(a+1,outer);
      for(let i=0;i<n;i++)light[i]=inner[i]*(1-weight)+outer[i]*weight;
    }
    for(let i=0;i<n;i++)scatter[i]+=ratio*light[i];
  }
  for(let c=0;c<3;c++){
    let active=false;
    for(let i=0,j=c;i<n;i++,j+=4){
      plane[i]=gain[i]?gain[i]*Math.max(0,data[j])**2.4:0;
      if(plane[i])active=true;
    }
    if(!active)continue;
    scatter.fill(0);
    if(redOnly){
      const sigma=radius*[1,.63,.38][c];
      spread(.48*sigma,.68);spread(1.45*sigma,.32);
    }else{
      spread(.21*radius,.52);spread(.72*radius,.33);spread(1.86*radius,.15);
    }
    const k=amount*(redOnly?[1,.24,.045][c]:1);
    for(let i=0,j=c;i<n;i++,j+=4){
      const delta=scatter[i]-plane[i];
      if(!delta||(redOnly&&delta<0))continue;
      const v=Math.sign(data[j])*Math.abs(data[j])**2.4+k*delta;
      data[j]=Math.sign(v)*Math.abs(v)**(1/2.4);
    }
  }
}

// Read-only, pre-display measurements in the browser's Rec.709 signal domain.
function cfScopes({width,height,data}) {
  if(!Number.isInteger(width)||!Number.isInteger(height)||width<=0||height<=0||width>16384||height>16384||
      !(data instanceof Float32Array)||data.length!==width*height*4)throw new Error('Se requiere una imagen RGBA float32');
  const bins=1024,side=513;
  const waveform=new Uint32Array(width*bins);
  const histogram={r:new Uint32Array(bins),g:new Uint32Array(bins),b:new Uint32Array(bins),y:new Uint32Array(bins)};
  const vectorscope=new Uint32Array(side*side);
  const palette=['#8036ED','#2147D9','#29B1CA','#65727F','#47C489','#EBADAD','#F4CE60','#F38341','#EF4054'];
  const bands=new Uint8Array(width*height),counts=new Uint32Array(palette.length);
  const low=[Infinity,Infinity,Infinity,Infinity],high=low.map(()=>-Infinity),below=[0,0,0,0],above=[0,0,0,0];
  const nearest=v=>{
    const base=Math.floor(v);
    return v-base===.5?base+(base&1):Math.round(v);
  };
  const inspect=(v,k)=>{
    if(v<low[k])low[k]=v;
    if(v>high[k])high[k]=v;
    if(v<0)below[k]++;
    if(v>1)above[k]++;
    return nearest(cfClamp01(v)*1023);
  };
  const edges=[.05,.18,.4,.55,.75,.95].map(Math.fround);
  let sum=0;
  for(let n=0,i=0;n<bands.length;n++,i+=4) {
    const r=data[i],g=data[i+1],b=data[i+2],y=g+.2126*(r-g)+.0722*(b-g);
    if(!Number.isFinite(y))throw new Error('Señal no finita en los instrumentos');
    const row=inspect(y,3);
    histogram.r[inspect(r,0)]++;histogram.g[inspect(g,1)]++;histogram.b[inspect(b,2)]++;
    histogram.y[row]++;waveform[row*width+n%width]++;
    const u=nearest(cfClamp01(.5+(b-y)/(2*(1-.0722)))*512);
    const v=nearest(cfClamp01(.5+(r-y)/(2*(1-.2126)))*512);
    vectorscope[v*side+u]++;
    let band=0;
    if(y>=0) {
      band=1;
      while(band<=edges.length&&Math.fround(y)>=edges[band-1])band++;
      if(y>1)band=8;
    }
    bands[n]=band;counts[band]++;sum+=y;
  }
  return {width,height,pixels:width*height,matrix:"bt709",space:"Rec.709 R'G'B'",histogram,waveform,vectorscope,
    falseColor:{palette,bands,counts},channels:['r','g','b','y'],low,high,below,above,meanY:sum/bands.length};
}

function cfRate(value,drop) {
  const parts=typeof value==='string'?value.split('/').map(Number):[value];
  const fps=parts.length===2?parts[0]/parts[1]:parts[0],nominal=Math.round(fps);
  if(parts.length>2||!Number.isFinite(fps)||fps<1||fps>240)throw new Error('Frecuencia no válida');
  if(drop&&(![30,60].includes(nominal)||Math.abs(fps-nominal*1000/1001)>.0001))
    throw new Error('Drop-frame requiere 30000/1001 o 60000/1001');
  return [nominal,drop?nominal/15:0];
}
function cfParseTime(text,rate) {
  if(Number.isSafeInteger(text))return text;
  const match=typeof text==='string' && /^(\d{2,}):(\d\d):(\d\d)([:;])(\d{2,3})$/.exec(text);
  if(!match)throw new Error('Se requiere cuadro entero o HH:MM:SS:FF');
  const [fps,drop]=cfRate(rate,match[4]===';');
  const h=+match[1],m=+match[2],s=+match[3],f=+match[5];
  if(m>=60||s>=60||f>=fps||drop&&m%10!==0&&s===0&&f<drop)
    throw new Error('Código de tiempo no válido o etiqueta omitida');
  const minutes=h*60+m;
  const frame=(minutes*60+s)*fps+f-drop*(minutes-Math.floor(minutes/10));
  if(!Number.isSafeInteger(frame))throw new Error('Duración fuera de rango');
  return frame;
}
function cfTimecode(frame,rate,df=false) {
  if(!Number.isSafeInteger(frame)||frame<0)throw new Error('Índice de cuadro no válido');
  const [fps,drop]=cfRate(rate,df);
  let index=frame;
  if(drop) {
    const block=600*fps-9*drop,minute=60*fps-drop;
    const remainder=frame%block;
    index+=9*drop*Math.floor(frame/block)+drop*Math.max(0,Math.floor((remainder-drop)/minute));
  }
  const seconds=Math.floor(index/fps);
  const p=n=>String(n).padStart(2,'0');
  return [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(p).join(':')+
    (df?';':':')+p(index%fps);
}
function cfTimeFields(raw,rate) {
  if(!raw||typeof raw!=='object'||Array.isArray(raw))throw new Error('Operación de montaje incorrecta');
  const step={...raw};
  if('in' in step) {
    const field=step.op==='replace'?'source':'start';
    if(field in step)throw new Error('Usa in o '+field+', no ambos');
    step[field]=step.in;
    delete step.in;
  }
  for(const key of ['start','end','at','source'])if(key in step)step[key]=cfParseTime(step[key],rate);
  return step;
}

// Preserve continuity even when a picture edit holds or replaces source
// frames. Times inside spans are source frame boundaries, including fractions.
function cfAudioSlice(spans,from,to){
  const out=[];
  let cursor=0;
  for(const {a,b,duration} of spans) {
    const u=Math.max(from,cursor),v=Math.min(to,cursor+duration);
    if(v-u>1e-9){
      const at=x=>a+(b-a)*((x-cursor)/duration);
      out.push({a:at(u),b:at(v),duration:v-u});
    }
    cursor+=duration;
    if(cursor>=to)break;
  }
  return out;
}
function cfAudioEdit(spans,op,start,end,n,delta) {
  if(op.op==='freeze'||op.op==='replace')return spans;
  if(op.op==='delete'){
    const shift=op.audioOffset??0;
    if(!Number.isInteger(shift)||start+shift<0||end+shift>n)
      throw new Error('El desplazamiento del corte de audio excede el material disponible');
    return [...cfAudioSlice(spans,0,start+shift),...cfAudioSlice(spans,end+shift,n)];
  }
  const part=cfAudioSlice(spans,start,end);
  if(op.op==='trim')return part;
  const left=cfAudioSlice(spans,0,start),right=cfAudioSlice(spans,end,n);
  if(op.op==='duplicate')return [...left,...part,...part,...right];
  if(op.op==='reverse')return [...left,...part.reverse().map(({a,b,duration})=>({a:b,b:a,duration})),...right];
  const ratio=(end-start+delta)/(end-start);
  return [...left,...part.map(p=>({...p,duration:p.duration*ratio})),...right];
}
