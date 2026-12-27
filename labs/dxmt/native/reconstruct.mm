#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>
// Test the generated MSL used by both Wine and the isolated native probe.
#include "dxmt_command.h"
namespace {
constexpr unsigned W = 3008, H = 1692, X = 2432, Y = 1368;
static id<MTLDevice> gpu;
static id<MTLCommandQueue> q;
static id<MTLTexture> target, lower, full;
enum { Native, Nearest, Linear, Cubic, Stable, ModeCount };
static id<MTLRenderPipelineState> pso[ModeCount];
static void require(bool b, const char *what, NSError *err = nil) {
  if (!b) {
    fprintf(stderr, "failed %s %s\n", what, err ? err.localizedDescription.UTF8String : "");
    exit(2);
  }
}
static void init() {
  gpu = MTLCreateSystemDefaultDevice();
  require(gpu != nil, "device");
  q = [gpu newCommandQueue];
  require(q != nil, "queue");
  auto make = [&](unsigned w, unsigned h, MTLTextureUsage flags) {
    auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                width:w
                                                               height:h
                                                            mipmapped:NO];
    d.usage = flags;
    d.storageMode = MTLStorageModeShared;
    auto r = [gpu newTextureWithDescriptor:d];
    require(r != nil, "texture");
    return r;
  };
  target = make(W, H, MTLTextureUsageRenderTarget);
  lower = make(X, Y, MTLTextureUsageShaderRead);
  full = make(W, H, MTLTextureUsageShaderRead);
  NSError *e = nil;
  MTLCompileOptions *opts = [MTLCompileOptions new];
  opts.languageVersion = MTLLanguageVersion3_1;
  NSString *s = [NSString stringWithUTF8String:dxmt_command];

