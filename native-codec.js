// Offline ISO BMFF sample reader and WebCodecs editor. No CDN, server or binary.
const cfSources = new WeakMap();
const cfAssert = (ok, message = 'MP4 incompleto o incompatible') => {
  if (!ok) throw new Error(message);
};

function cfReadMp4(buffer) {
  const v = new DataView(buffer);
  const u32 = i => v.getUint32(i);
  const u64 = i => {
    const n = u32(i) * 4294967296 + u32(i + 4);
    cfAssert(Number.isSafeInteger(n));
    return n;
  };
  const four = i => String.fromCharCode(...new Uint8Array(buffer, i, 4));
  function boxes(start, end) {
    const list = [];
    for (let i = start; i + 8 <= end;) {
      const size = u32(i), offset = i + (size === 1 ? 16 : 8);
      const next = size === 0 ? end : i + (size === 1 ? u64(i + 8) : size);
      cfAssert(offset <= next && next <= end && list.length < 250000);
      list.push({type: four(i + 4), offset, end: next});
      i = next;
    }
    return list;
  }
  const child = (parent, type, required = true) => {
    const box = boxes(parent.offset, parent.end).find(b => b.type === type);
    if (required) cfAssert(box, 'Falta el bloque ' + type + ' del MP4');
    return box;
  };
  const moov = child({offset: 0, end: buffer.byteLength}, 'moov');
  cfAssert(!child(moov, 'mvex', false), 'Se necesita un MP4 sin fragmentación');
  const tracks = boxes(moov.offset, moov.end).filter(b => b.type === 'trak').map(trak => {
    const media = child(trak, 'mdia');
    return {media, trak, type: four(child(media, 'hdlr').offset + 8)};
  });
  const track = tracks.find(t => t.type === 'vide');
  cfAssert(track, 'El archivo no contiene una pista de video');
  const mdhd = child(track.media, 'mdhd').offset;
  const scale = u32(mdhd + (v.getUint8(mdhd) === 1 ? 20 : 12));
  cfAssert(scale > 0);
  const header = child(track.trak, 'tkhd').offset;
  const matrix = header + (v.getUint8(header) === 1 ? 52 : 40);
  const angle = (Math.round(Math.atan2(v.getInt32(matrix + 4), v.getInt32(matrix)) * 2 / Math.PI) + 4) % 4;
  const table = child(child(track.media, 'minf'), 'stbl');
  const stsd = child(table, 'stsd');
  const entry = boxes(stsd.offset + 8, stsd.end)[0];
  cfAssert(entry && ['avc1', 'avc3', 'hvc1', 'hev1'].includes(entry.type),
    'Usa video H.264 o HEVC en MP4 o MOV');
  const width = v.getUint16(entry.offset + 24), height = v.getUint16(entry.offset + 26);
  cfAssert(width && height && width * height <= 34000000, 'Resolución no compatible');
  const hevc = entry.type === 'hvc1' || entry.type === 'hev1';
  const record = boxes(entry.offset + 78, entry.end).find(b => b.type === (hevc ? 'hvcC' : 'avcC'));
  cfAssert(record && record.end - record.offset >= (hevc ? 23 : 7), 'Falta la configuración del video');
  const description = new Uint8Array(buffer.slice(record.offset, record.end));
  const hex = x => x.toString(16).padStart(2, '0').toUpperCase();
  let codec = entry.type + '.' + [...description.slice(1, 4)].map(hex).join('');
  if (hevc) {
    // HEVC codec strings encode the compatibility flags in reverse bit order.
    const profile = description[1], space = ['', 'A', 'B', 'C'][profile >> 6];
    const compat = u32(record.offset + 2).toString(2).padStart(32, '0').split('').reverse().join('');
    const constraints = [...description.slice(6, 12)];
    while (constraints.length && constraints[constraints.length - 1] === 0) constraints.pop();
    codec = [entry.type, space + (profile & 31), parseInt(compat, 2).toString(16).toUpperCase(),
      (profile & 32 ? 'H' : 'L') + description[12], ...constraints.map(hex)].join('.');
  }
  const config = {codec, codedWidth: width, codedHeight: height, description};
  const sz = child(table, 'stsz'), fixedSize = u32(sz.offset + 4), n = u32(sz.offset + 8);
  cfAssert(n && n <= 500000 && (fixedSize || sz.offset + 12 + 4 * n <= sz.end), 'Cantidad de cuadros no válida');
  const samples = Array.from({length: n}, (_, i) => ({
    size: fixedSize || u32(sz.offset + 12 + i * 4), decode: i, key: false
  }));
  function rows(name, stride, required = true) {
    const box = child(table, name, required);
    if (!box) return null;
    const count = u32(box.offset + 4);
    cfAssert(count <= 500000 && box.offset + 8 + stride * count <= box.end);
    return Array.from({length: count}, (_, i) => box.offset + 8 + i * stride);
  }
  const stco = rows('stco', 4, false);
  const chunks = stco ? stco.map(u32) : rows('co64', 8).map(u64);
  const runs = rows('stsc', 12);
  cfAssert(runs.length && u32(runs[0]) === 1);
  let si = 0, ri = 0;
  chunks.forEach((offset, chunk) => {
    if (ri + 1 < runs.length && u32(runs[ri + 1]) === chunk + 1) ri++;
    const count = u32(runs[ri] + 4);
    cfAssert(count && si + count <= n && u32(runs[ri] + 8) === 1);
    for (let j = 0; j < count; j++) {
      const sample = samples[si++];
      sample.offset = offset;
      offset += sample.size;
      cfAssert(sample.size && offset <= buffer.byteLength);
    }
  });
  cfAssert(si === n);
  let sync = -1;
  const keys = rows('stss', 4, false);
  if (keys) {
    for (const k of keys) {
      const index = u32(k) - 1;
      cfAssert(index >= 0 && index < n);
      samples[index].key = true;
    }
  } else samples.forEach(s => { s.key = true; });
  let cur = 0, duration = 0;
  for (const r of rows('stts', 8)) {
    const count = u32(r), delta = u32(r + 4);
    cfAssert(count && delta && cur + count <= n);
    for (let i = 0; i < count; i++) {
      const s = samples[cur++];
      if (s.key) sync = s.decode;
      cfAssert(sync >= 0);
      s.sync = sync;
      s.pts = duration;
      s.ticks = delta;
      duration += delta;
    }
  }
  cfAssert(cur === n);
  const ctts = child(table, 'ctts', false);
  if (ctts) {
    const signed = v.getUint8(ctts.offset) === 1;
    cur = 0;
    for (const r of rows('ctts', 8)) {
      const count = u32(r), delta = signed ? v.getInt32(r + 4) : u32(r + 4);
      cfAssert(count && cur + count <= n);
      for (let i = 0; i < count; i++) samples[cur++].pts += delta;
    }
    cfAssert(cur === n);
  }
  const order = [...samples].sort((a, b) => a.pts - b.pts);
  const base = order[0].pts;
  order.forEach((s, i) => {
    s.index = i;
    s.us = Math.round(1e6 * (s.pts - base) / scale);
    cfAssert(Number.isSafeInteger(s.us) && (!i || s.us > order[i - 1].us));
  });
  const fps = n * scale / duration;
  cfAssert(fps >= 1 && fps <= 240, 'Se admiten entre 1 y 240 fps');
  return {width, height, angle, fps, samples, order, config,
    hasAudio: tracks.some(t => t.type === 'soun')};
}

