// SPDX-License-Identifier: LGPL-2.1-or-later
// Original procedural scene. Units are output pixels, independent of the
// sample grid. Both source and reference are rasterized from these strokes.
constexpr unsigned W=376, H=188;
struct Stroke { float x,y,u,v, width,r,g,b,alpha,pad[3]; };
static_assert(sizeof(Stroke)==48);
static const char *scene = R"MSL(
#include <metal_stdlib>
using namespace metal;
struct Stroke { float4 line; float4 ink; float4 a; };
struct P { float4 pos [[position]]; float2 uv; };
struct Q { float4 pos [[position]]; float2 axis; float2 radius; float4 rgba; };
vertex Q strokeVS(device const Stroke *strokes [[buffer(0)]],uint id [[vertex_id]],uint n [[instance_id]]) {
    const float2 corners[]={float2(-1,-1),float2(1,-1),float2(-1,1),float2(1,1)};
    Stroke s=strokes[n];
    float2 segment=s.line.zw-s.line.xy;
    float lengthPx=length(segment), radius=.5f*s.ink.x;
    float2 dir=segment/max(.0001f,lengthPx);
    float2 uv=corners[id]*(float2(.5f*lengthPx,0)+radius+.22f);
    float2 p=.5f*(s.line.xy+s.line.zw)+uv.x*dir+uv.y*float2(-dir.y,dir.x);
    return {float4(p*float2(2.f/376.f,-2.f/188.f)+float2(-1,1),0,1),uv,
            float2(.5f*lengthPx,radius),float4(s.ink.yzw,s.a.x)};
}
fragment float4 inkFS(Q i [[stage_in]]) {
    float sd=length(float2(max(abs(i.axis.x)-i.radius.x,0.f),i.axis.y))-i.radius.y;
    float a=i.rgba.w*(1.f-smoothstep(-.18f,.18f,sd));
    return float4(i.rgba.xyz*a,a);
}
vertex P fullVS(uint id [[vertex_id]]) {
    float2 q=float2((id<<1)&2u,id&2u);
    return {float4(q.x*2.f-1.f,1.f-q.y*2.f,0,1),q};
}
fragment float4 areaFS(P p [[stage_in]], texture2d<float,access::read> src [[texture(0)]],
                       constant uint& ss [[buffer(0)]]) {
    uint2 base=uint2(p.pos.xy)*ss;
    float4 result=0.f;
    for(uint y=0;y<ss;y++)for(uint x=0;x<ss;x++)result+=src.read(base+uint2(x,y));
    return result/float(ss*ss);
}
)MSL";

static std::vector<Stroke> draw(unsigned frame) {
 std::vector<Stroke> strokes;
 auto line=[&](float x,float y,float u,float v,float w,unsigned rgb,float a){
  strokes.push_back({x,y,u,v,w,float((rgb>>16)&255)/255.f,float((rgb>>8)&255)/255.f,float(rgb&255)/255.f,a,{}});
 };
 const float time=frame;
 const float phi=.461f;
 unsigned state=1931u;
 auto rand01=[&](){state=state*1664525u+1013904223u;return float(state>>8)/16777216.f;};
 // Orbital instruments. Intersecting translucent spokes and subpixel arcs.
 for(int j=0;j<6;j++){
  float cx=32.f+62.4f*j+3.7f*std::sin(.105f*time+phi);
  float cy=31.f+2.1f*std::cos(.132f*time+phi);
  float t=phi+float(j)*.26f+time*(.016f+.0022f*j);
  for(int q=0;q<56;q++){
   float a=t+q*.11219974f;
   float b=a+.111f;
   float r=23.8f+1.5f*std::cos(4*a-t*6.f);
   float rb=23.8f+1.5f*std::cos(4*b-t*6.f);
   line(cx+std::cos(a)*r,cy+std::sin(a)*r,cx+std::cos(b)*rb,cy+std::sin(b)*rb,
        .60f+.13f*j,0xffe4a6,.70f);
   if(q%2==0) {
    float f=q%8==0?2.8f:12.1f;
    line(cx+std::cos(a)*f,cy+std::sin(a)*f,cx+std::cos(a)*21.f,cy+std::sin(a)*21.f,
         q%8==0?1.31f:.58f,q%8==0?0xffffff:0x75ddff,.94f);
   }
   if(q%14==0)line(cx+std::cos(a)*25.f,cy+std::sin(a)*25.f,cx+std::cos(a)*26.f,cy+std::sin(a)*26.f,
                   2.5f,0xff6b41,.98f);
  }
 }
 // Independently moving short sparks, composited before sample averaging.
 for(int i=0;i<1160;i++){
  float angle=rand01()*6.283185f;
  float speed=(.015f+.097f*rand01())*time;
  float x=9.f+358.f*rand01()+5.1f*std::sin(angle+speed);
  float y=71.f+46.f*rand01()+4.1f*std::cos(angle+speed);
  float len=.34f+3.65f*rand01(),width=.43f+1.35f*rand01(),alpha=.24f+.73f*rand01();
  line(x,y,x+len*std::cos(angle+speed),y-len*std::sin(angle+speed),width,
       i%3==0?0x76e6ff:i%3==1?0xffc143:0xefedf9,alpha);
 }
 // The HUD moves continuously, with no glyph changes, flicker or animation steps.
 float dx=2.85f*std::sin(.149f*time+phi),dy=2.2f*std::cos(.12f*time+phi);
 for(int i=0;i<20;i++){
  float x=9.f+i*18.3f+dx,y=134.f+dy;
  unsigned mask=0x6du^unsigned((i*7)%127);
  for(unsigned j=0;j<7;j++)if((mask>>j)&1){
   float w=.69f+.16f*(i%5);
   if(j<3)line(x,y+11*j,x+10,y+11*j,w,0xfbfbee,.95f);
   else {
    float X=x+10*((j-3)%2), Y=y+11*((j-3)/2);
    line(X,Y+.4f,X,Y+10.6f,w,0xf6fff9,.92f);
   }
  }
  line(x,163.f+dy,x+12,163.f+dy,.63f,0x75e5ff,.82f);
  for(unsigned t=0;t<5;t++) line(x+t*3.6f,168.f+dy,x+t*3.6f,dy+(t?173.f:179.f),
                              t?.61f:1.05f,0xffc275,t?.62f:.97f);
 }
 return strokes;
}
