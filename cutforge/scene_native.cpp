// Offline, linear RGB CPU ray tracer. Private stdin protocol from scene.py.
// Coordinates are right handed, +Y up. No scripts, network or user paths.
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <limits>
#include <string>
#include <thread>
#include <vector>
#include <zlib.h>

using std::vector;
constexpr float pi=3.141592654f, farClip=1e5f, eps=1e-4f;
inline float sat(float x){return std::clamp(x,0.f,1.f);}
inline float sq(float x){return x*x;}
inline float mix(float a,float b,float s){return a+(b-a)*s;}
struct V {
    float x=0,y=0,z=0;
    V operator+(V b) const {return {x+b.x,y+b.y,z+b.z};}
    V operator-(V b) const {return {x-b.x,y-b.y,z-b.z};}
    V operator*(V b) const {return {x*b.x,y*b.y,z*b.z};}
    V operator*(float b) const {return {x*b,y*b,z*b};}
    float dot(V b) const {return x*b.x+y*b.y+z*b.z;}
    V cross(V b) const {return {y*b.z-z*b.y,z*b.x-x*b.z,x*b.y-y*b.x};}
    V norm() const {return (*this)*(1.f/sqrtf(std::max(1e-20f,dot(*this))));}
    float len() const {return sqrtf(dot(*this));}
    float lum() const {return x*.2126f+y*.7152f+z*.0722f;}
};
std::istream& operator>>(std::istream& s,V& v){return s>>v.x>>v.y>>v.z;}
constexpr V white{1,1,1},up{0,1,0};
struct Mat {
    V x,y,z;
    V local(V v) const {return {x.dot(v),y.dot(v),z.dot(v)};}
    V world(V v) const {return x*v.x+y*v.y+z*v.z;}
};
inline uint32_t hash32(uint32_t n){
    n^=n>>16; n*=0x7feb352du; n^=n>>15; n*=0x846ca68bu; return n^(n>>16);
}
inline float value(uint32_t n){return float(hash32(n)>>8)*(1.f/16777216.f);}
inline float ease(float x){return x*x*(3-2*x);}
float noise(V p,uint32_t key){
    float a=floorf(p.x),b=floorf(p.y),c=floorf(p.z);
    uint32_t i=uint32_t(int(a))+uint32_t(int(b))*157u+uint32_t(int(c))*7919u;
    float u=ease(p.x-a),v=ease(p.y-b),w=ease(p.z-c);
    auto layer=[&](uint32_t j){return mix(mix(value(j),value(j+1),u),mix(value(j+157),value(j+158),u),v);};
    i+=key;
    return mix(layer(i),layer(i+7919),w);
}
float fbm(V p,uint32_t key){
    return .54f*noise(p,key)+.27f*noise(p*2.07f,key)+.135f*noise(p*4.14f,key)+.055f*noise(p*8.28f,key);
}
struct Body {
    std::string kind;
    V center,half,color;
    Mat mat;
    float emission,mirror,bump,scale,roughness;
    float hit(V eye,V ray,V& normal) const {
        V o=mat.local(eye-center), d=mat.local(ray);
        if(kind=="plane" || kind=="ring"){
            if(fabsf(d.z)<1e-7f)return farClip;
            float t=-o.z/d.z; if(t<eps)return farClip;
            V p=o+d*t;
            if(kind=="ring"){
                float rr=p.x*p.x+p.y*p.y;
                if(rr>half.x*half.x || rr<half.y*half.y)return farClip;
            } else if(fabsf(p.x)>half.x || fabsf(p.y)>half.y)return farClip;
            normal=mat.z*(d.z>0?-1.f:1.f);
            return t;
        }
        if(kind=="sphere"){
            float b=o.dot(d),v=b*b-o.dot(o)+half.x*half.x;
            if(v<=0)return farClip;
            float t=-b-sqrtf(v); if(t<eps)return farClip;
            normal=mat.world((o+d*t).norm()); return t;
        }
        V inv={1.f/(fabsf(d.x)<1e-12f?1e-12f:d.x),
               1.f/(fabsf(d.y)<1e-12f?1e-12f:d.y),
               1.f/(fabsf(d.z)<1e-12f?1e-12f:d.z)};
        V a=(half-o)*inv,b=(V{}-half-o)*inv;
        float x=std::min(a.x,b.x),y=std::min(a.y,b.y),z=std::min(a.z,b.z);
        float t=std::max({x,y,z});
        if(t<eps || t>std::min({std::max(a.x,b.x),std::max(a.y,b.y),std::max(a.z,b.z)}))return farClip;
        normal=t==x?mat.x*(d.x>0?-1.f:1.f):t==y?mat.y*(d.y>0?-1.f:1.f):mat.z*(d.z>0?-1.f:1.f);
        return t;
    }
};
struct Light {V position,color;float power;};
struct Scene {
    uint32_t key=0;
    int w,h,samples; float seconds=0,focal,exposure,bloom,fog,ambient,dust;
    V eye,target,sky,side,vertical,forward;
    vector<Body> bodies;
    vector<Light> lights;
    bool read(){
        int nb,nl;
        if(!(std::cin>>w>>h>>samples>>seconds>>eye>>target>>focal>>exposure>>bloom>>fog>>ambient>>dust>>sky>>nb>>nl))return false;
        if(w<1||w>8192||h<1||h>8192||nb<0||nb>256||nl<0||nl>32)return false;
        forward=(target-eye).norm();side=forward.cross(up).norm();vertical=side.cross(forward);
        bodies.resize(nb); lights.resize(nl);
        for(auto& b:bodies)std::cin>>b.kind>>b.center>>b.half>>b.mat.x>>b.mat.y>>b.mat.z>>b.color>>b.emission>>b.mirror>>b.bump>>b.scale>>b.roughness;
        for(auto& l:lights)std::cin>>l.position>>l.color>>l.power;
        return bool(std::cin);
    }
    V shade(V origin,V d,int depth) const {
        float t=farClip; V n;
        const Body* obj=nullptr;
        for(auto& b:bodies){
            V nn;float q=b.hit(origin,d,nn);
            if(q<t){t=q;n=nn;obj=&b;}
        }
        V p=origin+d*std::min(t,75.f);
        float density=fog*std::min(60.f,t);
        float trans=expf(-density);
        V out,atmos=sky;
        if(fog>0){
            float cloud=fbm((origin+d*std::min(t,22.f))*V{.22f,.45f,.22f}+V{.04f*seconds,0,0},key);
            float shape=.12f+1.95f*cloud*cloud;
            atmos=sky*(shape*(.65f+.35f*expf(-4*fabsf(d.y))));
            for(auto& l:lights){
                V delta=l.position-origin;
                float dist=std::max(0.f,std::min(t,delta.dot(d)));
                float scatter=std::min(1.f,dist*.15f)/(2.f+(delta-d*dist).dot(delta-d*dist));
                atmos=atmos+l.color*(l.power*.018f*scatter*shape);
            }
        }
        // Three animated world-space layers. Particles are clipped by the nearest hit.
        V motes;
        if(dust>0 && depth==0){
            for(int i=0;i<3;++i){
                float dist=std::abs(d.z)<eps ? farClip : ((i*2.35f-2.6f)-origin.z)/d.z;
                if(dist<=0 || dist>t)continue;
                V q=(origin+d*dist)*(.92f+.22f*i)+V{-.048f*seconds,-.16f*seconds,0};
                int a=int(floorf(q.x)), b=int(floorf(q.y));
                uint32_t seed=hash32(key+uint32_t(a)+uint32_t(b)*137u+uint32_t(i)*521u);
                float dx=q.x-a-.08f-.84f*value(seed),dy=q.y-b-.08f-.84f*value(seed+13);
                float radius=.008f+.007f*value(seed+7);
                float dot=sat(1.f-(dx*dx+dy*dy)/sq(radius));
                if(dot>0){
                    float intensity=sq(value(seed+1))*sq(dot)*(.5f+.5f*sinf(6.28f*value(seed+71)+1.4f*seconds));
                    motes=motes+V{1,.43f,.12f}*(intensity*dust);
                }
            }
        }
        if(!obj)return atmos+motes;
        const Body& b=*obj;
        V base=b.color;
        if(b.emission>0)out=base*b.emission;
        else {
            V geo=n;
            if(b.bump>0){
                V q=b.mat.local(p-b.center)*b.scale;
                if(b.kind=="plane"){
                    q=q*V{.48f,3.8f,1}+V{seconds*.2f,0,seconds*.9f};
                    float dx=fbm(q,key)-.5f,dy=fbm(q+V{13,23,56},key)-.5f;
                    n=(n+(b.mat.x*dx+b.mat.y*(2.f*dy))*b.bump).norm();
                }else{
                    float ridge=fbm(q*V{.42f,.055f,.31f},key);
                    float stone=.65f*fbm(q*V{1,.46f,1},key)+.35f*ridge;
                    float fine=noise(q*9.2f,key);
                    base=base*(.1f+1.6f*stone*stone+.25f*fine)*(.5f+1.4f*ridge*ridge);
                    V detail={noise(q*3.2f,key)-.5f,fine-.5f,noise(q*3.2f+V{5,1,8},key)-.5f};
                    n=(n+b.mat.world(detail)*(b.bump*(1.5f-stone))).norm();
                }
            }
            out=base*(ambient*(.6f+.4f*n.y));
            for(auto& l:lights){
                V ld=l.position-p; float range=ld.len(); if(range<eps)continue;
                V dir=ld*(1.f/range);float light=n.dot(dir);
                if(light<=0 || geo.dot(dir)<=0)continue;
                bool blocked=false;
                for(auto& occ:bodies)if(&occ!=obj&&occ.emission==0){
                    V tmp;if(occ.hit(p+geo*eps,dir,tmp)<range){blocked=true;break;}
                }
                if(blocked)continue;
                float shine=2.f/sq(b.roughness);
                float spec=.003f*shine*powf(sat(n.dot((dir-d).norm())),shine);
                out=out+(base+white*spec)*l.color*(light*l.power/(1.f+range*range));
            }
            if(depth==0 && b.mirror>0){
                V ref=d-n*(2*d.dot(n));
                if(ref.dot(geo)<=0)ref=d-geo*(2*d.dot(geo));
                float fres=mix(b.mirror,1.f,powf(1-sat(-d.dot(n)),5));
                out=out*(1-fres)+shade(p+geo*.002f,ref,depth+1)*fres;
            }
        }
        return out*trans+atmos*(1-trans)+motes;
    }
    V pixel(int x,int y) const {
        V color;
        for(int i=0;i<samples;i++){
            float dx=std::fmod(.5f+i*.754877666f,1.f),dy=std::fmod(.5f+i*.56984029f,1.f);
            if(samples==2){dx=.25f+.5f*i;dy=((x+y)&1)?dx:1-dx;}
            V ray=forward*focal+side*((x+dx-w*.5f)/w)+vertical*((h*.5f-y-dy)/w);
            color=color+shade(eye,ray.norm(),0);
        }
        return color*(exposure/samples);
    }
};

