// SPDX-License-Identifier: LGPL-2.1-or-later
// Review of patch 68: passes that effects12.cpp leaves out. Offscreen, invented pictures only. check68_review.py runs it.
//
// Every case draws a scene with depth writes, then blended sprites in one or two more command lists of the
// same submission, so that a driver that joins passes can join them. It hashes every target and depth.
// The sprites of "soft" cases read the depth texture that is bound read-only at the same time.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::printf("TILES12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stdout);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static const char source[] = R"HLSL(
cbuffer Scene : register(b0) { float spread; float size; uint base; float cut; uint soft; };
Texture2D<float> behind : register(t0);
struct V { float4 p : SV_Position; float2 u : TEXCOORD0; nointerpolation float seed : SEED; };
float hash(uint n) { n = (n << 13) ^ n; n = n * (n * n * 15731 + 789221) + 1376312589; return (n & 0xffff) / 65536.0; }
V vs(uint v : SV_VertexID, uint i : SV_InstanceID) {
  float2 c = float2(v == 1 || v == 4 || v == 5, v == 2 || v == 3 || v == 5);
  uint n = i + base;
  float2 at = (float2(hash(n * 3), hash(n * 3 + 1)) - 0.5) * spread;
  V r;
  r.p = float4(at + (c - 0.5) * size, 0.2 + 0.6 * lerp(hash(n * 3 + 2), c.x, 0.2), 1.0);
  r.u = c;
  r.seed = hash(n * 7);
  return r;
}
struct O { float4 c[COUNT] : SV_Target0; };
float4 color(V v, uint i) {
  float alpha = frac(sin(dot(floor(v.u * 37) + v.seed, float2(12.9898, 78.233))) * 43.5453);
  if (alpha < cut) discard;
#if SOFT
  float near = soft ? saturate(40 * abs(v.p.z - behind.Load(int3(v.p.xy, 0)))) : 1;
#else
  float near = 1;
#endif
  float edge = saturate(4 * min(min(v.u.x, 1 - v.u.x), min(v.u.y, 1 - v.u.y))) * near;
  return float4(frac(alpha * (i + 1.37) + v.seed) * edge, near * 0.1, alpha * edge * 0.2, alpha * edge * 0.3);
}
O ps(V v) { O o; [unroll] for (uint i = 0; i < COUNT; ++i) o.c[i] = color(v, i); return o; }
struct Two { float4 a : SV_Target0; float4 b : SV_Target1; };
Two dual(V v) { Two o; o.a = color(v, 0); o.b = 1 - color(v, 1) * 0.5; return o; }
)HLSL";

enum { Soft = 1, Resume = 2, Join = 4, Stencil = 8, Dual = 16, Slice = 32, Mip = 64, Merge = 128, OpaqueTail = 256 };
constexpr DXGI_FORMAT P = DXGI_FORMAT_R11G11B10_FLOAT, H = DXGI_FORMAT_R16G16B16A16_FLOAT, B = DXGI_FORMAT_R8G8B8A8_UNORM, S = DXGI_FORMAT_R8G8B8A8_UNORM_SRGB,
                      W = DXGI_FORMAT_R32G32B32A32_FLOAT, G = DXGI_FORMAT_R16G16_FLOAT, N = DXGI_FORMAT_UNKNOWN;
