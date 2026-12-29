// SPDX-License-Identifier: LGPL-2.1-or-later
// Patch 85 on the screen. It fills the screen with one layer set up as the driver does and never takes a picture of it.
//   window85 play SECONDS IN OUT DRAWABLE_WIDTH HELPER   frames like a game's, a banner of ours from IN to OUT, HELPER=1: form B
//   window85 show                                        two still pictures for a person, see check85_window.py
// Lines: F frame times, H headroom of the screen and as the driver reads it, W watts of the backlight and of the Mac, E events.
#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <IOKit/IOKitLib.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#define WINEMETAL_API
#include "winemetal_thunks.h"
typedef int NTSTATUS;
#define STATUS_SUCCESS 0
#include "driver85.inc"

static id<MTLDevice> device;
static id<MTLCommandQueue> queue;
static NSWindow *window;
static CAMetalLayer *layers[2];
static double began;
static atomic_bool ending;

static double now(void) { return CACurrentMediaTime(); }
static void event(const char *name) {
  struct timeval t;
  gettimeofday(&t, NULL);
  printf("E %s %.4f %.3f\n", name, now(), t.tv_sec + t.tv_usec / 1e6);
  fflush(stdout);
}

// ---- Power, read only. The same sensors that monitoring tools show without sudo. ----
typedef struct {
  uint32_t key, version[2], limits[4], size, type;
  uint8_t attributes, unused[3], result, status, command;
  uint32_t index;
  uint8_t bytes[32];
} Sensor;
_Static_assert(sizeof(Sensor) == 80, "The sensor interface has another layout");
static io_connect_t sensors;
static float watts(uint32_t key) {
  Sensor in = {.key = key, .command = 9}, out;
  size_t n = sizeof out;
  float v = -1;
  if (!sensors || IOConnectCallStructMethod(sensors, 2, &in, sizeof in, &out, &n) || out.result || out.type != 'flt ')
    return v;
  in.size = out.size;
  in.command = 5;
  if (!IOConnectCallStructMethod(sensors, 2, &in, sizeof in, &out, &n) && !out.result)
    memcpy(&v, out.bytes, 4);
  return v;
}

// ---- Windows ----
@interface GameView : NSView
@end
@implementation GameView
- (CALayer *)makeBackingLayer { return [CAMetalLayer layer]; }
- (BOOL)wantsUpdateLayer { return YES; }
@end
@interface Screen : NSWindow
@end
@implementation Screen
- (BOOL)canBecomeKeyWindow { return YES; }
- (void)keyDown:(NSEvent *)e {
  if (e.keyCode == 53) { // Escape
    event("ESCAPE");
    exit(3);
  }
}
@end

static CAMetalLayer *picture(NSView *parent, NSRect frame, CGSize size) {
  GameView *view = [[GameView alloc] initWithFrame:frame];
  view.wantsLayer = YES;
  CAMetalLayer *layer = (CAMetalLayer *)view.layer;
  layer.device = device;
  layer.opaque = YES;
  layer.framebufferOnly = NO;
  layer.displaySyncEnabled = NO;
  layer.maximumDrawableCount = 2;
  layer.contentsScale = 2;
  layer.drawableSize = size;
  layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
  [parent addSubview:view];
  return layer;
}

static bool set(CAMetalLayer *layer, enum WMTColorSpace space) {
  struct unixcall_generic_obj_uint64_uint64_ret params = {.handle = (obj_handle_t)layer, .arg = space};
  _MetalLayer_setColorSpace(&params);
  return params.ret;
}