  auto l = [gpu newLibraryWithSource:s options:opts error:&e];
  require(l != nil, "MSL", e);
  for (int i = 0; i < ModeCount; i++) {
    auto d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [l newFunctionWithName:@"vs_present_quad"];
    auto vals = [MTLFunctionConstantValues new];
    for (unsigned j = 0; j < 9; j++) {
      bool b = (j == 0 && i == Native) || (j == 6 && i >= Cubic) ||
               (j == 7 && i >= Linear) || (j == 8 && i == Stable);
      [vals setConstantValue:&b type:MTLDataTypeBool atIndex:0x100 + j];
    }
    d.fragmentFunction = [l newFunctionWithName:@"fs_present_quad" constantValues:vals error:&e];
    require(d.fragmentFunction != nil, "fragment", e);
    d.colorAttachments[0].pixelFormat = target.pixelFormat;
    pso[i] = [gpu newRenderPipelineStateWithDescriptor:d error:&e];
    require(pso[i] != nil, "pso", e);
  }
}
static double draw(unsigned mode, unsigned copies = 1) {
  @autoreleasepool {
    auto c = [q commandBuffer];
    float values[] = {1.f, 1.f, 1.f};
    auto d = [MTLRenderPassDescriptor renderPassDescriptor];
    auto a = d.colorAttachments[0];
    a.texture = target;
    a.loadAction = MTLLoadActionDontCare;
    a.storeAction = MTLStoreActionStore;
    for (unsigned i = 0; i < copies; i++) {
      auto en = [c renderCommandEncoderWithDescriptor:d];
      require(en != nil, "encoder");
      [en setRenderPipelineState:pso[mode]];
      [en setFragmentBytes:values length:sizeof(values) atIndex:0];
      [en setFragmentTexture:mode ? lower : full atIndex:0];
      [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [en endEncoding];
    }
    [c commit];
    [c waitUntilCompleted];
    require(c.status == MTLCommandBufferStatusCompleted, "draw", c.error);
    return (c.GPUEndTime - c.GPUStartTime) * 1e6 / double(copies);
  }
}
// The same shapes are sampled on two different grids. RMSE is diagnostic.
// Exact native copies, constant colors, alpha and local ranges are hard checks.
std::vector<unsigned> scene(unsigned w, unsigned h, int mode) {
  std::vector<unsigned> p(w * h);
  for (unsigned j = 0; j < h; j++)
    for (unsigned i = 0; i < w; i++) {
      double x = (i + .5) / w, y = (j + .5) / h;
      double tone = .44 + .12 * sin(1850. * x + 27. * y) + .06 * sin(4500. * y - 2400. * x) +
                    .1 * sin(310. * x + 1230. * y);
      if (mode == 1)
        tone = (int((x + .22 * y) * 70) & 1) ? .86 : .095;
      if (mode == 2)
        tone = (int(211 * x + 132 * y) % 7 < 2) ? .36 : .39;
      if (mode == 3)
        tone = .317;
      if (mode == 4)
        tone = ((unsigned((i + .5) * X / w)) % 13 == 3) ? .86 : .125;
      if (mode == 5)
        tone = .06 + .88 * std::min(1., std::max(0., 0.5 + sin(550. * x) * 2.));
      if (mode == 6)
        tone = .45 + .39 * sin(5000. * x + 3049. * y);
      if (mode == 7)
        tone = .45 + .39 * sin(3300. * x) * cos(3100. * y);
      auto c = unsigned(std::round(tone * 255));
      p[j * w + i] = 0xff000000 | (c << 16) | ((250 - c) << 8) | (c >> 1);
    }
  return p;
}
void validate(int m) {
  std::vector<unsigned> ref = scene(W, H, m), src = scene(X, Y, m), out(W * H);
  [full replaceRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0 withBytes:ref.data() bytesPerRow:W * 4];
  [lower replaceRegion:MTLRegionMake2D(0, 0, X, Y) mipmapLevel:0 withBytes:src.data() bytesPerRow:X * 4];
  for (unsigned mode = Native; mode < ModeCount; ++mode) {
    draw(mode);
    [target getBytes:out.data() bytesPerRow:4 * W fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
    double ripple = 0;
    unsigned long long mse = 0, overshoot = 0, alpha = 0;
    for (unsigned y = 0; y < H; y++)
      for (unsigned x = 0; x < W; x++) {
        unsigned z = y * W + x;
        signed d = int((out[z] >> 16) & 255) - int((ref[z] >> 16) & 255);
        mse += d * d;
        alpha += out[z] >> 24 != 255;
        if (mode >= Cubic) {
          int i = floor((x + .5) * X / W - .5), j = floor((y + .5) * Y / H - .5);
          unsigned a = std::clamp(i, 0, int(X) - 1), b = std::clamp(i + 1, 0, int(X) - 1),
                   c = std::clamp(j, 0, int(Y) - 1) * X, e = std::clamp(j + 1, 0, int(Y) - 1) * X;
          for (unsigned u : {0, 8, 16}) {
            auto rgb = [&](int k) { return (src[k] >> u) & 255; };
            auto range = std::minmax({rgb(a + c), rgb(a + e), rgb(b + c), rgb(b + e)});
            auto val = (out[z] >> u) & 255;
            overshoot += val > range.second || val < range.first;
          }
        }
      }
    if (mode == Native)
      require(out == ref, "native equality");
    if (m == 3)
      require(out == ref, "constant color");
    if (m == 4 && mode >= Cubic)
      for (unsigned i = 0; i < W; i++) {
        int lo = 255, hi = 0;
        for (unsigned j = 0; j < 92; j++) {
          int g = (out[j * W + i] >> 16) & 255;
          lo = std::min(lo, g);
          hi = std::max(hi, g);
        }
        ripple = std::max(ripple, double(hi - lo));
      }
    if (m == 4 && mode >= Cubic) {
      printf("ripple=%g\n", ripple);
      require(ripple <= 1, "vertical line modulation");
    }
    printf("image=%d mode=%u rmse=%.4f overshoot=%llu alpha=%llu\n", m, mode, sqrt(double(mse) / out.size()),
           overshoot, alpha);
    require(!overshoot && !alpha, "bounds");
  }
}
double med(std::vector<double> &v) {
  std::sort(v.begin(), v.end());
  return v[v.size() / 2];
}
} // namespace
int main() {
  @autoreleasepool {
    init();
    for (int m : {3, 1, 2, 0, 4, 5, 6, 7})
      validate(m);
    // Alternate order after three warmups. Each timed sample uses seven draws.
    for (unsigned mode = Nearest; mode < ModeCount; ++mode) {
      std::vector<double> t[2], diff;
      for (int k = -3; k < 25; k++) {
        double dt = 0;
        for (unsigned v : {0u, 1u, 1u, 0u}) {
          auto idx = v ^ (k & 1);
          auto d = draw(idx ? mode : 0, 7);
          dt += (idx ? 1 : -1) * d * .5;
          if (k >= 0)
            t[idx].push_back(d);
        }
        if (k >= 0)
          diff.push_back(dt);
      }
      printf("us mode=%u full=%.2f resized=%.2f paired=%.2f\n", mode, med(t[0]), med(t[1]), med(diff));
    }
  }
}
