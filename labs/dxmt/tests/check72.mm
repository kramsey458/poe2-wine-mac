// One render pass writes a part of a Metal texture, the next pass reads it, and a check reads it again when the GPU is idle.
// Both reads have to agree. Metal tracks the hazard between the passes itself. No DXMT, no Wine.
//
// check72 ROUNDS FORMAT TILE LOAD DRAW [DRAW...]
//   FORMAT rg11 rgba16f bgra8 rg16f r32f, with + behind it for a texture with PixelFormatView
//   TILE   0 for Metal's own choice, 16, 32 or WIDTHxHEIGHT
//   LOAD   load clear dontcare
//   DRAW   KIND[:PLACE]  opaque, over (source alpha), one (the same, but the shader always returns alpha 1), add, zero (adds nothing),
//          fetch (the shader reads the old color). PLACE is part, whole or block (a part at multiples of 16 pixels).
//   depth or depth-write as a DRAW attaches depth and stencil, which the draws then test or write. Depth is compared as well.
#import <Metal/Metal.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

static NSString *const Source = @R"(
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; };
vertex V full(uint i [[vertex_id]], constant float &z [[buffer(1)]]) { return {float4(i == 1 ? 3 : -1, i == 2 ? 3 : -1, z, 1)}; }
static float4 color(float2 p, uint s) { return float4(p.x * .002 + (s & 255) * .001, p.y * .002, (s >> 8 & 255) * .003, .5); }
fragment float4 paint(V v [[stage_in]], constant uint &s [[buffer(0)]]) { return color(v.p.xy, s); }
fragment float4 solid(V v [[stage_in]], constant uint &s [[buffer(0)]]) { return float4(color(v.p.xy, s).rgb, 1); }
fragment float4 fetch(V v [[stage_in]], constant uint &s [[buffer(0)]], float4 old [[color(0)]]) { return color(v.p.xy, s) + old * 1e-9; }
fragment uint4 look(V v [[stage_in]], texture2d<float> t [[texture(0)]]) { return as_type<uint4>(t.read(uint2(v.p.xy))); }
fragment uint4 deep(V v [[stage_in]], depth2d<float> t [[texture(0)]]) { return as_type<uint>(t.read(uint2(v.p.xy))); }
static void compare(uint4 soon, uint4 now, device atomic_uint *bad, device uint4 *seen) {
  if (any(soon != now) && atomic_fetch_add_explicit(bad, 1, memory_order_relaxed) == 0) *seen = soon;
}
kernel void check(texture2d<uint> soon [[texture(0)]], texture2d<float> now [[texture(1)]], device atomic_uint *bad [[buffer(0)]],
                  device uint4 *seen [[buffer(1)]], uint2 p [[thread_position_in_grid]]) { compare(soon.read(p), as_type<uint4>(now.read(p)), bad, seen); }
kernel void checkDeep(texture2d<uint> soon [[texture(0)]], depth2d<float> now [[texture(1)]], device atomic_uint *bad [[buffer(0)]],
                      device uint4 *seen [[buffer(1)]], uint2 p [[thread_position_in_grid]]) { compare(soon.read(p), as_type<uint>(now.read(p)), bad, seen); }
)";
static uint64_t state = 88172645463325252ull;
static unsigned rnd(unsigned n) {
  state ^= state << 13; state ^= state >> 7; state ^= state << 17;
  return n ? unsigned((state >> 11) % n) : 0;
}
static void require(id good, NSError *error) {
  if (!good) { NSLog(@"FAIL %@", error); std::exit(1); }
}

