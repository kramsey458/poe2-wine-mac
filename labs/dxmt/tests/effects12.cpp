// SPDX-License-Identifier: LGPL-2.1-or-later
// Invented blended passes on both sides of each condition of patch 68.
// Offscreen. No files, assets or input. The turns mode presents to a window that is
// never shown. check68_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "EFFECTS12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static const char source[] = R"HLSL(
cbuffer Scene : register(b0) { uint rounds; float spread; float size; uint base; float cut; };
StructuredBuffer<float4> lights : register(t0);
struct V { float4 p : SV_Position; float2 u : TEXCOORD0; nointerpolation float seed : SEED; };
float hash(uint n) { n = (n << 13) ^ n; n = n * (n * n * 15731 + 789221) + 1376312589; return (n & 0xffff) / 65536.0; }
V vs(uint v : SV_VertexID, uint i : SV_InstanceID) {
  float2 c = float2(v == 1 || v == 4 || v == 5, v == 2 || v == 3 || v == 5);
  uint n = i + base;
  float2 at = (float2(hash(n * 3), hash(n * 3 + 1)) - 0.5) * spread;
  V r;
  r.p = float4(at + (c - 0.5) * size, 0.3 + 0.4 * hash(n * 3 + 2), 1.0);
  r.u = c;
  r.seed = hash(n * 7);
  return r;
}
struct O { float4 a : SV_Target0; float4 b : SV_Target1; };
O ps(V v) {
  float alpha = frac(sin(dot(floor(v.u * 37) + v.seed, float2(12.9898, 78.233))) * 43.5453);
  if (alpha < cut) discard;
  float3 sum = 0.02;
  for (uint k = 0; k < rounds; ++k) {
    float4 l = lights[(k * 7 + uint(v.seed * 64)) & 63];
    float3 d = l.xyz - float3(v.u, 0.1);
    sum += l.w * saturate(d * rsqrt(dot(d, d) + 0.01)) + 0.01 * frac(sum.yzx * 1.7);
  }
  float soft = saturate(4 * min(min(v.u.x, 1 - v.u.x), min(v.u.y, 1 - v.u.y)));
  O o;
  o.a = float4(sum * soft * alpha * 0.1, soft * alpha * 0.3);
  o.b = o.a * 0.5;
  return o;
}
)HLSL";

enum { Clean = 0, DepthWrite = 1, NoMask = 2, NoDepth = 4, Layers = 8, Query = 16, Raw = 32 };
struct Case {
  const char *name;
  UINT width, height, blended, each, opaque; // draws, instances a draw, draws without blending
  unsigned flags, samples;
  float spread, size;
  UINT rounds;
  bool small; // expects 16 x 16 tiles
};
static const Case cases[] = {
    {"crowd", 1280, 720, 10, 20, 0, Clean, 1, 1.2f, .4f, 6, true},
    {"few", 1280, 720, 10, 12, 0, Clean, 1, 1.2f, .4f, 6, false},
    {"just-enough", 1280, 720, 8, 16, 0, Clean, 1, 1.2f, .4f, 6, true},
    {"mostly-blended", 1280, 720, 12, 20, 3, Clean, 1, 1.2f, .4f, 6, true},
    {"mixed", 1280, 720, 11, 20, 3, Clean, 1, 1.2f, .4f, 6, false},
    {"depth-write", 1280, 720, 10, 20, 0, DepthWrite, 1, 1.2f, .4f, 6, true},
    {"no-mask", 1280, 720, 10, 20, 0, NoMask, 1, 1.2f, .4f, 6, false},
    {"no-depth", 1280, 720, 10, 20, 0, NoDepth, 1, 1.2f, .4f, 6, false},
    {"samples", 1280, 720, 10, 20, 0, Clean, 4, 1.2f, .4f, 6, false},
    {"layers", 1280, 720, 10, 20, 0, Layers, 1, 1.2f, .4f, 6, false},
    {"query", 1280, 720, 10, 20, 0, Query, 1, 1.2f, .4f, 6, false},
    {"narrow", 32, 720, 10, 20, 0, Clean, 1, 1.2f, .4f, 6, false},
    {"small", 320, 180, 1, 1, 0, Clean, 1, .2f, 1.4f, 6, true},
    {"small-opaque", 320, 180, 0, 0, 1, Clean, 1, .2f, 1.4f, 6, false},
    // Raw words come in by copy, the sprites cover a part, and a copy takes everything out again.
    {"raw", 1280, 720, 10, 20, 0, Raw, 1, 1.2f, .4f, 6, true},
    {"raw-few", 1280, 720, 10, 12, 0, Raw, 1, 1.2f, .4f, 6, false},
};
// One frame of the turns mode draws the first in a changing amount and the second always alike.
static const Case fight = {"fight", 1200, 675, 20, 30, 0, Clean, 1, .3f, .3f, 36, true};
static const Case fixed = {"fixed", 1200, 675, 2, 30, 0, Clean, 1, .3f, .3f, 36, false};
// Timed only. The same sprites, spread over the screen and then stacked in its middle.
static const Case heavy[] = {
    {"wide", 2400, 1350, 20, 30, 0, Clean, 1, 1.6f, .24f, 24, true},
    {"deep", 2400, 1350, 20, 30, 0, Clean, 1, .25f, .24f, 24, true},
    {"few-heavy", 2400, 1350, 2, 30, 0, Clean, 1, .25f, .24f, 24, false},
    {"quarter", 600, 338, 1, 60, 0, Clean, 1, .8f, .5f, 24, true},
    {"quarter-flat", 600, 338, 1, 1, 0, Clean, 1, .0f, 6.0f, 200, true},
    {"cheap", 2400, 1350, 10, 20, 0, Clean, 1, 1.6f, .05f, 0, true}, // The price of the option, with little to win.
};

