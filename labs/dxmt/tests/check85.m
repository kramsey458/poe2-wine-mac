// SPDX-License-Identifier: LGPL-2.1-or-later
// Patch 85 on real layers, but without a window. Prints one line for each state of the layer.
#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <stdio.h>
#include <string.h>
#define WINEMETAL_API
#include "winemetal_thunks.h"
typedef int NTSTATUS;
#define STATUS_SUCCESS 0
#include "driver85.inc"

static id<MTLDevice> device;
static id<MTLCommandQueue> queue;
enum { W = 256, H = 64 };

static bool set(CAMetalLayer *layer, enum WMTColorSpace space) {
  struct unixcall_generic_obj_uint64_uint64_ret params = {.handle = (obj_handle_t)layer, .arg = space};
  _MetalLayer_setColorSpace(&params);
  return params.ret;
}

static CAMetalLayer *make(MTLPixelFormat format) {
  CAMetalLayer *layer = [CAMetalLayer layer];
  layer.device = device;
  layer.pixelFormat = format;
  layer.framebufferOnly = NO;
  layer.opaque = YES;
  layer.displaySyncEnabled = NO;
  layer.drawableSize = CGSizeMake(W, H);
  layer.frame = CGRectMake(0, 0, W, H);
  return layer;
}

static void say(const char *name, CAMetalLayer *layer) {
  struct WMTEDRValue edr;
  struct unixcall_generic_obj_ptr_noret params = {.handle = (obj_handle_t)layer};
  params.arg.ptr = &edr;
  _MetalLayer_getEDRValue(&params);
  NSString *space = (NSString *)CGColorSpaceCopyName(layer.colorspace);
  printf("%s hdr=%d driver=%.1f headroom=%.1f range=%s tone=%s format=%lu space=%s opaque=%d sync=%d\n", name,
         layer.wantsExtendedDynamicRangeContent, edr.maximum_edr_color_component_value, layer.contentsHeadroom,
         layer.preferredDynamicRange.UTF8String, layer.toneMapMode.UTF8String, (unsigned long)layer.pixelFormat,
         space.UTF8String, layer.opaque, layer.displaySyncEnabled);
}

// The layer's picture as Core Animation draws it, into a texture of ours. Nothing appears on screen.
static NSData *drawn(CAMetalLayer *layer, NSData *source) {
  CALayer *root = [CALayer layer];
  root.frame = layer.frame;
  [root addSublayer:layer];
  id<CAMetalDrawable> drawable = [layer nextDrawable];
  id<MTLBuffer> buffer = [device newBufferWithBytes:source.bytes length:source.length options:0];
  id<MTLCommandBuffer> cmd = [queue commandBuffer];
  id<MTLBlitCommandEncoder> blit = [cmd blitCommandEncoder];
  [blit copyFromBuffer:buffer sourceOffset:0 sourceBytesPerRow:4 * W sourceBytesPerImage:4 * W * H sourceSize:MTLSizeMake(W, H, 1)
             toTexture:drawable.texture destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
  [blit endEncoding];
  [cmd presentDrawable:drawable];
  [cmd commit];
  [cmd waitUntilCompleted];
  usleep(100000);
  MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:W height:H mipmapped:NO];
  desc.usage = MTLTextureUsageRenderTarget;
  desc.storageMode = MTLStorageModeShared;
  id<MTLTexture> out = [device newTextureWithDescriptor:desc];
  CARenderer *renderer = [CARenderer rendererWithMTLTexture:out options:@{
    kCARendererColorSpace : (id)CGColorSpaceCreateWithName(kCGColorSpaceSRGB), kCARendererMetalCommandQueue : queue}];
  renderer.layer = root;
  renderer.bounds = root.bounds;
  [CATransaction flush];
  for (int i = 0; i < 3; i++) {
    [renderer beginFrameAtTime:CACurrentMediaTime() timeStamp:NULL];
    [renderer addUpdateRect:renderer.bounds];
    [renderer render];
    [renderer endFrame];
    usleep(20000);
  }
  NSMutableData *data = [NSMutableData dataWithLength:source.length];
  [out getBytes:data.mutableBytes bytesPerRow:4 * W fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
  return data;
}

int main(void) {
  @autoreleasepool {
    device = MTLCreateSystemDefaultDevice();
    queue = [device newCommandQueue];
    CAMetalLayer *layer = make(MTLPixelFormatBGRA8Unorm);
    set(layer, WMTColorSpaceSRGB);
    say("srgb", layer);
    set(layer, WMTColorSpaceHDR_PQ);
    say("pq", layer);
    set(layer, WMTColorSpaceSRGB);
    say("back", layer);
    set(layer, WMTColorSpaceBT2020);
    say("bt2020", layer);
    set(layer, WMTColorSpaceSRGBLinear);
    say("linear", layer);
    set(layer, WMTColorSpaceHDR_scRGB);
    say("scrgb", layer);
    if (set(layer, WMTColorSpaceInvalid))
      return 1;
    say("invalid", layer);
    for (int i = 0; i < 3; i++) {
      static const MTLPixelFormat formats[] = {MTLPixelFormatRGB10A2Unorm, MTLPixelFormatRGBA16Float, MTLPixelFormatRGBA8Unorm};
      layer.pixelFormat = formats[i];
      set(layer, WMTColorSpaceSRGB);
      say((const char *[]){"ten", "half", "rgba"}[i], layer);
    }
    // Every value of every channel, compared with a layer that never saw the driver's function.
    NSMutableData *source = [NSMutableData dataWithLength:4 * W * H];
    uint8_t *p = source.mutableBytes;
    for (int y = 0; y < H; y++)
      for (int x = 0; x < W; x++, p += 4)
        p[0] = x, p[1] = y < H / 2 ? x : 255 - x, p[2] = y * 4 + x / 64, p[3] = 255;
    CAMetalLayer *plain = make(MTLPixelFormatBGRA8Unorm), *ours = make(MTLPixelFormatBGRA8Unorm);
    plain.colorspace = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    set(ours, WMTColorSpaceSRGB);
    NSData *a = drawn(plain, source), *b = drawn(ours, source);
    long drew = 0;
    for (NSUInteger i = 0; i < a.length; i += 4)
      drew += ((const uint8_t *)a.bytes)[i + 1];
    printf("pixels drew=%d equal=%d\n", drew > 0, [a isEqual:b]);
  }
  return 0;
}
