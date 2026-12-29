// When does Metal stop starting vertex stages? Offscreen, with synthetic passes only.
// clang -O2 -fobjc-arc -framework Metal -framework Foundation pass-beat.m -o pass-beat
// pass-beat [name ...] runs all or the named settings and prints one line for each.
//
// Every pass has a quick vertex stage and slow pixels, and its pixels wait for the pass in front. So the vertices
// run ahead until something else stops them. The time stamps of the stages show where, and which pixels they waited for.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static NSString *const source = @R"(
#include <metal_stdlib>
using namespace metal;
struct Thin { float4 at [[position]]; };
struct Wide { float4 at [[position]]; float4 a, b, c, d, e, f, g, h; };
static float4 corner(uint v) { return float4(float(v % 3 == 1) * 4 - 1, float(v % 3 == 2) * 4 - 1, 0, 1); }
vertex Thin thin(uint v [[vertex_id]]) { return {corner(v)}; }
vertex Wide wide(uint v [[vertex_id]]) {
  // Only the first triangle covers anything.
  float4 p = v < 3 ? corner(v) : float4(2 + float(v % 7), 2, 0, 1), q = float4(v, v + 1, v + 2, v + 3) * .001;
  return {p, q, q + 1, q + 2, q + 3, q + 4, q + 5, q + 6, q + 7};
}
static half4 spin(float4 p, uint loops) {
  float4 a = fract(p.xyxy * float4(.0991, .0899, .0777, .0659));
  for (uint i = 0; i < loops; ++i) a = fract(a.wxyz * float4(1.19, 1.17, 1.23, 1.13) + a.zwxy * .379 + .113);
  return half4(a);
}
fragment half4 slow(float4 p [[position]], constant uint &loops [[buffer(0)]]) { return spin(p, loops); }
fragment half4 slowWide(Wide in [[stage_in]], constant uint &loops [[buffer(0)]]) {
  return spin(in.at + (in.a + in.b + in.c + in.d + in.e + in.f + in.g + in.h) * 1e-6, loops);
}
kernel void small(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) { out[i] = i * 7; }
)";

typedef struct {
  const char *name;
  int passes, per;           // render passes, and how many of them share a command buffer (0: all)
  int vertices, wide;        // of each pass, and whether they carry eight more vectors
  int size, loops;           // side of the square target, work of each pixel
  int compute, blit, empty;  // every how many render passes there is such an encoder, or a pass without a draw
  int queues, silent;        // queues that take turns, and passes at the start without time stamps
  int fences;                // 0: Metal tracks the targets itself
  int cap;                   // vertices also wait for the pixels of the pass this many places in front
} Setting;
static const Setting settings[] = {
  // name           passes per  vert wide size loops comp blit empty queues silent fences cap
  {"base",            960,   0,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"odd",            1000,   0,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0}, // moves the count for the rest, unless each queue has its own
  {"buffers-16",      960,  16,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"buffers-1",       960,   1,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"buffers-37",      960,  37,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"compute",         960,   0,    3, 0,  256, 90,   3,   0,   0,   1,     0,    1,     0},
  {"blit",            960,   0,    3, 0,  256, 90,   0,   3,   0,   1,     0,    1,     0},
  {"empty",           960,   0,    3, 0,  256, 90,   0,   0,   3,   1,     0,    1,     0},
  {"vertices",        960,   0, 3000, 0,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"wide",            960,   0, 3000, 1,  256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"wide-many",       960,   0, 12000, 1, 256, 90,   0,   0,   0,   1,     0,    1,     0},
  {"small",           960,   0,    3, 0,   64, 900,  0,   0,   0,   1,     0,    1,     0},
  {"large",           960,   0,    3, 0, 1536, 3,    0,   0,   0,   1,     0,    1,     0},
  {"two-queues",      960,   8,    3, 0,  256, 90,   0,   0,   0,   2,     0,    1,     0},
  {"silent",         1200,   0,    3, 0,  256, 90,   0,   0,   0,   1,   437,    1,     0},
  {"tracked",         960,   0,    3, 0,  256, 90,   0,   0,   0,   1,     0,    0,     0},
  {"cap-8",           960,   0,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,     8},
  {"cap-12",          960,   0,    3, 0,  256, 90,   0,   0,   0,   1,     0,    1,    12},
};
enum { Block = 1024, Back = 64 };

static void die(const char *what, NSError *e) {
  fprintf(stderr, "FAIL pass-beat %s %s\n", what, e ? e.localizedDescription.UTF8String : "");
  exit(1);
}

