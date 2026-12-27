// SPDX-License-Identifier: LGPL-2.1-or-later
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <dispatch/dispatch.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include "winemetal.h"
#include "generated.inc"

typedef void (*Fill)(MTLRenderPassDescriptor *, const struct WMTRenderPassInfo *);
static struct WMTRenderPassInfo initialized(void){
  struct WMTRenderPassInfo info={0};
  for(unsigned i=0;i<8;i++) {
    info.colors[i].store_action=WMTStoreActionStore;
    info.colors[i].clear_color.a=1;
  }
  return info;
}
static id<MTLTexture> target(id<MTLDevice> device, MTLPixelFormat format) {
  MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format
                               width:16 height:16 mipmapped:NO];
  desc.storageMode = MTLStorageModePrivate;
  desc.usage = MTLTextureUsageRenderTarget;
  id<MTLTexture> t=[device newTextureWithDescriptor:desc];
  assert(t);
  return t;
}
static id<MTLTexture> targets[8], depth;
static void resources(void) {
  id<MTLDevice> device=MTLCreateSystemDefaultDevice();
  assert(device);
  for (unsigned i=0;i<8;i++) targets[i]=target(device, MTLPixelFormatRGBA8Unorm);
  depth=target(device, MTLPixelFormatDepth32Float_Stencil8);
  [device release];
}
static void attachments(unsigned mask,struct WMTRenderPassInfo *info) {
  info->depth.texture=info->stencil.texture=(obj_handle_t)depth;
  info->depth.clear_depth=.125;
  info->stencil.clear_stencil=83;
  info->depth.load_action=info->stencil.load_action=WMTLoadActionClear;
  info->depth.store_action=info->stencil.store_action=WMTStoreActionStore;
  for(unsigned i=0;i<8;i++) {
    info->colors[i]=wmt_empty_color;
    if(mask&(1u<<i)) {
      info->colors[i].texture=(obj_handle_t)targets[i];
      info->colors[i].clear_color.g=.25;
      info->colors[i].load_action=WMTLoadActionClear;
    }
  }
}
static void same(MTLRenderPassColorAttachmentDescriptor *x,MTLRenderPassColorAttachmentDescriptor *y){
  assert(x && y && x.texture==y.texture && x.resolveTexture==y.resolveTexture);
  assert(x.loadAction==y.loadAction && x.storeAction==y.storeAction && x.level==y.level && x.slice==y.slice && x.depthPlane==y.depthPlane);
  assert(x.resolveLevel==y.resolveLevel && x.resolveSlice==y.resolveSlice && x.resolveDepthPlane==y.resolveDepthPlane);
  MTLClearColor a=x.clearColor,b=y.clearColor;
  assert(!memcmp(&a,&b,sizeof a));
}
static void check(const struct WMTRenderPassInfo *info){
  MTLRenderPassDescriptor *a=[[MTLRenderPassDescriptor alloc]init];
  MTLRenderPassDescriptor *b=[[MTLRenderPassDescriptor alloc]init];
  original(a,info); candidate(b,info);
  for(unsigned i=0;i<8;i++)same(a.colorAttachments[i],b.colorAttachments[i]);
  MTLRenderPassDepthAttachmentDescriptor *x=a.depthAttachment,*y=b.depthAttachment;
  assert(x.texture==y.texture && x.clearDepth==y.clearDepth && x.loadAction==y.loadAction &&
         x.storeAction==y.storeAction && x.depthPlane==y.depthPlane && x.level==y.level && x.slice==y.slice);
  MTLRenderPassStencilAttachmentDescriptor *p=a.stencilAttachment,*q=b.stencilAttachment;
  assert(p.texture==q.texture && p.clearStencil==q.clearStencil && p.loadAction==q.loadAction &&
         p.storeAction==q.storeAction && p.depthPlane==q.depthPlane && p.level==q.level && p.slice==q.slice);
  [a release];[b release];
}
static void parity(bool mismatch) {
  MTLRenderPassDescriptor *d=[[MTLRenderPassDescriptor alloc]init];
  if(mismatch)d.colorAttachments[7].resolveLevel=3; // Exercise the process-wide fallback.
  assert(wmt_native_color_defaults(d)==!mismatch);
  [d release];
  assert(sizeof(struct WMTColorAttachmentInfo)==72);
  struct WMTRenderPassInfo info=initialized();
  for(unsigned slot=0;slot<8;slot++) {
    assert(!memcmp(&info.colors[slot],&wmt_empty_color,sizeof wmt_empty_color));
    for(unsigned byte=0;byte<sizeof wmt_empty_color;byte++) {
      struct WMTColorAttachmentInfo test=wmt_empty_color;
      ((unsigned char*)&test)[byte]^=1;
      assert(!skip(&test));
    }
    for(unsigned n=0;n<16;n++) {
      struct WMTColorAttachmentInfo *x=&info.colors[slot]; *x=wmt_empty_color;
      switch(n) {
        case 0: x->clear_color.r=-0.0; break;
        case 1: {const uint64_t bits=UINT64_C(0x7ff8000000000042);memcpy(&x->clear_color.b,&bits,sizeof bits);break;}
        case 2: x->level=1;break;
        case 3: x->slice=1;break;
        case 4: x->depth_plane=3;break;
        case 5: x->resolve_level=1;break;
        case 6: x->resolve_slice=2;break;
        case 7: x->resolve_depth_plane=3;break;
        case 8: x->load_action=WMTLoadActionLoad;break;
        case 9: x->load_action=WMTLoadActionClear;break;
        case 10: x->store_action=WMTStoreActionDontCare;break;
        case 11: x->store_action=WMTStoreActionMultisampleResolve;break;
        case 12: x->store_action=WMTStoreActionStoreAndMultisampleResolve;break;
        case 13: x->store_action=WMTStoreActionUnknown;break;
        case 14: x->clear_color.a=0;break;
        case 15: x->clear_color.g=.2;break;
      }
      assert(!skip(x)); check(&info);
    }
    info.colors[slot]=wmt_empty_color;
  }
  for(unsigned mask=0;mask<256;mask++) {
    attachments(mask,&info);
    check(&info);
  }
  printf("PASS fallback=%d byteControls=576 properties=128 masks=256\n",mismatch);
}
static uint64_t ns(void) {
  struct timespec t;
  assert(!clock_gettime(CLOCK_MONOTONIC,&t));
  return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
static double timed(Fill fill,const struct WMTRenderPassInfo *info) {
  const unsigned n=2400;
  @autoreleasepool {
    const uint64_t start=ns();
    for(unsigned k=0;k<n;k++){
      MTLRenderPassDescriptor *d=[[MTLRenderPassDescriptor alloc]init];
      fill(d,info);
      [d release];
    }
    return (double)(ns()-start)/n;
  }
}
int main(int argc,char **argv) {
  @autoreleasepool {
    bool fallback=argc==2 && !strcmp(argv[1],"mismatch");
    resources();
    parity(fallback);
    if (fallback) return 0;
    const unsigned active[]={0,1,2,3,4,8};
    const Fill ops[]={original,candidate};
    for(unsigned j=0;j<sizeof(active)/sizeof(active[0]);j++) {
      struct WMTRenderPassInfo info=initialized();
      attachments((1u << active[j])-1,&info);
      for(unsigned k=0;k<2;k++)(void)timed(ops[k],&info);
      for(unsigned r=0;r<12;r++) {
        double t[2];
        for(unsigned o=0;o<2;o++) {
          unsigned n=o^(r&1);
          t[n]=timed(ops[n],&info);
        }
        printf("DESC %u %.3f %.3f\n",active[j],t[0],t[1]);
      }
    }
    for (unsigned i=0;i<8;i++) [targets[i] release];
    [depth release];
  }
}