// A click-through window above the game that asks for the same headroom as the system's own banners.
static NSPanel *above(NSRect frame, bool banner) {
  NSPanel *p = [[NSPanel alloc] initWithContentRect:frame styleMask:NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
                                            backing:NSBackingStoreBuffered defer:NO];
  p.level = NSStatusWindowLevel;
  p.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary |
                         NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorIgnoresCycle;
  p.ignoresMouseEvents = YES;
  p.hasShadow = NO;
  p.opaque = NO;
  p.backgroundColor = NSColor.clearColor;
  p.hidesOnDeactivate = NO;
  p.animationBehavior = NSWindowAnimationBehaviorNone;
  NSView *content = p.contentView;
  content.wantsLayer = YES;
  if (banner) {
    NSGlassEffectView *glass = [[NSGlassEffectView alloc] initWithFrame:content.bounds];
    glass.cornerRadius = 20;
    NSTextField *text = [NSTextField labelWithString:@"Test banner of the brightness check"];
    glass.contentView = text;
    [content addSubview:glass];
  }
  CAMetalLayer *ask = [CAMetalLayer layer];
  ask.device = device;
  ask.pixelFormat = MTLPixelFormatRGBA16Float;
  CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceExtendedLinearDisplayP3);
  ask.colorspace = space;
  CGColorSpaceRelease(space);
  ask.drawableSize = CGSizeMake(16, 16);
  ask.frame = CGRectMake(0, 0, 8, 8);
  ask.contentsHeadroom = 1.2;
  ask.preferredDynamicRange = CADynamicRangeConstrainedHigh;
  [content.layer addSublayer:ask];
  id<CAMetalDrawable> d = [ask nextDrawable];
  MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
  pass.colorAttachments[0].texture = d.texture;
  pass.colorAttachments[0].loadAction = MTLLoadActionClear;
  pass.colorAttachments[0].storeAction = MTLStoreActionStore;
  pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
  id<MTLCommandBuffer> cmd = [queue commandBuffer];
  [[cmd renderCommandEncoderWithDescriptor:pass] endEncoding];
  [cmd presentDrawable:d];
  [cmd commit];
  return p;
}

// ---- Frames ----
typedef struct {
  double begin, end;
  _Atomic double shown;
} Frame;
enum { MOST = 40000 };
static Frame *frames;
static int count;

static NSString *const shader = @"using namespace metal;"
"vertex float4 v(uint i [[vertex_id]]) { return float4(float2((i << 1) & 2, i & 2) * 2 - 1, 0, 1); }"
"fragment float4 f(float4 p [[position]], constant float2 &t [[buffer(0)]]) {"
"  float a = 0; float2 q = p.xy * .01;"
"  for (int i = 0; i < int(t.y); i++) a += sin(q.x * (1 + i) + t.x) * cos(q.y * (1 + i % 7) - a * .1);"
"  return float4(.3 + .2 * sin(a), .3 + .2 * sin(a + 2), .35 + .2 * cos(a), 1); }";