struct Case { const char *name; UINT width, height; DXGI_FORMAT formats[8]; UINT draws, each; unsigned flags; float spread, size; };
static const Case cases[] = {
    {"game", 2432, 1368, {P, P}, 20, 30, 0, 1.6f, .3f},                      // the packed targets of patch 56
    {"soft", 2432, 1368, {P, G, P}, 20, 30, Soft, 1.6f, .3f},
    {"soft-half", 608, 342, {S}, 1, 40, Soft, 1.2f, .6f},
    {"soft-stack", 1216, 684, {P, P}, 20, 30, Soft, .4f, .4f},
    {"soft-resume", 1216, 684, {P, P}, 20, 30, Soft | Resume, 1.4f, .4f},
    {"soft-join", 1216, 684, {P, P}, 20, 30, Soft | Join, 1.4f, .4f},
    {"eight-half", 1216, 684, {H, H, H, H, H, H, H, H}, 10, 20, 0, 1.4f, .5f}, // 64 bytes a pixel and depth
    {"four-wide", 1216, 684, {H, W, W, W}, 10, 20, 0, 1.4f, .5f},              // only the first one blends
    {"eight-wide", 640, 360, {H, W, W, W, W, W, W, W}, 10, 20, 0, 1.4f, .5f},  // 120 bytes a pixel and depth
    {"mixed-sizes", 1216, 684, {B, H, P, G, S, W}, 10, 20, 0, 1.4f, .5f},
    {"resume", 1216, 684, {P, P}, 20, 20, Resume, 1.4f, .4f},
    {"join", 1216, 684, {P, P}, 20, 20, Join, 1.4f, .4f},
    {"join-opaque", 1216, 684, {P, P}, 20, 20, Join | OpaqueTail, 1.4f, .4f},
    {"merge-clear", 1216, 684, {P, P}, 20, 20, Merge, 1.4f, .4f},
    {"stencil", 1216, 684, {P, P}, 20, 20, Stencil, 1.4f, .4f},
    {"stencil-join", 1216, 684, {P, P}, 20, 20, Stencil | Join, 1.4f, .4f},
    {"dual", 1216, 684, {H}, 20, 20, Dual, 1.4f, .4f},
    {"slice", 1216, 684, {P, P}, 10, 20, Slice, 1.4f, .4f},
    {"mip", 1216, 684, {P, P}, 10, 20, Mip, 1.4f, .4f},
};

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12Fence> fence;
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT64 serial = 0;
  void wait() {
    OK(queue->Signal(fence.Get(), ++serial));
    OK(fence->SetEventOnCompletion(serial, event));
    if (WaitForSingleObject(event, 30000)) fail("timeout");
  }
  void start() {
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
    D3D12_ROOT_PARAMETER p[2]{};
    p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p[0].Constants.Num32BitValues = 5;
    p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    p[1].DescriptorTable = {1, &range};
    D3D12_ROOT_SIGNATURE_DESC r{2, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  }
  static ComPtr<ID3DBlob> compile(const char *entry, const char *profile, UINT count, bool soft = false) {
    const std::string n = std::to_string(count);
    const D3D_SHADER_MACRO macros[] = {{"COUNT", n.c_str()}, {"SOFT", soft ? "1" : "0"}, {nullptr, nullptr}};
    ComPtr<ID3DBlob> code, error;
    const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "tiles", macros, nullptr, entry, profile, D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &error);
    if (FAILED(hr)) {
      if (error) std::printf("%s\n", (const char *)error->GetBufferPointer());
      fail(entry, hr);
    }
    return code;
  }
  ComPtr<ID3D12Resource> buffer(UINT64 size) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = D3D12_HEAP_TYPE_READBACK;
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = size; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&r)));
    return r;
  }
  void run(const Case &c, unsigned repeats) {
    UINT count = 0;
    while (count < 8 && c.formats[count] != N) ++count;
    const UINT level = c.flags & Mip ? 1 : 0, slice = c.flags & Slice ? 1 : 0;
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = D3D12_HEAP_TYPE_DEFAULT;
    std::vector<ComPtr<ID3D12Resource>> images(count + 1); // depth is the last one
    ComPtr<ID3D12DescriptorHeap> rtv, dsv, srv;
    D3D12_DESCRIPTOR_HEAP_DESC h{D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 8, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 2;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV; h.NumDescriptors = 1; h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&srv)));
    D3D12_CPU_DESCRIPTOR_HANDLE views[8], z = dsv->GetCPUDescriptorHandleForHeapStart(), frozen = z;
    frozen.ptr += device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
    for (UINT i = 0; i <= count; ++i) {
      const bool depth = i == count;
      D3D12_RESOURCE_DESC d{};
      d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
      d.Width = c.width << (depth ? 0 : level); d.Height = c.height << (depth ? 0 : level);
      d.DepthOrArraySize = depth ? 1 : 1 + 2 * slice; d.MipLevels = depth ? 1 : 1 + level;
      d.Format = depth ? DXGI_FORMAT_R32G8X24_TYPELESS : c.formats[i];
      d.SampleDesc.Count = 1;
      d.Flags = depth ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
      OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, depth ? D3D12_RESOURCE_STATE_DEPTH_WRITE : D3D12_RESOURCE_STATE_RENDER_TARGET,
                                         nullptr, IID_PPV_ARGS(&images[i])));
      if (depth) break;
      views[i] = rtv->GetCPUDescriptorHandleForHeapStart();
      views[i].ptr += i * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
      D3D12_RENDER_TARGET_VIEW_DESC v{};
      v.Format = c.formats[i];
      v.ViewDimension = slice ? D3D12_RTV_DIMENSION_TEXTURE2DARRAY : D3D12_RTV_DIMENSION_TEXTURE2D;
      if (slice) v.Texture2DArray = {0, 1, 1, 0};
      else v.Texture2D = {level, 0};
      device->CreateRenderTargetView(images[i].Get(), &v, views[i]);
    }
    D3D12_DEPTH_STENCIL_VIEW_DESC dv{DXGI_FORMAT_D32_FLOAT_S8X24_UINT, D3D12_DSV_DIMENSION_TEXTURE2D, D3D12_DSV_FLAG_NONE, {}};
    device->CreateDepthStencilView(images[count].Get(), &dv, z);
    dv.Flags = D3D12_DSV_FLAG_READ_ONLY_DEPTH | D3D12_DSV_FLAG_READ_ONLY_STENCIL;
    device->CreateDepthStencilView(images[count].Get(), &dv, frozen);
    D3D12_SHADER_RESOURCE_VIEW_DESC sv{};
    sv.Format = DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS;
    sv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
    sv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    sv.Texture2D.MipLevels = 1;
    device->CreateShaderResourceView(images[count].Get(), &sv, srv->GetCPUDescriptorHandleForHeapStart());

    // 0 scene with depth writes, 1 blended effects
    ComPtr<ID3D12PipelineState> pso[2];
    const auto vs = compile("vs", "vs_5_0", count), ps = compile("ps", "ps_5_0", count);
    ComPtr<ID3DBlob> dual; // or any other pixel shader for the effects
    if (c.flags & Dual) dual = compile("dual", "ps_5_0", count);
    if (c.flags & Soft) dual = compile("ps", "ps_5_0", count, true); // only the effects read depth
    for (unsigned k = 0; k < 2; ++k) {
      const auto &pixel = k && dual ? dual : ps;
      D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
      g.pRootSignature = root.Get();
      g.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
      g.PS = {pixel->GetBufferPointer(), pixel->GetBufferSize()};
      g.BlendState.IndependentBlendEnable = TRUE;
      for (UINT i = 0; i < 8; ++i) {
        auto &t = g.BlendState.RenderTarget[i];
        t.BlendEnable = k && i < count && c.formats[i] != W;
        t.SrcBlend = t.SrcBlendAlpha = D3D12_BLEND_ONE;
        t.DestBlend = t.DestBlendAlpha = D3D12_BLEND_INV_SRC_ALPHA;
        if (k && c.flags & Dual) { t.DestBlend = D3D12_BLEND_SRC1_COLOR; t.DestBlendAlpha = D3D12_BLEND_SRC1_ALPHA; }
        t.BlendOp = t.BlendOpAlpha = D3D12_BLEND_OP_ADD;
        t.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
        if (i < count) g.RTVFormats[i] = c.formats[i];
      }
      g.NumRenderTargets = count;
      g.SampleMask = UINT_MAX;
      g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
      g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
      g.RasterizerState.DepthClipEnable = TRUE;
      auto &ds = g.DepthStencilState;
      ds.DepthEnable = TRUE;
      ds.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL;
      ds.DepthWriteMask = k ? D3D12_DEPTH_WRITE_MASK_ZERO : D3D12_DEPTH_WRITE_MASK_ALL;
      if (k && c.flags & Stencil) { // every sprite may touch a pixel three times at most
        ds.StencilEnable = TRUE;
        ds.StencilReadMask = ds.StencilWriteMask = 255;
        ds.FrontFace = ds.BackFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_INCR_SAT, D3D12_COMPARISON_FUNC_GREATER};
      }
      g.DSVFormat = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
      g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
      g.SampleDesc.Count = 1;
      OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&pso[k])));
    }

    const bool soft = c.flags & Soft;
    ComPtr<ID3D12CommandAllocator> alloc;
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    ComPtr<ID3D12GraphicsCommandList> lists[4];
    for (auto &l : lists) {
      OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&l)));
      OK(l->Close());
    }
    // Layout of the readback: every target, depth, stencil
    struct Part { UINT image, sub; D3D12_PLACED_SUBRESOURCE_FOOTPRINT at; UINT64 row; };
    std::vector<Part> parts;
    UINT64 total = 0;
    for (UINT i = 0; i <= count + 1; ++i) {
      Part p{std::min(i, count), i > count ? 1 : i == count ? 0 : level + slice * (1 + level), {}, 0};
      const auto d = images[p.image]->GetDesc();
      UINT64 size;
      device->GetCopyableFootprints(&d, p.sub, 1, total, &p.at, nullptr, &p.row, &size);
      total = (p.at.Offset + size + 65535) & ~65535ull;
      parts.push_back(p);
    }
    auto back = buffer(total), held = buffer(total);
    const auto change = [&](ID3D12GraphicsCommandList *l, UINT first, UINT last, D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
      std::vector<D3D12_RESOURCE_BARRIER> all;
      for (UINT i = first; i < last; ++i) {
        D3D12_RESOURCE_BARRIER x{};
        x.Transition = {images[i].Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, a, b};
        all.push_back(x);
      }
      l->ResourceBarrier(UINT(all.size()), all.data());
    };
    const auto copy = [&](ID3D12GraphicsCommandList *l, const Part &p, ID3D12Resource *out) {
      D3D12_TEXTURE_COPY_LOCATION to{}, from{};
      to.pResource = out; to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; to.PlacedFootprint = p.at;
      from.pResource = images[p.image].Get(); from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; from.SubresourceIndex = p.sub;
      l->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    };
    const auto Z = D3D12_RESOURCE_STATE_DEPTH_WRITE, R = D3D12_RESOURCE_STATE_DEPTH_READ | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    const auto begin = [&](ID3D12GraphicsCommandList *l, bool effects) {
      const D3D12_CPU_DESCRIPTOR_HANDLE depth = effects && soft ? frozen : z;
      l->OMSetRenderTargets(count, views, FALSE, &depth);
      l->SetGraphicsRootSignature(root.Get());
      ID3D12DescriptorHeap *heaps[] = {srv.Get()};
      l->SetDescriptorHeaps(1, heaps);
      l->SetGraphicsRootDescriptorTable(1, srv->GetGPUDescriptorHandleForHeapStart());
      const D3D12_VIEWPORT v{0, 0, float(c.width), float(c.height), 0, 1};
      const D3D12_RECT s{0, 0, LONG(c.width), LONG(c.height)};
      l->RSSetViewports(1, &v);
      l->RSSetScissorRects(1, &s);
      l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
      l->OMSetStencilRef(3);
    };
    const auto sprites = [&](ID3D12GraphicsCommandList *l, UINT from, UINT to) {
      l->SetPipelineState(pso[1].Get());
      for (UINT i = from; i < to; ++i) {
        const struct { float spread, size; UINT base; float cut; UINT soft; } k{c.spread, c.size, 1000 + i * 100, .4f, soft};
        l->SetGraphicsRoot32BitConstants(0, 5, &k, 0);
        l->DrawInstanced(6, c.each, 0, 0);
      }
    };
    UINT64 first = 0, fresh = 0;
    unsigned odd = 0;
    size_t painted = 0;
    for (unsigned n = 0; n <= repeats; ++n) {
      OK(alloc->Reset());
      auto *a = lists[0].Get(), *b = lists[1].Get(), *d = lists[2].Get(), *e = lists[3].Get();
      OK(a->Reset(alloc.Get(), nullptr));
      const float grey[4] = {.1f, .2f, .3f, 1};
      for (UINT i = 0; i < count; ++i) a->ClearRenderTargetView(views[i], grey, 0, nullptr);
      a->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, .1f, 0, 0, nullptr);
      begin(a, false);
      if (!(c.flags & Merge)) {
        a->SetPipelineState(pso[0].Get());
        const struct { float spread, size; UINT base; float cut; UINT soft; } k{1.8f, .5f, 5, 0, 0};
        a->SetGraphicsRoot32BitConstants(0, 5, &k, 0);
        a->DrawInstanced(6, 60, 0, 0);
      } else sprites(a, 0, 3);
      if (!(c.flags & Merge)) { // Reading depth back keeps the effects out of the pass of the scene.
        change(a, count, count + 1, Z, D3D12_RESOURCE_STATE_COPY_SOURCE);
        copy(a, parts[count], held.Get());
        change(a, count, count + 1, D3D12_RESOURCE_STATE_COPY_SOURCE, soft ? R : Z);
      }
      OK(a->Close());
      OK(b->Reset(alloc.Get(), nullptr));
      begin(b, true);
      const bool halves = c.flags & (Resume | Join);
      sprites(b, 0, halves ? c.draws / 2 : c.draws);
      if (c.flags & Resume) { // A copy of the first target ends the pass. It then goes on.
        change(b, 0, 1, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        copy(b, parts[0], held.Get());
        change(b, 0, 1, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
        begin(b, true);
        sprites(b, c.draws / 2, c.draws);
      }
      OK(b->Close());
      OK(d->Reset(alloc.Get(), nullptr));
      if (c.flags & Join) {
        begin(d, true);
        sprites(d, c.draws / 2, c.draws);
        if (c.flags & OpaqueTail) {
          d->SetPipelineState(pso[0].Get());
          for (UINT i = 0; i < 30; ++i) {
            const struct { float spread, size; UINT base; float cut; UINT soft; } k{1.8f, .2f, 9000 + i * 10, .5f, 0};
            d->SetGraphicsRoot32BitConstants(0, 5, &k, 0);
            d->DrawInstanced(6, 2, 0, 0);
          }
        }
      }
      OK(d->Close());
      OK(e->Reset(alloc.Get(), nullptr));
      change(e, 0, count, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
      change(e, count, count + 1, soft ? R : Z, D3D12_RESOURCE_STATE_COPY_SOURCE);
      for (const auto &p : parts) copy(e, p, back.Get());
      change(e, 0, count, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
      change(e, count, count + 1, D3D12_RESOURCE_STATE_COPY_SOURCE, Z);
      OK(e->Close());
      ID3D12CommandList *all[] = {a, b, d, e};
      queue->ExecuteCommandLists(4, all);
      wait();
      UINT64 hash = 1469598103934665603ull;
      const unsigned char *bytes;
      painted = 0;
      OK(back->Map(0, nullptr, (void **)&bytes));
      for (const auto &p : parts)
        for (UINT y = 0; y < p.at.Footprint.Height; ++y) {
          const auto *line = bytes + p.at.Offset + UINT64(y) * p.at.Footprint.RowPitch;
          for (UINT64 x = 0; x + 4 <= p.row; x += 4) {
            UINT w;
            std::memcpy(&w, line + x, 4);
            hash = (hash ^ w) * 1099511628211ull;
            painted += std::memcmp(&w, bytes + p.at.Offset, 4) != 0;
          }
        }
      back->Unmap(0, nullptr);
      // The first use of new textures is reported alone. It can differ without any option of patch 68.
      if (!n) { fresh = hash; continue; }
      if (n == 1) first = hash;
      odd += hash != first;
    }
    std::printf("TILE12 %s %016llx %u of %u differ, painted %zu\n", c.name, (unsigned long long)first, odd, repeats, painted);
    if (fresh != first) std::printf("FRESH12 %s\n", c.name);
    std::fflush(stdout);
  }
};
static DWORD WINAPI watchdog(void *) {
  Sleep(90000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
int main(int argc, char **argv) {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  {
    App app;
    app.start();
    for (const auto &c : cases)
      if (argc < 3 || std::strstr(c.name, argv[2])) app.run(c, argc > 1 ? std::max(1, atoi(argv[1])) : 1);
    app.wait();
  }
  std::printf("TILES12 end\n");
  return 0;
}
