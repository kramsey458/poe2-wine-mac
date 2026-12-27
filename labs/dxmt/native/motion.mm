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
  Pipe ink, average, candidate, linear;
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
    for (bool active : {true,false}) {
      auto fc=[MTLFunctionConstantValues new];
      for (unsigned i=0;i<8;++i) {
        // Plain SDR, scaled, no MSAA, no gamma. Both arms share the actual candidate library.
        bool value=i==7 || (active && i==6);
        [fc setConstantValue:&value type:MTLDataTypeBool atIndex:0x100+i];
      }
      Pipe s=pipeline(lib,@"vs_present_quad",@"fs_present_quad",fc);
      if (active) candidate=s; else linear=s;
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
static unsigned violations(const Image &src,const Image &img,unsigned w) {
  unsigned bad=0;
  int h=w/2;
  for(unsigned y=0;y<H;++y) for(unsigned x=0;x<W;++x) {
    int i=int(floor((x+.5)*w/W-.5)),j=int(floor((y+.5)*h/H-.5));
    unsigned d=4*(y*W+x);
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
  void add(const Image &out,const Image &ref,const Image &prev,const Image &prior,unsigned top=1,unsigned end=H-1) {
    for(unsigned y=top;y<end;y++) for(unsigned x=1;x<W-1;x++) for(unsigned c=0;c<3;c++) {
      unsigned i=4*(y*W+x)+c;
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
  Error current,control,orbit,sparks,hud;
  unsigned outside=0;
  bool repeated=false;
};

static Result measure(Device &d,unsigned w,unsigned ss) {
  unsigned h=w/2;
  Tex src=d.texture(w,h),reference=d.texture(W,H);
  Tex raw=d.texture(w*ss,h*ss,false),truth=d.texture(W*4,H*4,false);
  Tex out=d.texture(W,H),base=d.texture(W,H);
  Result r;
  Image prev,prior,linear;
  for(int frame=-1;frame<8;++frame) @autoreleasepool {
    auto cards=draw(unsigned(std::max(frame,0)));
    auto lines=[d.gpu newBufferWithBytes:cards.data() length:cards.size()*sizeof(Stroke) options:MTLResourceStorageModeShared];
    require(lines!=nil,"geometry");
    Cmd cb=[d.queue commandBuffer];
    d.render(cb,lines,unsigned(cards.size()),raw,src,ss);
    d.render(cb,lines,unsigned(cards.size()),truth,reference,4);
    d.present(cb,src,out,d.candidate);
    d.present(cb,src,base,d.linear);
    d.finish(cb);
    auto now=pixels(out),ref=pixels(reference),plain=pixels(base);
    if(frame==0) {
      r.repeated=now==prev && ref==prior;
      prior.clear();
    }
    if(frame>=0) {
      r.outside+=violations(pixels(src),now,w);
      r.current.add(now,ref,prev,prior);
      r.control.add(plain,ref,linear,prior);
      r.orbit.add(now,ref,prev,prior,1,62);
      r.sparks.add(now,ref,prev,prior,64,125);
      r.hud.add(now,ref,prev,prior,127,187);
    }
    prev=std::move(now);
    prior=std::move(ref);
    linear=std::move(plain);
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
    bool ok=!bad && deterministic && quality;
    printf("{\"ok\":%s,\"outside\":%u,\"repeat\":%s,\"beats_linear\":%s,\"gpu_ms\":%.3f",
           ok?"true":"false",bad,deterministic?"true":"false",quality?"true":"false",d.gpuTime*1e3);
    auto report=[](const char *k,const Result &r){
      printf(",\"%s\":{\"rmse\":%.3f,\"delta\":%.3f,\"linear_rmse\":%.3f,\"linear_delta\":%.3f,\"orbit_delta\":%.3f,\"sparks_delta\":%.3f,\"hud_delta\":%.3f}",
             k,r.current.rmse(),r.current.temporal(),r.control.rmse(),r.control.temporal(),
             r.orbit.temporal(),r.sparks.temporal(),r.hud.temporal());
    };
    report("aa304",aa); report("aa324",wide); report("point304",point);
    puts("}");
    return ok ? 0 : 1;
  }
}
