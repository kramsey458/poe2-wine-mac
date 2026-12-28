// SPDX-License-Identifier: LGPL-2.1-or-later
// Review of patches 56, 57 and 68 together, over many frames. Offscreen, invented data only. check_evening.py runs it.
//
// play FRAMES EARLY  a small game with three frames in flight. Every frame rewrites its part of an upload ring,
//   fills committed, placed, aliased and compute-written buffers, makes all descriptors again in a moving part of
//   one heap, so that a slot changes its type, and reads them with valid and invalid indexes. Its packed color
//   targets keep a history over all frames and are drawn, blended, written by the CPU and by compute, cleared,
//   copied, resolved and read back. Every 24 frames the area changes: all targets and buffers are made again at
//   another size, while frames that use the old ones are still in flight. Now and then nothing is presented for a
//   while and the window changes its size, as after switching to another app. From frame EARLY on, the queue waits
//   for the compute queue before that has promised its signal.
// raw ...  the same, but every frame reads back every target.
// play FRAMES EARLY LABEL FRAME... also writes the pictures of these frames to files.
//   With a file expected.txt from an earlier log, the first frame that differs from it is written as well.
// stray FRAMES KIND  the compute queue stores behind a view (KIND 1) or to a null view (2) or stays inside (0). D3D12 drops
//   such stores. At the same time a pixel shader reads null views and records behind live views. All of that has to be zero.
// memory CYCLES EARLY  makes, uses and releases the same areas again and again and prints the memory of the device.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <set>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
using Buf = ComPtr<ID3D12Resource>;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::printf("EVENING error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stdout);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

constexpr UINT Slots = 3, RW = 512, RH = 256, RingBytes = 512 << 10, StatBytes = 384 << 10, GpuBytes = 256 << 10, PlacedBytes = 192 << 10, Part = 1200, RawEnd = 400 << 10;
constexpr UINT strides[5] = {8, 16, 36, 140, 2048};
constexpr DXGI_FORMAT P = DXGI_FORMAT_R11G11B10_FLOAT, U4 = DXGI_FORMAT_R32G32B32A32_UINT, U2 = DXGI_FORMAT_R32G32_UINT, U1 = DXGI_FORMAT_R32_UINT,
                      Z = DXGI_FORMAT_D32_FLOAT, N = DXGI_FORMAT_UNKNOWN;
constexpr auto RT = D3D12_RESOURCE_STATE_RENDER_TARGET, SRC = D3D12_RESOURCE_STATE_COPY_SOURCE, DST = D3D12_RESOURCE_STATE_COPY_DEST,
               UAV = D3D12_RESOURCE_STATE_UNORDERED_ACCESS, COMMON = D3D12_RESOURCE_STATE_COMMON;
constexpr auto READ = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;

struct Random {
  UINT64 s;
  UINT operator()() { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return UINT(s * 0x2545f4914f6cdd1dull >> 32); }
  UINT operator()(UINT n) { return (*this)() % n; }
};
static UINT64 mix(UINT64 h, const BYTE *p, size_t n) {
  for (; n >= 8; p += 8, n -= 8) { UINT64 w; std::memcpy(&w, p, 8); h = (h ^ w) * 0x9fb21c651e98df25ull; h ^= h >> 29; }
  for (; n; --n) h = (h ^ *p++) * 0x100000001b3ull;
  return h;
}
static D3D12_RESOURCE_DESC describe(UINT64 bytes, bool writes) {
  D3D12_RESOURCE_DESC d{};
  d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  d.Width = bytes; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  if (writes) d.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
  return d;
}
static D3D12_RESOURCE_DESC describe(UINT w, UINT h, DXGI_FORMAT f, D3D12_RESOURCE_FLAGS flags, UINT samples = 1) {
  D3D12_RESOURCE_DESC d{};
  d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
  d.Width = w; d.Height = h; d.DepthOrArraySize = d.MipLevels = 1; d.Format = f; d.SampleDesc.Count = samples; d.Flags = flags;
  return d;
}

struct Tex { Buf r; DXGI_FORMAT f = N; UINT w = 0, h = 0; D3D12_RESOURCE_STATES s = COMMON; };
// Everything that an area change replaces. It lives until the last frame that uses it is done.
struct Area {
  UINT w, h, first = 0;
  Tex cur, aux, hist[2], cpu, half, flat, many, words, sum, read, none, z;
  Buf stat, gpu[Slots], placed, placedUp, pass, back[Slots];
  void *upPtr = nullptr;
  UINT64 noneAt = 0, sumAt = 0, rawAt = 0, total = 0;
  ComPtr<ID3D12Heap> heap, upHeap;
};

struct Game {
  ComPtr<ID3D12Device> d;
  ComPtr<IDXGIAdapter3> adapter;
  ComPtr<IDXGIFactory5> factory;
  ComPtr<ID3D12CommandQueue> queue, side;
  ComPtr<ID3D12Fence> fence, gate;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> read, scene, sprite, nothing, mixer, halver, edge, sum, show, make, fx;
  ComPtr<ID3D12DescriptorHeap> views, staging, rtvs, dsvs;
  ComPtr<ID3D12CommandAllocator> alloc[Slots][3];
  ComPtr<ID3D12GraphicsCommandList> list[2], async;
  ComPtr<IDXGISwapChain3> swap;
  HWND window = nullptr;
  Buf back[Slots], ring;
  BYTE *ringPtr = nullptr;
  std::vector<ComPtr<IUnknown>> trash[Slots];
  std::shared_ptr<Area> area, used[Slots];
  UINT64 done[Slots]{}, serial = 0;
  std::set<UINT> wanted; // frames whose pictures go to a file
  std::string label;
  std::vector<std::string> expected; // the lines of an earlier run
  bool rawToo[Slots]{};
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT inc = 0, rtvInc = 0, at = 0, rtvAt = 0, scW = 320, scH = 180;
  ID3D12GraphicsCommandList *c = nullptr;

  static std::vector<BYTE> load(const char *name) {
    const std::string path = std::string("C:\\evening\\") + name + ".dxil";
    std::FILE *f = std::fopen(path.c_str(), "rb");
    if (!f) fail(path.c_str());
    std::vector<BYTE> v(1 << 20);
    v.resize(std::fread(v.data(), 1, v.size(), f));
    std::fclose(f);
    return v;
  }
  ComPtr<ID3D12PipelineState> draws(const char *vs, const char *ps, std::initializer_list<DXGI_FORMAT> to, bool blend = false, UINT samples = 1, bool depth = false) {
    const auto v = load(vs), p = load(ps);
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {v.data(), v.size()}; g.PS = {p.data(), p.size()};
    g.SampleMask = ~0u;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID; g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE; g.RasterizerState.DepthClipEnable = TRUE;
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    g.SampleDesc.Count = samples;
    g.BlendState.IndependentBlendEnable = TRUE;
    for (auto f : to) {
      auto &b = g.BlendState.RenderTarget[g.NumRenderTargets];
      if (blend) b = {TRUE, FALSE, g.NumRenderTargets ? D3D12_BLEND_SRC_ALPHA : D3D12_BLEND_ONE, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD,
                      D3D12_BLEND_ONE, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, 15};
      b.RenderTargetWriteMask = 15;
      g.RTVFormats[g.NumRenderTargets++] = f;
    }
    if (blend || depth) {
      g.DSVFormat = Z;
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL;
    }
    ComPtr<ID3D12PipelineState> o;
    OK(d->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&o)));
    return o;
  }
  ComPtr<ID3D12PipelineState> computes(const char *cs) {
    const auto v = load(cs);
    D3D12_COMPUTE_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.CS = {v.data(), v.size()};
    ComPtr<ID3D12PipelineState> o;
    OK(d->CreateComputePipelineState(&g, IID_PPV_ARGS(&o)));
    return o;
  }
  void start(HWND w) {
    window = w;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    ComPtr<IDXGIAdapter1> first;
    OK(factory->EnumAdapters1(0, &first));
    OK(first.As(&adapter));
    OK(D3D12CreateDevice(first.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(d->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    q.Type = D3D12_COMMAND_LIST_TYPE_COMPUTE;
    OK(d->CreateCommandQueue(&q, IID_PPV_ARGS(&side)));
    OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&gate)));
    D3D12_DESCRIPTOR_RANGE ranges[3] = {{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 7, 0, 0, 0}, {D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 7, 8, 0, 0}, {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 3, 0, 0, 0}};
    D3D12_ROOT_PARAMETER p[5]{};
    p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p[0].Constants = {0, 0, 8};
    for (UINT i = 0; i < 3; ++i) { p[i + 1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE; p[i + 1].DescriptorTable = {1, &ranges[i]}; }
    p[4].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
    p[4].Descriptor = {15, 0};
    D3D12_STATIC_SAMPLER_DESC s{};
    s.Filter = D3D12_FILTER_MIN_MAG_MIP_LINEAR;
    s.AddressU = s.AddressV = s.AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
    s.MaxLOD = 100; s.MaxAnisotropy = 1; s.ComparisonFunc = D3D12_COMPARISON_FUNC_ALWAYS;
    D3D12_ROOT_SIGNATURE_DESC r{5, p, 1, &s, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(d->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    read = draws("vs_full", "ps_read", {U4}); scene = draws("vs_full", "ps_scene", {P, P}); sprite = draws("vs_sprite", "ps_sprite", {P, P}, true);
    nothing = draws("vs_sprite", "ps_none", {U4}, false, 1, true);
    mixer = draws("vs_full", "ps_mix", {P}); halver = draws("vs_full", "ps_half", {P}); edge = draws("vs_full", "ps_edge", {P}, false, 4);
    sum = draws("vs_full", "ps_sum", {U2}); show = draws("vs_full", "ps_show", {DXGI_FORMAT_R8G8B8A8_UNORM});
    make = computes("cs_make"); fx = computes("cs_fx");
    auto heap = [&](D3D12_DESCRIPTOR_HEAP_TYPE t, UINT n, bool visible) {
      D3D12_DESCRIPTOR_HEAP_DESC h{t, n, visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
      ComPtr<ID3D12DescriptorHeap> o;
      OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&o)));
      return o;
    };
    views = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Part * Slots, true);
    staging = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 32, false);
    rtvs = heap(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 64 * Slots, false);
    dsvs = heap(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, Slots, false);
    inc = d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    rtvInc = d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    for (auto &slot : alloc) for (UINT i = 0; i < 3; ++i)
      OK(d->CreateCommandAllocator(i == 2 ? D3D12_COMMAND_LIST_TYPE_COMPUTE : D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&slot[i])));
    for (UINT i = 0; i < 2; ++i) { OK(d->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc[0][i].Get(), nullptr, IID_PPV_ARGS(&list[i]))); OK(list[i]->Close()); }
    OK(d->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_COMPUTE, alloc[0][2].Get(), nullptr, IID_PPV_ARGS(&async)));
    OK(async->Close());
    ring = buffer(D3D12_HEAP_TYPE_UPLOAD, RingBytes * Slots);
    OK(ring->Map(0, nullptr, (void **)&ringPtr));
    if (window) {
      DXGI_SWAP_CHAIN_DESC1 s1{};
      s1.Width = scW; s1.Height = scH; s1.Format = DXGI_FORMAT_R8G8B8A8_UNORM; s1.BufferCount = Slots; s1.SampleDesc.Count = 1;
      s1.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT; s1.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD; s1.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
      ComPtr<IDXGISwapChain1> chain;
      OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &s1, nullptr, nullptr, &chain));
      OK(chain.As(&swap));
      for (UINT i = 0; i < Slots; ++i) OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
    }
  }
  Buf buffer(D3D12_HEAP_TYPE type, UINT64 bytes, bool writes = false) {
    D3D12_HEAP_PROPERTIES h{type, {}, {}, 1, 1};
    const auto r = describe(bytes, writes);
    Buf b;
    OK(d->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &r, type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ : type == D3D12_HEAP_TYPE_READBACK ? DST : COMMON,
                                  nullptr, IID_PPV_ARGS(&b)));
    return b;
  }
  Tex texture(UINT w, UINT h, DXGI_FORMAT f, D3D12_RESOURCE_FLAGS flags, UINT samples = 1) {
    D3D12_HEAP_PROPERTIES hp{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
    const auto r = describe(w, h, f, flags, samples);
    Tex t{nullptr, f, w, h, COMMON};
    OK(d->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &r, COMMON, nullptr, IID_PPV_ARGS(&t.r)));
    return t;
  }
  std::shared_ptr<Area> newArea(UINT w, UINT h) {
    auto a = std::make_shared<Area>();
    constexpr auto T = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    a->w = w; a->h = h;
    a->cur = texture(w, h, P, T); a->aux = texture(w, h, P, T | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
    a->hist[0] = texture(w, h, P, T); a->hist[1] = texture(w, h, P, T); a->cpu = texture(w, h, P, T); a->flat = texture(w, h, P, T);
    a->many = texture(w, h, P, T, 4); a->words = texture(w, h, U1, D3D12_RESOURCE_FLAG_NONE); a->sum = texture(w, h, U2, T);
    a->read = texture(RW, RH, U4, T); a->none = texture(w, h, U4, T); a->z = texture(w, h, Z, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL);
    a->stat = buffer(D3D12_HEAP_TYPE_DEFAULT, StatBytes);
    for (auto &g : a->gpu) g = buffer(D3D12_HEAP_TYPE_DEFAULT, GpuBytes, true);
    // A buffer that ends where its heap ends, over the same memory as a packed texture.
    const auto half = describe(std::max(w / 2, 1u), std::max(h / 2, 1u), P, T);
    const auto need = d->GetResourceAllocationInfo(0, 1, &half);
    const UINT64 heapBytes = std::max<UINT64>((need.SizeInBytes + 65535) & ~65535ull, PlacedBytes);
    D3D12_HEAP_DESC hd{heapBytes, {D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1}, std::max<UINT64>(need.Alignment, 65536), D3D12_HEAP_FLAG_NONE};
    OK(d->CreateHeap(&hd, IID_PPV_ARGS(&a->heap)));
    OK(d->CreatePlacedResource(a->heap.Get(), 0, &half, COMMON, nullptr, IID_PPV_ARGS(&a->half.r)));
    a->half.f = P; a->half.w = w / 2; a->half.h = h / 2;
    const auto pb = describe(PlacedBytes, false);
    OK(d->CreatePlacedResource(a->heap.Get(), heapBytes - PlacedBytes, &pb, COMMON, nullptr, IID_PPV_ARGS(&a->placed)));
    hd = {PlacedBytes * Slots, {D3D12_HEAP_TYPE_UPLOAD, {}, {}, 1, 1}, 65536, D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS};
    OK(d->CreateHeap(&hd, IID_PPV_ARGS(&a->upHeap)));
    const auto up = describe(PlacedBytes * Slots, false);
    OK(d->CreatePlacedResource(a->upHeap.Get(), 0, &up, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&a->placedUp)));
    OK(a->placedUp->Map(0, nullptr, &a->upPtr));
    a->pass = buffer(D3D12_HEAP_TYPE_DEFAULT, UINT64(pitch(w, 4)) * h);
    a->noneAt = UINT64(pitch(RW, 16)) * RH;
    a->sumAt = a->noneAt + UINT64(pitch(w, 16)) * h;
    a->rawAt = (a->sumAt + UINT64(pitch(w, 8)) * h + 511) & ~511ull;
    a->total = a->rawAt + 7 * ((UINT64(pitch(w, 4)) * h + 511) & ~511ull);
    for (auto &b : a->back) b = buffer(D3D12_HEAP_TYPE_READBACK, a->total);
    return a;
  }
  static UINT pitch(UINT w, UINT bytes) { return (w * bytes + 255) & ~255u; }

  // ---- Recording ----
  void to(Tex &t, D3D12_RESOURCE_STATES s) { if (t.s != s) { barrier(t.r.Get(), t.s, s); t.s = s; } }
  void barrier(ID3D12Resource *r, D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
    D3D12_RESOURCE_BARRIER x{};
    x.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, a, b};
    c->ResourceBarrier(1, &x);
  }
  void alias(ID3D12Resource *before, ID3D12Resource *after) {
    D3D12_RESOURCE_BARRIER x{};
    x.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
    x.Aliasing = {before, after};
    c->ResourceBarrier(1, &x);
  }
  D3D12_CPU_DESCRIPTOR_HANDLE cpuAt(UINT i) const { return {views->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(i) * inc}; }
  D3D12_GPU_DESCRIPTOR_HANDLE gpuAt(UINT i) const { return {views->GetGPUDescriptorHandleForHeapStart().ptr + UINT64(i) * inc}; }
  D3D12_CPU_DESCRIPTOR_HANDLE target(ID3D12Resource *r) {
    const D3D12_CPU_DESCRIPTOR_HANDLE h{rtvs->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(rtvAt++) * rtvInc};
    d->CreateRenderTargetView(r, nullptr, h);
    return h;
  }
  void structured(ID3D12Resource *r, UINT64 begin, UINT64 bytes, UINT stride, Random &rnd, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    D3D12_SHADER_RESOURCE_VIEW_DESC v{};
    v.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
    v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    v.Buffer.StructureByteStride = stride;
    v.Buffer.NumElements = 1;
    if (r) {
      const UINT64 low = (begin + stride - 1) / stride, high = (begin + bytes) / stride;
      const UINT n = UINT(high - low);
      // A third of the views end with the buffer.
      v.Buffer.NumElements = 1 + rnd(rnd(2) ? std::min(n, 40u) : n);
      v.Buffer.FirstElement = rnd(3) ? low + rnd(n - v.Buffer.NumElements + 1) : high - v.Buffer.NumElements;
    }
    d->CreateShaderResourceView(r, &v, h);
  }
  // t0-t6 from every kind of buffer. Returns the first slot of the table.
  UINT buffers(Random &rnd, UINT slot, Area &a, bool placedNow, UINT &rootAt) {
    at += rnd(9); // Slots change their type from frame to frame.
    const UINT table = at;
    at += 7;
    const bool staged = rnd(2);
    auto handle = [&](UINT i) { return staged ? D3D12_CPU_DESCRIPTOR_HANDLE{staging->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(i) * inc} : cpuAt(table + i); };
    for (UINT i = 0; i < 5; ++i) {
      switch (rnd(9)) {
      case 0: case 1: structured(ring.Get(), UINT64(slot) * RingBytes, RingBytes, strides[i], rnd, handle(i)); break;
      case 2: structured(a.stat.Get(), 0, StatBytes, strides[i], rnd, handle(i)); break;
      case 3: structured(placedNow ? a.placed.Get() : a.stat.Get(), 0, placedNow ? PlacedBytes : StatBytes, strides[i], rnd, handle(i)); break;
      case 4: case 5: structured(a.gpu[slot].Get(), 0, GpuBytes, strides[i], rnd, handle(i)); break;
      case 6: structured(a.placedUp.Get(), UINT64(slot) * PlacedBytes, PlacedBytes, strides[i], rnd, handle(i)); break;
      case 7: { // A buffer for one frame. It is released while its descriptor stays behind.
        const UINT bytes = strides[i] * (1 + rnd(5));
        auto b = buffer(D3D12_HEAP_TYPE_UPLOAD, bytes);
        UINT *p;
        OK(b->Map(0, nullptr, (void **)&p));
        for (UINT k = 0; k < bytes / 4; ++k) p[k] = rnd();
        b->Unmap(0, nullptr);
        structured(b.Get(), 0, bytes, strides[i], rnd, handle(i));
        trash[slot].push_back(b);
        break;
      }
      default: structured(nullptr, 0, 0, strides[i], rnd, handle(i));
      }
    }
    D3D12_SHADER_RESOURCE_VIEW_DESC v{};
    v.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
    v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    v.Format = DXGI_FORMAT_R32_TYPELESS;
    v.Buffer.FirstElement = (UINT64(slot) * RingBytes + (rnd(64) << 8)) / 4;
    v.Buffer.NumElements = 1024 + 4;
    v.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_RAW;
    d->CreateShaderResourceView(ring.Get(), &v, handle(5));
    v.Format = DXGI_FORMAT_R32G32B32A32_UINT;
    v.Buffer.FirstElement = rnd(64);
    v.Buffer.NumElements = 256; // The shader also reads behind it.
    v.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_NONE;
    d->CreateShaderResourceView(rnd(5) ? a.stat.Get() : nullptr, &v, handle(6));
    if (staged) d->CopyDescriptorsSimple(7, cpuAt(table), staging->GetCPUDescriptorHandleForHeapStart(), D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    rootAt = rnd(256) * 256;
    return table;
  }
  UINT textures(Area &a, Tex *old, bool halfNow, Random &rnd) {
    at += rnd(5);
    const UINT table = at;
    at += 7;
    Tex *all[7] = {&a.cur, &a.aux, old, &a.cpu, halfNow ? &a.half : nullptr, &a.words, &a.flat};
    for (UINT i = 0; i < 7; ++i) {
      D3D12_SHADER_RESOURCE_VIEW_DESC v{};
      v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
      v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
      v.Format = all[i] ? all[i]->f : P;
      v.Texture2D.MipLevels = 1;
      d->CreateShaderResourceView(all[i] ? all[i]->r.Get() : nullptr, &v, cpuAt(table + i));
    }
    return table;
  }
  void constants(UINT seed, UINT frame, UINT w, UINT h, float x = 0, float y = 0, float z = 0, bool compute = false) {
    struct { UINT s, f, w, h; float t[4]; } k{seed, frame, w, h, {x, y, z, 0}};
    if (compute) c->SetComputeRoot32BitConstants(0, 8, &k, 0); else c->SetGraphicsRoot32BitConstants(0, 8, &k, 0);
  }
  void begin(ID3D12PipelineState *pso, std::initializer_list<Tex *> targets, const D3D12_CPU_DESCRIPTOR_HANDLE *depth = nullptr, const float *clear = nullptr) {
    D3D12_CPU_DESCRIPTOR_HANDLE h[4];
    UINT n = 0, w = 0, hh = 0;
    for (Tex *t : targets) { to(*t, RT); h[n++] = target(t->r.Get()); w = t->w; hh = t->h; }
    if (clear) for (UINT i = 0; i < n; ++i) c->ClearRenderTargetView(h[i], clear, 0, nullptr);
    c->OMSetRenderTargets(n, h, FALSE, depth);
    const D3D12_VIEWPORT v{0, 0, float(w), float(hh), 0, 1};
    const D3D12_RECT s{0, 0, LONG(w), LONG(hh)};
    c->RSSetViewports(1, &v);
    c->RSSetScissorRects(1, &s);
    c->SetPipelineState(pso);
  }
  static D3D12_TEXTURE_COPY_LOCATION whole(ID3D12Resource *r) {
    D3D12_TEXTURE_COPY_LOCATION l{};
    l.pResource = r;
    l.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    return l;
  }
  static D3D12_TEXTURE_COPY_LOCATION inBuffer(ID3D12Resource *r, UINT64 offset, DXGI_FORMAT f, UINT w, UINT h, UINT bytes) {
    D3D12_TEXTURE_COPY_LOCATION l{};
    l.pResource = r;
    l.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    l.PlacedFootprint = {offset, {f, w, h, 1, pitch(w, bytes)}};
    return l;
  }
  void toBuffer(Tex &t, ID3D12Resource *b, UINT64 offset, UINT bytes) {
    to(t, SRC);
    const auto x = inBuffer(b, offset, t.f, t.w, t.h, bytes), y = whole(t.r.Get());
    c->CopyTextureRegion(&x, 0, 0, 0, &y, nullptr);
  }
  // Raw words from the ring to a random place in the target. NaN and infinity are only for targets that nobody
  // draws to: a driver may change the payload of a NaN next to a drawn pixel, and the plain one does.
  void upload(Tex &t, UINT slot, Random &rnd, bool tame = false) {
    const UINT w = 1 + rnd(std::min(t.w, 200u)), h = 1 + rnd(std::min(t.h, 60u));
    const auto from = inBuffer(ring.Get(), UINT64(slot) * RingBytes + (tame ? RawEnd : 512ull * rnd(400)), t.f, w, h, 4), into = whole(t.r.Get());
    to(t, DST);
    c->CopyTextureRegion(&into, rnd(t.w - w + 1), rnd(t.h - h + 1), 0, &from, nullptr);
  }
  void move(Tex &from, Tex &into, Random &rnd) {
    if (&from == &into || from.f != into.f) return;
    const UINT w = 1 + rnd(std::min(from.w, into.w)), h = 1 + rnd(std::min(from.h, into.h));
    const UINT x = rnd(from.w - w + 1), y = rnd(from.h - h + 1);
    const D3D12_BOX box{x, y, 0, x + w, y + h, 1};
    to(from, SRC);
    to(into, DST);
    const auto a = whole(from.r.Get()), b = whole(into.r.Get());
    c->CopyTextureRegion(&b, rnd(into.w - w + 1), rnd(into.h - h + 1), 0, &a, &box);
  }
  void open(UINT slot, UINT i) {
    OK(list[i]->Reset(alloc[slot][i].Get(), nullptr));
    c = list[i].Get();
    prepare(false);
  }
  void prepare(bool compute) {
    ID3D12DescriptorHeap *h[] = {views.Get()};
    c->SetDescriptorHeaps(1, h);
    c->SetComputeRootSignature(root.Get());
    if (compute) return;
    c->SetGraphicsRootSignature(root.Get());
    c->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
  }
  void waitFor(UINT64 value) {
    if (fence->GetCompletedValue() >= value) return;
    OK(fence->SetEventOnCompletion(value, event));
    if (WaitForSingleObject(event, 30000)) fail("timeout");
  }
  // Prints the hashes of the frame that used this slot, then lets go of what it used.
  void collect(UINT slot) {
    if (!done[slot]) return;
    waitFor(done[slot]);
    OK(d->GetDeviceRemovedReason());
    Area &a = *used[slot];
    const BYTE *p;
    OK(a.back[slot]->Map(0, nullptr, (void **)&p));
    auto image = [&](UINT64 offset, UINT w, UINT h, UINT bytes) {
      UINT64 v = 0xcbf29ce484222325ull;
      for (UINT y = 0; y < h; ++y) v = mix(v, p + offset + UINT64(y) * pitch(w, bytes), size_t(w) * bytes);
      return v;
    };
    char text[640];
    int used_ = std::snprintf(text, sizeof(text), "F %llu %ux%u read=%016llx sum=%016llx", (unsigned long long)done[slot] - 1, a.w, a.h, (unsigned long long)image(0, RW, RH, 16),
                (unsigned long long)image(a.sumAt, a.w, a.h, 8));
    UINT zeros = 0;
    for (UINT y = 0; y < RH; ++y) for (UINT x = 0; x < RW; ++x) {
      const BYTE *q = p + UINT64(y) * pitch(RW, 16) + x * 16;
      zeros += std::all_of(q, q + 16, [](BYTE v) { return !v; });
    }
    used_ += std::snprintf(text + used_, sizeof(text) - used_, " zeros=%u", zeros);
    if (rawToo[slot]) for (UINT i = 0; i < 7; ++i)
      used_ += std::snprintf(text + used_, sizeof(text) - used_, " %s=%016llx", std::vector<const char *>{"cur", "aux", "hist", "cpu", "words", "flat", "half"}[i],
                  (unsigned long long)image(a.rawAt + i * ((UINT64(pitch(a.w, 4)) * a.h + 511) & ~511ull), i < 6 ? a.w : a.w / 2, i < 6 ? a.h : a.h / 2, 4));
    std::printf("%s\n", text);
    const size_t number = size_t(done[slot] - 1);
    const bool wrong = number < expected.size() && expected[number] != text;
    if (wrong) expected.clear(); // The first wrong frame is enough.
    nonzero(a, p, UINT(number));
    if (wrong || wanted.count(UINT(number))) {
      const std::string path = "C:\\evening\\" + label + "-" + std::to_string(done[slot] - 1) + ".bin";
      std::FILE *o = std::fopen(path.c_str(), "wb");
      const UINT64 head[6] = {a.w, a.h, a.sumAt, a.rawAt, a.total, rawToo[slot]};
      if (!o || std::fwrite(head, 1, sizeof(head), o) != sizeof(head) || std::fwrite(p, 1, size_t(a.total), o) != a.total) fail("dump");
      std::fclose(o);
    }
    a.back[slot]->Unmap(0, nullptr);
    trash[slot].clear();
    used[slot].reset();
    done[slot] = 0;
  }
  void idle() {
    for (UINT i = 0; i < Slots; ++i) collect((UINT(serial) + i) % Slots);
    waitFor(serial);
  }
  void change(UINT w, UINT h) { area = newArea(w, h); }
  void pause(UINT ms, UINT w, UINT h) { // Nothing is presented for a while, then the window has another size.
    idle();
    if (swap) {
      for (auto &b : back) b.Reset();
      SetWindowPos(window, nullptr, 0, 0, int(w), int(h), SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOMOVE);
      OK(swap->ResizeBuffers(Slots, scW = w, scH = h, DXGI_FORMAT_UNKNOWN, DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING));
      for (UINT i = 0; i < Slots; ++i) OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
    }
    Sleep(ms);
  }

  void frame(bool early, bool raw) {
    const UINT f = UINT(serial), slot = f % Slots;
    collect(slot);
    Area &a = *area;
    Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull};
    for (auto &x : alloc[slot]) OK(x->Reset());
    at = slot * Part + rnd(9);
    rtvAt = slot * 64;
    // The CPU rewrites the part of this frame while the GPU reads the others.
    auto fill = [&](UINT *p, UINT bytes) { for (UINT i = 0; i < bytes / 4; ++i) p[i] = rnd(); };
    fill((UINT *)(ringPtr + UINT64(slot) * RingBytes), RingBytes);
    for (UINT i = RawEnd / 4; i < RingBytes / 4; ++i) ((UINT *)(ringPtr + UINT64(slot) * RingBytes))[i] &= 0x7fdffbff;
    fill((UINT *)((BYTE *)a.upPtr + UINT64(slot) * PlacedBytes), PlacedBytes);

    // ---- Compute queue: a buffer that pixel shaders read as records ----
    OK(async->Reset(alloc[slot][2].Get(), nullptr));
    c = async.Get();
    prepare(true);
    {
      const UINT table = at;
      at += 3;
      D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
      u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
      u.Buffer.StructureByteStride = 4;
      u.Buffer.FirstElement = rnd(1000);
      u.Buffer.NumElements = 1 + rnd(20000);
      d->CreateUnorderedAccessView(a.gpu[slot].Get(), nullptr, &u, cpuAt(table));
      u.Buffer = {GpuBytes / 8 + 4ull * rnd(512), 4 * (1 + rnd(4000)), 0, 0, D3D12_BUFFER_UAV_FLAG_RAW};
      u.Format = DXGI_FORMAT_R32_TYPELESS;
      d->CreateUnorderedAccessView(a.gpu[slot].Get(), nullptr, &u, cpuAt(table + 1));
      D3D12_UNORDERED_ACCESS_VIEW_DESC t{};
      t.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
      t.Format = P;
      d->CreateUnorderedAccessView(a.aux.r.Get(), nullptr, &t, cpuAt(table + 2));
      barrier(a.gpu[slot].Get(), COMMON, UAV);
      c->SetPipelineState(make.Get());
      constants(rnd(), f, a.w, a.h, 0, 0, 0, true);
      c->SetComputeRootDescriptorTable(3, gpuAt(table));
      c->Dispatch(300, 1, 1);
      barrier(a.gpu[slot].Get(), UAV, COMMON);
    }
    OK(async->Close());

    // ---- First list: buffers, reads and the scene ----
    open(slot, 0);
    const UINT writes = at;
    at += 3;
    {
      D3D12_UNORDERED_ACCESS_VIEW_DESC t{};
      t.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
      t.Format = DXGI_FORMAT_R32_TYPELESS;
      t.Buffer = {0, 16, 0, 0, D3D12_BUFFER_UAV_FLAG_RAW};
      d->CreateUnorderedAccessView(nullptr, nullptr, &t, cpuAt(writes));
      d->CreateUnorderedAccessView(nullptr, nullptr, &t, cpuAt(writes + 1));
      t = {};
      t.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
      t.Format = P;
      d->CreateUnorderedAccessView(a.aux.r.Get(), nullptr, &t, cpuAt(writes + 2));
    }
    const bool fresh = a.first++ == 0, placedNow = fresh || rnd(2);
    Tex &old = a.hist[f & 1], &next = a.hist[~f & 1];
    if (fresh) {
      const float black[4] = {.25f, .5f, .125f, 1};
      for (Tex *t : {&a.cur, &a.aux, &a.hist[0], &a.hist[1], &a.cpu, &a.flat}) { to(*t, RT); c->ClearRenderTargetView(target(t->r.Get()), black, 0, nullptr); }
    }
    barrier(a.stat.Get(), COMMON, DST);
    for (UINT i = 0; i < (fresh ? 1u : 1 + rnd(3)); ++i) {
      const UINT bytes = fresh ? StatBytes : 4 * (1 + rnd(20000)), from = 4 * rnd((RingBytes - bytes) / 4 + 1), into = 4 * rnd((StatBytes - bytes) / 4 + 1);
      c->CopyBufferRegion(a.stat.Get(), into, ring.Get(), UINT64(slot) * RingBytes + from, bytes);
    }
    barrier(a.stat.Get(), DST, READ);
    if (placedNow) { // This overwrites a part of the texture in the same heap.
      alias(a.half.r.Get(), a.placed.Get());
      barrier(a.placed.Get(), COMMON, DST);
      c->CopyBufferRegion(a.placed.Get(), 0, a.placedUp.Get(), UINT64(slot) * PlacedBytes, PlacedBytes);
      barrier(a.placed.Get(), DST, READ);
    }
    UINT rootAt;
    UINT table = buffers(rnd, slot, a, placedNow, rootAt);
    begin(read.Get(), {&a.read});
    for (UINT i = 0; i < 4; ++i) { // One table for each part of the picture.
      if (i) table = buffers(rnd, slot, a, placedNow, rootAt);
      const D3D12_RECT part{0, LONG(i * RH / 4), RW, LONG((i + 1) * RH / 4)};
      c->RSSetScissorRects(1, &part);
      constants(rnd(), f, RW, RH);
      c->SetGraphicsRootDescriptorTable(1, gpuAt(table));
      c->SetGraphicsRootShaderResourceView(4, ring->GetGPUVirtualAddress() + UINT64(slot) * RingBytes + rootAt);
      c->DrawInstanced(3, 1, 0, 0);
    }
    to(old, READ);
    const UINT seen = textures(a, &old, false, rnd);
    const D3D12_CPU_DESCRIPTOR_HANDLE z{dsvs->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(slot) * d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV)};
    d->CreateDepthStencilView(a.z.r.Get(), nullptr, z);
    to(a.z, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    c->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH, .3f, 0, 0, nullptr);
    const float grey[4] = {rnd(100) / 50.f, .1f, 65024.f * rnd(2), 1};
    if (rnd(4)) {
      begin(scene.Get(), {&a.cur, &a.aux}, nullptr, rnd(2) ? grey : nullptr);
      constants(rnd(), f, a.w, a.h, .1f, .2f, .3f);
      c->SetGraphicsRootDescriptorTable(1, gpuAt(table));
      c->SetGraphicsRootDescriptorTable(2, gpuAt(seen));
      c->DrawInstanced(3, 1, 0, 0);
    } else if (rnd(2)) { // A part keeps the last frame.
      const D3D12_RECT r{LONG(a.w / 5), LONG(a.h / 3), LONG(a.w / 2), LONG(a.h - 1)};
      to(a.cur, RT);
      c->ClearRenderTargetView(target(a.cur.r.Get()), grey, 1, &r);
    }
    OK(c->Close());

    // ---- Second list: sprites, writes by the CPU and compute, copies, the history ----
    open(slot, 1);
    c->SetGraphicsRootDescriptorTable(1, gpuAt(table));
    begin(sprite.Get(), {&a.cur, &a.aux}, &z);
    for (UINT i = 0; i < 6; ++i) {
      constants(rnd(), f, a.w, a.h);
      c->DrawInstanced(6, 10 + rnd(40), 0, 0);
    }
    { // Reads that must give zero, with views that are all null and with short live views.
      Random other{(UINT64(f) + 7) * 0x2545f4914f6cdd1dull};
      const UINT nulls = at;
      at += 14;
      for (UINT i = 0; i < 5; ++i) {
        structured(nullptr, 0, 0, strides[i], other, cpuAt(nulls + i));
        structured(f & 1 ? ring.Get() : a.stat.Get(), f & 1 ? UINT64(slot) * RingBytes : 0, StatBytes, strides[i], other, cpuAt(nulls + 7 + i));
      }
      const float black[4] = {};
      begin(nothing.Get(), {&a.none}, &z, black);
      for (UINT i = 0; i < 6; ++i) {
        constants(f * 6 + i, f, a.w, a.h);
        c->SetGraphicsRootDescriptorTable(1, gpuAt(nulls + (i & 1) * 7));
        c->DrawInstanced(6, 30, 0, 0);
      }
    }
    for (UINT i = 0; i < 1 + rnd(3); ++i) upload(a.cpu, slot, rnd);
    if (!rnd(3)) upload(a.cur, slot, rnd, true);
    if (!rnd(3)) upload(a.words, slot, rnd);
    if (fresh || !rnd(3)) { // Raw words of a packed target through a buffer into another format.
      barrier(a.pass.Get(), COMMON, DST);
      toBuffer(rnd(2) ? a.cpu : a.cur, a.pass.Get(), 0, 4);
      barrier(a.pass.Get(), DST, SRC);
      to(a.words, DST);
      const auto from = inBuffer(a.pass.Get(), 0, U1, a.w, a.h, 4), into = whole(a.words.r.Get());
      c->CopyTextureRegion(&into, 0, 0, 0, &from, nullptr);
      barrier(a.pass.Get(), SRC, COMMON);
    }
    if (!rnd(2)) {
      to(a.aux, UAV);
      c->SetPipelineState(fx.Get());
      constants(rnd(), f, a.w, a.h, 0, 0, 0, true);
      c->SetComputeRootDescriptorTable(3, gpuAt(writes));
      c->Dispatch((a.w + 7) / 8, (a.h + 7) / 8, 1);
    }
    if (!rnd(6)) { // A clear by a view needs the view in both heaps.
      to(a.aux, UAV);
      D3D12_UNORDERED_ACCESS_VIEW_DESC t{};
      t.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
      t.Format = P;
      const D3D12_CPU_DESCRIPTOR_HANDLE other{staging->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(20 + slot) * inc};
      d->CreateUnorderedAccessView(a.aux.r.Get(), nullptr, &t, other);
      const D3D12_RECT r{LONG(rnd(a.w / 2)), LONG(rnd(a.h / 2)), LONG(a.w), LONG(a.h - 1)};
      const float v[4] = {rnd(64) / 16.f, 3, .75f, 1};
      c->ClearUnorderedAccessViewFloat(gpuAt(writes + 2), other, a.aux.r.Get(), v, 1, &r);
    }
    for (UINT i = 0; i < rnd(3); ++i) {
      Tex *all[] = {&a.cur, &a.aux, &a.cpu, &a.flat, &old};
      const UINT x = rnd(5);
      Tex &from = *all[x], &into = *all[x == 2 || x == 3 ? 2 + rnd(2) : rnd(4)];
      move(from, into, rnd);
    }
    if (!rnd(7)) { to(a.cur, SRC); to(a.flat, DST); c->CopyResource(a.flat.r.Get(), a.cur.r.Get()); }
    if (!rnd(4)) {
      begin(edge.Get(), {&a.many}, nullptr, grey);
      constants(rnd(), f, a.w, a.h);
      c->DrawInstanced(3, 1, 0, 0);
      to(a.many, D3D12_RESOURCE_STATE_RESOLVE_SOURCE);
      to(a.flat, D3D12_RESOURCE_STATE_RESOLVE_DEST);
      c->ResolveSubresource(a.flat.r.Get(), 0, a.many.r.Get(), 0, P);
    }
    // The small texture takes its memory back from the buffer.
    alias(a.placed.Get(), a.half.r.Get());
    const UINT seen2 = textures(a, &old, true, rnd);
    for (Tex *t : {&a.cur, &a.aux, &old, &a.cpu, &a.words, &a.flat}) to(*t, READ);
    c->SetGraphicsRootDescriptorTable(2, gpuAt(seen2));
    c->SetGraphicsRootDescriptorTable(1, gpuAt(buffers(rnd, slot, a, false, rootAt))); // The placed buffer is gone.
    begin(halver.Get(), {&a.half}, nullptr, grey);
    constants(rnd(), f, a.w / 2, a.h / 2);
    c->DrawInstanced(3, 1, 0, 0);
    if (!rnd(3)) { move(a.half, a.cpu, rnd); to(a.cpu, READ); }
    to(a.half, READ);
    begin(mixer.Get(), {&next});
    constants(rnd(), f, a.w, a.h, float(int(rnd(3)) - 1), .3f);
    c->DrawInstanced(3, 1, 0, 0);
    begin(sum.Get(), {&a.sum});
    c->DrawInstanced(3, 1, 0, 0);
    ID3D12Resource *b = a.back[slot].Get();
    toBuffer(a.read, b, 0, 16);
    toBuffer(a.none, b, a.noneAt, 16);
    toBuffer(a.sum, b, a.sumAt, 8);
    const UINT64 each = (UINT64(pitch(a.w, 4)) * a.h + 511) & ~511ull;
    if (raw) { UINT i = 0; for (Tex *t : {&a.cur, &a.aux, &next, &a.cpu, &a.words, &a.flat, &a.half}) toBuffer(*t, b, a.rawAt + i++ * each, 4); }
    if (swap) {
      to(a.cur, READ);
      const UINT i = swap->GetCurrentBackBufferIndex();
      Tex screen{back[i], DXGI_FORMAT_R8G8B8A8_UNORM, scW, scH, D3D12_RESOURCE_STATE_PRESENT};
      begin(show.Get(), {&screen});
      constants(0, f, scW, scH);
      c->DrawInstanced(3, 1, 0, 0);
      to(screen, D3D12_RESOURCE_STATE_PRESENT);
    }
    // Buffers fall back to COMMON at the end of a submission.
    OK(c->Close());

    ID3D12CommandList *ours[] = {list[0].Get(), list[1].Get()}, *other[] = {async.Get()};
    auto compute = [&] { side->ExecuteCommandLists(1, other); OK(side->Signal(gate.Get(), f + 1)); };
    if (!early) compute();
    OK(queue->Wait(gate.Get(), f + 1));
    queue->ExecuteCommandLists(2, ours);
    if (early) compute();
    if (swap) OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
    OK(queue->Signal(fence.Get(), done[slot] = ++serial));
    used[slot] = area;
    rawToo[slot] = raw;
  }
  void stray(UINT kind) {
    const UINT f = UINT(serial), slot = f % Slots;
    if (done[slot]) {
      waitFor(done[slot]);
      report(*used[slot], slot, UINT(done[slot] - 1));
    }
    Area &a = *area;
    for (auto &x : alloc[slot]) OK(x->Reset());
    at = slot * Part; rtvAt = slot * 64;
    Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull};
    OK(async->Reset(alloc[slot][2].Get(), nullptr));
    c = async.Get();
    prepare(true);
    const UINT writes = at;
    at += 3;
    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
    u.Buffer.StructureByteStride = 4;
    u.Buffer.NumElements = kind ? 1 : GpuBytes / 8;
    d->CreateUnorderedAccessView(kind == 2 ? nullptr : a.gpu[slot].Get(), nullptr, &u, cpuAt(writes));
    u.Buffer = {GpuBytes / 8, 4, 0, 0, D3D12_BUFFER_UAV_FLAG_RAW};
    u.Format = DXGI_FORMAT_R32_TYPELESS;
    d->CreateUnorderedAccessView(a.gpu[slot].Get(), nullptr, &u, cpuAt(writes + 1));
    u = {};
    u.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
    u.Format = P;
    d->CreateUnorderedAccessView(a.aux.r.Get(), nullptr, &u, cpuAt(writes + 2));
    c->SetPipelineState(make.Get());
    c->SetComputeRootDescriptorTable(3, gpuAt(writes));
    for (UINT i = 0; i < 40; ++i) { constants(rnd(), f, a.w, a.h, 0, 0, 0, true); c->Dispatch(512, 1, 1); }
    OK(async->Close());
    open(slot, 1);
    const UINT nulls = at;
    at += 14;
    for (UINT i = 0; i < 5; ++i) {
      structured(nullptr, 0, 0, strides[i], rnd, cpuAt(nulls + i));
      structured(ring.Get(), UINT64(slot) * RingBytes, StatBytes, strides[i], rnd, cpuAt(nulls + 7 + i));
    }
    const D3D12_CPU_DESCRIPTOR_HANDLE z{dsvs->GetCPUDescriptorHandleForHeapStart().ptr + SIZE_T(slot) * d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV)};
    d->CreateDepthStencilView(a.z.r.Get(), nullptr, z);
    to(a.z, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    c->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH, .3f, 0, 0, nullptr);
    const float black[4] = {};
    begin(nothing.Get(), {&a.none}, &z, black);
    for (UINT i = 0; i < 40; ++i) {
      constants(f * 40 + i, f, a.w, a.h);
      c->SetGraphicsRootDescriptorTable(1, gpuAt(nulls + (i & 1) * 7));
      c->DrawInstanced(6, 60, 0, 0);
    }
    toBuffer(a.none, a.back[slot].Get(), a.noneAt, 16);
    OK(c->Close());
    ID3D12CommandList *ours[] = {list[1].Get()}, *other[] = {async.Get()};
    side->ExecuteCommandLists(1, other);
    queue->ExecuteCommandLists(1, ours);
    OK(side->Signal(gate.Get(), f + 1));
    OK(queue->Wait(gate.Get(), f + 1)); // Only for the release of the allocators.
    OK(queue->Signal(fence.Get(), done[slot] = ++serial));
    used[slot] = area;
  }
  void report(Area &a, UINT slot, UINT number) {
    const BYTE *p;
    OK(a.back[slot]->Map(0, nullptr, (void **)&p));
    nonzero(a, p, number);
    a.back[slot]->Unmap(0, nullptr);
  }
  void nonzero(const Area &a, const BYTE *p, UINT number) {
    UINT lit[4]{}, sample[4]{};
    for (UINT y = 0; y < a.h; ++y) {
      const UINT *q = (const UINT *)(p + a.noneAt + UINT64(y) * pitch(a.w, 16));
      for (UINT x = 0; x < a.w * 4; ++x) if (q[x]) { ++lit[x % 4]; sample[x % 4] = q[x]; }
    }
    static const char *const kinds[4] = {"null, constant field", "null, computed field", "behind the view, constant field", "behind the view, computed field"};
    for (UINT i = 0; i < 4; ++i) if (lit[i]) std::printf("N %u %u pixels 0x%08x %s\n", number, lit[i], sample[i], kinds[i]);
  }
  double usage() const {
    DXGI_QUERY_VIDEO_MEMORY_INFO m{};
    OK(adapter->QueryVideoMemoryInfo(0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL, &m));
    return m.CurrentUsage / 1048576.0;
  }
};