function cfCanvas(width, height) {
  const c = document.createElement('canvas');
  c.width = width;
  c.height = height;
  return c;
}

// Request the decoder's visible planes in their native format. Initiate copyTo
// before closing VideoFrame. Unsupported conversions stay with the browser.
async function cfCopySource(frame,width,height,angle) {
  const format=frame.format,cs=frame.colorSpace;
  if(!/^(I(420|422|444)(P10|P12)?|NV12)$/.test(format) ||
     frame.visibleRect?.width!==width || frame.visibleRect?.height!==height ||
     !['bt709','smpte170m','bt470bg'].includes(cs?.matrix) || typeof cs.fullRange!=='boolean' ||
     ![null,undefined,'bt709','smpte170m','iec61966-2-1','bt470bg'].includes(cs.transfer) ||
     ![null,undefined,'bt709','smpte170m','bt470bg'].includes(cs.primaries)) return null;
  const {matrix,fullRange}=cs;
  try {
    const bytes=new Uint8Array(frame.allocationSize());
    const layout=await frame.copyTo(bytes);
    return {format,width,height,bytes,layout,angle,matrix,fullRange};
  } catch {
    // Some hardware surfaces cannot be mapped by WebCodecs.
    return null;
  }
}

// Decode from the actual sync sample. Timestamp lookup restores B-frame display order.
// A bounded cache avoids keeping all the decoded frames in memory on phones.
function cfDecoder(info, buffer) {
  const {samples, order, config, angle, width, height} = info;
  const capacity = Math.max(1, Math.min(30, Math.floor(48e6 / (10 * width * height))));
  const cache = new Map();
  let active = null, closed = false;
  const clear = () => {
    for (const item of cache.values()) item.bitmap.close();
    cache.clear();
  };
  async function load(index) {
    clear();
    const range = order.slice(index, index + capacity);
    const first = Math.min(...range.map(s => s.sync));
    const last = Math.max(...range.map(s => s.decode));
    const wanted = new Map(range.map(s => [s.us, s.index]));
    let failure;
    const jobs = [];
    const decoder = new VideoDecoder({
      output(frame) {
        const i = wanted.get(frame.timestamp);
        try {
          if (i === undefined || closed) return;
          let source = frame;
          if (angle) {
            source = cfCanvas(angle % 2 ? height : width, angle % 2 ? width : height);
            const ctx = source.getContext('2d');
            ctx.translate(source.width / 2, source.height / 2);
            ctx.rotate(angle * Math.PI / 2);
            ctx.drawImage(frame, -width / 2, -height / 2, width, height);
          }
          const raw = cfCopySource(frame, width, height, angle);
          jobs.push(Promise.all([createImageBitmap(source), raw]).then(([bitmap,planes]) => {
            if (closed) bitmap.close();
            else cache.set(i, {bitmap,planes});
          }).catch(error => { failure = error; }));
        } catch (error) { failure = error; }
        finally { frame.close(); }
      },
      error(error) { failure = error; }
    });
    active = decoder;
    try {
      decoder.configure(config);
      for (let j = first; j <= last; j++) {
        const s = samples[j];
        decoder.decode(new EncodedVideoChunk({
          type: s.key ? 'key' : 'delta', timestamp: s.us,
          data: new Uint8Array(buffer, s.offset, s.size)
        }));
        if (decoder.decodeQueueSize > 24) {
          while (!closed && !failure && decoder.decodeQueueSize > 12)
            await new Promise(r => setTimeout(r, 1));
          if (failure) throw failure;
          cfAssert(!closed, 'Clip cerrado');
        }
      }
      await decoder.flush();
    } finally {
      if (decoder.state !== 'closed') decoder.close();
      active = null;
      await Promise.all(jobs);
    }
    if (failure) throw failure;
    cfAssert(cache.has(index), 'No se pudo decodificar el cuadro solicitado');
  }
  return {
    async frame(i) {
      if (!cache.has(i)) await load(i);
      const item = cache.get(i);
      const bitmap = await createImageBitmap(item.bitmap);
      if (item.planes) Object.defineProperty(bitmap, 'cfPlanes', {value:item.planes});
      return bitmap;
    },
    close() {
      closed = true;
      if (active && active.state !== 'closed') active.close();
      buffer = null;
      clear();
    }
  };
}