int main(int argc, char **argv) { @autoreleasepool {
  if (argc < 6) return 2;
  constexpr unsigned W = 380, H = 250, Pairs = 8; // Neither is a multiple of 16.
  const std::map<std::string, MTLPixelFormat> formats{{"rg11", MTLPixelFormatRG11B10Float}, {"rgba16f", MTLPixelFormatRGBA16Float},
    {"bgra8", MTLPixelFormatBGRA8Unorm}, {"rg16f", MTLPixelFormatRG16Float}, {"r32f", MTLPixelFormatR32Float}};
  const unsigned rounds = unsigned(std::atoi(argv[1])), tile = unsigned(std::atoi(argv[3]));
  const char *times = std::strchr(argv[3], 'x'); const unsigned tall = times ? unsigned(std::atoi(times + 1)) : tile;
  std::string name = argv[2]; const bool view = name.back() == '+';
  if (view) name.pop_back();
  const MTLPixelFormat format = formats.at(name), deepFormat = MTLPixelFormatDepth32Float_Stencil8;
  const MTLLoadAction load = std::map<std::string, MTLLoadAction>{{"load", MTLLoadActionLoad}, {"clear", MTLLoadActionClear}, {"dontcare", MTLLoadActionDontCare}}.at(argv[4]);
  struct Draw { std::string kind, place; id<MTLRenderPipelineState> state; };
  std::vector<Draw> draws; bool depth = false, writes = false;
  for (int i = 5; i < argc; ++i) {
    const std::string s = argv[i]; const auto colon = s.find(':');
    if (s == "depth" || s == "depth-write") { depth = true; writes = s != "depth"; continue; }
    draws.push_back({s.substr(0, colon), colon == s.npos ? "part" : s.substr(colon + 1), nil});
  }
  id<MTLDevice> gpu = MTLCreateSystemDefaultDevice(); id<MTLCommandQueue> queue = [gpu newCommandQueue]; NSError *error = nil;
  id<MTLLibrary> library = [gpu newLibraryWithSource:Source options:nil error:&error]; require(library, error);
  const auto pipeline = [&](NSString *fragment, MTLPixelFormat to, bool deep, const std::string &blend) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new]; NSError *e = nil;
    d.vertexFunction = [library newFunctionWithName:@"full"];
    if (fragment) d.fragmentFunction = [library newFunctionWithName:fragment];
    auto a = d.colorAttachments[0]; a.pixelFormat = to;
    if (blend == "over" || blend == "one" || blend == "add" || blend == "zero") {
      a.blendingEnabled = YES;
      a.sourceRGBBlendFactor = a.sourceAlphaBlendFactor = blend == "add" ? MTLBlendFactorOne : blend == "zero" ? MTLBlendFactorZero : MTLBlendFactorSourceAlpha;
      a.destinationRGBBlendFactor = a.destinationAlphaBlendFactor = blend == "add" || blend == "zero" ? MTLBlendFactorOne : MTLBlendFactorOneMinusSourceAlpha;
    }
    if (deep) d.depthAttachmentPixelFormat = d.stencilAttachmentPixelFormat = deepFormat;
    id<MTLRenderPipelineState> s = [gpu newRenderPipelineStateWithDescriptor:d error:&e]; require(s, e);
    return s;
  };
  for (Draw &d : draws) d.state = pipeline(d.kind == "one" ? @"solid" : d.kind == "fetch" ? @"fetch" : @"paint", format, depth, d.kind);
  id<MTLRenderPipelineState> look = pipeline(@"look", MTLPixelFormatRGBA32Uint, false, ""), lookDeep = pipeline(@"deep", MTLPixelFormatRGBA32Uint, false, ""),
                             layers = pipeline(nil, MTLPixelFormatInvalid, true, "");
  id<MTLComputePipelineState> check = [gpu newComputePipelineStateWithFunction:[library newFunctionWithName:@"check"] error:&error],
                              checkDeep = [gpu newComputePipelineStateWithFunction:[library newFunctionWithName:@"checkDeep"] error:&error];
  const auto rule = [&](MTLCompareFunction f, bool write) {
    MTLDepthStencilDescriptor *d = [MTLDepthStencilDescriptor new]; d.depthCompareFunction = f; d.depthWriteEnabled = write;
    return [gpu newDepthStencilStateWithDescriptor:d];
  };
  id<MTLDepthStencilState> always = rule(MTLCompareFunctionAlways, true), test = rule(MTLCompareFunctionLessEqual, false);
  const auto texture = [&](MTLPixelFormat f, bool viewable) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:W height:H mipmapped:NO];
    d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | (viewable ? MTLTextureUsagePixelFormatView : 0);
    return [gpu newTextureWithDescriptor:d];
  };
  struct Plane { id<MTLTexture> made, soon; id<MTLBuffer> bad, seen; unsigned wrong = 0; };
  const auto plane = [&](MTLPixelFormat f) {
    return Plane{texture(f, view), texture(MTLPixelFormatRGBA32Uint, false), [gpu newBufferWithLength:4 options:MTLResourceStorageModeShared],
                 [gpu newBufferWithLength:16 options:MTLResourceStorageModeShared]};
  };
  struct Pair { Plane color, deep; }; std::vector<Pair> pairs;
  for (unsigned i = 0; i < Pairs; ++i) pairs.push_back({plane(format), depth ? plane(deepFormat) : Plane{}});

  unsigned wrong[2]{}; std::map<std::string, unsigned> values;
  for (unsigned round = 0; round < rounds; ++round) @autoreleasepool {
    id<MTLCommandBuffer> c = [queue commandBuffer];
    const auto attach = [&](MTLRenderPassDescriptor *d, id<MTLTexture> t, MTLLoadAction action) {
      d.depthAttachment.texture = d.stencilAttachment.texture = t; d.depthAttachment.loadAction = d.stencilAttachment.loadAction = action;
      d.depthAttachment.storeAction = d.stencilAttachment.storeAction = MTLStoreActionStore;
    };
    const auto put = [&](id<MTLRenderCommandEncoder> e, id<MTLRenderPipelineState> s, const std::string &place) {
      unsigned w = 40 + rnd(W - 40), h = 40 + rnd(H - 40), x = rnd(W - w + 1), y = rnd(H - h + 1);
      if (place == "whole") { x = y = 0; w = W; h = H; }
      if (place == "block") { x &= ~15u; y &= ~15u; w &= ~15u; h &= ~15u; }
      const float z = (1 + rnd(60000)) / 65536.f; const unsigned seed = rnd(1u << 30);
      [e setRenderPipelineState:s]; [e setScissorRect:{x, y, w, h}]; [e setVertexBytes:&z length:4 atIndex:1]; [e setFragmentBytes:&seed length:4 atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    };
    for (Pair &p : pairs) {
      if (depth && (writes || round % 16 == 0)) { // a new depth picture, with Metal's own tiles
        MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor]; attach(d, p.deep.made, MTLLoadActionClear);
        id<MTLRenderCommandEncoder> e = [c renderCommandEncoderWithDescriptor:d]; [e setDepthStencilState:always];
        for (int i = 0; i < 6; ++i) put(e, layers, "part");
        [e endEncoding];
      }
      MTLRenderPassDescriptor *d = [MTLRenderPassDescriptor renderPassDescriptor];
      d.colorAttachments[0].texture = p.color.made; d.colorAttachments[0].loadAction = load; d.colorAttachments[0].storeAction = MTLStoreActionStore;
      d.colorAttachments[0].clearColor = MTLClearColorMake(rnd(100) * .01, .2, .3, .4);
      if (depth) attach(d, p.deep.made, MTLLoadActionLoad);
      if (tile) { d.tileWidth = tile; d.tileHeight = tall; }
      id<MTLRenderCommandEncoder> e = [c renderCommandEncoderWithDescriptor:d];
      if (depth) [e setDepthStencilState:writes ? always : test];
      for (const Draw &draw : draws) put(e, draw.state, draw.place);
      [e endEncoding];
      for (Plane *t : {&p.color, &p.deep}) if (t->made) {
        MTLRenderPassDescriptor *r = [MTLRenderPassDescriptor renderPassDescriptor];
        r.colorAttachments[0].texture = t->soon; r.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> reader = [c renderCommandEncoderWithDescriptor:r]; [reader setFragmentTexture:t->made atIndex:0];
        put(reader, t == &p.color ? look : lookDeep, "whole"); [reader endEncoding];
      }
    }
    [c commit]; [c waitUntilCompleted]; require(c.error ? nil : c, c.error);
    c = [queue commandBuffer];
    for (Pair &p : pairs) for (Plane *t : {&p.color, &p.deep}) if (t->made) {
      *(unsigned *)t->bad.contents = 0;
      id<MTLComputeCommandEncoder> e = [c computeCommandEncoder]; [e setComputePipelineState:t == &p.color ? check : checkDeep];
      [e setTexture:t->soon atIndex:0]; [e setTexture:t->made atIndex:1]; [e setBuffer:t->bad offset:0 atIndex:0]; [e setBuffer:t->seen offset:0 atIndex:1];
      [e dispatchThreads:{W, H, 1} threadsPerThreadgroup:{16, 16, 1}]; [e endEncoding];
    }
    [c commit]; [c waitUntilCompleted];
    for (Pair &p : pairs) for (Plane *t : {&p.color, &p.deep}) if (t->made && *(unsigned *)t->bad.contents) {
      ++wrong[t == &p.deep];
      const unsigned *v = (const unsigned *)t->seen.contents; char text[48];
      std::snprintf(text, sizeof text, "%08x %08x %08x %08x", v[0], v[1], v[2], v[3]); ++values[text];
    }
  }
  std::string most; unsigned count = 0;
  for (auto &[text, n] : values) if (n > count) { most = text; count = n; }
  std::printf("READ %u color %u depth %u most %u %s\n", rounds * Pairs, wrong[0], wrong[1], count, most.c_str());
} }