int main(int argc, char **argv) {
  std::setvbuf(stdout, nullptr, _IOFBF, 1 << 16);
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
  if (argc < 4) fail("arguments");
  const std::string mode = argv[1];
  const UINT count = UINT(std::atoi(argv[2])), early = UINT(std::atoi(argv[3]));
  constexpr UINT sizes[][2] = {{640, 360}, {1216, 684}, {333, 177}, {2432, 1368}, {608, 342}, {1024, 1024}};
  // The window is never shown.
  WNDCLASSW wc{};
  wc.lpfnWndProc = DefWindowProcW;
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpszClassName = L"Evening12";
  if (!RegisterClassW(&wc)) fail("class");
  const HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, wc.lpszClassName, L"", WS_POPUP, 0, 0, 320, 180, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window) fail("window");
  {
    Game g;
    if (argc > 4) g.label = argv[4];
    for (int i = 5; i < argc; ++i) g.wanted.insert(UINT(std::atoi(argv[i])));
    if (std::FILE *e = g.label.empty() ? nullptr : std::fopen("C:\\evening\\expected.txt", "rb")) {
      char line[1024];
      while (std::fgets(line, sizeof(line), e)) if (line[0] == 'F') g.expected.push_back(std::string(line, std::strcspn(line, "\r\n")));
      std::fclose(e);
    }
    g.start(window);
    if (mode == "stray") {
      g.change(640, 360);
      for (UINT f = 0; f < count; ++f) g.stray(early);
      g.waitFor(g.serial);
      for (UINT i = 0; i < Slots; ++i) { if (g.done[i]) g.report(*g.used[i], i, UINT(g.done[i] - 1)); g.done[i] = 0; }
    } else if (mode != "memory") {
      for (UINT f = 0; f < count; ++f) {
        const UINT n = f / 24, *size = sizes[n % 6];
        // A large area lasts six frames.
        if (f % 24 == 0) g.change(size[0], size[1]);
        else if (n % 6 == 3 && f % 24 == 6) g.change(700, 400);
        if (f % 60 == 45) g.pause(f % 120 == 45 ? 1500 : 50, 320 + f % 7 * 20, 180 + f % 5 * 20);
        // Two of three frames read nothing back from the packed targets, like the game.
        g.frame(f >= early, mode == "raw" || (f % 3 == 0 && n % 2 == 0));
      }
    } else {
      for (UINT k = 0; k < count; ++k) {
        for (UINT n = 0; n < 3; ++n) {
          g.change(sizes[(k + n) % 3 * 2][0], sizes[(k + n) % 3 * 2][1]);
          for (UINT f = 0; f < 5; ++f) g.frame(k >= early, f == 3);
        }
        if (k % 8 == 7) {
          g.idle();
          g.area.reset();
          g.change(64, 64);
          for (UINT f = 0; f < 6; ++f) g.frame(k >= early, false); // Every allocator has started again.
          g.idle();
          Sleep(300);
          std::printf("M %u %.1f\n", k + 1, g.usage());
          std::fflush(stdout);
        }
      }
    }
    g.idle();
  }
  DestroyWindow(window);
  std::printf("EVENING end\n");
  std::fflush(stdout);
  return 0;
}
