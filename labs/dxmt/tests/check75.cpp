// Runs the applied renderer's labZeroAlpha on every blend state. Where it says yes, a pixel without alpha must leave
// the target alone for any color. check75.py extracts rule.inc from the patched source.
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <windows.h>
#include <d3d12.h>
#include "rule.inc"

static void require(bool good, const char *what) {
  if (!good) { std::printf("FAIL %s\n", what); std::exit(1); }
}
struct Color { double v[4]; };
static const D3D12_BLEND factors[] = {
    D3D12_BLEND_ZERO, D3D12_BLEND_ONE, D3D12_BLEND_SRC_COLOR, D3D12_BLEND_INV_SRC_COLOR, D3D12_BLEND_SRC_ALPHA, D3D12_BLEND_INV_SRC_ALPHA,
    D3D12_BLEND_DEST_ALPHA, D3D12_BLEND_INV_DEST_ALPHA, D3D12_BLEND_DEST_COLOR, D3D12_BLEND_INV_DEST_COLOR, D3D12_BLEND_SRC_ALPHA_SAT,
    D3D12_BLEND_BLEND_FACTOR, D3D12_BLEND_INV_BLEND_FACTOR, D3D12_BLEND_SRC1_COLOR, D3D12_BLEND_INV_SRC1_COLOR, D3D12_BLEND_SRC1_ALPHA, D3D12_BLEND_INV_SRC1_ALPHA};
static const D3D12_BLEND_OP ops[] = {D3D12_BLEND_OP_ADD, D3D12_BLEND_OP_SUBTRACT, D3D12_BLEND_OP_REV_SUBTRACT, D3D12_BLEND_OP_MIN, D3D12_BLEND_OP_MAX};
static double factor(D3D12_BLEND f, int c, const Color &s, const Color &s1, const Color &d) {
  constexpr double fixed = .3;
  switch (f) {
  case D3D12_BLEND_ZERO: return 0;
  case D3D12_BLEND_ONE: return 1;
  case D3D12_BLEND_SRC_COLOR: return s.v[c];
  case D3D12_BLEND_INV_SRC_COLOR: return 1 - s.v[c];
  case D3D12_BLEND_SRC_ALPHA: return s.v[3];
  case D3D12_BLEND_INV_SRC_ALPHA: return 1 - s.v[3];
  case D3D12_BLEND_DEST_ALPHA: return d.v[3];
  case D3D12_BLEND_INV_DEST_ALPHA: return 1 - d.v[3];
  case D3D12_BLEND_DEST_COLOR: return d.v[c];
  case D3D12_BLEND_INV_DEST_COLOR: return 1 - d.v[c];
  case D3D12_BLEND_SRC_ALPHA_SAT: return c == 3 ? 1 : std::fmin(s.v[3], 1 - d.v[3]);
  case D3D12_BLEND_BLEND_FACTOR: return fixed;
  case D3D12_BLEND_INV_BLEND_FACTOR: return 1 - fixed;
  case D3D12_BLEND_SRC1_COLOR: return s1.v[c];
  case D3D12_BLEND_INV_SRC1_COLOR: return 1 - s1.v[c];
  case D3D12_BLEND_SRC1_ALPHA: return s1.v[3];
  case D3D12_BLEND_INV_SRC1_ALPHA: return 1 - s1.v[3];
  default: require(false, "unknown factor"); return 0;
  }
}
static double blend(D3D12_BLEND_OP op, double s, double d, double sf, double df) {
  switch (op) {
  case D3D12_BLEND_OP_ADD: return s * sf + d * df;
  case D3D12_BLEND_OP_SUBTRACT: return s * sf - d * df;
  case D3D12_BLEND_OP_REV_SUBTRACT: return d * df - s * sf;
  case D3D12_BLEND_OP_MIN: return std::fmin(s, d);
  default: return std::fmax(s, d);
  }
}
// True if no tried pixel with an alpha of zero changes a target of this format.
static bool harmless(const D3D12_RENDER_TARGET_BLEND_DESC &rt, bool alpha) {
  static const double tones[] = {0, .25, 1, 7.5, 40000};
  for (double r : tones) for (double g : tones) for (double y : {0., .5, 1., 90.}) for (double a : {0., .4, 1.}) {
    const Color s{{r, g, 3, 0}}, s1{{g, .2, r, .7}}, d{{y, .1, 2, alpha ? a : 1}};
    for (int c = 0; c < (alpha ? 4 : 3); c++) {
      if (!(rt.RenderTargetWriteMask >> c & 1)) continue;
      const double out = !rt.BlendEnable ? s.v[c] : c < 3 ? blend(rt.BlendOp, s.v[c], d.v[c], factor(rt.SrcBlend, c, s, s1, d), factor(rt.DestBlend, c, s, s1, d))
          : blend(rt.BlendOpAlpha, s.v[3], d.v[3], factor(rt.SrcBlendAlpha, 3, s, s1, d), factor(rt.DestBlendAlpha, 3, s, s1, d));
      if (out != d.v[c]) return false;
    }
  }
  return true;
}
static D3D12_GRAPHICS_PIPELINE_STATE_DESC effect() {
  D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
  p.NumRenderTargets = 2;
  p.RTVFormats[0] = p.RTVFormats[1] = DXGI_FORMAT_R11G11B10_FLOAT;
  p.DSVFormat = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
  p.SampleDesc.Count = 1;
  p.DepthStencilState.DepthEnable = TRUE;
  p.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL;
  for (auto *f : {&p.DepthStencilState.FrontFace, &p.DepthStencilState.BackFace})
    *f = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_COMPARISON_FUNC_ALWAYS};
  for (auto &t : p.BlendState.RenderTarget)
    t = {TRUE, FALSE, D3D12_BLEND_SRC_ALPHA, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD, D3D12_BLEND_ZERO, D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, 15};
  return p;
}