// The sprites of a raw case end here, inside a tile. A small tile ends 16 pixels earlier than a default one.
static LONG edge(const Case &c) { return c.flags & Raw ? LONG(c.width) / 2 - 27 : LONG(c.width); }
// Metal loads and stores the whole tile. That gives every NaN in it another payload, with any option and with none.
static LONG touched(const Case &c) { return c.flags & Raw ? (edge(c) + 31) & ~31 : 0; }
static UINT plain(UINT v) {
  if ((v & 0x7ff) > 0x7c0) v = (v & ~0x3fu) | 0x20;
  if ((v >> 11 & 0x7ff) > 0x7c0) v = (v & ~(0x3fu << 11)) | 0x20 << 11;
  if (v >> 22 > 0x3e0) v = (v & ~(0x1fu << 22)) | 0x10 << 22;
  return v;
}
// Any bits outside that part, with a payload in every third NaN. Finite values under the sprites.
static UINT word(const Case &c, UINT x, UINT y, unsigned target) {
  UINT v = (y * c.width + x) * 2654435761u + target * 40503u;
  v ^= v >> 15; v *= 2246822519u; v ^= v >> 13;
  if (LONG(x) < edge(c)) return v & 0x6fdbfb7fu;
  if (x % 6 == 0) v |= 0x7c0;
  if (x % 6 == 3) v |= 0xf8000000u;
  return v;
}

