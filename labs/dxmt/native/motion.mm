// SPDX-License-Identifier: LGPL-2.1-or-later
// Native offscreen test only. Candidate MSL arrives via stdin.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>
#include "motion.inc"
#include "detail.inc"

using Tex = id<MTLTexture>;
using Pipe = id<MTLRenderPipelineState>;
using Cmd = id<MTLCommandBuffer>;
using Image = std::vector<uint8_t>;
constexpr auto format = MTLPixelFormatRGBA8Unorm;

static void require(bool ok, const char *reason, NSError *error=nil) {
  if (ok) return;
  if (error) fprintf(stderr, "%s\n",error.localizedDescription.UTF8String);
  printf("{\"ok\":false,\"error\":\"%s\"}\n", reason);
  std::exit(2);
}

static Image pixels(Tex texture) {
  Image data(texture.width*texture.height*4);
  [texture getBytes:data.data() bytesPerRow:4*texture.width
          fromRegion:MTLRegionMake2D(0,0,texture.width,texture.height) mipmapLevel:0];
  return data;
}

struct Device {
  id<MTLDevice> gpu = MTLCreateSystemDefaultDevice();
  id<MTLCommandQueue> queue;
  Pipe ink, average, candidate, linear, stable;
  double gpuTime = 0;

  Pipe pipeline(id<MTLLibrary> lib, NSString *vs, NSString *fs,
                MTLFunctionConstantValues *fc=nil, bool blend=false) {
    NSError *error=nil;
    auto p=[MTLRenderPipelineDescriptor new];
    p.vertexFunction=[lib newFunctionWithName:vs];
    p.fragmentFunction=fc ? [lib newFunctionWithName:fs constantValues:fc error:&error] :
                            [lib newFunctionWithName:fs];
    require(p.vertexFunction && p.fragmentFunction,"shader_entry",error);
    auto dst=p.colorAttachments[0];
    dst.pixelFormat=format;
    if (blend) {
      dst.blendingEnabled=YES;
      dst.sourceRGBBlendFactor=dst.sourceAlphaBlendFactor=MTLBlendFactorOne;
      dst.destinationRGBBlendFactor=dst.destinationAlphaBlendFactor=MTLBlendFactorOneMinusSourceAlpha;
    }
    auto state=[gpu newRenderPipelineStateWithDescriptor:p error:&error];
    require(state!=nil,"pipeline",error);
    return state;
  }

  Device(NSString *msl) {
    require(gpu && msl,"device_or_input");
    queue=[gpu newCommandQueue];
    require(queue!=nil,"queue");
    NSError *error=nil;
    auto service=[gpu newLibraryWithSource:[NSString stringWithUTF8String:scene] options:nil error:&error];
    require(service!=nil,"scene",error);
    ink=pipeline(service,@"strokeVS",@"inkFS",nil,true);
    average=pipeline(service,@"fullVS",@"areaFS");
    auto lib=[gpu newLibraryWithSource:msl options:nil error:&error];
    require(lib!=nil,"candidate_msl",error);
    for (unsigned arm : {0u,1u,2u}) {
      auto fc=[MTLFunctionConstantValues new];
      for (unsigned i=0;i<9;++i) {
        // Plain SDR. Select linear, cubic and stable from the same library.
        bool value=i==7 || (arm!=0 && i==6) || (arm==2 && i==8);
        [fc setConstantValue:&value type:MTLDataTypeBool atIndex:0x100+i];
      }
      Pipe s=pipeline(lib,@"vs_present_quad",@"fs_present_quad",fc);
      if (!arm) linear=s; else if (arm==1) candidate=s; else stable=s;
    }
  }