static void play(void) {
  CAMetalLayer *layer = layers[0];
  NSError *error = nil;
  id<MTLLibrary> lib = [device newLibraryWithSource:shader options:nil error:&error];
  MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
  desc.vertexFunction = [lib newFunctionWithName:@"v"];
  desc.fragmentFunction = [lib newFunctionWithName:@"f"];
  desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
  id<MTLRenderPipelineState> pso = [device newRenderPipelineStateWithDescriptor:desc error:&error];
  if (!pso) {
    fprintf(stderr, "%s\n", error.localizedDescription.UTF8String);
    exit(1);
  }
  __block _Atomic double load = 8, last = 0;
  while (!ending && count < MOST) {
    @autoreleasepool {
      id<CAMetalDrawable> d = [layer nextDrawable];
      if (!d)
        continue;
      Frame *f = &frames[count++];
      f->begin = now();
      float t[2] = {(float)(f->begin - began), (float)load};
      MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
      pass.colorAttachments[0].texture = d.texture;
      pass.colorAttachments[0].loadAction = MTLLoadActionDontCare;
      pass.colorAttachments[0].storeAction = MTLStoreActionStore;
      id<MTLCommandBuffer> cmd = [queue commandBuffer];
      id<MTLRenderCommandEncoder> e = [cmd renderCommandEncoderWithDescriptor:pass];
      [e setRenderPipelineState:pso];
      [e setFragmentBytes:t length:sizeof t atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [e endEncoding];
      [d addPresentedHandler:^(id<MTLDrawable> x) { f->shown = x.presentedTime; }];
      [cmd addCompletedHandler:^(id<MTLCommandBuffer> x) {
        f->end = x.GPUEndTime;
        // About 9.5 ms from the end of one frame to the end of the next. Two frames can overlap
        // on the GPU, so the time of a single one says too much. Settled in the first seconds, then left alone.
        double step = x.GPUEndTime - last;
        last = x.GPUEndTime;
        if (f->begin - began < 4)
          load = MAX(1, MIN(2000, load * (1 + .1 * (MIN(4, .0095 / MAX(1e-4, step)) - 1)) + .01));
      }];
      [cmd presentDrawable:d];
      [cmd commit];
    }
  }
}

// ---- Two still pictures ----
static void still(CAMetalLayer *layer) {
  size_t w = layer.drawableSize.width, h = layer.drawableSize.height;
  id<MTLBuffer> buffer = [device newBufferWithLength:4 * w * h options:0];
  uint8_t *p = buffer.contents;
  for (size_t y = 0; y < h; y++)
    for (size_t x = 0; x < w; x++, p += 4) {
      double u = (double)x / w, v = (double)y / h;
      int r, g, b;
      if (v < .2)
        r = g = b = (int)(u * 16) * 17; // Steps from black to white
      else if (v < .4)
        r = g = b = (int)(u * 12) * 4; // Dark steps, as in a cave
      else if (v < .6) { // Colors at full strength
        int k = (int)(u * 6) + 1;
        r = k & 1 ? 255 : 0, g = k & 2 ? 255 : 0, b = k & 4 ? 255 : 0;
      } else if (v < .8) // A sunset
        r = 255 * (1 - .6 * u), g = 200 * (1 - u), b = 60 + 120 * u;
      else
        r = g = b = u < .5 ? 255 : 128; // White and middle gray
      p[0] = b, p[1] = g, p[2] = r, p[3] = 255;
    }
  id<CAMetalDrawable> d = [layer nextDrawable];
  id<MTLCommandBuffer> cmd = [queue commandBuffer];
  id<MTLBlitCommandEncoder> e = [cmd blitCommandEncoder];
  [e copyFromBuffer:buffer sourceOffset:0 sourceBytesPerRow:4 * w sourceBytesPerImage:4 * w * h sourceSize:MTLSizeMake(w, h, 1)
          toTexture:d.texture destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
  [e endEncoding];
  [cmd presentDrawable:d];
  [cmd commit];
  [cmd waitUntilCompleted];
  [buffer release];
}

static void after(double seconds, dispatch_block_t block) {
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(seconds * 1e9)), dispatch_get_main_queue(), block);
}

static void every(double seconds, dispatch_block_t block) {
  dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
  dispatch_source_set_timer(t, DISPATCH_TIME_NOW, (uint64_t)(seconds * 1e9), 1000000);
  dispatch_source_set_event_handler(t, block);
  dispatch_resume(t);
}

static void finish(void) {
  ending = true;
  event("END");
  after(.3, ^{
    for (int i = 0; i < count; i++)
      printf("F %.6f %.6f %.6f\n", frames[i].begin, frames[i].end, (double)frames[i].shown);
    puts("DONE");
    exit(0);
  });
}