function cfEvent(el, name) {
  return new Promise((resolve, reject) => {
    const done = event => {
      clearTimeout(timer);
      el.removeEventListener(name, done);
      el.removeEventListener('error', done);
      if (event?.type === name) resolve();
      else reject(new Error('Error del navegador al procesar ' + name));
    };
    const timer = setTimeout(done, 20000);
    el.addEventListener(name, done);
    el.addEventListener('error', done);
  });
}

async function cfSeek(file, info) {
  const url = URL.createObjectURL(file), video = document.createElement('video');
  video.preload = 'auto';
  video.muted = true;
  video.playsInline = true;
  const close = () => { video.removeAttribute('src'); video.load(); URL.revokeObjectURL(url); };
  const ready = cfEvent(video, 'loadeddata');
  video.src = url;
  try { await ready; } catch (e) { close(); throw e; }
  return {close, async frame(index) {
    const start = info.order[index].us / 1e6;
    const end = info.order[index + 1]?.us / 1e6 || start + 1 / info.fps;
    const seeked = cfEvent(video, 'seeked');
    video.currentTime = start + (end - start) * .35;
    await seeked;
    if(globalThis.createImageBitmap) {
      try {return await createImageBitmap(video);}catch{ /* Canvas fallback below. */ }
    }
    const surface=cfCanvas(video.videoWidth,video.videoHeight);
    surface.getContext('2d').drawImage(video,0,0);
    surface.close=()=>{surface.width=surface.height=0;};
    return surface;
  }};
}

