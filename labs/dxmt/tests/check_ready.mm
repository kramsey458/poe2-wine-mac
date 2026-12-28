// SPDX-License-Identifier: LGPL-2.1-or-later
// Looks for ways to leave a block of a compressed Metal texture unready that the patches 71 to 73 do not cover.
// Something writes parts of a texture, the next pass reads it, and a check reads it again when the GPU is idle. Both reads
// have to agree. Metal tracks the hazards itself. No DXMT, no Wine. The copies go through split_copy from the patched source.
//
// Started by check_ready.py: ready ROUNDS KEY=VALUE...
//   format  rg11 rgba16f bgra8 rg16f r32f d32f d16 d32s8 s8     size WxH     levels, level     slices, slice     type 2d 3d     samples
//   view=1  a texture with PixelFormatView    write=1  a texture that compute may write     noise=1  pictures that hardly compress
//   do      what happens before the read, in this order, separated by commas:
//     copy      a part of another texture    buffer  the same through a buffer    upload    a part of a random buffer
//     patch     a large part, and small parts on top of it in the same encoder    pieces    a region in pieces of 37 x 23 in one encoder
//     thin      "lines" lines of one to "thick" pixels in one encoder. ways=0 only flat ones, 1 only upright ones, 2 both.
//               apart=1 gives every line its own encoder
//     draw      a pass with the draws of "draws"    compute  a dispatch that writes a part    mips   Metal makes all smaller levels
//   cut=0   copies stay in one piece
//   draws   opaque, over, discard, holes (discards single pixels), mask (writes red only), one (blends with alpha 1), each with
//           :part :whole :block :small, separated by commas
//   tile    0 or WxH     targets  attached color textures     load  load clear dontcare     depth  none, memoryless, test
//   heavy   so many more targets in RGBA32F, which make the pass too large for Metal's usual tiles
//   area    WxH: the pass covers just this much of the texture     layers  a layered pass
//   read    draw, compute or blit (a copy of the whole level, which a draw reads then)
#import <Metal/Metal.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <sstream>
#include <string>
#include <vector>

struct WMTOrigin { uint64_t x, y, z; };
struct WMTSize { uint64_t width, height, depth; };
enum WMTBlitOption { WMTBlitOptionNone = 0, WMTBlitOptionDepthFromDepthStencil = 1, WMTBlitOptionStencilFromDepthStencil = 2 };
#include "split.inc"

static NSString *const Source = @R"(
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; uint layer [[render_target_array_index]]; };
struct P { float4 p [[position]]; };
struct S { uint seed; uint noise; uint level; uint slice; float z; uint layers; uint2 pad; };
vertex V full(uint i [[vertex_id]], uint n [[instance_id]], constant S &s [[buffer(0)]]) { return {float4(i == 1 ? 3 : -1, i == 2 ? 3 : -1, s.z, 1), n}; }
vertex P flat(uint i [[vertex_id]], constant S &s [[buffer(0)]]) { return {float4(i == 1 ? 3 : -1, i == 2 ? 3 : -1, s.z, 1)}; }
static uint mix(uint x) { x ^= x >> 16; x *= 0x7feb352d; x ^= x >> 15; x *= 0x846ca68b; return x ^ x >> 16; }
static float4 color(float2 p, constant S &s) {
  if (s.noise) { uint h = mix(uint(p.x) + 4099 * uint(p.y) + s.seed * 77); return float4(h & 255, h >> 8 & 255, h >> 16 & 255, h >> 24) / 255; }
  return float4(p.x * .002 + (s.seed & 255) * .001, p.y * .002, (s.seed >> 8 & 255) * .003, .5);
}
constant uint count [[function_constant(0)]];
constant bool two = count > 1, three = count > 2, four = count > 3, five = count > 4, six = count > 5, seven = count > 6, eight = count > 7;
#define OUT(v) Out8 o; float4 q = v; o.a = o.b = o.c = o.d = o.e = o.f = o.g = o.h = q; return o;
struct Out8 { float4 a [[color(0)]], b [[color(1), function_constant(two)]], c [[color(2), function_constant(three)]], d [[color(3), function_constant(four)]],
  e [[color(4), function_constant(five)]], f [[color(5), function_constant(six)]], g [[color(6), function_constant(seven)]], h [[color(7), function_constant(eight)]]; };
