// SPDX-License-Identifier: LGPL-2.1-or-later
// Moving detail and saturated strokes. The source and reference use separate pixel apertures.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <vector>
namespace detail {
constexpr int sw=228,sh=114,w=282,h=141,frames=10;
static_assert(sw*47==w*38 && sh*47==h*38);
using RGB=std::array<float,3>;
using Bytes=std::vector<uint8_t>;

inline float encode(float a){return a<=.0031308f?12.92f*a:1.055f*std::pow(a,1/2.4f)-.055f;}
struct Random {
  uint32_t u=890241;
  float operator()(){u^=u<<13;u^=u>>17;u^=u<<5;return (u>>8)*0x1p-24f;}
};

struct Stripes {
  double pitch,width,ax,ay,velocity,shift;
  int ink;
  // Second integral of the periodically repeated interval [0,width).
  double integrate(double p)const{
    double n=std::floor(p/pitch),r=p-n*pitch;
    double local=r<width?.5*r*r:width*(r-.5*width);
    return width*n*(.5*pitch*(n+1)+r-.5*width)+local;
  }
  double area(double cx,double cy,double size,double frame,bool point)const{
    double p=cx*ax+cy*ay+velocity*frame+shift;
    if(point)return double(p-std::floor(p/pitch)*pitch<width);
    double u=std::abs(ax)*size,v=std::abs(ay)*size;
    double s=.5*(u+v),d=.5*(u-v);
    return std::clamp((integrate(p+s)+integrate(p-s)-integrate(p+d)-integrate(p-d))/(u*v),0.,1.);
  }
};
inline Stripes bands(int panel){
  // Every panel has an independent period, phase, angle, subpixel speed and stroke width.
  Random rng{811351u+unsigned(panel)*413};
  double slope=.38+1.21*rng(),inv=1./std::sqrt(1+slope*slope);
  double pitch=1.45+.365*panel+.25*rng();
  return {pitch,.37+.69*rng(),inv,(panel%2?-1:1)*slope*inv,
      (.123+.455*rng())*(panel%3?-1:1),rng()*pitch,panel%3};
}
inline Bytes diagonal(int t,bool ref,bool point){
  int X=ref?w:sw,Y=ref?h:sh;double step=double(w)/X;
  Bytes pixels(X*Y*4,255);
  constexpr int colors[3][2][3]={{{12,11,16},{238,240,251}},{{247,3,34},{11,125,251}},{{18,36,37},{255,196,96}}};
  for(int n=0;n<9;n++){
    auto stripes=bands(n);
    const auto &ink=colors[stripes.ink];
    for(int j=Y*(n/3)/3;j<Y*(1+n/3)/3;j++)for(int i=X*(n%3)/3;i<X*(1+n%3)/3;i++){
      double a=stripes.area((i+.5)*step,(j+.5)*step,step,t,!ref&&point);
      for(int c=0;c<3;c++)pixels[4*(j*X+i)+c]=uint8_t(.5+(1-a)*ink[0][c]+a*ink[1][c]);
    }
  }
  return pixels;
}
// Exclude artificial panel seams from RMS only. All range checks cover every pixel.
inline bool seam(int x,int y){return x%94<3||x%94>=91||y%47<3||y%47>=44;}

inline Bytes grass(int t,bool reference,bool point){
  const int X=reference?w:sw,Y=reference?h:sh;
  const float scale=float(X)/w;
  Random random;
  Bytes out(X*Y*4,255);
  // Layer subpixel tapered blades on a linear-light supersampled lattice.
  int ss=reference?12:point?1:8;
  int nx=X*ss,ny=Y*ss;
  std::vector<RGB> turf(nx*ny,RGB{.011f,.018f,.009f});
  for(int i=0;i<8800;i++){
    float cx=(random()*(w+14)-7.f+.187f*t)*scale*ss;
    float cy=(random()*(h+14)-3.f+.084f*t)*scale*ss;
    float height=(2.55f+random()*7.7f)*scale*ss;
    float radius=(.083f+.255f*random())*scale*ss;
    float lean=(random()-.5f)*.94f+.12f*std::sin(.1f*cx/(scale*ss)+.213f*t);
    float hot=random();hot=.022f+hot*hot*.31f;
    RGB ink={hot*(.16f+.48f*random()),hot,hot*(.05f+.15f*random())};
    if(i%67==7)ink={hot*2.4f,.011f,.004f};
    if(i%59==3)ink={.009f,.046f,hot*2.5f};
    for(int j=std::max(0,int(cy-height));j<ny&&j+.5f<cy;j++){
      float z=(cy-j-.5f)/height;
      if(z>=1)continue;
      float u=cx+lean*height*z*(.54f+.46f*z),r=radius*(1.f-.81f*z);
      int start=std::max(0,int(std::ceil(u-r-.5f)));
      for(int x=start;x<nx&&x+.5f<u+r;x++)turf[j*nx+x]=ink;
    }
  }
  for(int y=0;y<Y;y++)for(int x=0;x<X;x++){
    RGB sum{};
    for(int j=0;j<ss;j++)for(int i=0;i<ss;i++){
      auto &s=turf[(y*ss+j)*nx+x*ss+i];
      for(int k=0;k<3;k++)sum[k]+=s[k];
    }
    for(int k=0;k<3;k++){
      float code=255*encode(sum[k]/(ss*ss));
      out[(y*X+x)*4+k]=uint8_t(std::clamp(code,0.f,255.f)+.5f);
    }
  }
  return out;
}

constexpr int origin[]={252,6,11},step[]={-243,117,239};
inline Bytes strokes(){
  // Original five-column counters, with several fractional pixel phases.
  constexpr uint8_t digit[3][7]={{14,17,17,14,17,17,14},{30,1,1,14,16,16,31},{2,6,10,18,31,2,2}};
  auto ink=[](int x,int y){
    unsigned a=unsigned(x),b=unsigned(y);
    return a%7<5 && b%9<7 && ((digit[(a/7+b/9)%3][b%9]>>(4-a%7))&1u);
  };
  Bytes src(4*sw*sh,255);
  for(int y=0;y<sh;y++)for(int x=0;x<sw;x++){
    int f=(y/9)%4;
    int coverage=(4-f)*ink(x,y)+f*ink(x+1,y);
    for(int c=0;c<3;c++)src[4*(y*sw+x)+c]=uint8_t((origin[c]*4+step[c]*coverage+2)/4);
  }
  return src;
}
// Rounded RGB distance from the line through the two inks, only at high-contrast edges.
inline int inkP99(const Bytes &src,const Bytes &out){
  if(src.size()!=4*sw*sh||out.size()!=4*w*h)return 255;
  int n=0,bins[256]{};
  for(int y=1;y<h-1;y++)for(int x=1;x<w-1;x++){
    int u=int((x+.5)*sw/w-.5),v=int((y+.5)*sh/h-.5);
    int i=4*(v*sw+u);
    auto span=std::minmax({src[i],src[i+4],src[i+4*sw],src[i+4*sw+4]});
    if(span.second-span.first<32)continue;
    double dot=0,square=0;
    for(int c=0;c<3;c++){
      int d=out[4*(y*w+x)+c]-origin[c];
      dot+=d*step[c];square+=d*d;
    }
    double off=std::sqrt(std::max(0.,square-dot*dot/double(243*243+117*117+239*239)));
    bins[std::min(255,int(off+.5))]++;n++;
  }
  if(n<1000)return 255;
  int k=0,total=bins[0];while(total*100<99*n)total+=bins[++k];
  return k;
}
} // namespace detail