export async function openClip(file) {
  cfAssert(file && file.size > 0 && file.size < 512 * 1024 * 1024, 'Usa un archivo local de menos de 512 MB');
  const buffer = await file.arrayBuffer();
  const info = cfReadMp4(buffer);
  const {width, height, angle, order, fps, hasAudio} = info;
  let native = false;
  try { native = !!globalThis.VideoDecoder && (await VideoDecoder.isConfigSupported(info.config)).supported; }
  catch { /* Try the platform player when WebCodecs rejects the profile. */ }
  let reader = native ? cfDecoder(info, buffer) : await cfSeek(file, info);
  let decoded = false;
  let closed = false, pending = Promise.resolve();
  const clip = {
    width: angle % 2 ? height : width, height: angle % 2 ? width : height,
    frames: order.length, fps, hasAudio, get precision() {return native ? 'sample' : 'seek';},
    frame(i) {
      const job = pending.then(async () => {
        cfAssert(!closed && Number.isInteger(i) && i >= 0 && i < order.length, 'Índice de cuadro no válido');
        try {
          const bitmap=await reader.frame(i);
          decoded=true;
          return bitmap;
        } catch(error) {
          // A positive capability probe can still fail for the first sample
          // on a specific hardware profile. Never change precision mid-clip.
          if(closed||!native||decoded||typeof document==='undefined')throw error;
          reader.close();
          const fallback=await cfSeek(file,info);
          if(closed){fallback.close();throw new Error('Clip cerrado');}
          native=false;reader=fallback;
          return reader.frame(i);
        }
      });
      pending = job.catch(() => {});
      return job;
    },
    close() {
      closed = true;
      cfSources.delete(clip);
      reader.close();
    }
  };
  const source = {file, order, fps, hasAudio};
  cfSources.set(clip, i => ({source, index: i}));
  return clip;
}

export function joinClips(clips) {
  cfAssert(Array.isArray(clips) && clips.length, 'Se requieren uno o más videos');
  const {width, height, fps} = clips[0];
  let frames = 0;
  const parts = clips.map(clip => {
    cfAssert(cfSources.has(clip) && clip.width === width && clip.height === height &&
      Math.abs(clip.fps - fps) < .05, 'Los videos necesitan la misma resolución y frecuencia');
    const start = frames;
    frames += clip.frames;
    return {start, end: frames, clip};
  });
  const locate = i => {
    cfAssert(cfSources.has(joined) && Number.isInteger(i) && i >= 0 && i < frames, 'Cuadro no disponible');
    const part = parts.find(p => i < p.end);
    cfAssert(cfSources.has(part.clip), 'El video de origen está cerrado');
    return {clip: part.clip, index: i - part.start};
  };
  const joined = {
    width, height, fps, frames, hasAudio: clips.some(c => c.hasAudio),
    get precision(){return clips.every(c => c.precision === 'sample') ? 'sample' : 'seek';},
    async frame(i) { const p = locate(i); return p.clip.frame(p.index); },
    close() { cfSources.delete(joined); }
  };
  cfSources.set(joined, i => { const p = locate(i); return cfSources.get(p.clip)(p.index); });
  return joined;
}