fragment Out8 paint(P v [[stage_in]], constant S &s [[buffer(0)]]) { OUT(color(v.p.xy, s)) }
fragment Out8 solid(P v [[stage_in]], constant S &s [[buffer(0)]]) { OUT(float4(color(v.p.xy, s).rgb, 1)) }
fragment Out8 torn(P v [[stage_in]], constant S &s [[buffer(0)]]) { if (length(fract(v.p.xy / 53) - .5) < .3) discard_fragment(); OUT(color(v.p.xy, s)) }
fragment Out8 holes(P v [[stage_in]], constant S &s [[buffer(0)]]) { if (mix(uint(v.p.x) * 31 + uint(v.p.y) * 1009 + s.seed) % 97 == 0) discard_fragment(); OUT(color(v.p.xy, s)) }
fragment uint4 look(P v [[stage_in]], texture2d<float> t [[texture(0)]], constant S &s [[buffer(0)]]) { return as_type<uint4>(t.read(uint2(v.p.xy), s.level)); }
fragment uint4 lookArray(P v [[stage_in]], texture2d_array<float> t [[texture(0)]], constant S &s [[buffer(0)]]) { return as_type<uint4>(t.read(uint2(v.p.xy), s.slice, s.level)); }
fragment uint4 look3(P v [[stage_in]], texture3d<float> t [[texture(0)]], constant S &s [[buffer(0)]]) { return as_type<uint4>(t.read(uint3(uint2(v.p.xy), s.slice), s.level)); }
fragment uint4 lookStencil(P v [[stage_in]], texture2d<uint> t [[texture(0)]], constant S &s [[buffer(0)]]) { return t.read(uint2(v.p.xy), s.level); }
kernel void copyOut(texture2d<float> t [[texture(0)]], texture2d<uint, access::write> o [[texture(1)]], constant S &s [[buffer(0)]], uint2 p [[thread_position_in_grid]]) { o.write(as_type<uint4>(t.read(p, s.level)), p); }
kernel void copyOutArray(texture2d_array<float> t [[texture(0)]], texture2d<uint, access::write> o [[texture(1)]], constant S &s [[buffer(0)]], uint2 p [[thread_position_in_grid]]) { o.write(as_type<uint4>(t.read(p, s.slice, s.level)), p); }
kernel void copyOut3(texture3d<float> t [[texture(0)]], texture2d<uint, access::write> o [[texture(1)]], constant S &s [[buffer(0)]], uint2 p [[thread_position_in_grid]]) { o.write(as_type<uint4>(t.read(uint3(p, s.slice), s.level)), p); }
kernel void copyOutStencil(texture2d<uint> t [[texture(0)]], texture2d<uint, access::write> o [[texture(1)]], constant S &s [[buffer(0)]], uint2 p [[thread_position_in_grid]]) { o.write(t.read(p, s.level), p); }
kernel void store(texture2d<float, access::write> t [[texture(0)]], constant S &s [[buffer(0)]], constant uint2 &at [[buffer(1)]], uint2 p [[thread_position_in_grid]]) { t.write(color(float2(p + at), s), p + at, s.level); }
kernel void same(texture2d<uint> a [[texture(0)]], texture2d<uint> b [[texture(1)]], device atomic_uint *bad [[buffer(0)]], device uint4 *seen [[buffer(1)]], uint2 p [[thread_position_in_grid]]) {
  if (any(a.read(p) != b.read(p)) && atomic_fetch_add_explicit(bad, 1, memory_order_relaxed) == 0) { seen[0] = a.read(p); seen[1] = b.read(p); seen[2] = uint4(p, 0, 0); }
}
)";
static uint64_t state = 88172645463325252ull;
static unsigned rnd(unsigned n) {
  state ^= state << 13; state ^= state >> 7; state ^= state << 17;
  return n ? unsigned((state >> 11) % n) : 0;
}
static void require(id good, NSError *error) {
  if (!good) { NSLog(@"FAIL %@", error); std::exit(1); }
}
struct S { unsigned seed, noise, level, slice; float z; unsigned layers, pad[2]; };
struct Box { unsigned x, y, w, h; };

