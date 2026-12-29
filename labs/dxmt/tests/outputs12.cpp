// SPDX-License-Identifier: LGPL-2.1-or-later
// Invented vertex and pixel shaders for patch 79, which hands over only the numbers that are read.
// Offscreen. No files, assets or input. check79_wine.py builds and runs it, and supplies the DXIL programs.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include "outputs.dxil.h"

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "OUTPUTS12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

// Triangles of every size, some of them behind the eye, all with their own w. Values that lose bits when they are rounded.
static const char source[] = R"HLSL(
cbuffer Scene : register(b0) { uint base; uint pick; float shift; float unused; };
float hash(uint n) { n = (n << 13) ^ n; n = n * (n * n * 15731 + 789221) + 1376312589; return (n & 0xffffff) / 16777216.0; }
float4 four(uint n) { return float4(hash(n), hash(n + 1), hash(n + 2), hash(n + 3)) * 3.7 - 1.3; }
float4 place(uint v, uint i) {
  float2 c = float2(v == 1, v == 2) * 1.4 - 0.5;
  uint n = (i + base) * 11;
  float w = 0.4 + 2.5 * hash(n + v + 3) - (i % 9 == 0 ? 0.9 : 0.0);
  float2 at = (float2(hash(n), hash(n + 1)) - 0.5) * 2.2 + c * (0.05 + 0.9 * hash(n + 2));
  return float4(at * w, (0.2 + 0.6 * hash(n + v + 6)) * w, w);
}
struct Wide { float4 p : SV_Position; float4 t[10] : TEXCOORD0; };
Wide vs_wide(uint v : SV_VertexID, uint i : SV_InstanceID) {
  Wide r; r.p = place(v, i);
  for (uint k = 0; k < 10; ++k) r.t[k] = four(i * 131 + v * 17 + k * 5);
  return r;
}
float4 ps_few(Wide v) : SV_Target { return float4(v.t[1].z, v.t[4].x, v.t[4].w, v.t[9].y); }
float4 ps_all(Wide v) : SV_Target { float4 s = 0; for (uint k = 0; k < 10; ++k) s = s * 0.7 + v.t[k].wxzy; return s; }
float4 ps_index(Wide v) : SV_Target { return v.t[(uint(v.p.x) / 8 + pick) % 10].yzwx; }
float4 ps_slope(Wide v) : SV_Target { return float4(ddx(v.t[2].y), ddy(v.t[2].y), fwidth(v.t[7].w), v.t[2].y); }
float4 ps_place(Wide v, bool front : SV_IsFrontFace) : SV_Target { return float4(v.p.xy * 0.01, v.p.z, front ? v.t[0].x : v.p.w); }
float4 ps_none() : SV_Target { return float4(0.1, 0.2, 0.3, 0.4); }
)HLSL"
// The kinds of interpolation, whole numbers, short numbers, packed semantics and clip distances.
R"HLSL(
#ifndef __DXC_VERSION_MAJOR
#define sample // Wine's compiler knows neither this word nor the functions of ps_pull.
#endif
struct Kinds {
  float4 p : SV_Position;
  nointerpolation uint4 a : A; nointerpolation int2 b : B; nointerpolation float3 flat : FLAT;
  noperspective float4 c : C; centroid float4 d : D; noperspective centroid float2 e : E;
  float2 f : F; float g : G; min16float3 h : H; sample float3 s : S; float clip : SV_ClipDistance0; float cull : SV_ClipDistance1;
};
Kinds vs_kinds(uint v : SV_VertexID, uint i : SV_InstanceID) {
  Kinds r; uint n = i * 97 + v * 13;
  r.p = place(v, i); r.a = uint4(n * 2654435761u, n ^ 0x80000001u, n, ~n); r.b = int2(-int(n), n * 7);
  r.flat = four(n).xyz; r.c = four(n + 4); r.d = four(n + 8); r.e = four(n + 12).xy; r.f = four(n + 16).zw; r.g = hash(n + 20);
  r.h = min16float3(four(n + 24).xyz); r.s = four(n + 28).xyz; r.clip = hash(n + 32) - 0.2; r.cull = hash(n + 33) - 0.1;
  return r;
}
float4 ps_kinds(Kinds v) : SV_Target {
  return float4(float(v.a.y & 0xffff) + v.flat.z, v.c.w + v.d.y * 0.3, v.e.y + v.g + float(v.b.x), v.f.x * float(v.h.y));
}
float4 ps_kinds_rest(Kinds v) : SV_Target {
  return float4(float(v.a.w >> 12) + v.flat.x, v.c.x - v.d.z, v.e.x * v.f.y, float(v.h.z) + float(v.b.y & 255));
}
float4 ps_sample(Kinds v) : SV_Target { return float4(v.s.zx, v.d.w, v.f.x); }
#ifdef __DXC_VERSION_MAJOR
float4 ps_pull(Kinds v, uint k : SV_SampleIndex) : SV_Target {
  return float4(EvaluateAttributeAtSample(v.f, k).y, EvaluateAttributeCentroid(v.f).x, EvaluateAttributeSnapped(v.f, int2(3, -5)).x, v.d.z);
}
#endif
struct Many { float4 p : SV_Position; float4 t[30] : TEXCOORD0; };
Many vs_many(uint v : SV_VertexID, uint i : SV_InstanceID) {
  Many r; r.p = place(v, i);
  for (uint k = 0; k < 30; ++k) r.t[k] = four(i * 131 + v * 17 + k * 5);
  return r;
}
float4 ps_many(Many v) : SV_Target { float4 s = 0; for (uint k = 0; k < 30; ++k) s = s * 0.9 + v.t[k].zwyx; return s; }
float4 ps_many_few(Many v) : SV_Target { return float4(v.t[29].w, v.t[0].x, v.t[13].z, v.t[21].y); }
// The sum t goes into two numbers of an output, and ps_shared reads one of them. If the other is dropped, Metal may add in another order.
struct Shared { float4 p : SV_Position; float4 a : A; float4 b : B; };
Shared vs_shared(uint v : SV_VertexID, uint i : SV_InstanceID) {
  Shared r; uint n = i * 53 + v * 19;
  float4 k = four(n), t = four(n + 4) + four(n + 8) * k.wzyx;
  r.p = place(v, i); r.a = float4(k.xy + t.xy, t.xy * 1.7); r.b = float4(t.zw * 0.9, k.zw + t.zw);
  return r;
}
float4 ps_shared(Shared v) : SV_Target { return float4(v.a.x - v.a.y * 2, v.b.z + v.b.w * 3, v.a.x * v.b.w, 1); }
// The same where it is harder to keep the others: one is never written, two are equal, or the selection begins with one never written.
struct Odd { float4 p : SV_Position; float4 a : A; float4 b : B; float4 c : C; };
Odd vs_odd(uint v : SV_VertexID, uint i : SV_InstanceID) {
  Odd r; uint n = i * 59 + v * 23;
  float4 k = four(n), t = four(n + 4) + four(n + 8) * k.wzyx;
  r.p = place(v, i);
  r.a.xyz = float3(k.x + t.x, t.x * 1.7, t.x * 0.9);
  r.b = float4(k.y + t.y, t.y * 1.7, t.y * 1.7, k.y);
  r.c.yzw = float3(k.z + t.z, t.z * 1.7, t.z * 0.9);
  return r;
}
float4 ps_unwritten(Odd v) : SV_Target { return float4(v.a.x * 2, 3 - v.a.x, 0, 1); }
float4 ps_equal(Odd v) : SV_Target { return float4(v.b.x * 2, 3 - v.b.x, 0, 1); }
float4 ps_first(Odd v) : SV_Target { return float4(v.c.y * 2, 3 - v.c.y, v.c.x == 1234.5 ? 1 : 0, 1); }
[maxvertexcount(3)] void gs(triangle Wide v[3], inout TriangleStream<Wide> o) {
  for (uint k = 0; k < 3; ++k) { Wide r = v[k]; r.t[4].x += shift; o.Append(r); }
}
)HLSL";