// Every segment maps an output interval onto a source interval. Reversal
// operates on samples (not just on 1/fps-second chunks). Straight edits copy
// decoded PCM exactly. Retiming uses a windowed-sinc anti-alias filter.
function cfAudioSegment(channels,output,start,stop,a,b) {
  const n=b-a;
  if(n<=0||start===stop)return;
  const backward=start>stop,left=Math.min(start,stop),right=Math.max(start,stop);
  if(right-left===n){
    for(let c=0;c<2;c++){
      const input=channels[c],out=output[c];
      if(!backward)out.set(input.subarray(left,right),a);
      else for(let i=0;i<n;i++)out[a+i]=input[right-1-i]??0;
    }
    return;
  }
  const scale=(stop-start)/n,frequency=Math.min(1,1/Math.abs(scale));
  const radius=Math.min(96,Math.ceil(10/frequency)),taps=2*radius,phases=512;
  const coefficients=new Float32Array(taps*phases);
  for(let p=0;p<phases;p++){
    let sum=0;
    for(let k=0;k<taps;k++){
      const x=k-radius+1-p/phases,v=Math.PI*x*frequency;
      const window=.5+.5*Math.cos(Math.PI*x/radius);
      const weight=(v===0?1:Math.sin(v)/v)*window;
      coefficients[p*taps+k]=weight;
      sum+=weight;
    }
    for(let k=0;k<taps;k++)coefficients[p*taps+k]/=sum;
  }
  for(let i=0;i<n;i++){
    const x=start+(i+.5)*scale-.5,j=Math.floor(x);
    const base=Math.floor((x-j)*phases)*taps;
    let l=0,r=0;
    for(let k=0;k<taps;k++){
      const index=Math.max(left,Math.min(right-1,j+k-radius+1)),wt=coefficients[base+k];
      l+=(channels[0][index]??0)*wt;
      r+=(channels[1][index]??0)*wt;
    }
    output[0][a+i]=l;output[1][a+i]=r;
  }
}

async function cfSound(clip, order) {
  if (!clip.hasAudio) return null;
  const rate = 48000, length = Math.round(order.length * rate / clip.fps);
  cfAssert(length <= 30 * 60 * rate, 'El audio supera 30 minutos de edición en memoria');
  const output = [new Float32Array(length), new Float32Array(length)];
  const groups = new Map();
  const route = cfSources.get(clip);
  const spans = order.cutforgeAudio || order.map(i => ({a:i,b:i+1,duration:1}));
  const clock = t => Math.round(t*rate/clip.fps);
  const point = (source,index,fraction) => {
    const start=source.order[index].us;
    const stop=source.order[index+1]?.us??(start+1e6/source.fps);
    return Math.round((start+(stop-start)*fraction)*rate/1e6);
  };
  let cursor=0;
  for(const span of spans) {
    const {a,b,duration}=span;
    cfAssert(Number.isFinite(a)&&Number.isFinite(b)&&Number.isFinite(duration)&&duration>0&&
      a!==b&&Math.min(a,b)>=-1e-7&&Math.max(a,b)<=clip.frames+1e-7,'Intervalo de sonido no válido');
    const dir=b>a?1:-1,first=dir>0?Math.floor(a+1e-8):Math.ceil(a-1e-8)-1;
    const last=dir>0?Math.ceil(b-1e-8)-1:Math.floor(b+1e-8);
    const outputAt=t=>clock(cursor+(t-a)/(b-a)*duration);
    let current=null;
    for(let frame=first;dir>0?frame<=last:frame>=last;frame+=dir) {
      const {source,index}=route(frame);
      if(!source.hasAudio){current=null;continue;}
      const lo=frame===first?a:frame+(dir<0?1:0);
      const hi=frame===last?b:frame+(dir>0?1:0);
      if (!groups.has(source)) groups.set(source, []);
      const start=point(source,index,lo-frame),stop=point(source,index,hi-frame);
      if(current&&current.source===source&&current.stop===start) {
        current.stop=stop;current.end=outputAt(hi);
      } else {
        current={source,start,stop,begin:outputAt(lo),end:outputAt(hi)};
        groups.get(source).push(current);
      }
    }
    cursor+=duration;
  }
  cfAssert(clock(cursor)===length,'Audio y video tienen duraciones distintas');
  const context = new OfflineAudioContext(2, 1, rate);
  for (const [source, jobs] of groups) {
    let audio;
    try { audio = await context.decodeAudioData(await source.file.arrayBuffer()); }
    catch { throw new Error('No se pudo decodificar el audio. La exportación se detuvo para conservarlo.'); }
    const channels = [audio.getChannelData(0), audio.getChannelData(Math.min(1, audio.numberOfChannels - 1))];
    for (const {start,stop,begin,end} of jobs) cfAudioSegment(channels,output,start,stop,begin,end);
  }
  return output;
}