  Tex texture(unsigned w,unsigned h,bool cpu=true) {
    auto d=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format width:w height:h mipmapped:NO];
    d.storageMode=cpu ? MTLStorageModeShared : MTLStorageModePrivate;
    d.usage=MTLTextureUsageShaderRead|MTLTextureUsageRenderTarget;
    Tex t=[gpu newTextureWithDescriptor:d];
    require(t!=nil,"texture");
    return t;
  }

  id<MTLRenderCommandEncoder> start(Cmd cb,Tex target,Pipe p) {
    auto d=[MTLRenderPassDescriptor renderPassDescriptor];
    auto a=d.colorAttachments[0];
    a.texture=target;
    a.clearColor=MTLClearColorMake(.018,.036,.074,1);
    a.loadAction=MTLLoadActionClear;
    a.storeAction=MTLStoreActionStore;
    auto e=[cb renderCommandEncoderWithDescriptor:d];
    require(e!=nil,"encoder");
    [e setRenderPipelineState:p];
    return e;
  }

  void render(Cmd cb,id<MTLBuffer> lines,unsigned n,Tex high,Tex target,unsigned ss) {
    auto e=start(cb,high,ink);
    [e setVertexBuffer:lines offset:0 atIndex:0];
    [e drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4 instanceCount:n];
    [e endEncoding];
    e=start(cb,target,average);
    [e setFragmentTexture:high atIndex:0];
    [e setFragmentBytes:&ss length:sizeof(ss) atIndex:0];
    [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [e endEncoding];
  }

  void present(Cmd cb,Tex source,Tex target,Pipe p) {
    auto e=start(cb,target,p);
    const float metadata[]={1,10000,100};
    [e setFragmentTexture:source atIndex:0];
    [e setFragmentBytes:metadata length:sizeof(metadata) atIndex:0];
    [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [e endEncoding];
  }

  void finish(Cmd cb) {
    require(gpuTime<1.0,"gpu_budget");
    [cb commit];
    [cb waitUntilCompleted];
    require(cb.status==MTLCommandBufferStatusCompleted,"gpu_execution",cb.error);
    require(cb.GPUEndTime>cb.GPUStartTime && cb.GPUStartTime>0,"gpu_timing");
    gpuTime+=cb.GPUEndTime-cb.GPUStartTime;
  }
};

// No kernel coefficients are assumed. Every output channel must stay within
// its four source neighbors to one UNORM code, including borders and alpha.
static unsigned violations(const Image &src,const Image &img,unsigned w,
                           unsigned width=W,unsigned height=H) {
  unsigned bad=0;
  int h=w/2;
  for(unsigned y=0;y<height;++y) for(unsigned x=0;x<width;++x) {
    int i=int(floor((x+.5)*w/width-.5)),j=int(floor((y+.5)*h/height-.5));
    unsigned d=4*(y*width+x);
    for(unsigned c=0;c<4;c++) {
      int lo=255,hi=0;
      for(int v:{j,j+1}) for(int u:{i,i+1}) {
        int code=src[4*(std::clamp(v,0,h-1)*w+std::clamp(u,0,int(w)-1))+c];
        lo=std::min(lo,code);
        hi=std::max(hi,code);
      }
      bad+=img[d+c]<lo-1 || img[d+c]>hi+1 || (c==3 && img[d+c]!=255);
    }
  }
  return bad;
}

struct Error {
  uint64_t square=0,delta=0,n=0,nt=0;
  double rmse() const { return std::sqrt(double(square)/n); }
  double temporal() const { return std::sqrt(double(delta)/nt); }
  void add(const Image &out,const Image &ref,const Image &prev,const Image &prior,
           unsigned top=1,unsigned end=H-1,unsigned width=W,bool panels=false) {
    for(unsigned y=top;y<end;y++) for(unsigned x=1;x<width-1;x++) for(unsigned c=0;c<3;c++) {
      if(panels && detail::seam(x,y)) continue;
      unsigned i=4*(y*width+x)+c;
      int err=int(out[i])-ref[i];
      square+=err*err; ++n;
      if(!prior.empty()) {
        int change=err-(int(prev[i])-prior[i]);
        delta+=change*change; ++nt;
      }
    }
  }
};

struct Result {
  Error current,control,orbit,sparks,hud,stable;
  unsigned outside=0;
  bool repeated=false;
};

static Result measure(Device &d,unsigned w,unsigned ss) {
  unsigned h=w/2;
  Tex src=d.texture(w,h),reference=d.texture(W,H);
  Tex raw=d.texture(w*ss,h*ss,false),truth=d.texture(W*4,H*4,false);
  Tex out=d.texture(W,H),base=d.texture(W,H),extra=d.texture(W,H);
  Result r;
  Image prev,prior,linear,previousStable;
  for(int frame=-1;frame<8;++frame) @autoreleasepool {
    auto cards=draw(unsigned(std::max(frame,0)));
    auto lines=[d.gpu newBufferWithBytes:cards.data() length:cards.size()*sizeof(Stroke) options:MTLResourceStorageModeShared];
    require(lines!=nil,"geometry");
    Cmd cb=[d.queue commandBuffer];
    d.render(cb,lines,unsigned(cards.size()),raw,src,ss);
    d.render(cb,lines,unsigned(cards.size()),truth,reference,4);
    d.present(cb,src,out,d.candidate);
    d.present(cb,src,base,d.linear);
    d.present(cb,src,extra,d.stable);
    d.finish(cb);
    auto now=pixels(out),ref=pixels(reference),plain=pixels(base),filtered=pixels(extra);
    if(frame==0) {
      r.repeated=now==prev && ref==prior && plain==linear && filtered==previousStable;
      prior.clear();
    }
    if(frame>=0) {
      auto input=pixels(src);
      r.outside+=violations(input,now,w)+violations(input,filtered,w);
      r.stable.add(filtered,ref,previousStable,prior);
      r.current.add(now,ref,prev,prior);
      r.control.add(plain,ref,linear,prior);
      r.orbit.add(now,ref,prev,prior,1,62);
      r.sparks.add(now,ref,prev,prior,64,125);
      r.hud.add(now,ref,prev,prior,127,187);
    }
    prev=std::move(now);
    prior=std::move(ref);
    linear=std::move(plain);
    previousStable=std::move(filtered);
  }
  return r;
}

// Delta measures changes in reconstruction error, so reference motion is removed.
static bool faithful(const Error &cubic,const Error &stable,double tolerance) {
  return stable.rmse()<=1.03*cubic.rmse()+.05 &&
         stable.temporal()<=tolerance*cubic.temporal()+.01;
}

struct Detail {
  Error cubic,stable;
  int ink=255,stableInk=255;
  bool different=false;
};

static Detail measureDetail(Device &d,Image (*field)(int,bool,bool),bool point,
                            unsigned &bad,bool &repeat) {
  using namespace detail;
  Tex src=d.texture(sw,sh),out=d.texture(w,h),extra=d.texture(w,h);
  Detail r;
  Image prev,prevStable,prior;
  // A null field selects a static two-ink control, scored by color distance.
  for(int frame=-1;frame<(field?frames:1);++frame) @autoreleasepool {
    int t=std::max(0,frame);
    auto input=field ? field(t,false,point) : strokes();
    [src replaceRegion:MTLRegionMake2D(0,0,sw,sh) mipmapLevel:0
             withBytes:input.data() bytesPerRow:4*sw];
    Cmd cb=[d.queue commandBuffer];
    d.present(cb,src,out,d.candidate);
    d.present(cb,src,extra,d.stable);
    d.finish(cb);
    auto a=pixels(out),b=pixels(extra);
    if(frame==0) repeat=repeat && a==prev && b==prevStable;
    if(frame>=0) {
      bad+=violations(input,a,sw,w,h)+violations(input,b,sw,w,h);
      r.different|=a!=b;
      if(!field) {
        r.ink=inkP99(input,a);
        r.stableInk=inkP99(input,b);
      } else {
        auto ref=field(t,true,point);
        r.cubic.add(a,ref,prev,prior,1,h-1,w,field==diagonal);
        r.stable.add(b,ref,prevStable,prior,1,h-1,w,field==diagonal);
        prior=std::move(ref);
      }
    }
    prev=std::move(a);
    prevStable=std::move(b);
  }
  return r;
}

int main() {
  @autoreleasepool {
    auto source=[[NSString alloc] initWithData:[[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile]
                                      encoding:NSUTF8StringEncoding];
    Device d(source);
    const auto aa=measure(d,304,4), point=measure(d,304,1), wide=measure(d,324,4);
    unsigned bad=aa.outside+point.outside+wide.outside;
    bool deterministic=aa.repeated && point.repeated && wide.repeated;
    auto beats=[](const Result &r){
      return r.current.square<r.control.square && r.current.delta<r.control.delta;
    };
    bool quality=beats(aa) && beats(wide);
    auto test=[&](auto field,bool sampled){return measureDetail(d,field,sampled,bad,deterministic);};
    const auto bands=test(detail::diagonal,false), dots=test(detail::diagonal,true);
    const auto grass=test(detail::grass,false), blades=test(detail::grass,true);
    const auto ink=test(nullptr,false);
    bool motion=faithful(aa.current,aa.stable,1.03) && faithful(point.current,point.stable,1.03) &&
                faithful(wide.current,wide.stable,1.03);
    bool different=true;
    for(auto r:{&bands,&dots,&grass,&blades}) {
      motion &= faithful(r->cubic,r->stable,1.01);
      different &= r->different;
    }
    bool ok=!bad && deterministic && quality && motion && different && ink.ink<=4 && ink.stableInk<=4;
    printf("{\"ok\":%s,\"outside\":%u,\"repeat\":%s,\"beats_linear\":%s,\"gpu_ms\":%.3f",
           ok?"true":"false",bad,deterministic?"true":"false",quality?"true":"false",d.gpuTime*1e3);
    auto report=[](const char *k,const Result &r){
      printf(",\"%s\":{\"rmse\":%.3f,\"delta\":%.3f,\"linear_rmse\":%.3f,\"linear_delta\":%.3f,\"orbit_delta\":%.3f,\"sparks_delta\":%.3f,\"hud_delta\":%.3f,\"stable_rmse\":%.3f,\"stable_delta\":%.3f}",
             k,r.current.rmse(),r.current.temporal(),r.control.rmse(),r.control.temporal(),
             r.orbit.temporal(),r.sparks.temporal(),r.hud.temporal(),r.stable.rmse(),r.stable.temporal());
    };
    report("aa304",aa); report("aa324",wide); report("point304",point);
    printf(",\"motion_ok\":%s,\"different\":%s,\"ink_p99\":%d,\"cubic_ink_p99\":%d,\"detail\":{",
           motion?"true":"false",different?"true":"false",ink.stableInk,ink.ink);
    auto score=[](const char *key,const Detail &r){
      printf("\"%s\":{\"rmse\":%.3f,\"delta\":%.3f,\"stable_rmse\":%.3f,\"stable_delta\":%.3f}",
             key,r.cubic.rmse(),r.cubic.temporal(),r.stable.rmse(),r.stable.temporal());
    };
    score("diagonal",bands); printf(","); score("diagonal_point",dots); printf(",");
    score("grass",grass); printf(","); score("grass_point",blades);
    puts("}}");
    return ok ? 0 : 1;
  }
}
