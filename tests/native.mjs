import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const src = await readFile('extension/native-core.js','utf8');
const {boot} = await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'));
const e=await boot(await readFile('extension/core.wasm'));
const cut=e.plan(10,[{op:'split',at:3},{op:'delete',start:2,end:5},{op:'reverse',start:0,end:4},
  {op:'freeze',start:2,end:4},{op:'duplicate',start:0,end:2},{op:'replace',start:6,end:7,source:2}]);
assert.deepEqual(cut.order,[6,5,6,5,1,1,2,8,9]);
assert.deepEqual(e.plan(4,[{op:'speed',rate:.5}]).order,[0,0,1,1,2,2,3,3]);
for(let i=0;i<20;i++) for(let j=i+1;j<=20;j++) {
  const data=Array.from({length:20},(_,n)=>n);
  for(const op of ['reverse','trim','duplicate','delete']) {
    const args=[{op,start:i,end:j}];
    if(op==='delete' && i===0 && j===20) {assert.throws(()=>e.plan(20,args));continue;}
    const expected=op==='trim'?data.slice(i,j):[...data.slice(0,i),...(op==='reverse'?data.slice(i,j).reverse():
      op==='duplicate'?[...data.slice(i,j),...data.slice(i,j)]:[]),...data.slice(j)];
    assert.deepEqual(e.plan(20,args).order,expected);
  }
}
const a=e.plan(3,[{op:'grade',saturation:[0,1]}]);
assert.equal(e.animate(a.fx,1,3)[0].saturation,.5);
for(const op of [{op:'exec'},{op:'constructor'},{op:'grade',warmth:2},{op:'freeze',end:0},{op:'speed',rate:0}])
  assert.throws(()=>e.plan(3,[op]));
const data=new Uint8ClampedArray([255,1,2,67]);
e.grade({data,width:1,height:1},{saturation:0},0);
assert.deepEqual([...data],[55,55,55,67]);
console.log('WebAssembly: 840 ranges, remap, interpolation, guardrails, RGBA passed');

// A fractional step, negative and super-white all survive multiple nodes.
const image=(a,width=a.length/4)=>({data:new Float32Array(a),width,height:a.length/(4*width)});
const close=(a,b,tol=2e-6)=>assert(Math.abs(a-b)<tol,a+' != '+b);
const hdr=image([-.03125,.50005,1.225,.8]);
const initial=hdr.data.slice();
e.gradeFloat(hdr,{exposure:2.2});
assert(hdr.data[0]<0&&hdr.data[1]>1&&hdr.data[2]>2);
e.gradeFloat(hdr,{exposure:-2.2});
assert.deepEqual(hdr.data,initial);
const bright={data:new Uint8ClampedArray([241,199,129,184]),width:1,height:1};
e.grade(bright,[{exposure:2.2},{exposure:-2.2}]);
assert.deepEqual([...bright.data],[241,199,129,184]);
let seen;
e.setScopeReader(frame=>{seen=frame.data.slice();});
const display=e.writeDisplay(hdr,{width:1,height:1,data:new Uint8ClampedArray(4)});
assert.deepEqual(seen,initial);
assert.deepEqual([...display.data],[0,128,255,204]);
e.setScopeReader(null);
assert.throws(()=>e.writeDisplay(image([Infinity,0,0,1]),display));
assert.throws(()=>e.gradeFloat(image([0,0,0,1],2),{contrast:2}));
const alpha=e.overlay(image([1.6,-.4,1.5,1]),image([.2,.8,.1,.5]),.5);
close(alpha.data[0],1.25);close(alpha.data[1],-.1);close(alpha.data[2],1.15);
const pair=image([.4,.25,.5,1,1.8,-.5,.5,1]);
const moved=e.warp(pair,[{x:.75}]);
close(moved.data[4],1.1);close(moved.data[5],-.125);
const identity=e.warp(pair,[{rotation:0,scale:1}]);
assert.deepEqual(identity.data,pair.data);

