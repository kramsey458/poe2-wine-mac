// Runs the applied renderer's split_copy. First its geometry, then real copies into compressed Metal textures.
// check71.py extracts split.inc from the patched source.
#import <Metal/Metal.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

struct WMTOrigin { uint64_t x, y, z; };
struct WMTSize { uint64_t width, height, depth; };
enum WMTBlitOption { WMTBlitOptionNone = 0, WMTBlitOptionDepthFromDepthStencil = 1, WMTBlitOptionStencilFromDepthStencil = 2 };
#include "split.inc"

static uint64_t state = 88172645463325252ull;
static unsigned rnd(unsigned n) {
  state ^= state << 13; state ^= state >> 7; state ^= state << 17;
  return n ? unsigned((state >> 11) % n) : 0;
}
static void require(bool good, const char *what) {
  if (!good) { std::printf("FAIL %s\n", what); std::exit(1); }
}

static id<MTLDevice> gpu;
static id<MTLTexture> texture(MTLPixelFormat format, unsigned w, unsigned h, unsigned levels, MTLTextureUsage usage) {
  MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format width:w height:h mipmapped:NO];
  d.mipmapLevelCount = levels; d.storageMode = MTLStorageModePrivate; d.usage = usage;
  return [gpu newTextureWithDescriptor:d];
}

// Every pixel of the copy belongs to exactly one part, and a part covers all of its blocks in the same way.
static void geometry() {
  const MTLTextureUsage plain = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead, view = plain | MTLTextureUsagePixelFormatView;
  const unsigned sizes[][2] = {{640, 360}, {380, 250}, {633, 357}, {64, 48}, {17, 5}, {16, 16}, {1, 1}};
  unsigned long long copies = 0, cut = 0, most = 0;
  for (auto &s : sizes) for (unsigned levels : {1u, 3u}) {
    if ((std::max(s[0], s[1]) >> (levels - 1)) == 0) continue;
    id<MTLTexture> t = texture(MTLPixelFormatRG11B10Float, s[0], s[1], levels, plain), v = texture(MTLPixelFormatRG11B10Float, s[0], s[1], levels, view),
                   z = texture(MTLPixelFormatDepth32Float, s[0], s[1], levels, view), b = texture(MTLPixelFormatBC1_RGBA, 64, 64, 1, MTLTextureUsageShaderRead);
    for (unsigned n = 0; n < 6000; ++n) {
      const unsigned level = rnd(levels), W = std::max(s[0] >> level, 1u), H = std::max(s[1] >> level, 1u);
      unsigned x = rnd(W), y = rnd(H), w = 1 + rnd(W - x), h = 1 + rnd(H - y);
      if (rnd(4) == 0) w = W - x;
      if (rnd(4) == 0) h = H - y;
      if (rnd(4) == 0) { w += x % 16; x -= x % 16; }
      if (rnd(4) == 0) { h += y % 16; y -= y % 16; }
      copy_part parts[9]; unsigned bytes = 0;
      const WMTOrigin at{x, y, 0}; const WMTSize size{w, h, 1};
      const unsigned count = split_copy(t, level, at, size, WMTBlitOptionNone, &bytes, parts);
      const bool whole = !x && !y && w == W && h == H, aligned = !((x | y | (x + w) | (y + h)) % 16);
      require(!count == (whole || aligned), "which copies stay in one piece");
      require(split_copy(v, level, at, size, WMTBlitOptionNone, &bytes, parts) == 0, "a viewable color target stays in one piece");
      require(split_copy(z, level, at, size, WMTBlitOptionNone, &bytes, parts) == count && (!count || bytes == 4), "depth is cut like color");
      ++copies;
      if (!count) continue;
      ++cut; most = std::max<unsigned long long>(most, count);
      split_copy(t, level, at, size, WMTBlitOptionNone, &bytes, parts);
      require(bytes == 4, "bytes of a pixel");
      std::vector<unsigned char> seen(size_t(w) * h);
      for (unsigned i = 0; i < count; ++i) {
        const copy_part &p = parts[i];
        require(p.width && p.height && p.x >= x && p.y >= y && p.x + p.width <= x + w && p.y + p.height <= y + h, "a part leaves the copy");
        for (unsigned v2 = 0; v2 < p.height; ++v2) for (unsigned u = 0; u < p.width; ++u) ++seen[size_t(p.y - y + v2) * w + p.x - x + u];
        // Which columns and rows of its block a part covers has to be the same for all of its blocks.
        const auto same = [](unsigned from, unsigned n, unsigned end) {
          const bool one = from / 16 == (from + n - 1) / 16;
          return one || (from % 16 == 0 && (from + n) % 16 == 0 && from + n <= end);
        };
        require(same(p.x, p.width, W) && same(p.y, p.height, H), "a part covers its blocks in different ways");
      }
      require(std::all_of(seen.begin(), seen.end(), [](unsigned char c) { return c == 1; }), "a pixel is missing or written twice");
    }
    copy_part parts[9]; unsigned bytes = 0;
    require(split_copy(b, 0, {4, 4, 0}, {8, 8, 1}, WMTBlitOptionNone, &bytes, parts) == 0, "a block format stays in one piece");
  }
  std::printf("PASS %llu copies: %llu are cut, into at most %llu parts, with every pixel once\n", copies, cut, most);
}

