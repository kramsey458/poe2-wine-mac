// SPDX-License-Identifier: LGPL-2.1-or-later
// Invented blended passes on both sides of each condition of patch 68.
// Offscreen. No window, files, assets or input. check68_wine.py builds and runs it.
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

enum { Clean = 0, DepthWrite = 1, NoMask = 2, NoDepth = 4, Layers = 8, Query = 16 };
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
};
// Timed only. The same sprites, spread over the screen and then stacked in its middle.
static const Case heavy[] = {
    {"wide", 2400, 1350, 20, 30, 0, Clean, 1, 1.6f, .24f, 24, true},
    {"deep", 2400, 1350, 20, 30, 0, Clean, 1, .25f, .24f, 24, true},
    {"few-heavy", 2400, 1350, 2, 30, 0, Clean, 1, .25f, .24f, 24, false},
    {"quarter", 600, 338, 1, 60, 0, Clean, 1, .8f, .5f, 24, true},
    {"quarter-flat", 600, 338, 1, 1, 0, Clean, 1, .0f, 6.0f, 200, true},
    {"cheap", 2400, 1350, 10, 20, 0, Clean, 1, 1.6f, .05f, 0, true}, // The price of the option, with little to win.
};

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
      } else if (l == 1) {
        d->OMSetRenderTargets(2, views, FALSE, c.flags & NoDepth ? nullptr : &z);
        d->SetGraphicsRootSignature(root.Get());
        const D3D12_VIEWPORT v{0, 0, float(c.width), float(c.height), 0, 1};
        const D3D12_RECT s{0, 0, LONG(c.width), LONG(c.height)};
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
    size_t painted = 0;
    const unsigned char *bytes;
    OK(back->Map(0, nullptr, (void **)&bytes));
    for (const auto &part : parts) {
      UINT rows = part.at.Footprint.Height, row = part.at.Footprint.Width * 4;
      for (UINT y = 0; y < rows; ++y) {
        const auto *line = (const UINT *)(bytes + part.at.Offset + UINT64(y) * part.at.Footprint.RowPitch);
        for (UINT x = 0; x < row / 4; ++x) { hash = (hash ^ line[x]) * 1099511628211ull; painted += line[x] != *(const UINT *)(bytes + part.at.Offset); }
      }
    }
    back->Unmap(0, nullptr);
    if (c.flags & Query) {
      const UINT64 *v;
      OK(seen->Map(0, nullptr, (void **)&v));
      samples = *v;
      seen->Unmap(0, nullptr);
    }
    std::printf("%s %s %u %u %016llx %llu %llu\n", timed ? "HEAVY12" : "EFFECT12", c.name, unsigned(c.small), repeats, (unsigned long long)hash,
                (unsigned long long)painted, (unsigned long long)samples);
    std::fflush(stdout);
  }
};

int main(int argc, char **argv) {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  const unsigned repeats = argc > 1 ? atoi(argv[1]) : 0;
  {
    App app;
    app.start();
    if (repeats) for (unsigned round = 0; round < 2; ++round) for (const auto &c : heavy) app.run(c, repeats, true);
    else for (const auto &c : cases) app.run(c, 1, false);
    app.wait();
  }
  std::printf("EFFECTS12 end\n");
  return 0;
}