// Minimal indexed WebM. Blob composition avoids duplicating all encoded payloads.
function cfWebm(packets, width, height, fps, duration, audioLength) {
  const bytes = (...values) => Uint8Array.from(values);
  const int = (n, size = Math.max(1, Math.ceil(Math.log2(n + 1) / 8))) => {
    const result = new Uint8Array(size);
    for (let i = size - 1; i >= 0; i--) { result[i] = n % 256; n = Math.floor(n / 256); }
    return result;
  };
  function float(n) {
    const a = new Uint8Array(8);
    new DataView(a.buffer).setFloat64(0, n);
    return a;
  }
  const tag = (id, ...parts) => {
    const payload = new Blob(parts.map(p => typeof p === 'number' ? int(p) : p));
    const len = Math.max(1, Math.ceil(Math.log2(payload.size + 2) / 7));
    const size = int(payload.size, len);
    size[0] |= 128 >> (len - 1);
    return new Blob([int(id), size, payload]);
  };
  const header = tag(0x1a45dfa3, tag(0x4286, 1), tag(0x42f7, 1), tag(0x42f2, 4),
    tag(0x42f3, 8), tag(0x4282, 'webm'), tag(0x4287, 4), tag(0x4285, 2));
  const info = tag(0x1549a966, tag(0x2ad7b1, 1000000), tag(0x4d80, 'CutForge'),
    tag(0x5741, 'CutForge'), tag(0x4489, float(duration)));
  const video = tag(0xae, tag(0xd7, 1), tag(0x73c5, 1), tag(0x83, 1), tag(0x86, 'V_VP8'),
    tag(0x23e383, Math.round(1e9 / fps)), tag(0xe0, tag(0xb0, width), tag(0xba, height)));
  const audio = audioLength ? tag(0xae, tag(0xd7, 2), tag(0x73c5, 2), tag(0x83, 2),
    tag(0x86, 'A_OPUS'), tag(0x63a2, 'OpusHead', bytes(1, 2, 56, 1, 128, 187, 0, 0, 0, 0, 0)),
    tag(0x56aa, 6500000), tag(0x56bb, 80000000),
    tag(0xe1, tag(0xb5, float(48000)), tag(0x9f, 2))) : '';
  const tracks = tag(0x1654ae6b, video, audio);
  const clusters = [], cues = [];
  let offset = info.size + tracks.size, group = [], base = 0;
  function finish() {
    if (!group.length) return;
    const data = tag(0x1f43b675, tag(0xe7, base), ...group);
    cues.push(tag(0xbb, tag(0xb3, base), tag(0xb7, tag(0xf7, 1), tag(0xf1, offset))));
    clusters.push(data);
    offset += data.size;
    group = [];
  }
  packets.sort((a, b) => a.ms - b.ms || a.track - b.track);
  for (const packet of packets) {
    if (packet.track === 1 && packet.key) {
      finish();
      base = packet.ms;
    }
    const delta = packet.ms - base;
    cfAssert(delta >= 0 && delta < 32768, 'Intervalo de cuadros clave demasiado largo');
    const h = bytes(128 + packet.track, delta >> 8, delta, packet.key ? 128 : 0);
    if (packet.padding > 0) {
      h[3] = 0;
      group.push(tag(0xa0, tag(0xa1, h, packet.data), tag(0x75a2, int(packet.padding, 8))));
    } else group.push(tag(0xa3, h, packet.data));
  }
  finish();
  const segment = tag(0x18538067, info, tracks, ...clusters, tag(0x1c53bb6b, ...cues));
  return new Blob([header, segment], {type: 'video/webm'});
}