static ComPtr<ID3DBlob> compile(const char *entry, const char *profile) {
  ComPtr<ID3DBlob> code, error;
  const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "effects", nullptr, nullptr, entry, profile, D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &error);
  if (FAILED(hr)) {
    if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
    fail(entry, hr);
  }
  return code;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(100000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12Resource> lights;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3DBlob> vs, ps;
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT64 serial = 0;

  void wait() {
    OK(queue->Signal(fence.Get(), ++serial));
    OK(fence->SetEventOnCompletion(serial, event));
    if (WaitForSingleObject(event, 30000)) fail("timeout");
    OK(device->GetDeviceRemovedReason());
  }
  ComPtr<ID3D12Resource> buffer(UINT64 size, D3D12_HEAP_TYPE type) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = size; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d,
        type == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&r)));
    return r;
  }
  ComPtr<ID3D12Resource> image(const Case &c, DXGI_FORMAT format, bool depth) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = c.width; d.Height = c.height; d.DepthOrArraySize = c.flags & Layers ? 2 : 1; d.MipLevels = 1;
    d.Format = format; d.SampleDesc.Count = c.samples;
    d.Flags = depth ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    D3D12_CLEAR_VALUE clear{};
    clear.Format = format;
    if (depth) clear.DepthStencil.Depth = .1f;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, depth ? D3D12_RESOURCE_STATE_DEPTH_WRITE : D3D12_RESOURCE_STATE_RENDER_TARGET,
                                       &clear, IID_PPV_ARGS(&r)));
    return r;
  }
  ComPtr<ID3D12PipelineState> pipeline(const Case &c, bool blend) {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
    g.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
    g.BlendState.IndependentBlendEnable = TRUE;
    for (unsigned i = 0; i < 2; ++i) {
      auto &t = g.BlendState.RenderTarget[i];
      t.BlendEnable = blend;
      t.SrcBlend = t.SrcBlendAlpha = D3D12_BLEND_ONE;
      t.DestBlend = t.DestBlendAlpha = D3D12_BLEND_INV_SRC_ALPHA;
      t.BlendOp = t.BlendOpAlpha = D3D12_BLEND_OP_ADD;
      t.RenderTargetWriteMask = c.flags & NoMask ? 0 : D3D12_COLOR_WRITE_ENABLE_ALL;
      g.RTVFormats[i] = DXGI_FORMAT_R11G11B10_FLOAT;
    }
    g.NumRenderTargets = 2;
    g.SampleMask = UINT_MAX;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.RasterizerState.DepthClipEnable = TRUE;
    if (!(c.flags & NoDepth)) {
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL;
      g.DepthStencilState.DepthWriteMask = c.flags & DepthWrite ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
      g.DSVFormat = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
    }
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    g.SampleDesc.Count = c.samples;
    ComPtr<ID3D12PipelineState> p;
    OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&p)));
    return p;
  }
  void start() {
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    D3D12_ROOT_PARAMETER p[2]{};
    p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p[0].Constants.Num32BitValues = 5;
    p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
    D3D12_ROOT_SIGNATURE_DESC r{2, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    vs = compile("vs", "vs_5_0");
    ps = compile("ps", "ps_5_0");
    lights = buffer(64 * 16, D3D12_HEAP_TYPE_UPLOAD);
    float *l;
    OK(lights->Map(0, nullptr, (void **)&l));
    unsigned n = 1;
    for (unsigned i = 0; i < 256; ++i) { n = n * 1664525u + 1013904223u; l[i] = float(n >> 8) / 16777216.f; }
    lights->Unmap(0, nullptr);
  }
  // Every submission is one pass, so that the renderer's own log can time it.
  void run(const Case &c, unsigned repeats, bool timed) {
    ComPtr<ID3D12Resource> color[2] = {image(c, DXGI_FORMAT_R11G11B10_FLOAT, false), image(c, DXGI_FORMAT_R11G11B10_FLOAT, false)};
    auto depth = image(c, DXGI_FORMAT_D32_FLOAT_S8X24_UINT, true);
    auto blend = pipeline(c, true), solid = pipeline(c, false);
    ComPtr<ID3D12DescriptorHeap> rtv, dsv;
    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = 2;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 1;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsv)));
    auto at = rtv->GetCPUDescriptorHandleForHeapStart(), z = dsv->GetCPUDescriptorHandleForHeapStart();
    D3D12_CPU_DESCRIPTOR_HANDLE views[2] = {at, at};
    views[1].ptr += device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    for (unsigned i = 0; i < 2; ++i) device->CreateRenderTargetView(color[i].Get(), nullptr, views[i]);
    device->CreateDepthStencilView(depth.Get(), nullptr, z);
    ComPtr<ID3D12QueryHeap> queries;
    D3D12_QUERY_HEAP_DESC qd{D3D12_QUERY_HEAP_TYPE_OCCLUSION, 1, 0};
    OK(device->CreateQueryHeap(&qd, IID_PPV_ARGS(&queries)));
    auto seen = buffer(8, D3D12_HEAP_TYPE_READBACK);

    ComPtr<ID3D12Resource> words[2];
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT place{};
    if (c.flags & Raw) for (unsigned i = 0; i < 2; ++i) {
      const auto desc = color[i]->GetDesc();
      UINT64 size;
      device->GetCopyableFootprints(&desc, 0, 1, 0, &place, nullptr, nullptr, &size);
      words[i] = buffer(size, D3D12_HEAP_TYPE_UPLOAD);
      unsigned char *to;
      OK(words[i]->Map(0, nullptr, (void **)&to));
      for (UINT y = 0; y < c.height; ++y) for (UINT x = 0; x < c.width; ++x) ((UINT *)(to + SIZE_T(y) * place.Footprint.RowPitch))[x] = word(c, x, y, i);
      words[i]->Unmap(0, nullptr);
    }
    ComPtr<ID3D12CommandAllocator> alloc;
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    ComPtr<ID3D12GraphicsCommandList> lists[3], &clear = lists[0], &draw = lists[1], &copy = lists[2];
    for (unsigned l = 0; l < 3; ++l) {
      OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&lists[l])));
      auto *d = lists[l].Get();
      if (l == 0) {
        const float grey[4] = {.1f, .2f, .3f, 1};
        for (auto v : views) d->ClearRenderTargetView(v, grey, 0, nullptr);
        d->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, .1f, 0, 0, nullptr);
        for (unsigned i = 0; i < 2 && c.flags & Raw; ++i) {
          D3D12_RESOURCE_BARRIER b{};
          b.Transition = {color[i].Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_DEST};
          d->ResourceBarrier(1, &b);
          D3D12_TEXTURE_COPY_LOCATION to{}, from{};
          to.pResource = color[i].Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
          from.pResource = words[i].Get(); from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; from.PlacedFootprint = place;
          d->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
          std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
          d->ResourceBarrier(1, &b);
        }
      } else if (l == 1) {
        d->OMSetRenderTargets(2, views, FALSE, c.flags & NoDepth ? nullptr : &z);
        d->SetGraphicsRootSignature(root.Get());
        const D3D12_VIEWPORT v{0, 0, float(c.width), float(c.height), 0, 1};
        const D3D12_RECT s{0, 0, edge(c), LONG(c.height)};
        d->RSSetViewports(1, &v);
        d->RSSetScissorRects(1, &s);
        d->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        d->SetGraphicsRootShaderResourceView(1, lights->GetGPUVirtualAddress());
        if (c.flags & Query) d->BeginQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
        for (UINT i = 0; i < c.opaque + c.blended; ++i) {
          struct { UINT rounds; float spread, size; UINT base; float cut; } k{c.rounds, c.spread, c.size, i * 100, .5f};
          d->SetPipelineState(i < c.opaque ? solid.Get() : blend.Get());
          d->SetGraphicsRoot32BitConstants(0, 5, &k, 0);
          d->DrawInstanced(6, i < c.opaque ? 1 : c.each, 0, 0);
        }
        if (c.flags & Query) d->EndQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
      }
      if (l < 2) OK(d->Close());
    }
    // Copy both colors and depth, or the resolved colors.
    UINT64 total = 0;
    std::vector<ComPtr<ID3D12Resource>> single;
    struct Part { ID3D12Resource *from; D3D12_PLACED_SUBRESOURCE_FOOTPRINT at; UINT sub; };
    std::vector<Part> parts;
    ComPtr<ID3D12Resource> back;
    Case one = c;
    one.samples = 1;
    for (unsigned i = 0; i < 3; ++i) {
      ID3D12Resource *r = i < 2 ? color[i].Get() : depth.Get();
      if (c.samples > 1) {
        if (i == 2) break;
        single.push_back(image(one, DXGI_FORMAT_R11G11B10_FLOAT, false));
        D3D12_RESOURCE_BARRIER b[2]{};
        for (auto &x : b) x.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b[0].Transition.pResource = r;
        b[0].Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
        b[0].Transition.StateAfter = D3D12_RESOURCE_STATE_RESOLVE_SOURCE;
        b[1].Transition.pResource = single.back().Get();
        b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
        b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_RESOLVE_DEST;
        copy->ResourceBarrier(2, b);
        copy->ResolveSubresource(single.back().Get(), 0, r, 0, DXGI_FORMAT_R11G11B10_FLOAT);
        D3D12_RESOURCE_BARRIER to = b[1];
        to.Transition.StateBefore = D3D12_RESOURCE_STATE_RESOLVE_DEST;
        to.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
        copy->ResourceBarrier(1, &to);
        r = single.back().Get();
      } else {
        D3D12_RESOURCE_BARRIER b{};
        b.Transition.pResource = r;
        b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b.Transition.StateBefore = i < 2 ? D3D12_RESOURCE_STATE_RENDER_TARGET : D3D12_RESOURCE_STATE_DEPTH_WRITE;
        b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
        copy->ResourceBarrier(1, &b);
      }
      for (UINT layer = 0; layer < (c.flags & Layers ? 2u : 1u); ++layer) {
        auto desc = r->GetDesc();
        Part part{r, {}, layer};
        UINT64 size;
        device->GetCopyableFootprints(&desc, layer, 1, total, &part.at, nullptr, nullptr, &size);
        total = (part.at.Offset + size + 511) & ~511ull;
        parts.push_back(part);
      }
    }
    back = buffer(total, D3D12_HEAP_TYPE_READBACK);
    for (const auto &part : parts) {
      D3D12_TEXTURE_COPY_LOCATION to{}, from{};
      to.pResource = back.Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; to.PlacedFootprint = part.at;
      from.pResource = part.from; from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; from.SubresourceIndex = part.sub;
      copy->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    }
    if (c.flags & Query) copy->ResolveQueryData(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0, 1, seen.Get(), 0);
    OK(copy->Close());
    // A few in flight keep the GPU at one speed.
    for (unsigned i = 0; i < repeats; ++i) {
      ID3D12CommandList *a[] = {clear.Get()}, *b[] = {draw.Get()};
      queue->ExecuteCommandLists(1, a);
      queue->ExecuteCommandLists(1, b);
      if (i % 4 == 3) wait();
    }
    ID3D12CommandList *last[] = {copy.Get()};
    queue->ExecuteCommandLists(1, last);
    wait();
    UINT64 hash = 1469598103934665603ull, samples = 0;
    size_t painted = 0, lost = 0; // lost: words outside the sprites that are not what came in, apart from payloads in a shared tile
    const unsigned char *bytes;
    OK(back->Map(0, nullptr, (void **)&bytes));
    for (const auto &part : parts) {
      UINT rows = part.at.Footprint.Height, row = part.at.Footprint.Width * 4;
      for (UINT y = 0; y < rows; ++y) {
        const auto *line = (const UINT *)(bytes + part.at.Offset + UINT64(y) * part.at.Footprint.RowPitch);
        const unsigned target = unsigned(&part - parts.data());
        for (UINT x = 0; x < row / 4; ++x) {
          const bool shared = target < 2 && LONG(x) < touched(c);
          hash = (hash ^ (shared ? plain(line[x]) : line[x])) * 1099511628211ull;
          painted += line[x] != *(const UINT *)(bytes + part.at.Offset);
          if (c.flags & Raw && target < 2 && LONG(x) >= edge(c))
            lost += shared ? plain(line[x]) != plain(word(c, x, y, target)) : line[x] != word(c, x, y, target);
        }
      }
    }
    back->Unmap(0, nullptr);
    if (c.flags & Query) {
      const UINT64 *v;
      OK(seen->Map(0, nullptr, (void **)&v));
      samples = *v;
      seen->Unmap(0, nullptr);
    }
    std::printf("%s %s %u %u %016llx %llu %llu %llu\n", timed ? "HEAVY12" : "EFFECT12", c.name, unsigned(c.small), repeats, (unsigned long long)hash,
                (unsigned long long)painted, (unsigned long long)samples, (unsigned long long)lost);
    std::fflush(stdout);
  }
  // Presents a scene that gets heavier and lighter within a second, like a fight, so
  // that the renderer takes turns between its tile sizes and its recorder sees it.
  void turns(HWND window, unsigned frames) {
    enum { Slots = 3 };
    ComPtr<IDXGIFactory5> factory;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = 320; desc.Height = 180; desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    desc.BufferCount = Slots; desc.SampleDesc.Count = 1; desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD; desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    ComPtr<IDXGISwapChain1> chain;
    ComPtr<IDXGISwapChain3> swap;
    OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &chain));
    OK(chain.As(&swap));
    ComPtr<ID3D12DescriptorHeap> rtv, dsv;
    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = 4 + Slots;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 2;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsv)));
    auto color = [&](unsigned i) {
      auto at = rtv->GetCPUDescriptorHandleForHeapStart();
      at.ptr += SIZE_T(i) * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
      return at;
    };
    auto depth = [&](unsigned i) {
      auto at = dsv->GetCPUDescriptorHandleForHeapStart();
      at.ptr += SIZE_T(i) * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
      return at;
    };
    const Case *const parts[2] = {&fight, &fixed};
    ComPtr<ID3D12Resource> images[6], back[Slots];
    for (unsigned i = 0; i < 2; ++i) {
      for (unsigned k = 0; k < 2; ++k) {
        images[i * 3 + k] = image(*parts[i], DXGI_FORMAT_R11G11B10_FLOAT, false);
        device->CreateRenderTargetView(images[i * 3 + k].Get(), nullptr, color(i * 2 + k));
      }
      images[i * 3 + 2] = image(*parts[i], DXGI_FORMAT_D32_FLOAT_S8X24_UINT, true);
      device->CreateDepthStencilView(images[i * 3 + 2].Get(), nullptr, depth(i));
    }
    for (unsigned i = 0; i < Slots; ++i) {
      OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
      device->CreateRenderTargetView(back[i].Get(), nullptr, color(4 + i));
    }
    auto blend = pipeline(fight, true);
    ComPtr<ID3D12CommandAllocator> alloc[Slots];
    ComPtr<ID3D12GraphicsCommandList> list;
    for (auto &a : alloc) OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&a)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc[0].Get(), nullptr, IID_PPV_ARGS(&list)));
    OK(list->Close());
    UINT64 done[Slots]{};
    unsigned random = 7;
    float burst = 0;
    LARGE_INTEGER rate, before, now;
    QueryPerformanceFrequency(&rate);
    QueryPerformanceCounter(&before);
    for (unsigned n = 0; n < frames; ++n) {
      const unsigned slot = n % Slots;
      if (done[slot] > fence->GetCompletedValue()) {
        OK(fence->SetEventOnCompletion(done[slot], event));
        if (WaitForSingleObject(event, 30000)) fail("timeout");
      }
      random = random * 1664525u + 1013904223u;
      burst = burst * .94f + ((random >> 16) % 64 == 0 ? .6f : 0);
      const UINT each = UINT(12 + 10 * (.5f + .5f * std::sin(n * .021f)) + 16 * (burst > 1 ? 1 : burst));
      OK(alloc[slot]->Reset());
      OK(list->Reset(alloc[slot].Get(), nullptr));
      list->SetGraphicsRootSignature(root.Get());
      list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
      list->SetGraphicsRootShaderResourceView(1, lights->GetGPUVirtualAddress());
      for (unsigned i = 0; i < 2; ++i) {
        const Case &c = *parts[i];
        const D3D12_CPU_DESCRIPTOR_HANDLE views[2] = {color(i * 2), color(i * 2 + 1)}, z = depth(i);
        const float grey[4] = {.1f, .2f, .3f, 1};
        for (auto v : views) list->ClearRenderTargetView(v, grey, 0, nullptr);
        list->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, .1f, 0, 0, nullptr);
        list->OMSetRenderTargets(2, views, FALSE, &z);
        const D3D12_VIEWPORT v{0, 0, float(c.width), float(c.height), 0, 1};
        const D3D12_RECT s{0, 0, LONG(c.width), LONG(c.height)};
        list->RSSetViewports(1, &v);
        list->RSSetScissorRects(1, &s);
        list->SetPipelineState(blend.Get());
        for (UINT d = 0; d < c.blended; ++d) {
          struct { UINT rounds; float spread, size; UINT base; float cut; } k{c.rounds, c.spread, c.size, d * 100, .5f};
          list->SetGraphicsRoot32BitConstants(0, 5, &k, 0);
          list->DrawInstanced(6, i ? c.each : each, 0, 0);
        }
      }
      const UINT image = swap->GetCurrentBackBufferIndex();
      D3D12_RESOURCE_BARRIER b{};
      b.Transition = {back[image].Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET};
      list->ResourceBarrier(1, &b);
      const float black[4] = {0, 0, 0, 1};
      list->ClearRenderTargetView(color(4 + image), black, 0, nullptr);
      std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
      list->ResourceBarrier(1, &b);
      OK(list->Close());
      ID3D12CommandList *all[] = {list.Get()};
      queue->ExecuteCommandLists(1, all);
      OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
      OK(queue->Signal(fence.Get(), done[slot] = ++serial));
      MSG m;
      while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&m);
      if (n == 23) QueryPerformanceCounter(&before);
    }
    QueryPerformanceCounter(&now);
    wait();
    std::printf("TURNS12 %u %.3f\n", frames, 1e3 * double(now.QuadPart - before.QuadPart) / double(rate.QuadPart) / (frames - 24));
  }
};

int main(int argc, char **argv) {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  const unsigned repeats = argc > 1 ? atoi(argv[1]) : 0, frames = argc > 2 ? atoi(argv[2]) : 0;
  if (frames) {
    if (frames < 48 || frames > 20000) fail("arguments");
    WNDCLASSW wc{};
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.lpfnWndProc = DefWindowProcW;
    wc.lpszClassName = L"DXMTEffects12";
    if (!RegisterClassW(&wc)) fail("class");
    HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, wc.lpszClassName, L"", WS_POPUP, 0, 0, 320, 180, nullptr, nullptr, wc.hInstance, nullptr);
    if (!window) fail("window");
    {
      App app;
      app.start();
      app.turns(window, frames);
    }
    DestroyWindow(window);
  } else {
    App app;
    app.start();
    if (repeats) for (unsigned round = 0; round < 2; ++round) for (const auto &c : heavy) app.run(c, repeats, true);
    else for (const auto &c : cases) app.run(c, 1, false);
    app.wait();
  }
  std::printf("EFFECTS12 end\n");
  return 0;
}