const cdl={style:'no_clamp',slope:[1.2,1,.5],offset:[.1,0,-.1],power:[2,2,.5],saturation:.5};
const cdlPixel=image([.5,.5,-.2,.75]);
e.gradeFloat(cdlPixel,{cdl});
const y=.49*.2126+.25*.7152-.2*.0722;
for(const [i,v] of [.49,.25,-.2].entries())close(cdlPixel.data[i],y+(v-y)*.5);
assert.equal(cdlPixel.data[3],.75);
const lut=['TITLE "Swizzle"', 'DOMAIN_MIN -1 -1 -1','DOMAIN_MAX 1 1 1','LUT_3D_SIZE 2',
  '0 0 0','0 0 1','0 1 0','0 1 1','2 0 0','2 0 1','2 1 0','2 1 1'].join('\n');
const lookup=await e.loadCube(new Blob([lut]));
assert.equal(lookup,lut);
const plan=e.plan(3,[{op:'grade',cdl,start:0,end:1},{op:'grade',lut:lookup,start:1,end:2}]);
assert.deepEqual(e.animate(plan.fx,0,3)[0].cdl,cdl);
assert.equal(e.animate(plan.fx,2,3).length,0);
const graded=image([-.5,0,.5,.9]);
e.gradeFloat(graded,e.animate(plan.fx,1,3));
close(graded.data[0],1.5);close(graded.data[1],.5);close(graded.data[2],.25);close(graded.data[3],.9);
for(const bad of [{slope:[1,2]},{power:[1,-1,1]},{offset:[NaN,0,0]},{saturation:-1},{extra:true}]){
  assert.throws(()=>e.plan(1,[{op:'grade',cdl:bad}]));
}
for(const bad of ['',lut+'\n1 1 1',lut.replace('2 1 1','1 NaN 1'),lut.replace('1 1 1\nLUT','0 0 -1\nLUT')]){
  assert.throws(()=>e.plan(1,[{op:'grade',lut:bad}]));
}

// WebCodecs-shaped source with nonzero plane offsets and padded row strides.
// This checks the native copy contract without requiring a hardware decoder.
const codec=await readFile('extension/native-codec.js','utf8');
const {cfCopySource}=await import('data:text/javascript;base64,'+Buffer.from(codec+'\nexport {cfCopySource};').toString('base64'));
async function yuv(format,values,w,angle=0,fullRange=false) {
  const h=values.length/w,ss=format==='NV12'?'420':format.slice(1,4);
  const bits=Number(format.split('P')[1]||8), mul=bits===8?1:2;
  const sw=ss==='444'?w:Math.ceil(w/2),sh=ss==='420'?Math.ceil(h/2):h;
  const stride=w*mul+4,cs=sw*mul*(format==='NV12'?2:1)+2;
  const uo=6+h*stride,vo=uo+cs*sh;
  const data=new Uint8Array(vo+cs*sh),dv=new DataView(data.buffer);
  const put=(i,v)=>mul===1?dv.setUint8(i,v):dv.setUint16(i,v,true);
  values.forEach((v,j)=>put(6+stride*Math.floor(j/w)+(j%w)*mul,v));
  for(let j=0;j<sh;j++)for(let i=0;i<sw;i++){
    const off=cs*j+i*mul*(format==='NV12'?2:1);
    put(uo+off,2**(bits-1));put((format==='NV12'?uo+1:vo)+off,2**(bits-1));
  }
  const layout=[{offset:6,stride},{offset:uo,stride:cs}];
  if(format!=='NV12')layout.push({offset:vo,stride:cs});
  const frame={format,visibleRect:{width:w,height:h},colorSpace:{matrix:'bt709',fullRange,transfer:'bt709'},
    allocationSize:()=>data.byteLength,copyTo:async dest=>{dest.set(data);return layout;}};
  const raw=await cfCopySource(frame,w,h,angle);
  assert(raw);assert.equal(raw.bytes.byteLength,data.byteLength);
  return raw;
}
const ten=await yuv('I420P10',Array.from({length:1024},(_,n)=>n),32);
const ramp=e.readPlanes(ten);
const red=v=>v.filter((_,i)=>i%4===0);
const unique=v=>new Set(red(v)).size;
assert.equal(unique(ramp.data),1024);
close(ramp.data[0],-64/876);
close(ramp.data[940*4],1);
close(ramp.data[1023*4],(1023-64)/876);
e.gradeFloat(ramp,[{exposure:3},{exposure:-3}]);
assert.equal(unique(ramp.data),1024);
const pack=e.writeDisplay(ramp,{width:32,height:32,data:new Uint8ClampedArray(32*32*4)});
assert.equal(unique(pack.data),256);
assert.throws(()=>e.readPlanes({...ten,bytes:ten.bytes.slice(0,5)}));
for(const format of ['I420','I422','I444','NV12','I420P10','I422P10','I444P10','I420P12','I422P12','I444P12']){
  const depth=Number(format.split('P')[1]||8),max=(1<<depth)-1;
  const raw=await yuv(format,[0,1,2,max-2,max-1,max],3,1,true);
  const result=e.readPlanes(raw);
  assert.equal(result.width,2);assert.equal(result.height,3);
  [max-2,0,max-1,1,max,2].forEach((n,j)=>close(result.data[j*4],n/max));
}
const twelve=e.readPlanes(await yuv('I444P12',Array.from({length:4096},(_,i)=>i),64,0,true));
assert.equal(unique(twelve.data),4096);
assert.equal(await cfCopySource({format:'P010'},32,32,0),null);
assert.equal(await cfCopySource({format:'I420P10',visibleRect:{width:32,height:32},
  colorSpace:{matrix:'bt709',fullRange:false,transfer:'pq'}},32,32,0),null);