enum { Clean = 0, Equal = 1, Blend = 2, Dxil = 4 };  // Dxil: not from DXBC.
struct Case { const char *name, *vs, *ps; unsigned samples, flags; const char *gs; };
static const Case cases[] = {
    {"few", "vs_wide", "ps_few", 1, Clean, nullptr},
    {"all", "vs_wide", "ps_all", 1, Blend, nullptr},
    {"index", "vs_wide", "ps_index", 1, Clean, nullptr},
    {"slope", "vs_wide", "ps_slope", 1, Clean, nullptr},
    {"place", "vs_wide", "ps_place", 1, Clean, nullptr},
    {"none", "vs_wide", "ps_none", 1, Blend, nullptr},
    {"few-samples", "vs_wide", "ps_few", 4, Clean, nullptr},
    // Depth alone first, then only the pixels with exactly that depth. The first pipeline has no pixel shader.
    {"equal", "vs_wide", "ps_few", 1, Equal, nullptr},
    {"kinds", "vs_kinds", "ps_kinds", 1, Clean, nullptr},
    {"kinds-rest", "vs_kinds", "ps_kinds_rest", 1, Clean, nullptr},
    {"kinds-samples", "vs_kinds", "ps_kinds", 4, Clean, nullptr},
    {"sample", "vs_kinds", "ps_sample", 4, Clean, nullptr},
    {"pull", "vs_kinds", "ps_pull", 4, Dxil, nullptr},
    {"many", "vs_many", "ps_many", 1, Clean, nullptr},
    {"many-few", "vs_many", "ps_many_few", 1, Equal, nullptr},
    {"shared", "vs_shared", "ps_shared", 1, Clean, nullptr},
    {"unwritten", "vs_odd", "ps_unwritten", 1, Clean, nullptr},
    {"equal-numbers", "vs_odd", "ps_equal", 1, Clean, nullptr},
    {"unwritten-first", "vs_odd", "ps_first", 1, Clean, nullptr},
    {"geometry", "vs_wide", "ps_few", 1, Clean, "gs"},
};
constexpr UINT Width = 640, Height = 360, Copies = 60;

