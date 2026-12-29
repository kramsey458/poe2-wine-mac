// Does a clear that nothing draws into stop the vertices of the passes behind it, and what ends that? Offscreen, with synthetic passes only.
// clang -O2 -fobjc-arc -framework Metal -framework Foundation lone-clear.m -o lone-clear
// lone-clear [ROUNDS] runs every kind of clear in turn, each second round backwards, and prints one line for each.
//
// A frame: compute, a pass with slow pixels, the clear, two passes that read the cleared target, and a pass with many vertices. The pixels of each
// pass wait for the pass in front, as in the driver. No vertices have to wait, so they run ahead until something else stops them.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static NSString *const source = @R"(
#include <metal_stdlib>
using namespace metal;
struct Thin { float4 at [[position]]; };
struct Wide { float4 at [[position]]; float4 a, b, c, d; };
vertex Thin whole(uint v [[vertex_id]]) { return {float4(float(v % 3 == 1) * 4 - 1, float(v % 3 == 2) * 4 - 1, 0, 1)}; }
static float number(uint n) { n = (n << 13) ^ n; n = n * (n * n * 15731 + 789221) + 1376312589; return float(n & 0xffffff) / 16777216.; }
// Many small triangles all over the image.
vertex Wide many(uint v [[vertex_id]], constant uint &seed [[buffer(0)]]) {
  float2 mid = float2(number(v / 48 * 31 + seed), number(v / 48 * 57 + seed)) * 1.8 - .9;
  float4 p = float4(number(v), number(v + 7), number(v + 19), number(v + 31));
  return {float4(mid + p.xy * .02, .5, 1), p, sin(p * 3), cos(p * 5), normalize(p + .01)};
}
static half4 spin(float4 p, uint loops) {
  float4 a = fract(p.xyxy * float4(.0991, .0899, .0777, .0659));
  for (uint i = 0; i < loops; ++i) a = fract(a.wxyz * float4(1.19, 1.17, 1.23, 1.13) + a.zwxy * .379 + .113);
  return half4(a);
}
fragment half4 slow(Thin in [[stage_in]], constant uint &loops [[buffer(0)]]) { return spin(in.at, loops); }
fragment half4 light(Wide in [[stage_in]]) { return half4(in.a + in.b + in.c + in.d) * .01h; }
fragment half4 mix_(Thin in [[stage_in]], texture2d<half> a [[texture(0)]], texture2d<half> cleared [[texture(1)]]) {
  uint2 p = uint2(in.at.xy); return a.read(p) * .5h + cleared.read(p / 2); }
fragment half4 same(constant half4 &color [[buffer(0)]]) { return color; }
kernel void work(device uint *out [[buffer(0)]], uint i [[thread_position_in_grid]]) { uint a = i; for (int k = 0; k < 300; ++k) a = a * 1664525 + 1013904223; out[i] = a; }
)";

enum Draw { Nothing, State, Masked, None, Color };
enum Memory { Own, Views, Heap, Targets };  // Only the first one is compressed.
static const struct Kind { const char *name; enum Draw draw; bool waits, skip; enum Memory memory; const char *what; } kinds[] = {
  {"lone", Nothing, true, false, Own, "the clear alone"},
  {"state", State, true, false, Own, "with a pipeline but no draw"},
  {"triangle", Masked, true, false, Own, "with a triangle that writes nothing, as in patch 92"},
  {"empty", None, true, false, Own, "with a draw of no instances"},
  {"color", Color, true, false, Own, "with a triangle in the same color"},
  {"unordered", Nothing, false, false, Own, "alone and without its wait, which is not allowed"},
  {"skipped", Nothing, true, true, Own, "no pass. The target still holds the color from before"},
  {"views", Nothing, true, false, Views, "alone, the target allows views in other formats"},
  {"heap", Nothing, true, false, Heap, "alone, the target is on a heap"},
};
enum { Kinds = sizeof kinds / sizeof *kinds, Passes = 5, Width = 2048, Height = 1152, Loops = 60, Vertices = 1440000 };
enum { Slow, Clear, First, Second, Heavy };