// Force two WASM tiles. The first two rows of the second tile must retain
// headroom and the same gain as the corresponding first tile pixel.
const large={width:2048,height:1082,data:new Float32Array(2048*1082*4)};
large.data.fill(.825);e.gradeFloat(large,{exposure:2.2});
close(large.data[0],1.65);close(large.data[large.data.length-4],1.65);
console.log('Float32: YUV ramps 1024/4096 unique, 256 at display, recovery, tiled grading, warp, overlay, CDL, .cube, scope tap passed');

function correction(input,params){
  const p=e.plan(1,[{op:'grade',...params}]);
  return e.gradeFloat(input,e.animate(p.fx,0,1));
}
const hueSample=[1,.01,0,1,0,.75,0,1,1,0,.015,1,.25,.25,.25,1];
const qualifier={hue:0,width:30,feather:5,saturation:[.8,1],luma:[0,1],softness:.02};
const key=correction(image(hueSample),{exposure:-2.2,qualifier}).data;
close(key[0],.5);close(key[5],.75);close(key[8],.5);close(key[12],.25);
const invert=correction(image(hueSample),{exposure:-2.2,qualifier:{...qualifier,invert:true}}).data;
close(invert[0],1);close(invert[5],.375);close(invert[8],1);close(invert[12],.125);
const orig=image(hueSample).data;
assert.deepEqual(correction(image(hueSample),{enabled:false,exposure:2,bloom:{amount:1}}).data,orig);
const curves={master:[[0,0],[.5,.6],[1,1]],red:[[0,0],[1,2]]};
const curved=correction(image([.5,1.25,-.1,.5]),{curves}).data;
close(curved[0],1.2);close(curved[1],1.2);close(curved[2],-.12);close(curved[3],.5);
const wc=correction(image([.15,.15,.15,1]),{wheels:{lift:{hue:120,strength:.05,master:.03}}}).data;
assert(wc[1]>wc[0]&&wc[1]>wc[2]);
const log=correction(image([.98,.98,.98,1,.01,.01,.01,1]),{log_wheels:{shadows:{hue:0,strength:.02}}}).data;
assert(log[4]>log[5]&&Math.abs(log[0]-log[1])<1e-6);
const flat=()=>image(new Float32Array(9*9*4).fill(.875),9);
for(const op of ['bloom','halation']){
  const flatFx=correction(flat(),{[op]:{amount:.7,threshold:.1}}).data;
  for(const v of flatFx)close(v,.875);
}
const impulse=()=>{
  const input=image(new Float32Array(33*33*4),33);
  for(let i=3;i<input.data.length;i+=4)input.data[i]=1;
  for(let c=0;c<3;c++)input.data[(16*33+16)*4+c]=2;
  return input;
};
const central=(16*33+16)*4;
const halation=correction(impulse(),{halation:{amount:.5,radius:3,threshold:.2,knee:.25}}).data;
assert(halation[central+4]>halation[central+5]&&halation[central+5]>halation[central+6]);
close(halation[central],2);
const bloom=correction(impulse(),{bloom:{amount:.75,radius:2.5,threshold:.25,knee:.25}}).data;
assert(bloom[central]<2&&bloom[central+4]>0);
close(bloom[central-4],bloom[central+4]);
close(red(bloom).reduce((sum,v)=>sum+v**2.4,0),2**2.4,1e-5);
for(const invalid of [{enabled:1},{curves:{red:[[.6,.8],[.25,.5]]}},{wheels:{low:{}}},
  {log_wheels:{shadows:{hue:-40000}}},{qualifier:{saturation:[.8,.2]}},{bloom:{amount:2}},
  {halation:{knee:NaN}},{curves:{master:[[1,1],[1.00000001,1]]}}]){
  assert.throws(()=>e.plan(1,[{op:'grade',...invalid}]));
}
console.log('Secondary: hue wrap, invert, qualifier, bypass, curves, wheels, red halation, conservative bloom and invalid parameters passed');