int main(int argc, char **argv) { @autoreleasepool {
  std::map<std::string, std::string> key{{"format", "rg11"}, {"size", "380x250"}, {"levels", "1"}, {"level", "0"}, {"slices", "1"}, {"slice", "0"}, {"type", "2d"},
    {"samples", "1"}, {"view", "0"}, {"write", "0"}, {"noise", "0"}, {"do", "copy"}, {"cut", "1"}, {"draws", "opaque:part"}, {"tile", "0"}, {"targets", "1"},
    {"load", "load"}, {"depth", "none"}, {"area", "0"}, {"layers", "0"}, {"heavy", "0"}, {"lines", "12"}, {"thick", "3"}, {"ways", "2"}, {"apart", "0"}, {"read", "draw"}, {"seed", "1"}};
  if (argc < 2) return 2;
  for (int i = 2; i < argc; ++i) {
    const std::string s = argv[i]; const auto at = s.find('=');
    if (at == s.npos || !key.count(s.substr(0, at))) { std::printf("FAIL unknown %s\n", argv[i]); return 2; }
    key[s.substr(0, at)] = s.substr(at + 1);
  }
  const auto number = [&](const char *k) { return unsigned(std::atoi(key[k].c_str())); };
  const auto pair = [&](const char *k) { unsigned a = 0, b = 0; const int n = std::sscanf(key[k].c_str(), "%ux%u", &a, &b); return std::pair<unsigned, unsigned>{a, n == 2 ? b : a}; };
  const auto list = [](const std::string &s) { std::vector<std::string> v; std::stringstream in(s); for (std::string x; std::getline(in, x, ',');) v.push_back(x); return v; };
  const unsigned rounds = unsigned(std::atoi(argv[1])), levels = number("levels"), level = number("level"), slices = number("slices"), slice = number("slice"),
                 samples = number("samples"), targets = number("targets"), heavy = number("heavy"), layers = number("layers"), Pairs = 8;
  const auto [BW, BH] = pair("size"); const auto [TW, TH] = pair("tile"); const auto [AW, AH] = pair("area");
  const unsigned W = std::max(BW >> level, 1u), H = std::max(BH >> level, 1u);
  state += number("seed") * 0x9e3779b97f4a7c15ull;
  const std::map<std::string, std::pair<MTLPixelFormat, unsigned>> formats{{"rg11", {MTLPixelFormatRG11B10Float, 4}}, {"rgba16f", {MTLPixelFormatRGBA16Float, 8}},
    {"bgra8", {MTLPixelFormatBGRA8Unorm, 4}}, {"rg16f", {MTLPixelFormatRG16Float, 4}}, {"r32f", {MTLPixelFormatR32Float, 4}}, {"rgba32f", {MTLPixelFormatRGBA32Float, 16}}, {"d32f", {MTLPixelFormatDepth32Float, 4}},
    {"d16", {MTLPixelFormatDepth16Unorm, 2}}, {"d32s8", {MTLPixelFormatDepth32Float_Stencil8, 4}}, {"s8", {MTLPixelFormatDepth32Float_Stencil8, 1}}};
  const auto [format, bytes] = formats.at(key["format"]);
  const bool deep = key["format"][0] == 'd' || key["format"] == "s8", stencil = key["format"] == "s8", planar = format == MTLPixelFormatDepth32Float_Stencil8, three = key["type"] == "3d";
  const WMTBlitOption plane = !planar ? WMTBlitOptionNone : stencil ? WMTBlitOptionStencilFromDepthStencil : WMTBlitOptionDepthFromDepthStencil;
  id<MTLDevice> gpu = MTLCreateSystemDefaultDevice(); id<MTLCommandQueue> queue = [gpu newCommandQueue]; NSError *error = nil;
  id<MTLLibrary> library = [gpu newLibraryWithSource:Source options:nil error:&error]; require(library, error);
  const bool withDepth = key["depth"] != "none";
  const auto function = [&](NSString *name, unsigned n) {
    MTLFunctionConstantValues *v = [MTLFunctionConstantValues new]; [v setConstantValue:&n type:MTLDataTypeUInt atIndex:0]; NSError *e = nil;
    id<MTLFunction> f = [library newFunctionWithName:name constantValues:v error:&e]; require(f, e); return f;
  };
  const auto pipeline = [&](NSString *fragment, MTLPixelFormat to, unsigned n, const std::string &blend, MTLPixelFormat zs, unsigned count, bool layered) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new]; NSError *e = nil;
    d.vertexFunction = function(layered ? @"full" : @"flat", 1); if (fragment) d.fragmentFunction = function(fragment, n);
    if (layered) d.inputPrimitiveTopology = MTLPrimitiveTopologyClassTriangle;
    d.rasterSampleCount = count;
    for (unsigned i = 0; i < n; ++i) {
      auto a = d.colorAttachments[i]; a.pixelFormat = to;
      if (blend == "mask") a.writeMask = MTLColorWriteMaskRed;
      if (blend == "over" || blend == "one") {
        a.blendingEnabled = YES; a.sourceRGBBlendFactor = a.sourceAlphaBlendFactor = MTLBlendFactorSourceAlpha;
        a.destinationRGBBlendFactor = a.destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
      }
    }
    if (count == samples && n == targets && fragment && to != MTLPixelFormatRGBA32Uint && blend != "base") for (unsigned i = 0; i < heavy; ++i) d.colorAttachments[n + i].pixelFormat = MTLPixelFormatRGBA32Float;
    if (zs != MTLPixelFormatInvalid) { if (zs != MTLPixelFormatStencil8) d.depthAttachmentPixelFormat = zs; if (zs == MTLPixelFormatDepth32Float_Stencil8) d.stencilAttachmentPixelFormat = zs; }
    id<MTLRenderPipelineState> s = [gpu newRenderPipelineStateWithDescriptor:d error:&e]; require(s, e); return s;
  };
  struct Draw { std::string kind, place; id<MTLRenderPipelineState> state; }; std::vector<Draw> draws;
  const MTLPixelFormat zs = deep ? format : withDepth ? MTLPixelFormatDepth32Float : MTLPixelFormatInvalid;
  for (const std::string &s : list(key["draws"])) {
    const auto colon = s.find(':'); const std::string kind = s.substr(0, colon);
    NSString *f = kind == "one" ? @"solid" : kind == "discard" ? @"torn" : kind == "holes" ? @"holes" : @"paint";
    draws.push_back({kind, colon == s.npos ? "part" : s.substr(colon + 1), pipeline(deep ? nil : f, format, deep ? 0 : targets, kind, zs, samples, layers > 0)});
  }
  const bool array = slices > 1 && !three;
  id<MTLRenderPipelineState> base = pipeline(deep ? nil : @"paint", format, deep ? 0 : 1, "base", deep ? format : MTLPixelFormatInvalid, 1, false),
    look = pipeline(stencil ? @"lookStencil" : key["read"] == "blit" ? @"look" : three ? @"look3" : array ? @"lookArray" : @"look", MTLPixelFormatRGBA32Uint, 1, "", MTLPixelFormatInvalid, 1, false);
  const auto kernel = [&](NSString *name) { NSError *e = nil; id<MTLComputePipelineState> k = [gpu newComputePipelineStateWithFunction:function(name, 1) error:&e]; require(k, e); return k; };
  id<MTLComputePipelineState> out = kernel(stencil ? @"copyOutStencil" : three ? @"copyOut3" : array ? @"copyOutArray" : @"copyOut"), store = kernel(@"store"), same = kernel(@"same");
  MTLDepthStencilDescriptor *zd = [MTLDepthStencilDescriptor new]; zd.depthCompareFunction = MTLCompareFunctionAlways; zd.depthWriteEnabled = deep || key["depth"] == "memoryless";
  MTLStencilDescriptor *face = [MTLStencilDescriptor new]; face.depthStencilPassOperation = MTLStencilOperationReplace;
  if (planar) zd.frontFaceStencil = zd.backFaceStencil = face;
  id<MTLDepthStencilState> rule = [gpu newDepthStencilStateWithDescriptor:zd];

  const auto texture = [&](MTLPixelFormat f, unsigned w, unsigned h, unsigned mips, unsigned layer, unsigned count, MTLTextureUsage usage, bool volume, MTLStorageMode mode) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor new];
    d.textureType = volume ? MTLTextureType3D : count > 1 ? (layer > 1 ? MTLTextureType2DMultisampleArray : MTLTextureType2DMultisample) : layer > 1 ? MTLTextureType2DArray : MTLTextureType2D;
    d.pixelFormat = f; d.width = w; d.height = h; d.mipmapLevelCount = mips; d.sampleCount = count; d.storageMode = mode; d.usage = usage;
    if (volume) d.depth = layer; else d.arrayLength = layer;
    return [gpu newTextureWithDescriptor:d];
  };
  const MTLTextureUsage plain = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead, made = plain | (number("view") || stencil ? MTLTextureUsagePixelFormatView : 0) | (number("write") ? MTLTextureUsageShaderWrite : 0),
                        words = plain | MTLTextureUsageShaderWrite | MTLTextureUsagePixelFormatView;
  struct Pair { std::vector<id<MTLTexture>> into; std::vector<id<MTLTexture>> more; id<MTLTexture> multi, zs, from, soon, late; id<MTLBuffer> raw, bad, seen; };
  const NSUInteger pitch = (W * bytes + 255) & ~255ul; std::vector<Pair> pairs(Pairs);
  id<MTLBuffer> random = [gpu newBufferWithLength:pitch * H * 2 options:MTLResourceStorageModeShared];
  for (NSUInteger i = 0; i < pitch * H / 2; ++i) ((uint32_t *)random.contents)[i] = deep && !stencil ? (bytes == 4 ? 0x3f000000u | rnd(1u << 22) : rnd(1u << 30)) : rnd(1u << 30) * 5u & 0x7bdf7bdfu & (bytes == 8 ? 0x3bff3bffu : ~0u);
  for (Pair &p : pairs) {
    for (unsigned i = 0; i < targets; ++i) p.into.push_back(texture(format, BW, BH, levels, slices, 1, made, three, MTLStorageModePrivate));
    for (unsigned i = 0; i < heavy; ++i) p.more.push_back(texture(MTLPixelFormatRGBA32Float, BW, BH, levels, 1, samples, plain | MTLTextureUsagePixelFormatView, false, MTLStorageModePrivate));
    if (samples > 1) p.multi = texture(format, BW, BH, 1, 1, samples, plain, false, MTLStorageModePrivate);
    if (withDepth && !deep) p.zs = texture(MTLPixelFormatDepth32Float, BW, BH, levels, 1, samples, MTLTextureUsageRenderTarget, false, key["depth"] == "memoryless" ? MTLStorageModeMemoryless : MTLStorageModePrivate);
    p.from = texture(format, W, H, 1, 1, 1, plain, false, MTLStorageModePrivate);
    p.soon = texture(MTLPixelFormatRGBA32Uint, W, H, 1, 1, 1, words, false, MTLStorageModePrivate); p.late = texture(MTLPixelFormatRGBA32Uint, W, H, 1, 1, 1, words, false, MTLStorageModePrivate);
    p.raw = [gpu newBufferWithLength:pitch * H options:MTLResourceStorageModePrivate]; p.bad = [gpu newBufferWithLength:4 options:MTLResourceStorageModeShared]; p.seen = [gpu newBufferWithLength:48 options:MTLResourceStorageModeShared];
  }
  const auto settings = [&](unsigned slot) { return S{rnd(1u << 30), number("noise") ? rnd(3) != 0 : 0u, level, slot, (1 + rnd(60000)) / 65536.f, 0, {}}; };
  const auto some = [&](unsigned w, unsigned h, const std::string &place) {
    Box b; const unsigned low = place == "small" ? 1 : std::min(40u, w), lowH = place == "small" ? 1 : std::min(40u, h);
    b.w = place == "small" ? 1 + rnd(std::min(60u, w)) : low + rnd(w - low + 1); b.h = place == "small" ? 1 + rnd(std::min(60u, h)) : lowH + rnd(h - lowH + 1);
    b.x = rnd(w - b.w + 1); b.y = rnd(h - b.h + 1);
    if (rnd(3) == 0) b.x = w - b.w;
    if (rnd(3) == 0) b.y = h - b.h;
    if (place == "whole") b = {0, 0, w, h};
    if (place == "block") b = {b.x & ~15u, b.y & ~15u, std::max(b.w & ~15u, 16u), std::max(b.h & ~15u, 16u)};
    return b;
  };
  const auto target = [&](MTLRenderPassDescriptor *d, id<MTLTexture> t, MTLLoadAction load, unsigned mip, unsigned layer) {
    const auto set = [&](MTLRenderPassAttachmentDescriptor *a) { a.texture = t; a.loadAction = load; a.storeAction = MTLStoreActionStore; a.level = mip; if (t.textureType == MTLTextureType3D) a.depthPlane = layer; else a.slice = layer; };
    if (!deep) return set(d.colorAttachments[0]);
    set(d.depthAttachment); if (planar) set(d.stencilAttachment);
  };
  const auto step = [&](id<MTLCommandBuffer> c, const auto &body) { id<MTLBlitCommandEncoder> e = [c blitCommandEncoder]; body(e); [e endEncoding]; };
  const auto put = [&](id<MTLBlitCommandEncoder> e, Pair &p, Box b, unsigned l, unsigned t, id<MTLBuffer> raw) {
    copy_part parts[9] = {{b.x, b.y, b.w, b.h}}; unsigned size = bytes, count = 1;
    if (number("cut")) count = std::max(1u, split_copy(p.into[0], level, {b.x, b.y, three ? slice : 0}, {b.w, b.h, 1}, plane, &size, parts));
    if (size != bytes) { std::printf("FAIL %u bytes and not %u\n", size, bytes); std::exit(1); }
    if (count == 1) parts[0] = {b.x, b.y, b.w, b.h};
    for (unsigned i = 0; i < count; ++i) {
      const unsigned dx = parts[i].x - b.x, dy = parts[i].y - b.y; const MTLSize s{parts[i].width, parts[i].height, 1}; const MTLOrigin to{parts[i].x, parts[i].y, three ? slice : 0};
      if (raw) [e copyFromBuffer:raw sourceOffset:(t + dy) * pitch + (l + dx) * bytes sourceBytesPerRow:pitch sourceBytesPerImage:three ? pitch * H : 0 sourceSize:s toTexture:p.into[0] destinationSlice:three ? 0 : slice destinationLevel:level destinationOrigin:to options:(MTLBlitOption)plane];
      else [e copyFromTexture:p.from sourceSlice:0 sourceLevel:0 sourceOrigin:{l + dx, t + dy, 0} sourceSize:s toTexture:p.into[0] destinationSlice:three ? 0 : slice destinationLevel:level destinationOrigin:to];
    }
  };
  const std::vector<std::string> steps = list(key["do"]); unsigned wrong = 0, pixels = 0, tw = 0, th = 0; std::map<std::string, unsigned> values;
  for (unsigned round = 0; round < rounds; ++round) @autoreleasepool {
    id<MTLCommandBuffer> c = [queue commandBuffer];
    for (Pair &p : pairs) {
      const auto fill = [&](id<MTLTexture> t, unsigned mip, unsigned layer) {
        MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor]; target(d, t, MTLLoadActionClear, mip, layer);
        id<MTLRenderCommandEncoder> e = [c renderCommandEncoderWithDescriptor:d]; [e setRenderPipelineState:base]; if (deep) [e setDepthStencilState:rule];
        const unsigned w = std::max<unsigned>(t.width >> mip, 1), h = std::max<unsigned>(t.height >> mip, 1);
        for (unsigned i = 0; i < (deep ? 6 : 1); ++i) { // Depth comes from the triangle, so take several.
          const S s = settings(0); const Box b = some(w, h, deep && i ? "part" : "whole"); [e setVertexBytes:&s length:sizeof s atIndex:0]; [e setFragmentBytes:&s length:sizeof s atIndex:0];
          if (planar) [e setStencilReferenceValue:rnd(256)];
          [e setScissorRect:{b.x, b.y, b.w, b.h}]; [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        }
        [e endEncoding];
      };
      if (!round) for (auto t : p.into) for (unsigned m = 0; m < levels; ++m) for (unsigned s = 0; s < (three ? std::max(slices >> m, 1u) : slices); ++s) fill(t, m, s);
      for (const std::string &what : steps) {
        if (what == "copy" || what == "buffer" || what == "patch" || what == "pieces" || what == "thin") {
          fill(p.from, 0, 0);
          const bool buffer = what == "buffer" || (what != "copy" && rnd(2)) || planar;
          if (buffer) step(c, [&](id<MTLBlitCommandEncoder> e) { [e copyFromTexture:p.from sourceSlice:0 sourceLevel:0 sourceOrigin:{0, 0, 0} sourceSize:{W, H, 1} toBuffer:p.raw destinationOffset:0 destinationBytesPerRow:pitch destinationBytesPerImage:0 options:(MTLBlitOption)plane]; });
          id<MTLBlitCommandEncoder> e = [c blitCommandEncoder]; {
            const auto one = [&](Box b) { put(e, p, b, rnd(W - b.w + 1), rnd(H - b.h + 1), buffer ? p.raw : nil); };
            if (what == "pieces") { const Box b = some(W, H, "part"); for (unsigned y = 0; y < b.h; y += 23) for (unsigned x = 0; x < b.w; x += 37) one({b.x + x, b.y + y, std::min(37u, b.w - x), std::min(23u, b.h - y)}); }
            else if (what == "thin") {
              const unsigned thick = number("thick"), ways = number("ways");
              for (unsigned i = 0; i < number("lines"); ++i) {
                Box b = some(W, H, "part"); const bool upright = ways == 2 ? i & 1 : ways == 1;
                if (upright) { b.w = std::min(1 + rnd(thick), W); b.x = rnd(W - b.w + 1); } else { b.h = std::min(1 + rnd(thick), H); b.y = rnd(H - b.h + 1); }
                if (i && number("apart")) { [e endEncoding]; e = [c blitCommandEncoder]; }
                one(b);
              }
            }
            else { one(some(W, H, "part")); if (what == "patch") for (unsigned i = 0; i < 8; ++i) one(some(W, H, "small")); }
          } [e endEncoding];
        } else if (what == "upload") step(c, [&](id<MTLBlitCommandEncoder> e) { const Box b = some(W, H, "part"); put(e, p, b, rnd(W - b.w + 1), rnd(H - b.h + 1) + rnd(H), random); });
        else if (what == "mips") step(c, [&](id<MTLBlitCommandEncoder> e) { [e generateMipmapsForTexture:p.into[0]]; });
        else if (what == "compute") {
          id<MTLComputeCommandEncoder> e = [c computeCommandEncoder]; const Box b = some(W, H, "part"); const S s = settings(slice); const unsigned at[2] = {b.x, b.y};
          [e setComputePipelineState:store]; [e setTexture:p.into[0] atIndex:0]; [e setBytes:&s length:sizeof s atIndex:0]; [e setBytes:at length:8 atIndex:1];
          [e dispatchThreads:{b.w, b.h, 1} threadsPerThreadgroup:{8, 8, 1}]; [e endEncoding];
        } else if (what == "draw") {
          MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
          const MTLLoadAction load = key["load"] == "load" ? MTLLoadActionLoad : key["load"] == "clear" ? MTLLoadActionClear : MTLLoadActionDontCare;
          target(d, samples > 1 ? p.multi : p.into[0], round || samples == 1 ? load : MTLLoadActionClear, level, layers || samples > 1 ? 0 : slice);
          for (unsigned i = 0; i < targets && !deep; ++i) {
            auto a = d.colorAttachments[i]; if (i) { a.texture = p.into[i]; a.loadAction = load; a.level = level; a.storeAction = MTLStoreActionStore; }
            a.clearColor = MTLClearColorMake(rnd(100) * .01, .2, .3, .4);
          }
          for (unsigned i = 0; i < heavy; ++i) { auto a = d.colorAttachments[targets + i]; a.texture = p.more[i]; a.level = level; a.loadAction = round ? load : MTLLoadActionClear; a.storeAction = MTLStoreActionStore; }
          if (samples > 1) { auto a = d.colorAttachments[0]; a.resolveTexture = p.into[0]; a.resolveLevel = level; a.resolveSlice = slice; a.storeAction = MTLStoreActionStoreAndMultisampleResolve; }
          if (p.zs) { d.depthAttachment.texture = p.zs; d.depthAttachment.level = level; d.depthAttachment.loadAction = MTLLoadActionClear; d.depthAttachment.storeAction = key["depth"] == "memoryless" ? MTLStoreActionDontCare : MTLStoreActionStore; }
          if (deep) { d.depthAttachment.clearDepth = rnd(100) * .01; }
          if (AW) { d.renderTargetWidth = AW; d.renderTargetHeight = AH; d.defaultRasterSampleCount = 0; }
          if (layers) d.renderTargetArrayLength = layers;
          if (TW) { d.tileWidth = TW; d.tileHeight = TH; }
          id<MTLRenderCommandEncoder> e = [c renderCommandEncoderWithDescriptor:d]; tw = unsigned(e.tileWidth); th = unsigned(e.tileHeight);
          if (deep || p.zs) [e setDepthStencilState:rule];
          for (const Draw &draw : draws) {
            const Box b = some(AW ? AW : W, AW ? AH : H, draw.place); const S s = settings(0);
            if (planar) [e setStencilReferenceValue:rnd(256)];
            [e setRenderPipelineState:draw.state]; [e setScissorRect:{b.x, b.y, b.w, b.h}]; [e setVertexBytes:&s length:sizeof s atIndex:0]; [e setFragmentBytes:&s length:sizeof s atIndex:0];
            [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3 instanceCount:std::max(layers, 1u)];
          }
          [e endEncoding];
        } else { std::printf("FAIL unknown step %s\n", what.c_str()); return 2; }
      }
      const unsigned which = rnd(targets); S s = settings(slice); if (which) std::swap(p.into[0], p.into[which]);
      id<MTLTexture> t = p.into[0]; if (planar) t = stencil ? [t newTextureViewWithPixelFormat:MTLPixelFormatX32_Stencil8] : t;
      if (key["read"] == "blit") { // The first reader is a copy, and it takes the whole level.
        step(c, [&](id<MTLBlitCommandEncoder> e) { [e copyFromTexture:p.into[0] sourceSlice:three ? 0 : slice sourceLevel:level sourceOrigin:{0, 0, three ? slice : 0} sourceSize:{W, H, 1} toTexture:p.from destinationSlice:0 destinationLevel:0 destinationOrigin:{0, 0, 0}]; });
        t = stencil ? [p.from newTextureViewWithPixelFormat:MTLPixelFormatX32_Stencil8] : p.from; s.level = s.slice = 0;
      }
      const auto read = [&](id<MTLCommandBuffer> b, id<MTLTexture> to, bool compute) {
        if (compute) {
          id<MTLComputeCommandEncoder> e = [b computeCommandEncoder]; [e setComputePipelineState:out]; [e setTexture:t atIndex:0]; [e setTexture:to atIndex:1]; [e setBytes:&s length:sizeof s atIndex:0];
          [e dispatchThreads:{W, H, 1} threadsPerThreadgroup:{16, 16, 1}]; [e endEncoding]; return;
        }
        MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor]; d.colorAttachments[0].texture = to; d.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> e = [b renderCommandEncoderWithDescriptor:d]; [e setRenderPipelineState:look]; [e setFragmentTexture:t atIndex:0]; [e setVertexBytes:&s length:sizeof s atIndex:0]; [e setFragmentBytes:&s length:sizeof s atIndex:0];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [e endEncoding];
      };
      read(c, p.soon, key["read"] == "compute");
    }
    [c commit]; [c waitUntilCompleted]; require(c.error ? nil : c, c.error);
    c = [queue commandBuffer];
    for (Pair &p : pairs) {
      id<MTLTexture> t = p.into[0]; if (stencil) t = [t newTextureViewWithPixelFormat:MTLPixelFormatX32_Stencil8];
      S s{0, 0, level, slice, 0, 0, {}}; *(unsigned *)p.bad.contents = 0;
      id<MTLComputeCommandEncoder> e = [c computeCommandEncoder]; [e setComputePipelineState:out]; [e setTexture:t atIndex:0]; [e setTexture:p.late atIndex:1]; [e setBytes:&s length:sizeof s atIndex:0];
      [e dispatchThreads:{W, H, 1} threadsPerThreadgroup:{16, 16, 1}];
      [e setComputePipelineState:same]; [e setTexture:p.soon atIndex:0]; [e setTexture:p.late atIndex:1]; [e setBuffer:p.bad offset:0 atIndex:0]; [e setBuffer:p.seen offset:0 atIndex:1];
      [e dispatchThreads:{W, H, 1} threadsPerThreadgroup:{16, 16, 1}]; [e endEncoding];
    }
    [c commit]; [c waitUntilCompleted]; require(c.error ? nil : c, c.error);
    for (Pair &p : pairs) if (const unsigned n = *(unsigned *)p.bad.contents) {
      ++wrong; pixels += n; const unsigned *v = (const unsigned *)p.seen.contents; char text[96];
      std::snprintf(text, sizeof text, "%08x.%08x.%08x for %08x.%08x.%08x", v[0], v[1], v[2], v[4], v[5], v[6]); ++values[text];
    }
  }
  std::string most; unsigned count = 0;
  for (auto &[text, n] : values) if (n > count) { most = text; count = n; }
  std::printf("READ %u wrong %u pixels %u tile %ux%u most %u %s\n", rounds * Pairs, wrong, pixels, tw, th, count, most.c_str());
  return 0;
} }