static DWORD WINAPI watchdog(void *) {
  Sleep(100000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12Fence> fence;
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT64 serial = 0;
  bool dxil = false;

  D3D12_SHADER_BYTECODE program(const char *entry, ComPtr<ID3DBlob> &keep) {
    if (!entry) return {};
    if (dxil) {
      for (const auto &p : dxil_programs) if (!std::strcmp(p.name, entry)) return {p.data, p.size};
      fail(entry);
    }
    const std::string profile = std::string(entry, 2) + "_5_0";
    ComPtr<ID3DBlob> error;
    const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "outputs", nullptr, nullptr, entry, profile.c_str(), D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &keep, &error);
    if (FAILED(hr)) {
      if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
      fail(entry, hr);
    }
    return {keep->GetBufferPointer(), keep->GetBufferSize()};
  }
  ComPtr<ID3D12Resource> resource(D3D12_HEAP_TYPE type, const D3D12_RESOURCE_DESC &d, D3D12_RESOURCE_STATES state, const D3D12_CLEAR_VALUE *clear) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, state, clear, IID_PPV_ARGS(&r)));
    return r;
  }
  ComPtr<ID3D12Resource> image(DXGI_FORMAT format, unsigned samples, D3D12_RESOURCE_FLAGS flags) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = Width; d.Height = Height; d.DepthOrArraySize = d.MipLevels = 1; d.Format = format; d.SampleDesc.Count = samples; d.Flags = flags;
    D3D12_CLEAR_VALUE clear{};
    clear.Format = format;
    if (flags & D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL) clear.DepthStencil.Depth = 1;
    return resource(D3D12_HEAP_TYPE_DEFAULT, d, flags & D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL ? D3D12_RESOURCE_STATE_DEPTH_WRITE : D3D12_RESOURCE_STATE_RENDER_TARGET, &clear);
  }
  ComPtr<ID3D12PipelineState> pipeline(const Case &c, bool depth_only) {
    ComPtr<ID3DBlob> keep[3];
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = program(c.vs, keep[0]);
    if (!depth_only) g.PS = program(c.ps, keep[1]);
    g.GS = program(c.gs, keep[2]);
    auto &t = g.BlendState.RenderTarget[0];
    t.BlendEnable = !!(c.flags & Blend);
    t.SrcBlend = t.SrcBlendAlpha = D3D12_BLEND_ONE;
    t.DestBlend = t.DestBlendAlpha = D3D12_BLEND_INV_SRC_ALPHA;
    t.BlendOp = t.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    t.RenderTargetWriteMask = depth_only ? 0 : D3D12_COLOR_WRITE_ENABLE_ALL;
    if (!depth_only) { g.RTVFormats[0] = DXGI_FORMAT_R32G32B32A32_FLOAT; g.NumRenderTargets = 1; }
    g.SampleMask = UINT_MAX;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.RasterizerState.DepthClipEnable = TRUE;
    g.DepthStencilState.DepthEnable = TRUE;
    g.DepthStencilState.DepthFunc = c.flags & Equal && !depth_only ? D3D12_COMPARISON_FUNC_EQUAL : c.flags & Blend ? D3D12_COMPARISON_FUNC_ALWAYS : D3D12_COMPARISON_FUNC_LESS;
    g.DepthStencilState.DepthWriteMask = c.flags & Equal && !depth_only ? D3D12_DEPTH_WRITE_MASK_ZERO : D3D12_DEPTH_WRITE_MASK_ALL;
    g.DSVFormat = DXGI_FORMAT_D32_FLOAT;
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
    D3D12_ROOT_PARAMETER p{};
    p.ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p.Constants.Num32BitValues = 4;
    D3D12_ROOT_SIGNATURE_DESC r{1, &p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  }
  void run(const Case &c) {
    auto color = image(DXGI_FORMAT_R32G32B32A32_FLOAT, c.samples, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET);
    auto depth = image(DXGI_FORMAT_D32_FLOAT, c.samples, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL);
    ComPtr<ID3D12DescriptorHeap> rtv, dsv;
    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = 1;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsv)));
    const auto view = rtv->GetCPUDescriptorHandleForHeapStart(), z = dsv->GetCPUDescriptorHandleForHeapStart();
    device->CreateRenderTargetView(color.Get(), nullptr, view);
    device->CreateDepthStencilView(depth.Get(), nullptr, z);
    ComPtr<ID3D12PipelineState> first, main = pipeline(c, false);
    if (c.flags & Equal) first = pipeline(c, true);
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> list;
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&list)));
    const float none[4] = {};
    list->ClearRenderTargetView(view, none, 0, nullptr);
    list->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
    list->SetGraphicsRootSignature(root.Get());
    const D3D12_VIEWPORT v{0, 0, float(Width), float(Height), 0, 1};
    const D3D12_RECT s{0, 0, LONG(Width), LONG(Height)};
    list->RSSetViewports(1, &v);
    list->RSSetScissorRects(1, &s);
    list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    const struct { UINT base, pick; float shift, unused; } k{17, 3, .25f, 0};
    list->SetGraphicsRoot32BitConstants(0, 4, &k, 0);
    if (first) {
      list->OMSetRenderTargets(0, nullptr, FALSE, &z);
      list->SetPipelineState(first.Get());
      list->DrawInstanced(3, Copies, 0, 0);
    }
    list->OMSetRenderTargets(1, &view, FALSE, &z);
    list->SetPipelineState(main.Get());
    list->DrawInstanced(3, Copies, 0, 0);
    // Take the color out, resolved if it has samples.
    ComPtr<ID3D12Resource> from = color;
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {color.Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_RENDER_TARGET, c.samples > 1 ? D3D12_RESOURCE_STATE_RESOLVE_SOURCE : D3D12_RESOURCE_STATE_COPY_SOURCE};
    list->ResourceBarrier(1, &b);
    if (c.samples > 1) {
      from = image(DXGI_FORMAT_R32G32B32A32_FLOAT, 1, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET);
      b.Transition = {from.Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_RESOLVE_DEST};
      list->ResourceBarrier(1, &b);
      list->ResolveSubresource(from.Get(), 0, color.Get(), 0, DXGI_FORMAT_R32G32B32A32_FLOAT);
      b.Transition.StateBefore = D3D12_RESOURCE_STATE_RESOLVE_DEST; b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
      list->ResourceBarrier(1, &b);
    }
    const auto desc = from->GetDesc();
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT at{};
    UINT64 size;
    device->GetCopyableFootprints(&desc, 0, 1, 0, &at, nullptr, nullptr, &size);
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = size; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    auto back = resource(D3D12_HEAP_TYPE_READBACK, d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr);
    D3D12_TEXTURE_COPY_LOCATION to{}, in{};
    to.pResource = back.Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; to.PlacedFootprint = at;
    in.pResource = from.Get(); in.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    list->CopyTextureRegion(&to, 0, 0, 0, &in, nullptr);
    OK(list->Close());
    ID3D12CommandList *all[] = {list.Get()};
    queue->ExecuteCommandLists(1, all);
    OK(queue->Signal(fence.Get(), ++serial));
    OK(fence->SetEventOnCompletion(serial, event));
    if (WaitForSingleObject(event, 30000)) fail("timeout");
    OK(device->GetDeviceRemovedReason());
    const unsigned char *bytes;
    OK(back->Map(0, nullptr, (void **)&bytes));
    UINT64 hash = 1469598103934665603ull;
    unsigned painted = 0;
    for (UINT y = 0; y < Height; ++y) {
      const auto *line = (const UINT *)(bytes + UINT64(y) * at.Footprint.RowPitch);
      for (UINT x = 0; x < Width * 4; ++x) hash = (hash ^ line[x]) * 1099511628211ull;
      for (UINT x = 0; x < Width; ++x) painted += line[x * 4] || line[x * 4 + 1] || line[x * 4 + 2] || line[x * 4 + 3];
    }
    back->Unmap(0, nullptr);
    std::printf("OUTPUT12 %s-%s %016llx %u\n", dxil ? "dxil" : "dxbc", c.name, (unsigned long long)hash, painted);
    std::fflush(stdout);
  }
};

int main() {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  App app;
  app.start();
  for (const bool dxil : {false, true}) {
    app.dxil = dxil;
    for (const auto &c : cases) if (dxil || !(c.flags & Dxil)) app.run(c);
  }
  std::printf("OUTPUTS12 end\n");
  return 0;
}