int main(int argc, char **argv) { @autoreleasepool {
  id<MTLDevice> device = MTLCreateSystemDefaultDevice();
  if (!device || ![device supportsCounterSampling:MTLCounterSamplingPointAtStageBoundary]) die("needs time stamps of stages", nil);
  id<MTLCounterSet> clock = nil;
  for (id<MTLCounterSet> s in device.counterSets) if ([s.name isEqualToString:MTLCommonCounterSetTimestamp]) clock = s;
  NSError *error = nil;
  id<MTLLibrary> library = [device newLibraryWithSource:source options:nil error:&error];
  if (!library) die("shaders", error);
  id<MTLRenderPipelineState> draws[2];
  for (int i = 0; i < 2; ++i) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [library newFunctionWithName:i ? @"wide" : @"thin"];
    d.fragmentFunction = [library newFunctionWithName:i ? @"slowWide" : @"slow"];
    d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    if (!(draws[i] = [device newRenderPipelineStateWithDescriptor:d error:&error])) die("pipeline", error);
  }
  id<MTLComputePipelineState> small = [device newComputePipelineStateWithFunction:[library newFunctionWithName:@"small"] error:&error];
  if (!small) die("compute", error);
  id<MTLBuffer> scratch = [device newBufferWithLength:65536 options:MTLResourceStorageModePrivate | MTLResourceHazardTrackingModeUntracked];
  printf("%s, macOS %s\n", device.name.UTF8String, NSProcessInfo.processInfo.operatingSystemVersionString.UTF8String);

  for (size_t n = 0; n < sizeof settings / sizeof *settings; ++n) @autoreleasepool {
    const Setting *s = &settings[n];
    bool wanted = argc == 1;
    for (int i = 1; i < argc; ++i) wanted |= !strcmp(argv[i], s->name);
    if (!wanted) continue;
    const int stamped = s->passes - s->silent, stores = (stamped + Block - 1) / Block;
    NSMutableArray<id<MTLCounterSampleBuffer>> *samples = [NSMutableArray new];
    for (int i = 0; i < stores; ++i) {
      MTLCounterSampleBufferDescriptor *d = [MTLCounterSampleBufferDescriptor new];
      d.counterSet = clock;
      d.storageMode = MTLStorageModeShared;
      d.sampleCount = 4 * Block;
      id<MTLCounterSampleBuffer> b = [device newCounterSampleBufferWithDescriptor:d error:&error];
      if (!b) die("time stamps", error);
      [samples addObject:b];
    }
    id<MTLCommandQueue> queues[2] = {[device newCommandQueueWithMaxCommandBufferCount:1024], [device newCommandQueueWithMaxCommandBufferCount:1024]};
    id<MTLFence> chain[2] = {[device newFence], [device newFence]}, places[32];
    for (int i = 0; i < 32; ++i) places[i] = [device newFence];
    id<MTLTexture> targets[2][2];
    MTLTextureDescriptor *t = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:s->size height:s->size mipmapped:NO];
    t.usage = MTLTextureUsageRenderTarget;
    t.storageMode = MTLStorageModePrivate;
    t.hazardTrackingMode = s->fences ? MTLHazardTrackingModeUntracked : MTLHazardTrackingModeTracked;
    for (int i = 0; i < 4; ++i) targets[i / 2][i % 2] = [device newTextureWithDescriptor:t];

    const int per = s->per ? s->per : s->passes;
    NSMutableArray<id<MTLCommandBuffer>> *all = [NSMutableArray new];
    id<MTLCommandBuffer> buffer = nil;
    int q = 0;
    for (int p = 0; p < s->passes; ++p) {
      if (p % per == 0) {
        q = p / per % s->queues;
        buffer = [queues[q] commandBufferWithUnretainedReferences];
        [all addObject:buffer];
      }
      if (s->compute && p % s->compute == 0) {
        id<MTLComputeCommandEncoder> e = [buffer computeCommandEncoder];
        [e setComputePipelineState:small];
        [e setBuffer:scratch offset:0 atIndex:0];
        [e dispatchThreads:MTLSizeMake(64, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
        [e endEncoding];
      }
      if (s->blit && p % s->blit == 0) {
        id<MTLBlitCommandEncoder> e = [buffer blitCommandEncoder];
        [e fillBuffer:scratch range:NSMakeRange(32768, 256) value:1];
        [e endEncoding];
      }
      MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor new];
      d.colorAttachments[0].texture = targets[q][s->fences ? p % 2 : 0];
      d.colorAttachments[0].loadAction = s->fences ? MTLLoadActionClear : MTLLoadActionLoad;
      d.colorAttachments[0].storeAction = MTLStoreActionStore;
      if (p >= s->silent) {
        const int i = p - s->silent;
        MTLRenderPassSampleBufferAttachmentDescriptor *a = d.sampleBufferAttachments[0];
        a.sampleBuffer = samples[i / Block];
        a.startOfVertexSampleIndex = 4 * (i % Block);
        a.endOfVertexSampleIndex = 4 * (i % Block) + 1;
        a.startOfFragmentSampleIndex = 4 * (i % Block) + 2;
        a.endOfFragmentSampleIndex = 4 * (i % Block) + 3;
      }
      id<MTLRenderCommandEncoder> e = [buffer renderCommandEncoderWithDescriptor:d];
      if (s->fences) [e waitForFence:chain[q] beforeStages:MTLRenderStageFragment];
      if (s->cap && p >= s->cap) [e waitForFence:places[(p - s->cap) % 32] beforeStages:MTLRenderStageVertex];
      if (!s->empty || p % s->empty) {
        const uint32_t loops = (uint32_t)s->loops;
        [e setRenderPipelineState:draws[s->wide]];
        [e setFragmentBytes:&loops length:4 atIndex:0];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:(NSUInteger)s->vertices];
      }
      if (s->fences) [e updateFence:chain[q] afterStages:MTLRenderStageFragment];
      if (s->cap) [e updateFence:places[p % 32] afterStages:MTLRenderStageFragment];
      [e endEncoding];
    }
    for (id<MTLCommandBuffer> b in all) [b commit];
    for (id<MTLCommandBuffer> b in all) {
      [b waitUntilCompleted];
      if (b.status != MTLCommandBufferStatusCompleted) die(s->name, b.error);
    }

    // [vertex start, vertex end, pixel start, pixel end] in ns
    uint64_t (*at)[4] = calloc((size_t)stamped, sizeof *at);
    for (int i = 0; i < stores; ++i) @autoreleasepool {
      const int count = stamped - i * Block < Block ? stamped - i * Block : Block;
      NSData *data = [samples[i] resolveCounterRange:NSMakeRange(0, 4 * (NSUInteger)count)];
      if (data.length < 32 * (NSUInteger)count) die("read time stamps", nil);
      memcpy(at + i * Block, data.bytes, 32 * (size_t)count);
    }
    if (getenv("PASS_BEAT_RAW")) for (int i = 0; i < stamped; ++i)
      printf("RAW %s %d %llu %llu %llu %llu\n", s->name, i + s->silent, at[i][0], at[i][1], at[i][2], at[i][3]);
    // A stop: no vertex work on this queue, then a start within 6 us after the end of some pixels. Which ones?
    int back[Back + 1] = {}, most = 0, stops = 0, held[64], runs = 0;
    long recent[2] = {-100, -100};  // of each queue: its latest pass that the stop held
    double pixels = 0;
    for (int i = 1; i < stamped; ++i) {
      const int queue = (i + s->silent) / per % s->queues;
      int ahead = 0, prior = -1, found = 0, place = 0;
      uint64_t best = 6000;
      pixels += (double)(at[i][3] - at[i][2]) / 1e3 / stamped;
      for (int j = i - 1; j >= 0; --j) {
        if ((j + s->silent) / per % s->queues != queue) continue;
        if (prior < 0) prior = j;
        ahead += at[j][3] > at[i][0] + 1000;
        if (++place <= Back && at[i][0] >= at[j][3] && at[i][0] - at[j][3] < best) best = at[i][0] - at[j][3], found = place;
      }
      if (ahead > most) most = ahead;
      if (prior < 0 || at[i][0] < at[prior][1] + 5000) continue;
      ++stops;
      ++back[found];
      if (found != 8) continue;
      // The place in its own queue, counted from 1. Several passes in a row can be held. Only the first one counts.
      const int n = i + s->silent, own = s->queues == 1 ? n : n / per / s->queues * per + n % per;
      if (own > recent[queue] + 12 && runs < 64) held[runs++] = own + 1;
      recent[queue] = own;
    }
    printf("%-11s pixels %3.0f us, vertices at most %2d passes ahead, %3d stops, most often for", s->name, pixels, most, stops);
    for (int k = 0; k < 3; ++k) {
      int top = 1;
      for (int i = 2; i <= Back; ++i) if (back[i] > back[top]) top = i;
      if (back[top]) printf(" %d back (%d),", top, back[top]);
      back[top] = 0;
    }
    printf(" 8 back first at");
    for (int i = 0; i < runs; ++i) printf(" %d", held[i]);
    printf("\n");
    fflush(stdout);
    free(at);
  }
  return 0;
} }