// Scopes are derived from unquantized, pre-display samples. Their presence
// cannot change a pixel, even on footage beyond the display interval.
const levels=[-.05,0,.05,.18,.4,.55,.75,.95,1,1.07];
const bars=image(levels.flatMap(x=>[x,x,x,1]));
const snapshot=bars.data.slice();
const measured=e.scopes(correction(bars,{scopes:true}));
assert.deepEqual(bars.data,snapshot);
assert.equal(measured.matrix,'bt709');
assert.deepEqual([...measured.falseColor.bands],[0,1,2,3,4,5,6,7,7,8]);
assert.deepEqual([...measured.falseColor.counts],[1,1,1,1,1,1,1,2,1]);
assert.equal(measured.vectorscope[256*513+256],10);
assert.equal(measured.waveform.length,10240);
assert.equal(measured.waveform[1023*10+9],1);
for(const channel of ['r','g','b','y']){
  const values=measured.histogram[channel];
  assert.equal(values.length,1024);assert.equal(values.reduce((a,b)=>a+b),10);
  assert.equal(values[0],2);assert.equal(values[1023],2);
}
assert.deepEqual(measured.below,[1,1,1,1]);assert.deepEqual(measured.above,[1,1,1,1]);
const rgb=e.scopes(image([1,0,0,1,0,1,0,1,0,0,1,1]));
assert.equal(rgb.waveform[217*3],1);
assert.equal(rgb.waveform[732*3+1],1);
assert.equal(rgb.waveform[74*3+2],1);
assert.equal(rgb.vectorscope[512*513+197],1);
assert.equal(rgb.vectorscope[233*513+512],1);
assert.throws(()=>e.plan(1,[{op:'grade',scopes:1}]));
assert.throws(()=>e.scopes({width:1,height:1,data:new Uint8Array(4)}));
assert.throws(()=>e.scopes(image([NaN,0,0,1])));
console.log('Scopes passed: 1024-code waveform, RGBy histograms, 513² CbCr, all false-color boundaries, untouched output');