async function cfRenderFrame(clip, draw, i, sourceIndex) {
  const bitmap = await clip.frame(sourceIndex);
  try {
    const canvas = await draw(bitmap, i, sourceIndex);
    cfAssert(canvas && canvas.width && canvas.height, 'El compositor debe devolver un canvas');
    return canvas;
  } finally { bitmap.close(); }
}

async function cfRecord(clip, order, draw, first, sound, progress) {
  const mime = globalThis.MediaRecorder && [
    'video/mp4', 'video/webm;codecs=vp8,opus', 'video/webm'
  ].find(t => MediaRecorder.isTypeSupported(t));
  cfAssert(mime && first.captureStream, 'El navegador no puede codificar este video');
  const surface = cfCanvas(first.width, first.height), ctx = surface.getContext('2d');
  const stream = surface.captureStream(clip.fps);
  let context, source, recorder;
  const chunks = [];
  try {
    if (sound) {
      context = new AudioContext({sampleRate: 48000});
      let timeout;
      try {
        await Promise.race([context.resume(),new Promise((_,reject)=>{
          timeout=setTimeout(()=>reject(new Error('El navegador no permitió iniciar el audio. Actívalo y vuelve a exportar.')),8000);
        })]);
      } finally {clearTimeout(timeout);}
      cfAssert(context.state === 'running', 'Activa el audio del navegador antes de exportar');
      const dest = context.createMediaStreamDestination();
      source = context.createBufferSource();
      source.buffer = context.createBuffer(2, sound[0].length, 48000);
      sound.forEach((data, c) => source.buffer.copyToChannel(data, c));
      source.connect(dest);
      stream.addTrack(dest.stream.getAudioTracks()[0]);
    }
    recorder = new MediaRecorder(stream, {mimeType: mime, videoBitsPerSecond: 9000000});
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    const done = new Promise((resolve, reject) => {
      recorder.onstop = resolve;
      recorder.onerror = e => reject(e.error || new Error('Error de grabación'));
    });
    done.catch(() => {});
    recorder.start();
    if (source) source.start();
    const start = performance.now();
    const wait = async i => {
      const remaining = start + i * 1000 / clip.fps - performance.now();
      if (remaining > 0) await new Promise(r => setTimeout(r, remaining));
      cfAssert(performance.now()-start-i*1000/clip.fps<250, 'El navegador perdió sincronía. Reduce la resolución o usa WebCodecs.');
    };
    for (let i = 0; i < order.length; i++) {
      const frame = i ? await cfRenderFrame(clip, draw, i, order[i]) : first;
      cfAssert(frame.width===surface.width&&frame.height===surface.height,'El tamaño cambió durante la exportación');
      await wait(i);
      ctx.drawImage(frame, 0, 0);
      progress(.99 * (i + 1) / order.length);
    }
    await wait(order.length);
    recorder.stop();
    await done;
    cfAssert(chunks.length, 'El navegador no generó video');
    return new Blob(chunks, {type: recorder.mimeType.split(';')[0]});
  } finally {
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    stream.getTracks().forEach(track => track.stop());
    if (context) await context.close();
  }
}

