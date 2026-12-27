// Local faceted meshes. The camera looks toward the origin from z = 5.
const cfMeshes = new Map();
const cfTau = Math.PI * 2;
const cfDot = (a,b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
const cfUnit = a => {
  const length = Math.hypot(...a) || 1;
  return a.map(v => v/length);
};
const cfSubtract = (a,b) => a.map((v,i) => v-b[i]);

function cfMesh(shape) {
  if (cfMeshes.has(shape)) return cfMeshes.get(shape);
  const faces = [];
  function polygon(points, center = [0,0,0]) {
    const a = cfSubtract(points[1],points[0]), b = cfSubtract(points[2],points[0]);
    let normal = cfUnit([a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]);
    const mid = [0,1,2].map(i => points.reduce((s,p) => s+p[i],0)/points.length);
    if (cfDot(normal,cfSubtract(mid,center)) < 0) normal = normal.map(n => -n);
    faces.push({points, mid, normal});
  }
  if (shape === 'ring') {
    const point = (u,v) => {
      const r = .79 + .185*Math.cos(v);
      return [r*Math.cos(u), r*Math.sin(u), .185*Math.sin(v)];
    };
    for (let i=0; i<48; i++) {
      const a = i*cfTau/48, b = (i+1)*cfTau/48;
      const center = [.79*Math.cos((a+b)/2), .79*Math.sin((a+b)/2), 0];
      for (let j=0; j<12; j++) {
        const c = j*cfTau/12, d = (j+1)*cfTau/12;
        polygon([point(a,c),point(a,d),point(b,d),point(b,c)],center);
      }
    }
  } else if (shape === 'orb') {
    // Two rounds of geodesic subdivision of an icosahedron.
    const g = (1+Math.sqrt(5))/2;
    const vertices = [];
    for (const a of [-1,1]) for (const b of [-g,g]) vertices.push([0,a,b],[b,0,a],[a,b,0]);
    const near = (p,q) => Math.abs(Math.hypot(...cfSubtract(p,q))-2)<1e-6;
    const halfway = (p,q) => cfUnit(p.map((v,i)=>v+q[i]));
    function refine(a,b,c,n) {
      if (!n) return polygon([a,b,c]);
      const ab=halfway(a,b), ac=halfway(a,c), bc=halfway(b,c);
      refine(a,ab,ac,n-1); refine(ab,b,bc,n-1);
      refine(ac,bc,c,n-1); refine(ab,bc,ac,n-1);
    }
    vertices.forEach((a,i) => vertices.forEach((b,j) => {
      if (i>=j || !near(a,b)) return;
      vertices.forEach((c,k) => {
        if (k>j && near(a,c) && near(b,c)) refine(cfUnit(a),cfUnit(b),cfUnit(c),2);
      });
    }));
  } else {
    // Octagonal prism, bevelled crown and base, planar cap on each end.
    const edge = (h,r) => Array.from({length:8}, (_,i) => [
      r*Math.cos(i*cfTau/8), h, r*Math.sin(i*cfTau/8)
    ]);
    const rings = [[-.87,.38],[-.78,.49],[-.73,.51],[.73,.51],[.78,.49],[.87,.38]]
      .map(([h,r]) => edge(h,r));
    polygon(rings[0]); polygon(rings[rings.length-1]);
    for (let i=0;i<rings.length-1;i++) for (let j=0;j<8;j++) {
      const next=(j+1)%8;
      polygon([rings[i][j],rings[i][next],rings[i+1][next],rings[i+1][j]]);
    }
  }
  cfMeshes.set(shape,faces);
  return faces;
}

export function draw3d(ctx,spec,progress) {
  if (!spec) return;
  const {shape='prism',x=.5,y=.5,size=.25,turns=1,color='#ffbc5b',wire=false} = spec;
  if (!['prism','orb','ring'].includes(shape) || !/^#[\da-f]{6}$/i.test(color) ||
      ![x,y,size,turns,progress].every(Number.isFinite) || size<=0 || typeof wire!=='boolean')
    throw new Error('Parámetros 3D no válidos');
  const {width,height} = ctx.canvas;
  const radius = size*Math.min(width,height)/2;
  const phase = progress*turns*cfTau;
  const tilt = .31 + .24*Math.sin(phase), yaw = .42+phase, roll = -.21+.15*Math.cos(phase);
  const [a,b,c,d,e,f]=[Math.sin(tilt),Math.cos(tilt),Math.sin(yaw),Math.cos(yaw),Math.sin(roll),Math.cos(roll)];
  const turn = ([u,v,w]) => {
    const k = a*v+b*w, i = d*u+c*k, j = b*v-a*w;
    return [f*i-e*j,e*i+f*j,d*k-c*u];
  };
  const base = [1,3,5].map(i=>parseInt(color.slice(i,i+2),16));
  const visible = [];
  for (const {mid,normal,points} of cfMesh(shape)) {
    const center=turn(mid), N=turn(normal), V=cfUnit(cfSubtract([0,0,5],center));
    const nv=cfDot(N,V);
    if (nv<=0) continue;
    // Direction of an environment reflection. Two strip lights and a cooler rim.
    const [rx,ry,rz]=N.map((val,i)=>2*nv*val-V[i]);
    const strip=Math.exp(-65*(rx+.5+ry*.22)**2)*Math.max(.15,.6+ry*.4+rz*.26);
    const glint=Math.exp(-280*(ry-.33+rx*.27)**2)*.68;
    const rim=(1-nv)**3*.8 + Math.exp(-39*(rx-.89)**2)*.37;
    const diffuse=.1+.5*Math.max(0,cfDot(N,[-.48,.69,.54]))+.18*Math.max(0,ry);
    const rgb=base.map((n,i)=>Math.min(255,Math.round(n*(diffuse+strip*.68)
      +[255,235,211][i]*(glint+strip*.6)+[141,194,255][i]*rim)));
    const xy=points.map(p=>{
      const [u,v,z]=turn(p), scale=radius*5/(5-z);
      return [width*x+u*scale,height*y-v*scale];
    });
    visible.push({xy,z:center[2],paint:'rgb('+rgb.join(',')+')'});
  }
  visible.sort((a,b)=>a.z-b.z);
  ctx.save();
  try {
    ctx.lineJoin='round';
    ctx.lineWidth=wire ? Math.max(1,radius*.009) : .85;
    for (const face of visible) {
      ctx.beginPath();
      face.xy.forEach(([px,py],i)=>i ? ctx.lineTo(px,py) : ctx.moveTo(px,py));
      ctx.closePath();
      ctx.strokeStyle=wire ? color : face.paint;
      if (!wire) { ctx.fillStyle=face.paint; ctx.fill(); }
      ctx.stroke();
    }
  } finally { ctx.restore(); }
}