void glow(vector<V>& rgb,int w,int h,float amount){
    if(amount==0)return;
    vector<V> layer(rgb);
    for(auto& c:layer)c=c*sat((c.lum()-.55f)*2);
    int a=w,b=h;
    for(int level=0;level<7 && a>=4 && b>=4;level++){
        int nx=a/2,ny=b/2;
        vector<V> down(nx*ny);
        for(int j=0;j<ny;j++) for(int i=0;i<nx;i++){
            int k=2*(j*a+i);
            down[j*nx+i]=(layer[k]+layer[k+1]+layer[k+a]+layer[k+a+1])*.25f;
        }
        layer.swap(down); a=nx;b=ny;
        if(level==0)continue;
        for(int j=0;j<h;j++){
            float v=std::max(0.f,(j+.5f)*b/h-.5f);int y=int(v),yp=std::min(y+1,b-1);v-=y;
            for(int i=0;i<w;i++){
                float u=std::max(0.f,(i+.5f)*a/w-.5f);int x=int(u),xp=std::min(x+1,a-1);u-=x;
                V c=(layer[y*a+x]*(1-u)+layer[y*a+xp]*u)*(1-v)+(layer[yp*a+x]*(1-u)+layer[yp*a+xp]*u)*v;
                rgb[j*w+i]=rgb[j*w+i]+c*(amount*.15f);
            }
        }
    }
}
using Byte=unsigned char;
void bigend(Byte* p,unsigned n){for(int j=3;j>=0;--j){p[j]=n&255;n>>=8;}}
bool chunk(FILE* f,const char* tag,const Byte* data,unsigned n){
    Byte tmp[4];bigend(tmp,n);
    if(fwrite(tmp,1,4,f)!=4||fwrite(tag,1,4,f)!=4)return false;
    uLong crc=crc32(0,(const Byte*)tag,4);
    if(n){if(fwrite(data,1,n,f)!=n)return false;crc=crc32(crc,data,n);}
    bigend(tmp,crc);return fwrite(tmp,1,4,f)==4;
}
Byte film(float x,float dither){
    float l=sat(x*(2.51f*x+.03f)/(x*(2.43f*x+.59f)+.14f));
    float s=l<.0031308f?12.92f*l:1.055f*powf(l,1/2.4f)-.055f;
    return Byte(std::clamp(255*s+dither,0.f,255.f));
}
bool writePNG(int frame,const vector<V>& rgb,int w,int h,uint32_t key){
    vector<Byte> data((w*3+1)*h,0);
    for(int i=0;i<w*h;i++){
        int p=i*3+i/w+1;float d=value(key+i);
        data[p]=film(rgb[i].x,d);data[p+1]=film(rgb[i].y,d);data[p+2]=film(rgb[i].z,d);
    }
    uLongf size=compressBound(data.size());vector<Byte> compressed(size);
    if(compress2(compressed.data(),&size,data.data(),data.size(),1)!=Z_OK)return false;
    char name[32];snprintf(name,sizeof name,"%06d.png",frame);
    FILE* f=fopen(name,"wb");if(!f)return false;
    Byte hdr[13]={0,0,0,0,0,0,0,0,8,2,0,0,0};bigend(hdr,w);bigend(hdr+4,h);
    bool ok=fwrite("\x89PNG\r\n\x1a\n",1,8,f)==8&&chunk(f,"IHDR",hdr,13)&&chunk(f,"IDAT",compressed.data(),size)&&chunk(f,"IEND",nullptr,0);
    return fclose(f)==0&&ok;
}
void little32(Byte* p,uint32_t n){
    for(int j=0;j<4;j++){p[j]=Byte(n);n>>=8;}
}
void putFloat(Byte* p,float x){
    static_assert(sizeof(float)==4 && std::numeric_limits<float>::is_iec559);
    uint32_t bits;
    std::memcpy(&bits,&x,4);
    little32(p,bits);
}
// The shared header from scene.py includes the scanline offset table.
// Preserve linear radiance after exposure and glow, before film() or dithering.
bool writeEXR(int frame,const vector<V>& rgb,int w,int h,const vector<char>& header){
    char name[32];snprintf(name,sizeof name,"%06d.exr",frame);
    FILE* f=fopen(name,"wb");if(!f)return false;
    bool ok=fwrite(header.data(),1,header.size(),f)==header.size();
    vector<Byte> line(8+12*w);
    little32(line.data()+4,12*w);
    for(int y=0;ok && y<h;y++){
        little32(line.data(),y);
        for(int x=0;x<w;x++){
            const V& c=rgb[y*w+x];
            if(!std::isfinite(c.x)||!std::isfinite(c.y)||!std::isfinite(c.z)){ok=false;break;}
            Byte* p=line.data()+8+4*x;
            putFloat(p,c.z);putFloat(p+4*w,c.y);putFloat(p+8*w,c.x);
        }
        ok=ok && fwrite(line.data(),1,line.size(),f)==line.size();
    }
    return fclose(f)==0 && ok;
}
int main(){
    int count,threads,headerBytes;
    uint32_t userSeed;
    if(!(std::cin>>count>>threads>>headerBytes>>userSeed)||threads<1||threads>64||
       headerBytes<0||headerBytes>131072||std::cin.get()!='\n')return 1;
    vector<char> header(headerBytes);
    if(headerBytes && !std::cin.read(header.data(),headerBytes))return 1;
    for(int frame=0;frame<count;++frame){
        Scene s; s.key=hash32(userSeed); if(!s.read())return 2;
        vector<V> rgb(s.w*s.h);
        std::atomic<int> row{0};
        vector<std::thread> pool;
        for(int t=0;t<threads;t++)pool.emplace_back([&](){
            for(int y;(y=row.fetch_add(1))<s.h;)
                for(int x=0;x<s.w;x++)rgb[y*s.w+x]=s.pixel(x,y);
        });
        for(auto& worker:pool)worker.join();
        glow(rgb,s.w,s.h,s.bloom);
        bool ok=header.empty() ? writePNG(frame,rgb,s.w,s.h,s.key) : writeEXR(frame,rgb,s.w,s.h,header);
        if(!ok)return 3;
    }
}