int main(int argc, char **argv) {
  @autoreleasepool {
    const bool show = argc == 2 && !strcmp(argv[1], "show");
    if (!show && (argc != 7 || strcmp(argv[1], "play")))
      return 2;
    const char *stop = getenv("CHECK85_STOP");
    NSDictionary *session = (NSDictionary *)CGSessionCopyCurrentDictionary();
    if (!session || [session[@"CGSSessionScreenIsLocked"] boolValue] || CGDisplayIsAsleep(CGMainDisplayID())) {
      fprintf(stderr, "The Mac is locked or its display is off. Nothing was opened.\n");
      return 5;
    }
    if (stop && !access(stop, F_OK)) {
      fprintf(stderr, "Told to stop. Nothing was opened.\n");
      return 4;
    }
    device = MTLCreateSystemDefaultDevice();
    queue = [device newCommandQueue];
    frames = calloc(MOST, sizeof *frames);
    io_service_t smc = IOServiceGetMatchingService(0, IOServiceMatching("AppleSMC"));
    if (smc)
      IOServiceOpen(smc, mach_task_self(), 0, &sensors);

    [NSApplication sharedApplication];
    NSApp.activationPolicy = NSApplicationActivationPolicyRegular;
    NSScreen *screen = NSScreen.screens[0];
    window = [[Screen alloc] initWithContentRect:screen.frame styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskResizable | NSWindowStyleMaskFullSizeContentView
                                         backing:NSBackingStoreBuffered defer:NO];
    window.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
    window.titlebarAppearsTransparent = YES;
    window.backgroundColor = NSColor.blackColor;
    window.title = @"Brightness check";
    [window makeKeyAndOrderFront:nil];
    [NSApp activate];
    __block bool full = false;
    [NSNotificationCenter.defaultCenter addObserverForName:NSWindowDidEnterFullScreenNotification object:window queue:nil usingBlock:^(NSNotification *n) {
      if (full)
        return;
      full = true;
      began = now();
      event("FULL");
      NSRect all = window.contentView.bounds;
      [NSCursor setHiddenUntilMouseMoves:YES];
      if (show) {
        NSTextField *text = [NSTextField labelWithString:@"The pictures come in 18 seconds. Please do not touch anything."];
        text.textColor = NSColor.grayColor;
        text.font = [NSFont systemFontOfSize:28];
        text.alignment = NSTextAlignmentCenter;
        text.frame = NSMakeRect(0, 8, all.size.width, 44);
        [window.contentView addSubview:text];
        after(18, ^{ // The Dock has been gone for 15 s, and the brightness has settled.
          for (int i = 0; i < 2; i++) {
            NSRect r = NSMakeRect(i * all.size.width / 2, 60, all.size.width / 2, all.size.height - 120);
            layers[i] = picture(window.contentView, r, CGSizeMake(r.size.width * 2, r.size.height * 2));
            CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
            layers[i].colorspace = space;
            CGColorSpaceRelease(space);
            still(layers[i]);
          }
          text.stringValue = @"1   as now";
          event("ONE");
        });
        after(28, ^{
          set(layers[1], WMTColorSpaceSRGB);
          still(layers[1]);
          text.stringValue = @"2   with the option, in the right half";
          event("TWO");
        });
        after(38, ^{ finish(); });
        return;
      }
      double width = atof(argv[5]), w = width / 2, h = width == 3008 ? 846 : all.size.height;
      layers[0] = picture(window.contentView, NSMakeRect((all.size.width - w) / 2, (all.size.height - h) / 2, w, h), CGSizeMake(width, h * 2));
      if (!set(layers[0], WMTColorSpaceSRGB))
        exit(1);
      if (atoi(argv[6]))
        [above(NSMakeRect(0, 0, 8, 8), false) orderFrontRegardless];
      if (atof(argv[4]) > atof(argv[3])) {
        NSPanel *banner = above(NSMakeRect(screen.frame.size.width - 364, screen.frame.size.height - 130, 344, 76), true);
        after(atof(argv[3]), ^{ event("IN"); [banner orderFrontRegardless]; });
        after(atof(argv[4]), ^{ event("OUT"); [banner orderOut:nil]; });
      }
      after(atof(argv[2]), ^{ finish(); });
      [NSThread detachNewThreadWithBlock:^{ play(); }];
    }];
    every(.05, ^{
      if (stop && !access(stop, F_OK)) {
        event("STOPPED");
        exit(4);
      }
      if (!full)
        return;
      struct WMTEDRValue edr = {0};
      if (layers[show]) {
        struct unixcall_generic_obj_ptr_noret params = {.handle = (obj_handle_t)layers[show]};
        params.arg.ptr = &edr;
        _MetalLayer_getEDRValue(&params);
      }
      printf("H %.4f %.4f %.4f\n", now(), window.screen.maximumExtendedDynamicRangeColorComponentValue, edr.maximum_edr_color_component_value);
      static int n;
      if (n++ % 5 == 0)
        printf("W %.4f %.4f %.4f\n", now(), watts('PDBR'), watts('PSTR'));
    });
    after(8, ^{
      if (!full) {
        fprintf(stderr, "The window did not fill the screen.\n");
        exit(6);
      }
    });
    after(.5, ^{ [window toggleFullScreen:nil]; });
    [NSApp run];
  }
  return 0;
}