static NSString *const Source = @R"(
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; };
vertex V full(uint i [[vertex_id]]) { return {float4(i == 1 ? 3 : -1, i == 2 ? 3 : -1, 0, 1)}; }
fragment float4 paint(V v [[stage_in]], constant uint &s [[buffer(0)]]) { return float4(v.p.x * .001 + (s & 255) * .001, v.p.y * .002, (s >> 8 & 255) * .003, 1); }
fragment uint4 look(V v [[stage_in]], texture2d<float> t [[texture(0)]]) { return as_type<uint4>(t.read(uint2(v.p.xy))); }
kernel void check(texture2d<uint> soon [[texture(0)]], texture2d<float> now [[texture(1)]], device atomic_uint *bad [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {
  if (any(soon.read(p) != as_type<uint4>(now.read(p)))) atomic_fetch_add_explicit(bad, 1, memory_order_relaxed);
}
)";

// One blit writes a part of a texture and the next pass reads it. The same texture is read again when the GPU is idle.
static unsigned copies(MTLPixelFormat format, unsigned bytes, bool buffer, bool split, unsigned rounds) {
  constexpr unsigned W = 633, H = 357, Pairs = 8;
  NSError *error = nil;
  id<MTLLibrary> library = [gpu newLibraryWithSource:Source options:nil error:&error];
  require(library, "the shaders");
  const auto pipeline = [&](NSString *name, MTLPixelFormat to) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [library newFunctionWithName:@"full"]; d.fragmentFunction = [library newFunctionWithName:name];
    d.colorAttachments[0].pixelFormat = to;
    return [gpu newRenderPipelineStateWithDescriptor:d error:nil];
  };
  id<MTLRenderPipelineState> paint = pipeline(@"paint", format), look = pipeline(@"look", MTLPixelFormatRGBA32Uint);
  id<MTLComputePipelineState> check = [gpu newComputePipelineStateWithFunction:[library newFunctionWithName:@"check"] error:nil];
  id<MTLCommandQueue> queue = [gpu newCommandQueue];
  const MTLTextureUsage usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
  const NSUInteger pitch = (W * bytes + 255) & ~255ul;
  struct Pair { id<MTLTexture> from, into, soon; id<MTLBuffer> raw, bad; };
  std::vector<Pair> pairs(Pairs);
  for (Pair &p : pairs)
    p = {texture(format, W, H, 1, usage), texture(format, W, H, 1, usage), texture(MTLPixelFormatRGBA32Uint, W, H, 1, usage),
         [gpu newBufferWithLength:pitch * H options:MTLResourceStorageModePrivate], [gpu newBufferWithLength:4 options:MTLResourceStorageModeShared]};
  unsigned wrong = 0;
  for (unsigned round = 0; round < rounds; ++round) @autoreleasepool {
    id<MTLCommandBuffer> c = [queue commandBuffer];
    const auto draw = [&](id<MTLTexture> to, id<MTLRenderPipelineState> state, id<MTLTexture> read) {
      MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
      d.colorAttachments[0].texture = to; d.colorAttachments[0].storeAction = MTLStoreActionStore;
      id<MTLRenderCommandEncoder> e = [c renderCommandEncoderWithDescriptor:d];
      [e setRenderPipelineState:state];
      const unsigned seed = rnd(1u << 30);
      [e setFragmentBytes:&seed length:4 atIndex:0]; [e setFragmentTexture:read atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [e endEncoding];
    };
    for (Pair &p : pairs) {
      draw(p.from, paint, nil);
      const unsigned w = 40 + rnd(W - 40), h = 40 + rnd(H - 40), l = rnd(W - w + 1), t = rnd(H - h + 1);
      unsigned x = rnd(W - w + 1), y = rnd(H - h + 1);
      if (rnd(2)) y = H - h; // Half of the copies end where the edge of the texture cuts a block.
      if (buffer) {
        id<MTLBlitCommandEncoder> e = [c blitCommandEncoder];
        [e copyFromTexture:p.from sourceSlice:0 sourceLevel:0 sourceOrigin:{l, t, 0} sourceSize:{w, h, 1} toBuffer:p.raw destinationOffset:0
           destinationBytesPerRow:pitch destinationBytesPerImage:0];
        [e endEncoding];
      }
      copy_part parts[9] = {{x, y, w, h}}; unsigned size = bytes, count = 1;
      if (split) count = std::max(1u, split_copy(p.into, 0, {x, y, 0}, {w, h, 1}, WMTBlitOptionNone, &size, parts));
      require(size == bytes, "bytes of a pixel");
      id<MTLBlitCommandEncoder> e = [c blitCommandEncoder];
      for (unsigned i = 0; i < count; ++i) {
        const unsigned dx = parts[i].x - x, dy = parts[i].y - y; const MTLSize s{parts[i].width, parts[i].height, 1}; const MTLOrigin to{parts[i].x, parts[i].y, 0};
        if (buffer) [e copyFromBuffer:p.raw sourceOffset:dy * pitch + dx * bytes sourceBytesPerRow:pitch sourceBytesPerImage:0 sourceSize:s
                            toTexture:p.into destinationSlice:0 destinationLevel:0 destinationOrigin:to];
        else [e copyFromTexture:p.from sourceSlice:0 sourceLevel:0 sourceOrigin:{l + dx, t + dy, 0} sourceSize:s toTexture:p.into destinationSlice:0
               destinationLevel:0 destinationOrigin:to];
      }
      [e endEncoding];
      draw(p.soon, look, p.into);
    }
    [c commit]; [c waitUntilCompleted];
    require(!c.error, "the GPU reports an error");
    c = [queue commandBuffer];
    for (Pair &p : pairs) {
      *(unsigned *)p.bad.contents = 0;
      id<MTLComputeCommandEncoder> e = [c computeCommandEncoder];
      [e setComputePipelineState:check]; [e setTexture:p.soon atIndex:0]; [e setTexture:p.into atIndex:1]; [e setBuffer:p.bad offset:0 atIndex:0];
      [e dispatchThreads:{W, H, 1} threadsPerThreadgroup:{16, 16, 1}]; [e endEncoding];
    }
    [c commit]; [c waitUntilCompleted];
    for (Pair &p : pairs) wrong += *(unsigned *)p.bad.contents != 0;
  }
  return wrong;
}

int main(int argc, char **argv) { @autoreleasepool {
  gpu = MTLCreateSystemDefaultDevice();
  geometry();
  const unsigned rounds = argc > 1 ? unsigned(std::atoi(argv[1])) : 1000;
  const struct { const char *name; MTLPixelFormat format; unsigned bytes; } formats[] = {
    {"RG11B10F", MTLPixelFormatRG11B10Float, 4}, {"RGBA16F", MTLPixelFormatRGBA16Float, 8}, {"BGRA8", MTLPixelFormatBGRA8Unorm, 4},
    {"BGRA8_SRGB", MTLPixelFormatBGRA8Unorm_sRGB, 4}, {"RG16F", MTLPixelFormatRG16Float, 4}, {"R32F", MTLPixelFormatR32Float, 4}};
  unsigned before = 0, after = 0;
  for (auto &f : formats) for (bool buffer : {false, true}) {
    const unsigned whole = copies(f.format, f.bytes, buffer, false, rounds), cut = copies(f.format, f.bytes, buffer, true, rounds);
    std::printf("%-10s from a %-7s  in one piece %3u of %u read too early, cut %u\n", f.name, buffer ? "buffer" : "texture", whole, rounds * 8, cut);
    before += whole; after += cut;
  }
  require(!after, "the next pass reads blocks that are not ready");
  std::printf(before ? "PASS the cut removes the fault that this GPU has\n" : "PASS but this GPU does not show the fault, so the cut proves nothing here\n");
} }