static void die(const char *what, NSError *e) {
  fprintf(stderr, "FAIL lone-clear %s %s\n", what, e ? e.localizedDescription.UTF8String : "");
  exit(1);
}
static int order(const void *a, const void *b) { return (*(const double *)a > *(const double *)b) - (*(const double *)a < *(const double *)b); }
static double middle(double *v, int n) { qsort(v, (size_t)n, sizeof *v, order); return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2; }

int main(int argc, char **argv) { @autoreleasepool {
  const int rounds = argc > 1 ? atoi(argv[1]) : 40;
  id<MTLDevice> device = MTLCreateSystemDefaultDevice();
  if (rounds < 2 || !device || ![device supportsCounterSampling:MTLCounterSamplingPointAtStageBoundary]) die("needs two rounds and time stamps of stages", nil);
  NSError *error = nil;
  id<MTLLibrary> library = [device newLibraryWithSource:source options:nil error:&error];
  if (!library) die("shaders", error);
  const MTLPixelFormat packed = MTLPixelFormatRG11B10Float, half4 = MTLPixelFormatRGBA16Float;
  id<MTLRenderPipelineState> (^pipeline)(NSString *, NSString *, MTLPixelFormat, bool, bool) = ^(NSString *v, NSString *f, MTLPixelFormat format, bool add, bool masked) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [library newFunctionWithName:v];
    d.fragmentFunction = f ? [library newFunctionWithName:f] : nil;
    d.colorAttachments[0].pixelFormat = format;
    d.colorAttachments[0].blendingEnabled = add;
    d.colorAttachments[0].destinationRGBBlendFactor = add ? MTLBlendFactorOne : MTLBlendFactorZero;
    if (masked) d.colorAttachments[0].writeMask = MTLColorWriteMaskNone;
    NSError *e = nil;
    id<MTLRenderPipelineState> p = [device newRenderPipelineStateWithDescriptor:d error:&e];
    if (!p) die("pipeline", e);
    return p;
  };
  id<MTLRenderPipelineState> slow = pipeline(@"whole", @"slow", packed, false, false), mixed = pipeline(@"whole", @"mix_", packed, false, false),
                             many = pipeline(@"many", @"light", packed, true, false), masked = pipeline(@"whole", nil, half4, false, true),
                             color = pipeline(@"whole", @"same", half4, false, false);
  id<MTLComputePipelineState> work = [device newComputePipelineStateWithFunction:[library newFunctionWithName:@"work"] error:&error];
  if (!work) die("compute", error);

  MTLHeapDescriptor *h = [MTLHeapDescriptor new];
  h.storageMode = MTLStorageModePrivate;
  h.hazardTrackingMode = MTLHazardTrackingModeUntracked;
  h.size = 32 << 20;
  id<MTLHeap> heap = [device newHeapWithDescriptor:h];
  id<MTLTexture> (^texture)(MTLPixelFormat, int, enum Memory) = ^(MTLPixelFormat format, int part, enum Memory memory) {
    MTLTextureDescriptor *t = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format width:Width / part height:Height / part mipmapped:NO];
    t.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | (memory == Own ? 0 : MTLTextureUsagePixelFormatView);
    t.storageMode = MTLStorageModePrivate;
    t.hazardTrackingMode = MTLHazardTrackingModeUntracked;
    return memory == Heap ? [heap newTextureWithDescriptor:t] : [device newTextureWithDescriptor:t];
  };
  NSArray<id<MTLTexture>> *images = @[texture(packed, 1, Views), texture(packed, 1, Views), texture(packed, 1, Views)];
  NSArray<id<MTLTexture>> *targets = @[texture(half4, 2, Own), texture(half4, 2, Views), texture(half4, 2, Heap)];
  id<MTLBuffer> scratch = [device newBufferWithLength:1 << 22 options:MTLResourceStorageModePrivate | MTLResourceHazardTrackingModeUntracked];
  const NSUInteger imageBytes = Width * Height * 4, targetBytes = Width / 2 * Height / 2 * 8, bytes = 3 * imageBytes + targetBytes;
  id<MTLFence> fence = [device newFence];
  id<MTLCommandQueue> queue = [device newCommandQueue];
  MTLCounterSampleBufferDescriptor *sd = [MTLCounterSampleBufferDescriptor new];
  for (id<MTLCounterSet> s in device.counterSets) if ([s.name isEqualToString:MTLCommonCounterSetTimestamp]) sd.counterSet = s;
  sd.storageMode = MTLStorageModeShared;
  sd.sampleCount = 4 * Passes;
  id<MTLCounterSampleBuffer> stamps = [device newCounterSampleBufferWithDescriptor:sd error:&error];
  if (!stamps) die("time stamps", error);

  // One frame. dirty: write another color into the target first, so that a clear that does nothing shows. out: copy all images there.
  id<MTLCommandBuffer> (^frame)(const struct Kind *, bool, bool, id<MTLBuffer>) = ^(const struct Kind *k, bool stamped, bool dirty, id<MTLBuffer> out) {
    id<MTLCommandBuffer> buffer = [queue commandBuffer];
    id<MTLTexture> target = targets[k->memory];
    const __fp16 tint[4] = {.75, .5, .25, 1}, other[4] = {3, 5, 7, 9};
    if (dirty && !k->skip) {
      MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor new];
      d.colorAttachments[0].texture = target;
      d.colorAttachments[0].loadAction = MTLLoadActionDontCare;
      id<MTLRenderCommandEncoder> e = [buffer renderCommandEncoderWithDescriptor:d];
      [e setRenderPipelineState:color];
      [e setFragmentBytes:other length:8 atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [e updateFence:fence afterStages:MTLRenderStageFragment];
      [e endEncoding];
    }
    id<MTLComputeCommandEncoder> c = [buffer computeCommandEncoder];
    [c waitForFence:fence];
    [c setComputePipelineState:work];
    [c setBuffer:scratch offset:0 atIndex:0];
    [c dispatchThreads:MTLSizeMake(1 << 20, 1, 1) threadsPerThreadgroup:MTLSizeMake(256, 1, 1)];
    [c updateFence:fence];
    [c endEncoding];
    for (int p = 0; p < Passes; ++p) {
      if (p == Clear && k->skip) continue;
      MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor new];
      d.colorAttachments[0].texture = p == Clear ? target : images[p == First ? 1 : p == Second ? 2 : 0];
      d.colorAttachments[0].loadAction = p == Clear ? MTLLoadActionClear : p == Heavy ? MTLLoadActionLoad : MTLLoadActionDontCare;
      d.colorAttachments[0].storeAction = MTLStoreActionStore;
      d.colorAttachments[0].clearColor = MTLClearColorMake(tint[0], tint[1], tint[2], tint[3]);
      if (stamped) {
        MTLRenderPassSampleBufferAttachmentDescriptor *a = d.sampleBufferAttachments[0];
        a.sampleBuffer = stamps;
        a.startOfVertexSampleIndex = 4 * (NSUInteger)p;
        a.endOfVertexSampleIndex = 4 * (NSUInteger)p + 1;
        a.startOfFragmentSampleIndex = 4 * (NSUInteger)p + 2;
        a.endOfFragmentSampleIndex = 4 * (NSUInteger)p + 3;
      }
      id<MTLRenderCommandEncoder> e = [buffer renderCommandEncoderWithDescriptor:d];
      if (p != Clear || k->waits) [e waitForFence:fence beforeStages:MTLRenderStageFragment];
      if (p == Slow) [e waitForFence:fence beforeStages:MTLRenderStageVertex];  // The compute work in front is a full stop.
      const uint32_t loops = Loops, seed = 11;
      if (p == Clear) {
        if (k->draw != Nothing) [e setRenderPipelineState:k->draw == Color ? color : masked];
        if (k->draw == Color) [e setFragmentBytes:tint length:8 atIndex:0];
        if (k->draw > State) [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3 instanceCount:k->draw != None];
      } else {
        [e setRenderPipelineState:p == Slow ? slow : p == Heavy ? many : mixed];
        [e setVertexBytes:&seed length:4 atIndex:0];
        [e setFragmentBytes:&loops length:4 atIndex:0];
        if (p == First || p == Second) [e setFragmentTexture:images[p == First ? 0 : 1] atIndex:0], [e setFragmentTexture:target atIndex:1];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:p == Heavy ? Vertices : 3];
      }
      [e updateFence:fence afterStages:MTLRenderStageFragment];
      [e endEncoding];
    }
    if (out) {
      id<MTLBlitCommandEncoder> b = [buffer blitCommandEncoder];
      [b waitForFence:fence];
      for (NSUInteger i = 0; i < 4; ++i) {
        id<MTLTexture> t = i < 3 ? images[i] : target;
        const NSUInteger row = t.width * (i < 3 ? 4 : 8);
        [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1)
                  toBuffer:out destinationOffset:i * imageBytes destinationBytesPerRow:row destinationBytesPerImage:row * t.height];
      }
      [b endEncoding];
    }
    [buffer commit];
    [buffer waitUntilCompleted];
    if (buffer.status != MTLCommandBufferStatusCompleted) die(k->name, buffer.error);
    return buffer;
  };

  printf("%s, macOS %s\n", device.name.UTF8String, NSProcessInfo.processInfo.operatingSystemVersionString.UTF8String);
  id<MTLBuffer> want = [device newBufferWithLength:bytes options:MTLResourceStorageModeShared], got = [device newBufferWithLength:bytes options:MTLResourceStorageModeShared];
  int wrong = 0;
  for (int k = 0; k < Kinds; ++k) {
    frame(&kinds[k], false, true, k ? got : want);
    const __fp16 *t = (const __fp16 *)((const char *)(k ? got : want).contents + 3 * imageBytes);
    const bool cleared = t[0] == (__fp16).75 && t[1] == (__fp16).5 && t[2] == (__fp16).25 && t[3] == 1 && !memcmp(t, t + 4, targetBytes - 8);
    if (!cleared || memcmp(want.contents, got.contents, k ? bytes : 0)) ++wrong, printf("WRONG %s: %s\n", kinds[k].name, cleared ? "another image" : "not cleared");
  }

  // [kind][round]: us from the end of the slow pixels to the vertices of the clear and of the heavy pass, own pixels of the clear in us, GPU ms
  double (*seen)[4][rounds] = calloc(Kinds, sizeof *seen);
  if (!seen) die("memory", nil);
  for (int r = -2; r < 2 * rounds; ++r) for (int i = 0; i < Kinds; ++i) @autoreleasepool {
    const int k = r & 2 ? Kinds - 1 - i : i, n = r >> 1;  // Two frames a round, one with time stamps and one without.
    id<MTLCommandBuffer> b = frame(&kinds[k], r & 1, false, nil);
    if (r < 0) continue;
    if (!(r & 1)) { seen[k][3][n] = (b.GPUEndTime - b.GPUStartTime) * 1e3; continue; }
    NSData *data = [stamps resolveCounterRange:NSMakeRange(0, 4 * Passes)];
    const uint64_t(*at)[4] = data.bytes;  // [vertex start, vertex end, pixel start, pixel end] in ns
    const double end = (double)at[Slow][3];
    seen[k][0][n] = kinds[k].skip ? NAN : ((double)at[Clear][0] - end) / 1e3;
    seen[k][1][n] = ((double)at[Heavy][0] - end) / 1e3;
    seen[k][2][n] = kinds[k].skip ? 0 : (double)(at[Clear][3] - at[Clear][2]) / 1e3;
  }
  printf("%d frames each. Vertex starts in us from the end of all pixels in front of the clear.\n%-10s %8s %8s %8s %8s\n", rounds, "", "clear", "heavy", "own us", "GPU ms");
  for (int k = 0; k < Kinds; ++k)
    printf("%-10s %8.0f %8.0f %8.1f %8.3f  %s\n", kinds[k].name, kinds[k].skip ? NAN : middle(seen[k][0], rounds), middle(seen[k][1], rounds),
           middle(seen[k][2], rounds), middle(seen[k][3], rounds), kinds[k].what);
  printf("%s: %d of %d kinds with another image\n", wrong ? "FAIL" : "PASS", wrong, Kinds);
  free(seen);
  return wrong != 0;
} }