int main() {
  unsigned long long states = 0, yes = 0, missed = 0;
  // Color and alpha are independent, so vary one while the other is known to be harmless, then both on a few.
  for (auto format : {DXGI_FORMAT_R11G11B10_FLOAT, DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB})
    for (int part : {0, 1}) for (auto src : factors) for (auto dst : factors) for (auto op : ops) for (UINT8 mask : {0, 1, 7, 8, 15}) for (BOOL on : {FALSE, TRUE}) {
      auto p = effect();
      p.NumRenderTargets = 1;
      p.RTVFormats[0] = format;
      auto &t = p.BlendState.RenderTarget[0];
      t.BlendEnable = on; t.RenderTargetWriteMask = mask;
      (part ? t.SrcBlendAlpha : t.SrcBlend) = src;
      (part ? t.DestBlendAlpha : t.DestBlend) = dst;
      (part ? t.BlendOpAlpha : t.BlendOp) = op;
      const bool rule = labZeroAlpha(p), safe = harmless(t, format != DXGI_FORMAT_R11G11B10_FLOAT);
      require(!rule || safe, "a pixel without alpha changes this target");
      require(!rule || mask, "a pipeline that writes nothing needs no rule");
      ++states; yes += rule; missed += safe && !rule && mask && on;
    }
  require(yes > 100, "the rule must accept something");
  auto expect = [](bool want, const char *what, auto change) { auto p = effect(); change(p); require(labZeroAlpha(p) == want, what); };
  using P = D3D12_GRAPHICS_PIPELINE_STATE_DESC;
  auto premultiplied = [](auto &t) { t.SrcBlend = D3D12_BLEND_ONE; };
  expect(true, "the usual effect", [](P &) {});
  expect(true, "an added effect", [](P &p) { p.BlendState.RenderTarget[0].DestBlend = D3D12_BLEND_ONE; });
  expect(false, "premultiplied color", [&](P &p) { premultiplied(p.BlendState.RenderTarget[0]); });
  expect(true, "the second blend state is not in use", [&](P &p) { premultiplied(p.BlendState.RenderTarget[1]); });
  expect(false, "the second blend state is in use", [&](P &p) { p.BlendState.IndependentBlendEnable = TRUE; premultiplied(p.BlendState.RenderTarget[1]); });
  expect(true, "the second target is not written", [&](P &p) { p.BlendState.IndependentBlendEnable = TRUE; premultiplied(p.BlendState.RenderTarget[1]); p.BlendState.RenderTarget[1].RenderTargetWriteMask = 0; });
  expect(true, "the second target is missing", [&](P &p) { p.BlendState.IndependentBlendEnable = TRUE; premultiplied(p.BlendState.RenderTarget[1]); p.RTVFormats[1] = DXGI_FORMAT_UNKNOWN; });
  expect(false, "no target", [](P &p) { p.NumRenderTargets = 0; });
  expect(false, "a logic operation", [](P &p) { p.BlendState.RenderTarget[0].LogicOpEnable = TRUE; });
  expect(false, "depth writes", [](P &p) { p.DepthStencilState.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL; });
  expect(true, "depth writes without a depth test", [](P &p) { p.DepthStencilState.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL; p.DepthStencilState.DepthEnable = FALSE; });
  auto stencil = [](P &p) { p.DepthStencilState.StencilEnable = TRUE; p.DepthStencilState.StencilWriteMask = 255; };
  expect(true, "a stencil test alone", stencil);
  expect(false, "a stencil write", [&](P &p) { stencil(p); p.DepthStencilState.BackFace.StencilPassOp = D3D12_STENCIL_OP_REPLACE; });
  expect(false, "a stencil write where depth fails", [&](P &p) { stencil(p); p.DepthStencilState.FrontFace.StencilDepthFailOp = D3D12_STENCIL_OP_INCR; });
  expect(true, "a masked stencil write", [&](P &p) { stencil(p); p.DepthStencilState.FrontFace.StencilPassOp = D3D12_STENCIL_OP_REPLACE; p.DepthStencilState.StencilWriteMask = 0; });
  expect(false, "several samples", [](P &p) { p.SampleDesc.Count = 4; });
  expect(false, "coverage from alpha", [](P &p) { p.BlendState.AlphaToCoverageEnable = TRUE; });
  std::printf("%llu blend states, %llu accepted and all of them harmless, %llu harmless ones left alone. 17 pipelines as expected.\n", states, yes, missed);
}
