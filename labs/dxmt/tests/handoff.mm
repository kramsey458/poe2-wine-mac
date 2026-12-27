// Shows when macOS holds a translated process's frames until their GPU work ends.
// Opens a small inactive panel for a few seconds. Procedural pixels, no input or capture.
// Build for x86_64 and run with and without CA_DISABLE_PRESENT_ON_FINISH=1. arm64 is the control.
#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <atomic>
#include <algorithm>
#include <cstdio>
#include <thread>
#include <vector>

static const char *source = R"(
#include <metal_stdlib>
using namespace metal;
vertex float4 vs(uint v [[vertex_id]]) { return float4(float2((v << 1) & 2, v & 2) * 2 - 1, 0, 1); }
fragment float4 ps(float4 p [[position]], constant uint &rounds [[buffer(0)]]) {
  float4 a = fract(p.xyxy * float4(.0991, .0899, .0777, .0659));
  for (uint i = 0; i < rounds; ++i) a = fract(a.wxyz * float4(1.19, 1.17, 1.23, 1.13) + a.zwxy * .379 + .113);
  return float4(a.xyz * .1, 1);
}
fragment float4 copy(float4 p [[position]], texture2d<float> scene [[texture(0)]]) {
  constexpr sampler s(filter::linear);
  return scene.sample(s, p.xy / float2(3008, 1692));
})";
struct Frame { std::atomic<double> shown{0}, end{0}; double sample = 0; };

int main() {
  @autoreleasepool {
    constexpr int count = 600, warmup = 60;
    constexpr double target = .010;
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    id<MTLCommandQueue> queue = [device newCommandQueue];
    id<MTLLibrary> library = [device newLibraryWithSource:@(source) options:nil error:nil];
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [library newFunctionWithName:@"vs"];
    pd.fragmentFunction = [library newFunctionWithName:@"ps"];
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    id<MTLRenderPipelineState> state = [device newRenderPipelineStateWithDescriptor:pd error:nil];
    pd.fragmentFunction = [library newFunctionWithName:@"copy"];
    id<MTLRenderPipelineState> copy = [device newRenderPipelineStateWithDescriptor:pd error:nil];
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:2432 height:1368 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> scene = [device newTextureWithDescriptor:td];
    if (!state || !copy || !scene) return 2;
    // Zero rounds copies the scene, so every shown frame depends on its own work.
    auto draw = [&](id<MTLCommandBuffer> cmd, id<MTLTexture> to, unsigned rounds) {
      MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
      rp.colorAttachments[0].texture = to;
      rp.colorAttachments[0].loadAction = MTLLoadActionDontCare;
      rp.colorAttachments[0].storeAction = MTLStoreActionStore;
      id<MTLRenderCommandEncoder> e = [cmd renderCommandEncoderWithDescriptor:rp];
      [e setRenderPipelineState:rounds ? state : copy];
      if (rounds) [e setFragmentBytes:&rounds length:sizeof rounds atIndex:0];
      else [e setFragmentTexture:scene atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [e endEncoding];
    };
    unsigned rounds = 256;
    for (int i = 0; i < 8; ++i) { // Settle clocks before scoring.
      id<MTLCommandBuffer> first, last;
      for (int k = 0; k < 20; ++k) {
        last = [queue commandBuffer];
        draw(last, scene, rounds);
        [last commit];
        if (k == 9) first = last;
      }
      [last waitUntilCompleted];
      const double each = (last.GPUEndTime - first.GPUEndTime) / 10;
      rounds = std::max(1u, unsigned(rounds * std::clamp(target / each, .67, 1.5)));
    }

    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    NSPanel *panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(24, 56, 416, 234)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskNonactivatingPanel backing:NSBackingStoreBuffered defer:NO];
    panel.title = @"handoff check";
    panel.ignoresMouseEvents = YES;
    panel.hidesOnDeactivate = NO;
    CAMetalLayer *layer = [CAMetalLayer layer];
    layer.device = device;
    layer.framebufferOnly = NO;
    layer.opaque = YES;
    layer.drawableSize = CGSizeMake(3008, 1692);
    layer.maximumDrawableCount = 2;
    layer.displaySyncEnabled = NO;
    panel.contentView.wantsLayer = YES;
    panel.contentView.layer = layer;
    [panel orderFrontRegardless];

    std::vector<Frame> frames(count);
    std::thread game([&] {
      id<MTLCommandBuffer> flight[2] = {};
      for (int n = 0; n < count; ++n) @autoreleasepool {
        [flight[n % 2] waitUntilCompleted]; // Two frames in flight.
        Frame *f = &frames[n];
        f->sample = CACurrentMediaTime();
        while (CACurrentMediaTime() < f->sample + .0035) {}
        // A repeating burst: ramp, spike and recovery.
        const int t = n % 100;
        const double scale = t < 40 ? 1 : t < 56 ? 1.4 : t < 72 ? .8 : t < 78 ? 1.65 : t < 90 ? .85 : 1;
        id<MTLCommandBuffer> work = [queue commandBuffer];
        draw(work, scene, unsigned(rounds * scale));
        [work commit];
        id<MTLCommandBuffer> cmd = [queue commandBuffer];
        id<CAMetalDrawable> drawable = [layer nextDrawable];
        if (!drawable) continue;
        draw(cmd, drawable.texture, 0);
        [drawable addPresentedHandler:^(id<MTLDrawable> d) { f->shown = d.presentedTime; }];
        [cmd addCompletedHandler:^(id<MTLCommandBuffer> c) { f->end = c.GPUEndTime; }];
        [cmd presentDrawable:drawable];
        [cmd commit];
        flight[n % 2] = cmd;
      }
      for (id<MTLCommandBuffer> cmd : flight) [cmd waitUntilCompleted];
      usleep(200000);
      dispatch_async(dispatch_get_main_queue(), ^{ [NSApp stop:nil];
        [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined location:NSZeroPoint modifierFlags:0
            timestamp:0 windowNumber:0 context:nil subtype:0 data1:0 data2:0] atStart:YES]; });
    });
    [NSApp run];
    game.join();
    [panel close];

    int late = 0, worst = 0, slow = 0, scored = 0;
    double age = 0;
    std::vector<double> wait;
    for (int n = warmup; n < count; ++n) {
      const double now = frames[n].shown, before = frames[n - 1].shown;
      if (!(now > 0) || !(before > 0)) continue; // A locked or sleeping display reports zero.
      late += now - before > .020;
      worst += now - before > .025;
      slow += frames[n].end - frames[n - 1].end > .020; // The GPU itself was late.
      age += now - frames[n].sample;
      wait.push_back((now - frames[n].end) * 1e3);
      ++scored;
    }
    if (scored < 500) return puts("INVALID display asleep, locked or covered"), 3;
    std::sort(wait.begin(), wait.end());
#if defined(__x86_64__)
    const char *arch = "x86_64";
#else
    const char *arch = "arm64";
#endif
    const char *off = getenv("CA_DISABLE_PRESENT_ON_FINISH");
    printf("HANDOFF %s early %d intervals %d over20 %d over25 %d gpu_over20 %d age_ms %.2f gpu_to_shown_ms p10 %.2f p50 %.2f p90 %.2f\n",
           arch, off && atoi(off), scored, late, worst, slow, age / scored * 1e3,
           wait[scored / 10], wait[scored / 2], wait[scored * 9 / 10]);
  }
}
