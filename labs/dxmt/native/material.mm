// Translate the same DXIL twice with one renderer feature changed.
// Supply the descriptor layout used by the Windows bridge from native Metal.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include "airconv_public.h"
#include <algorithm>
#include <array>
#include <cstdint>
#include <cmath>
#include <cstdio>
#include <vector>
#include <cstring>
constexpr unsigned W = 3016, H = 1702, T = 1024;
static id<MTLDevice> gpu;
static id<MTLCommandQueue> q;
static id<MTLFunction> vertex;
static id<MTLTexture> outRT[2], samples[3];
static id<MTLBuffer> coeff, rows, params, srvs[2], samps; // The second table is for near zeros.
static id<MTLSamplerState> linearRepeat;
static const MTLPixelFormat formats[] = {MTLPixelFormatRG11B10Float, MTLPixelFormatRGBA8Unorm};
struct Record {
  uint64_t ptr, len, third, fourth;
};
constexpr size_t zeroBytes = 2048, poisonBytes = 64;
// Structured data as the driver allocates it, with zeros for one record of the
// largest legal stride behind it. Poison follows them.
static id<MTLBuffer> padded(const void *data, size_t length) {
  auto b = [gpu newBufferWithLength:length + zeroBytes + poisonBytes options:MTLResourceStorageModeShared];
  if (!b || !b.gpuAddress || length % 4)
    return nil;
  memcpy(b.contents, data, length);
  memset((char *)b.contents + length, 0, zeroBytes);
  memset((char *)b.contents + length + zeroBytes, 0xab, poisonBytes);
  return b;
}
static Record structured(id<MTLBuffer> b, size_t offset, size_t length) {
  return {b.gpuAddress + offset, length, 0, (b.length - zeroBytes - poisonBytes - offset) / 4};
}
// Zeros for one record of the largest legal stride follow the table. Poison
// after them exposes a read that runs past the end. As in the driver, the
// fourth word leads to them. For near zeros it is the distance to those behind
// the buffer, from the start in the third word. That is the pointer again, or
// for a null view the zeros after the table.
template <unsigned long N> static id<MTLBuffer> makeTable(Record (&table)[N], bool near = false) {
  auto buf = [gpu newBufferWithLength:sizeof(table) + zeroBytes + poisonBytes options:MTLResourceStorageModeShared];
  if (!buf || !buf.gpuAddress)
    return nil;
  auto *dest = (Record *)buf.contents;
  memcpy(dest, table, sizeof(table));
  memset(dest + N, 0, zeroBytes);
  memset((char *)(dest + N) + zeroBytes, 0xab, poisonBytes);
  for (unsigned k = 0; k < N; k++)
    if (near)
      dest[k].third = table[k].fourth ? table[k].ptr : buf.gpuAddress + sizeof(table);
    else
      dest[k].fourth = buf.gpuAddress + sizeof(table);
  return buf;
}
struct Root {
  float grid[4];
  uint32_t mode[4];
  uint64_t srvs, samps, cbv;
};
static_assert(sizeof(Root) == 56);
static_assert(sizeof(Record) == 32);
static void check(bool ok, const char *what, NSError *e = nil) {
  if (!ok) {
    fprintf(stderr, "failed %s %s\n", what, e ? e.localizedDescription.UTF8String : "");
    exit(2);
  }
}
static void converted(int rc, sm50_error_t e) {
  if (!rc)
    return;
  char msg[2048] = {};
  if (e)
    SM50GetErrorMessage(e, msg, sizeof(msg));
  fprintf(stderr, "failed conversion %d %.2000s\n", rc, msg);
  exit(3);
}
static NSData *readShader(NSString *base, NSString *ext) {
  NSData *b = [NSData dataWithContentsOfFile:[base stringByAppendingPathExtension:ext]];
  check(b.length >= 44 && b.length <= 1 << 20 && memcmp(b.bytes, "DXBC", 4) == 0, "shader file");
  return b;
}
static id<MTLFunction> translate(NSString *base, uint32_t flags, bool words, NSData **capture = nullptr) {
  const char *name = "ps_material";
  auto bin = readShader(base, @"bin"), rs = readShader(base, @"sig");
  sm50_shader_t s = nullptr;
  sm50_error_t err = nullptr;
  MTL_SHADER_REFLECTION ref{};
  int rc = SM50Initialize(bin.bytes, bin.length, &s, &ref, &err);
  converted(rc, err);
  SM50_SHADER_COMMON_DATA common{nullptr, SM50_SHADER_COMMON, SM50_SHADER_METAL_310, {}};
  common.flags = SM50_SHADER_FLAG(flags);
  SM50_SHADER_PSO_PIXEL_SHADER_DATA ps{&common,
                                       SM50_SHADER_PSO_PIXEL_SHADER,
                                       ~0u,
                                       false,
                                       false,
                                       0,
                                       {uint32_t(formats[0]), uint32_t(formats[1])}};
  if (words) {
    ps.pixel_formats[0] = MTLPixelFormatRGBA32Uint;
    ps.pixel_formats[1] = 0;
  }
  SM50_SHADER_ROOT_SIGNATURE_DATA sig{&ps, SM50_SHADER_ROOT_SIGNATURE, rs.bytes, rs.length};
  sm50_bitcode_t obj = nullptr;
  rc = SM50Compile(s, (SM50_SHADER_COMPILATION_ARGUMENT_DATA *)&sig, name, &obj, &err);
  converted(rc, err);
  SM50_COMPILED_BITCODE bits{};
  SM50GetCompiledBitcode(obj, &bits);
  check(bits.Size > 64 && bits.Data, "AIR bytes");
  char entry[64], counts[1536];
  check(!SM50CountShader(bits.Data, bits.Size / 2, entry, sizeof(entry), counts, sizeof(counts)) &&
            !SM50CountShader(bits.Data, bits.Size, entry, sizeof(entry), counts, 40),
        "counts of half a library");
  check(SM50CountShader(bits.Data, bits.Size, entry, sizeof(entry), counts, sizeof(counts)) && !strcmp(entry, name),
        "counts");
  printf("COUNTS %s\n", counts);
  if (capture)
    *capture = [NSData dataWithBytes:bits.Data length:bits.Size];
  auto data = dispatch_data_create(bits.Data, bits.Size, nullptr, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
  printf("strategy %s, %llu bytes\n",
         flags & SM50_SHADER_FLAG_SRV_NEAR_ZERO    ? "near"
         : flags & SM50_SHADER_FLAG_SRV_RECORD_ROW ? "records"
         : flags & SM50_SHADER_FLAG_QUAD_EXIT    ? "quads"
         : flags & SM50_SHADER_FLAG_PIXEL_LOOPS  ? "expanded"
         : flags & SM50_SHADER_FLAG_SRV_ZERO_ROW ? "groups"
                                                 : "base",
         (unsigned long long)bits.Size);
  SM50DestroyBitcode(obj);
  SM50Destroy(s);
  NSError *e = nil;
  auto lib = [gpu newLibraryWithData:data error:&e];
  check(lib != nil, "AIR library", e);
  auto fn = [lib newFunctionWithName:[NSString stringWithUTF8String:name]];
  check(fn != nil, "fragment");
  return fn;
}
static id<MTLRenderPipelineState> pipeline(NSString *base, bool grouped, bool words = false, bool loops = false,
                                           NSData **capture = nullptr, bool quads = false, bool records = false,
                                           bool near = false, bool fused = false) {
  const uint32_t flags = (grouped ? SM50_SHADER_FLAG_SRV_ZERO_ROW : 0) | (loops ? SM50_SHADER_FLAG_PIXEL_LOOPS : 0) |
                         (quads ? SM50_SHADER_FLAG_QUAD_EXIT : 0) | (records ? SM50_SHADER_FLAG_SRV_RECORD_ROW : 0) |
                         (near ? SM50_SHADER_FLAG_SRV_NEAR_ZERO : 0) | (fused ? SM50_SHADER_FLAG_FUSED_MAD : 0);
  NSError *e = nil;
  auto d = [MTLRenderPipelineDescriptor new];
  if ([base isEqualToString:@"depth"])
    d.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
  d.vertexFunction = vertex;
  d.fragmentFunction = translate(base, flags, words, capture);
  d.supportIndirectCommandBuffers = YES;
  for (int i = 0; i < 2; i++)
    d.colorAttachments[i].pixelFormat = !words ? formats[i] : i ? MTLPixelFormatInvalid : MTLPixelFormatRGBA32Uint;
  auto p = [gpu newRenderPipelineStateWithDescriptor:d error:&e];
  check(p != nil, "PSO", e);
  return p;
}
static uint32_t next32() {
  static uint32_t v = 48313;
  v ^= v << 13;
  v ^= v >> 17;
  v ^= v << 5;
  return v;
}
static id<MTLBuffer> populate(unsigned count) {
  std::vector<float> values(count);
  for (auto &x : values)
    x = (next32() >> 8) * 0x1p-24f;
  auto b = padded(values.data(), values.size() * 4);
  check(b != nil, "buffer");
  return b;
}
static void setup() {
  gpu = MTLCreateSystemDefaultDevice();
  q = [gpu newCommandQueue];
  check(gpu && q, "gpu");
  NSError *err = nil;
  auto v = [gpu
      newLibraryWithSource:
          @"#include <metal_stdlib>\nusing namespace metal;\n"
           "vertex float4 vs(uint i [[vertex_id]]) { return float4(i==1?3.f:-1.f,i==2?3.f:-1.f,.5f,1.f); }"
                   options:nil
                     error:&err];
  check(v != nil, "vertex", err);
  vertex = [v newFunctionWithName:@"vs"];
  for (int i = 0; i < 2; i++) {
    auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:formats[i]
                                                                width:W
                                                               height:H
                                                            mipmapped:NO];
    d.storageMode = MTLStorageModeShared;
    d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    outRT[i] = [gpu newTextureWithDescriptor:d];
    check(outRT[i] != nil, "rt");
  }
  auto sd = [MTLSamplerDescriptor new];
  sd.supportArgumentBuffers = YES;
  sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
  sd.sAddressMode = sd.tAddressMode = MTLSamplerAddressModeRepeat;
  linearRepeat = [gpu newSamplerStateWithDescriptor:sd];
  check(linearRepeat != nil, "sampler");
  Record sampler{linearRepeat.gpuResourceID._impl, linearRepeat.gpuResourceID._impl, 0, 0};
  samps = [gpu newBufferWithBytes:&sampler length:sizeof(sampler) options:MTLResourceStorageModeShared];
  Record records[5]{};
  for (int i = 0; i < 3; i++) {
    auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                width:T
                                                               height:T
                                                            mipmapped:NO];
    d.storageMode = MTLStorageModeShared;
    d.usage = MTLTextureUsageShaderRead;
    samples[i] = [gpu newTextureWithDescriptor:d];
    check(samples[i] != nil, "sample");
    std::vector<uint32_t> tex(T * T);
    for (auto &c : tex)
      c = next32();
    [samples[i] replaceRegion:MTLRegionMake2D(0, 0, T, T)
                  mipmapLevel:0
                    withBytes:tex.data()
                  bytesPerRow:4 * T];
    records[i].ptr = samples[i].gpuResourceID._impl;
  }
  coeff = populate(1024 * 4);
  rows = populate(1024 * 3);
  params = populate(128 * 4);
  records[3] = structured(coeff, 0, 1024 * 4 * 4);
  records[4] = structured(rows, 0, 1024 * 3 * 4);
  for (int i = 0; i < 2; i++)
    srvs[i] = makeTable(records, i);
  check(srvs[0] && srvs[1] && samps, "descriptor tables");
}
static double measure(id<MTLRenderPipelineState> p, int mode, int steps, unsigned seed = 3, bool near = false) {
  @autoreleasepool {
    auto cb = [q commandBuffer];
    auto desc = [MTLRenderPassDescriptor renderPassDescriptor];
    for (int i = 0; i < 2; i++) {
      auto c = desc.colorAttachments[i];
      c.texture = outRT[i];
      c.loadAction = MTLLoadActionClear;
      c.storeAction = MTLStoreActionStore;
      c.clearColor = MTLClearColorMake(0, 0, 0, 0);
    }
    float thresholds[][3] = {{0, 0, 0}, {.26f, .42f, .42f}, {.64f, .455f, .445f}};
    auto th = thresholds[mode];
    float rate = mode == 2 ? .18f : 1.f;
    Root root{{rate / W, rate / H, th[0], .5f},
              {seed, 11u, 0, 0},
              srvs[near].gpuAddress,
              samps.gpuAddress,
              params.gpuAddress};
    memcpy(root.mode + 2, th + 1, 8);
    id<MTLResource> inputs[] = {srvs[near], samps, coeff, rows, params, samples[0], samples[1], samples[2]};
    for (int i = 0; i < steps; i++) {
      auto enc = [cb renderCommandEncoderWithDescriptor:desc];
      [enc setRenderPipelineState:p];
      [enc useResources:inputs count:8 usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
      [enc setFragmentBytes:&root length:sizeof(root) atIndex:0];
      [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [enc endEncoding];
    }
    [cb commit];
    [cb waitUntilCompleted];
    check(cb.status == MTLCommandBufferStatusCompleted && cb.GPUEndTime > cb.GPUStartTime, "gpu draw",
          cb.error);
    return (cb.GPUEndTime - cb.GPUStartTime) * 1e6 / steps;
  }
}
static unsigned farthest, flipped; // Of all images: the largest step of a channel, and pixels that appeared or vanished.
static unsigned compare(int mode, int variant) {
  static std::vector<uint32_t> ref[2];
  unsigned errors = 0;
  for (int i = 0; i < 2; i++) {
    std::vector<uint32_t> data(W * H);
    [outRT[i] getBytes:data.data() bytesPerRow:4 * W fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
    unsigned touched = 0, bad = 0, coverage = 0, worst = 0;
    uint64_t sum = 0;
    for (unsigned j = 0; j < W * H; j++) {
      touched += data[j] != 0;
      sum += data[j];
      if (variant && ref[i][j] != data[j]) {
        bad++;
        coverage += (data[j] == 0) != (ref[i][j] == 0);
        unsigned shift = 0;
        for (unsigned c = 0; c < (i ? 4u : 3u); c++) {
          unsigned bits = i ? 8 : (c < 2 ? 11 : 10), mask = (1u << bits) - 1;
          int l = (ref[i][j] >> shift) & mask, r = (data[j] >> shift) & mask;
          worst = std::max(worst, unsigned(abs(l - r)));
          shift += bits;
        }
      }
    }
    printf("mask=%d v=%d rt=%d touched=%u sum=%016llx errors=%u max-step=%u coverage=%u\n", mode, variant,
           i, touched, (unsigned long long)sum, bad, worst, coverage);
    if (!variant)
      ref[i].swap(data);
    check(touched > 0, "blank frame");
    farthest = std::max(farthest, worst);
    flipped += coverage;
    errors += bad;
  }
  return errors;
}
static double median(std::vector<double> &v) {
  std::sort(v.begin(), v.end());
  return .5 * (v[(v.size() - 1) / 2] + v[v.size() / 2]);
}
#include "views.hpp"
#include "edges.hpp"
#include "rows.hpp"
#include "overlap.hpp"
int main(int argc, char **argv) {
  @autoreleasepool {
    setbuf(stdout, nullptr);
    check(argc == 2 || (argc == 3 && !strcmp(argv[2], "--time")), "expected fixture [--time]");
    setup();
    NSString *name = [NSString stringWithUTF8String:argv[1]];
    printf("device=%s fixture=%s\n", gpu.name.UTF8String, argv[1]);
    if ([name isEqualToString:@"bounds"] || [name isEqualToString:@"sparse"])
      return verifyViews(name);
    if ([@[@"edges", @"wave", @"depth", @"early"] containsObject:name])
      return verifyEdges(name);
    if ([name isEqualToString:@"rows"])
      return verifyRows(name);
    if ([name hasPrefix:@"overlap"] || [name hasPrefix:@"forward"])
      return verifyOverlap(name, argc == 3);
    if ([name isEqualToString:@"short"]) {
      // No record here is longer than 32 bytes, so nothing may change. The
      // new flag must also do nothing unless grouped reads are enabled.
      NSData *out[4]{};
      for (int i = 0; i < 4; i++) {
        NSData *air = nil;
        pipeline(name, i > 1, false, false, &air, false, i & 1);
        out[i] = air;
      }
      check([out[0] isEqualToData:out[1]] && [out[2] isEqualToData:out[3]], "short records changed AIR");
      check(![out[0] isEqualToData:out[2]], "grouped reads missing");
      NSData *air = nil;
      pipeline(name, false, false, false, &air, false, false, true);
      check([out[0] isEqualToData:air], "near zeros need grouped reads");
      return 0;
    }
    check([@[ @"layer", @"strict", @"records", @"records-strict", @"stress", @"loop", @"loop-strict",
              @"loop-eight", @"loop-nine", @"loop-varying", @"loop-fixed", @"loop-even",
              @"quad", @"quad-strict", @"quad-records", @"quad-loop", @"whole", @"whole-strict",
              @"near", @"near-strict", @"near-short", @"near-loop", @"fused", @"fused-strict" ]
              containsObject:name], "unknown fixture");
    bool loops = [name hasPrefix:@"loop"];
    bool quads = [name hasPrefix:@"quad"];
    bool whole = [name hasPrefix:@"whole"]; // Grouped reads and quad exits in both arms.
    bool near = [name hasPrefix:@"near"]; // The same, with another way to read zeros.
    bool fused = [name hasPrefix:@"fused"]; // Grouped reads and quad exits in both arms, and other rounding in one.
    bool fixed = [name isEqualToString:@"loop-fixed"];
    bool even = [name isEqualToString:@"loop-even"];
    bool skipped = [name isEqualToString:@"loop-eight"] || fixed || even;
    unsigned start = [name isEqualToString:@"loop-eight"] ? 1 : [name isEqualToString:@"loop-nine"] ? 2 : 4;
    NSData *baseline = nil, *candidate = nil;
    id<MTLRenderPipelineState> p[] = {
        pipeline(name, loops || quads || whole || near || fused, false, false, &baseline, whole || near || fused),
        pipeline(name, true, false, loops, &candidate, quads || whole || near || fused, whole, near, fused)};
    // With -Gis every mad() is precise, so the option must do nothing.
    if (fused)
      check([baseline isEqualToData:candidate] == [name hasSuffix:@"strict"], "precise mad() or ordinary mad()");
    if (skipped)
      check([baseline isEqualToData:candidate], "skipped loop changed AIR");
    unsigned errors = 0;
    for (unsigned i = 0; i < (loops && !fixed ? 8u : 1u); i++) {
      unsigned seed = loops ? (even ? 2 * i : i) : 3;
      if (loops)
        printf("%s=%u\n", [name isEqualToString:@"loop-varying"] ? "phase" : "iterations",
               [name isEqualToString:@"loop-varying"] ? i : fixed ? 12 : seed + start);
      for (int m = 0; m < 3; m++)
        for (int r : {0, 1}) {
          measure(p[r], m, 1, seed, near && r);
          errors += compare(m, r);
        }
    }
    if (fused && errors) {
      printf("FUSED values=%u farthest=%u flipped=%u\n", errors, farthest, flipped);
      check(farthest <= 1 && !flipped, "more than rounding");
    } else
      check(errors == 0, "image mismatch");
    if (argc != 3)
      return 0;
    for (int m = 0; m < 3; m++) {
      std::vector<double> data[2], deltas;
      // Two warmups, then 12 blocks alternating ABBA and BAAB. Each
      // measurement covers three GPU draws and excludes CPU readback.
      for (int rep = -2; rep < 12; rep++) {
        double interval = 0;
        for (int k : {0, 1, 1, 0}) {
          int v = k ^ (rep & 1);
          auto us = measure(p[v], m, 3, 3, near && v);
          if (rep >= 0)
            data[v].push_back(us);
          interval += (v ? -1 : 1) * us * .5;
        }
        if (rep >= 0)
          deltas.push_back(interval);
      }
      double med = median(deltas);
      printf("mask=%d baseline=%.2f candidate=%.2f saved=%.2f [%.2f,%.2f] us\n", m, median(data[0]),
             median(data[1]), med, deltas[3], deltas[9]);
    }
  }
  return 0;
}