// Parse/format nominal frame labels and drop-frame boundaries, including the
// first real frame of minutes 1 and 10. No wall-clock float accumulation.
for(const [fps,nominal,skip] of [['30000/1001',30,2],['60000/1001',60,4]]) {
  assert.equal(e.parseTime('00:01:00;0'+skip,fps),nominal*60);
  assert.throws(()=>e.parseTime('00:01:00;00',fps));
  assert.equal(e.parseTime('00:10:00;00',fps),nominal*600-9*skip);
  for(let f=0;f<=nominal*600+80;f++)assert.equal(e.parseTime(e.timecode(f,fps,true),fps),f);
  for(const f of [1,50000,1000000,25000000])assert.equal(e.parseTime(e.timecode(f,fps,true),fps),f);
}
assert.throws(()=>e.parseTime('00:01:00;04',24));
assert.throws(()=>e.parseTime('00:00:03:24',24));
assert.equal(e.parseTime('01:01:00:03','24000/1001'),87843);
const labels=e.plan(256,[{op:'trim',in:'00:00:01:00',end:'00:00:02:00'},
 {op:'replace',start:2,end:3,in:'00:00:03:00'}],24);
assert.equal(labels.order.length,24);assert.equal(labels.order[2],72);

// Decoded stereo calibration ramps. The only substitute here is the browser
// audio decoder. Use the live PCM editing and export routing functions.
const {cfSources,cfSound}=await import('data:text/javascript;base64,'+Buffer.from(codec+'\nexport {cfSources,cfSound};').toString('base64'));
globalThis.OfflineAudioContext=class {
  async decodeAudioData(samples){return {numberOfChannels:2,getChannelData:c=>samples[c]};}
};
const spf=2000;
const pcm=[Float32Array.from({length:12*spf},(_,i)=>i/(12*spf)),Float32Array.from({length:12*spf},(_,i)=>1-i/(12*spf))];
const source={fps:24,hasAudio:true,order:Array.from({length:12},(_,k)=>({us:Math.round(k*1e6/24)})),
  file:{arrayBuffer:async()=>pcm}};
const soundClip={fps:24,frames:12,hasAudio:true};
cfSources.set(soundClip,index=>({source,index}));
const mix=steps=>cfSound(soundClip,e.plan(12,steps,24).order);
const preserved=await mix([{op:'freeze',start:1,end:9},{op:'replace',start:9,end:12,source:4}]);
assert.deepEqual(preserved,pcm);
const reversed=await mix([{op:'reverse',start:2,end:9}]);
for(let ch=0;ch<2;ch++){
  const expected=pcm[ch].slice();expected.subarray(2*spf,9*spf).reverse();
  assert.deepEqual(reversed[ch],expected);
}
for(const offset of [-2,0,1]){
  const audio=await mix([{op:'delete',start:3,end:8,audioOffset:offset}]);
  const at=(3+offset)*spf;
  assert.equal(audio[0].length,7*spf);
  assert.deepEqual(audio[0].subarray(0,at),pcm[0].subarray(0,at));
  assert.deepEqual(audio[1].subarray(at),pcm[1].subarray((8+offset)*spf));
}
assert.throws(()=>e.plan(12,[{op:'delete',start:1,end:4,audioOffset:-2}]));
const twice=await mix([{op:'trim',start:2,end:6},{op:'duplicate',start:1,end:3}]);
assert.equal(twice[0].length,6*spf);
assert.deepEqual(twice[0].subarray(spf,3*spf),twice[0].subarray(3*spf,5*spf));
for(const rate of [.5,2]) {
  const audio=await mix([{op:'speed',rate}]);
  assert.equal(audio[0].length,pcm[0].length/rate);
  for(let j=spf;j<audio[0].length-spf;j+=237)close(audio[0][j],((j+.5)*rate-.5)/pcm[0].length,3e-6);
}
console.log('Timecode and stereo PCM: DF roundtrips, trims, duplicate, freeze, replace, reverse samples, J/L offsets, 0.5× and 2× passed');