export async function exportCut(clip, order, draw, onProgress = () => {}) {
  cfAssert(cfSources.has(clip) && Array.isArray(order) && order.length &&
    order.every(i => Number.isInteger(i) && i >= 0 && i < clip.frames), 'Montaje vacío o cuadro no válido');
  onProgress(0);
  const sound = await cfSound(clip, order);
  const first = await cfRenderFrame(clip, draw, 0, order[0]);
  const {width, height} = first, fps = clip.fps;
  const video = {codec: 'vp8', width, height, framerate: fps, latencyMode: 'quality',
    bitrate: Math.round(Math.min(36000000, Math.max(1800000, width * height * fps * .28)))};
  const audio = {codec: 'opus', sampleRate: 48000, numberOfChannels: 2, bitrate: 160000,
    opus: {frameDuration: 20000}};
  const supported = async (encoder, config) => {
    try { return !!encoder && (await encoder.isConfigSupported(config)).supported; }
    catch { return false; }
  };
  if (!await supported(globalThis.VideoEncoder, video) ||
      (sound && !await supported(globalThis.AudioEncoder, audio))) {
    const result = await cfRecord(clip, order, draw, first, sound, onProgress);
    onProgress(1);
    return result;
  }
  const packets = [];
  let failure, ve, ae, audioFrames = 0, videoFrames = 0, lastAudio;
  const callbacks = track => ({
    error(error) { failure = error; },
    output(chunk) {
      // Some implementations append an extra Opus packet containing only encoder padding.
      if (track === 2 && audioFrames * 960 >= sound[0].length + 312) return;
      const data = new Uint8Array(chunk.byteLength);
      chunk.copyTo(data);
      const packet = {data, track, key: chunk.type === 'key',
        ms: track === 1 ? Math.round(chunk.timestamp / 1000) : audioFrames++ * 20};
      if (track === 2) lastAudio = packet;
      else videoFrames++;
      packets.push(packet);
    }
  });
  async function limit(enc) {
    while (!failure && enc.encodeQueueSize > 6) await new Promise(r => setTimeout(r, 1));
    if (failure) throw failure;
  }
  const timestamp = i => Math.round(i * 1e6 / fps);
  try {
    ve = new VideoEncoder(callbacks(1));
    ve.configure(video);
    for (let i = 0; i < order.length; i++) {
      const surface = i ? await cfRenderFrame(clip, draw, i, order[i]) : first;
      cfAssert(surface.width === width && surface.height === height, 'El tamaño cambió durante la exportación');
      const frame = new VideoFrame(surface, {timestamp: timestamp(i), duration: timestamp(i + 1) - timestamp(i)});
      try { ve.encode(frame, {keyFrame: !(i % Math.max(1, Math.round(fps * 2)))}); }
      finally { frame.close(); }
      await limit(ve);
      onProgress(.9 * (i + 1) / order.length);
    }
    await ve.flush();
    if (failure) throw failure;
    cfAssert(videoFrames === order.length, 'El codificador perdió cuadros');
    if (sound) {
      ae = new AudioEncoder(callbacks(2));
      ae.configure(audio);
      const total = sound[0].length;
      for (let i = 0; i < total + 312; i += 960) {
        const data = new Float32Array(1920);
        sound.forEach((channel, c) => data.set(channel.subarray(i, i + 960), 960 * c));
        const block = new AudioData({format: 'f32-planar', numberOfChannels: 2,
          numberOfFrames: 960, sampleRate: 48000, timestamp: Math.round(i * 1e6 / 48000), data});
        try { ae.encode(block); } finally { block.close(); }
        await limit(ae);
      }
      await ae.flush();
      if (failure) throw failure;
      cfAssert(lastAudio && audioFrames * 960 >= total + 312, 'Audio incompleto en la exportación');
      lastAudio.padding = Math.round((audioFrames * 960 - total - 312) * 1e9 / 48000);
    }
    const result = cfWebm(packets, width, height, fps, order.length * 1000 / fps, sound?.[0].length);
    onProgress(1);
    return result;
  } finally {
    if (ve && ve.state !== 'closed') ve.close();
    if (ae && ae.state !== 'closed') ae.close();
  }
}
