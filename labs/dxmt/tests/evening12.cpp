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
//   such stores. KIND 4 counts through null views that came by copies instead, which has to do nothing. At the same time
//   a pixel shader reads null views and records behind live views. All of that has to be zero.
// routes FRAMES  the same stores next to null and empty views that came into the heap in different ways.
// layouts FRAMES CASE  passes of blended layers whose depth and stencil may or may not change, see "shapes". Prints how many of them may
//   get small tiles. The next pass reads the depth, and it is read again later.
// cuts COUNT SPOIL  copies between mips, slices, planes, 3D textures and buffers. The CPU makes the expected result. With SPOIL 1 it expects one wrong bit in
//   every copy, so all of them have to fail.
// edge FRAMES WAYS [FORMAT]  one pass writes a target and the next pass reads it. The target is read again when the GPU has
//   been done with it for long. Both reads have to agree. FORMAT is the DXGI number of a color or depth format, 26 is the
//   packed one. The printed "same" counts writes that changed nothing, so it has to be 0 unless the depth is not written.
//   "old" counts the wrong pixels that show what the target held before. The others show NaN, magenta or noise.
//   WAYS adds up one or more ways to write:
//        1 a copy out of a target               2 a copy out of a texture that is no target (not for depth)
//        4 small uploads of raw packed words    8 a draw
//   and any of these:
//       16 copies of whole targets             32 copies at multiples of 32 pixels
//       64 a compute queue uploads beside it  128 the CPU waits before the second pass
//      256 targets of 633 x 355 and not 640 x 360, 1024 of 2432 x 1368, 8192 of 380 x 250. DXMT_LAB_DISTRIBUTE=wide draws
//          the last size with 16 x 16 tiles
//      512 the copies go through a buffer    2048 the draw changes only a part
//     4096 a compute pass writes that part instead
//    16384 the draw is a pass of blended sprites with depth, which gets 16 x 16 tiles from effect-tiles. For such a pass:
//          32768 the shape of a real one: 128 instances, stencil and, for packed targets, two of them
//          65536 the depth is tested but not written   131072 one draw instead of four
//         262144 no depth at all                       524288 the last draw is opaque
//        1048576 three more copies into the same target before anybody reads it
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

// EVENING_SEED=N gives other numbers everywhere.
static const UINT64 salt = [] { const char *v = std::getenv("EVENING_SEED"); return v ? std::strtoull(v, nullptr, 10) * 0xd1342543de82ef95ull : 0; }();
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
  Tex cur, aux, hist[2], cpu, half, flat, many, words, sum, read, none, late[Slots], z;
  Buf stat, gpu[Slots], placed, placedUp, pass, back[Slots];
  void *upPtr = nullptr;
  UINT64 noneAt = 0, lateAt = 0, sumAt = 0, rawAt = 0, total = 0;
  ComPtr<ID3D12Heap> heap, upHeap;
};

struct Game {
  ComPtr<ID3D12Device> d;
  ComPtr<IDXGIAdapter3> adapter;
  ComPtr<IDXGIFactory5> factory;
  ComPtr<ID3D12CommandQueue> queue, side;
  ComPtr<ID3D12Fence> fence, gate;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> read, scene, sprite, nothing, routes, mixer, halver, edge, sum, show, look, edgeOne, edgeDepth, make, fx, tally, edgeFx, edgeCrowd, edgeLast, edge2;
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
  bool byWay = false;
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
  ComPtr<ID3D12PipelineState> draws(const char *vs, const char *ps, std::initializer_list<DXGI_FORMAT> to, bool blend = false, UINT samples = 1, bool depth = false, DXGI_FORMAT z = Z, bool writes = false, int stencil = 0) {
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
    if ((blend || depth) && z != N) {
      g.DSVFormat = z;
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthFunc = writes ? D3D12_COMPARISON_FUNC_ALWAYS : D3D12_COMPARISON_FUNC_GREATER_EQUAL;
      g.DepthStencilState.DepthWriteMask = writes ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    }
    if (stencil) { // 1 tests only, 2 counts up, 3 the same behind a mask of 0
      const D3D12_DEPTH_STENCILOP_DESC face{D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, stencil > 1 ? D3D12_STENCIL_OP_INCR : D3D12_STENCIL_OP_KEEP, D3D12_COMPARISON_FUNC_ALWAYS};
      g.DepthStencilState.StencilEnable = TRUE;
      g.DepthStencilState.StencilReadMask = 255; g.DepthStencilState.StencilWriteMask = stencil == 3 ? 0 : 255;
      g.DepthStencilState.FrontFace = g.DepthStencilState.BackFace = face;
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
    routes = draws("vs_full", "ps_routes", {U4});
    mixer = draws("vs_full", "ps_mix", {P}); halver = draws("vs_full", "ps_half", {P}); edge = draws("vs_full", "ps_edge", {P}, false, 4);
    sum = draws("vs_full", "ps_sum", {U2}); show = draws("vs_full", "ps_show", {DXGI_FORMAT_R8G8B8A8_UNORM});
    look = draws("vs_full", "ps_look", {U1});
    if (ed) edgeDepth = draws("vs_full", "ps_depth", {}, false, 1, true, ed, true);
    else edgeOne = draws("vs_full", ef == P ? "ps_edge" : "ps_edge4", {ef});
    const bool writes = !(flavor & NoDepth), two = flavor & Shape && (ed || ef == P);
    deepFormat = ed ? ed : flavor & Shape ? DXGI_FORMAT_D32_FLOAT_S8X24_UINT : Z;
    edgeCrowd = two ? draws("vs_full", "ps_edge2", {P, P}, true, 1, true, deepFormat, writes)
                    : draws("vs_full", "ps_edge4", {ed ? P : ef}, true, 1, true, flavor & NoTest ? N : deepFormat, writes);
    if (flavor & Opaque) edgeLast = draws("vs_full", "ps_edge4", {ed ? P : ef}, false, 1, !(flavor & NoTest), deepFormat, writes);
    edge2 = draws("vs_full", "ps_edge4", {P});
    make = computes("cs_make"); fx = computes("cs_fx"); tally = computes("cs_tally"); edgeFx = computes("cs_edge");
    auto heap = [&](D3D12_DESCRIPTOR_HEAP_TYPE t, UINT n, bool visible) {
      D3D12_DESCRIPTOR_HEAP_DESC h{t, n, visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
      ComPtr<ID3D12DescriptorHeap> o;
      OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&o)));
      return o;
    };
    views = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Part * Slots + 16, true);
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
    a->read = texture(RW, RH, U4, T); a->none = texture(w, h, U4, T); for (Tex &t : a->late) t = texture(256, 64, P, T); a->z = texture(w, h, Z, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL);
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
    a->lateAt = a->noneAt + UINT64(pitch(w, 16)) * h;
    a->sumAt = a->lateAt + 1024 * 64;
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
    UINT w = 1 + rnd(std::min(t.w, 200u)), h = 1 + rnd(std::min(t.h, 60u));
    if (!tame && UINT64(pitch(t.w, 4)) * t.h < RingBytes - 400 * 512 && !rnd(3)) { w = t.w; h = t.h; } // all of a small target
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
    int used_ = std::snprintf(text, sizeof(text), "F %llu %ux%u read=%016llx sum=%016llx late=%016llx", (unsigned long long)done[slot] - 1, a.w, a.h,
                               (unsigned long long)image(0, RW, RH, 16), (unsigned long long)image(a.sumAt, a.w, a.h, 8), (unsigned long long)image(a.lateAt, 256, 64, 4));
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
    Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull ^ salt};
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
      // The other queue also writes raw words to a packed target. This queue copies them out. Once it waits before the
      // signal, its copy is recorded and submitted before the driver has seen the write.
      const auto from = inBuffer(ring.Get(), UINT64(slot) * RingBytes, P, 256, 64, 4), into = whole(a.late[slot].r.Get());
      barrier(a.late[slot].r.Get(), COMMON, DST);
      c->CopyTextureRegion(&into, 0, 0, 0, &from, nullptr);
      barrier(a.late[slot].r.Get(), DST, COMMON);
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
      const bool clear = rnd(2);
      if (clear && !rnd(3)) for (Tex *t : {&a.cur, &a.aux}) { to(*t, RT); c->DiscardResource(t->r.Get(), nullptr); }
      begin(scene.Get(), {&a.cur, &a.aux}, nullptr, clear ? grey : nullptr);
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
      Random other{(UINT64(f) + 7) * 0x2545f4914f6cdd1dull ^ salt};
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
    toBuffer(a.late[slot], b, a.lateAt, 4);
    to(a.late[slot], COMMON);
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
  static constexpr const char *ways[] = {"made in the heap", "copied from a staging heap", "copied in ranges", "from another visible heap that is gone",
                                         "over a live view", "over another type", "no elements of a live buffer", "no elements, copied",
                                         "copied over a view with a counter", "copied through two heaps", "never written, copied", "never written"};
  static constexpr UINT Ways = sizeof(ways) / sizeof(*ways);
  // Fourteen slots, t0 to t6 and t8 to t14. All of them have to read as zero, except where nobody ever wrote a view.
  UINT way(UINT k, UINT slot, Area &a, Random &rnd) {
    auto put = [&](D3D12_CPU_DESCRIPTOR_HANDLE base, ID3D12Resource *live) {
      for (UINT i = 0; i < 14; ++i) {
        D3D12_SHADER_RESOURCE_VIEW_DESC v{};
        v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        const bool buffer = i < 7;
        v.ViewDimension = buffer ? D3D12_SRV_DIMENSION_BUFFER : D3D12_SRV_DIMENSION_TEXTURE2D;
        v.Format = i < 5 ? DXGI_FORMAT_UNKNOWN : i == 5 ? DXGI_FORMAT_R32_TYPELESS : i == 6 ? U4 : i == 12 ? U1 : P;
        if (buffer) {
          v.Buffer.StructureByteStride = i < 5 ? strides[i] : 0;
          v.Buffer.NumElements = live && i < 6 ? 0 : 16;
          v.Buffer.FirstElement = live && i < 6 ? rnd(100) : 0;
          if (i == 5) v.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_RAW;
        } else v.Texture2D.MipLevels = 1;
        d->CreateShaderResourceView(live && i < 6 ? live : nullptr, &v, {base.ptr + SIZE_T(i) * inc});
      }
    };
    at += rnd(5);
    const UINT table = at;
    at += 14;
    const auto here = cpuAt(table), there = staging->GetCPUDescriptorHandleForHeapStart();
    constexpr auto T = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    switch (k) {
    case 0: put(here, nullptr); break;
    case 1: put(there, nullptr); d->CopyDescriptorsSimple(14, here, there, T); break;
    case 2: {
      put(there, nullptr);
      const UINT whole_ = 14, parts[] = {3, 4, 7};
      const D3D12_CPU_DESCRIPTOR_HANDLE from[] = {there, {there.ptr + 3 * SIZE_T(inc)}, {there.ptr + 7 * SIZE_T(inc)}};
      d->CopyDescriptors(1, &here, &whole_, 3, from, parts, T);
      break;
    }
    case 3: { // The heap is gone before the GPU reads, and something else gets its memory.
      const D3D12_DESCRIPTOR_HEAP_DESC h{T, 512, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
      {
        ComPtr<ID3D12DescriptorHeap> other;
        OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&other)));
        put(other->GetCPUDescriptorHandleForHeapStart(), nullptr);
        d->CopyDescriptorsSimple(14, here, other->GetCPUDescriptorHandleForHeapStart(), T);
      }
      for (UINT i = 0; i < 4; ++i) {
        auto b = buffer(D3D12_HEAP_TYPE_UPLOAD, 512 * inc + (i ? 2048 : 32));
        void *p;
        OK(b->Map(0, nullptr, &p));
        std::memset(p, 0x5b, 512 * inc + (i ? 2048 : 32));
        trash[slot].push_back(b);
      }
      break;
    }
    case 4: for (UINT i = 0; i < 5; ++i) structured(ring.Get(), UINT64(slot) * RingBytes, RingBytes, strides[i], rnd, {here.ptr + SIZE_T(i) * inc}); put(here, nullptr); break;
    case 5: {
      for (UINT i = 0; i < 14; ++i) {
        const D3D12_CPU_DESCRIPTOR_HANDLE h{here.ptr + SIZE_T(i) * inc};
        if (i & 1) {
          D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
          u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
          u.Buffer.StructureByteStride = 16;
          u.Buffer.NumElements = 100;
          d->CreateUnorderedAccessView(a.gpu[slot].Get(), nullptr, &u, h);
        } else {
          D3D12_SHADER_RESOURCE_VIEW_DESC v{};
          v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
          v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
          v.Format = P;
          v.Texture2D.MipLevels = 1;
          d->CreateShaderResourceView(a.cur.r.Get(), &v, h);
        }
      }
      put(here, nullptr);
      break;
    }
    case 6: put(here, ring.Get()); break;
    case 7: put(there, ring.Get()); d->CopyDescriptorsSimple(14, here, there, T); break;
    case 8:
      for (UINT i = 0; i < 14; ++i) {
        D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
        u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
        u.Buffer.StructureByteStride = 16;
        u.Buffer.NumElements = 100;
        d->CreateUnorderedAccessView(a.gpu[slot].Get(), a.gpu[slot].Get(), &u, {here.ptr + SIZE_T(i) * inc});
      }
      put(there, nullptr);
      d->CopyDescriptorsSimple(14, here, there, T);
      break;
    case 9: case 10: {
      const D3D12_DESCRIPTOR_HEAP_DESC h{T, 64, k == 9 ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
      ComPtr<ID3D12DescriptorHeap> other;
      OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&other)));
      const auto middle = other->GetCPUDescriptorHandleForHeapStart();
      if (k == 9) { put(there, nullptr); d->CopyDescriptorsSimple(14, middle, there, T); }
      d->CopyDescriptorsSimple(14, here, middle, T);
      break;
    }
    default: return Part * Slots; // The heap has a few slots that nobody writes.
    }
    return table;
  }
  // ---- A write to a packed target and a read right behind it ----
  enum { FromPacked = 1, FromPlain = 2, FromWords = 4, Draws = 8, Whole = 16, Aligned = 32, Beside = 64, Strict = 128, Odd = 256, Through = 512, Large = 1024, Inside = 2048, Compute = 4096, Small = 8192, Crowd = 16384, Shape = 32768, NoDepth = 65536, Single = 131072, NoTest = 262144, Opaque = 524288, Again = 1048576, Pairs = 8 };
  UINT flavor = 0;
  UINT EW = 640, EH = 360;
  DXGI_FORMAT er = P, ef = P, ed = N; // resource, view and depth format
  void format(UINT n) {
    ef = er = DXGI_FORMAT(n);
    if (n == DXGI_FORMAT_D32_FLOAT) { ed = ef; er = DXGI_FORMAT_R32_TYPELESS; ef = DXGI_FORMAT_R32_FLOAT; }
    if (n == DXGI_FORMAT_D16_UNORM) { ed = ef; er = DXGI_FORMAT_R16_TYPELESS; ef = DXGI_FORMAT_R16_UNORM; }
    if (n == DXGI_FORMAT_D32_FLOAT_S8X24_UINT) { ed = ef; er = DXGI_FORMAT_R32G8X24_TYPELESS; ef = DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS; }
    if (n == DXGI_FORMAT_D24_UNORM_S8_UINT) { ed = ef; er = DXGI_FORMAT_R24G8_TYPELESS; ef = DXGI_FORMAT_R24_UNORM_X8_TYPELESS; }
  }
  struct Pair { Tex from, plain, into, soon, later; Buf carry; std::vector<UINT> old; D3D12_BOX box{}; UINT way = 0; UINT64 frame = 0; };
  Pair pairs[Slots][Pairs];
  Tex beside[Slots];
  Buf proof[Slots];
  UINT64 checked = 0, blocks = 0, same = 0, wrongPixels = 0, oldPixels = 0;
  DXGI_FORMAT deepFormat = Z;
  Tex paint[Slots][2], deep[Slots]; // what a crowded pass needs besides the target
  UINT one(Tex &t) {
    at += 1;
    D3D12_SHADER_RESOURCE_VIEW_DESC v{};
    v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
    v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    v.Format = t.f == er ? ef : t.f;
    v.Texture2D.MipLevels = 1;
    d->CreateShaderResourceView(t.r.Get(), &v, cpuAt(at - 1));
    return at - 1;
  }
  void fullscreen(ID3D12PipelineState *pso, Tex &t, UINT seed, Tex *source = nullptr) {
    if (source) to(*source, READ);
    begin(pso, {&t});
    constants(seed, 0, t.w, t.h);
    if (source) c->SetGraphicsRootDescriptorTable(2, gpuAt(one(*source)));
    c->DrawInstanced(3, 1, 0, 0);
  }
  void fill(Tex &t, UINT seed, const D3D12_BOX *part = nullptr, bool compute = false) {
    const D3D12_BOX box = part ? *part : D3D12_BOX{0, 0, 0, t.w, t.h, 1};
    const D3D12_RECT s{LONG(box.left), LONG(box.top), LONG(box.right), LONG(box.bottom)};
    if (compute) {
      to(t, UAV);
      at += 3;
      D3D12_UNORDERED_ACCESS_VIEW_DESC v{};
      v.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
      v.Format = ef;
      d->CreateUnorderedAccessView(t.r.Get(), nullptr, &v, cpuAt(at - 1));
      c->SetPipelineState(edgeFx.Get());
      constants(seed, 0, box.right - box.left, box.bottom - box.top, float(box.left), float(box.top), 0, true);
      c->SetComputeRootDescriptorTable(3, gpuAt(at - 3));
      c->Dispatch((box.right - box.left + 7) / 8, (box.bottom - box.top + 7) / 8, 1);
      return;
    }
    if (!ed) {
      begin(edgeOne.Get(), {&t});
      c->RSSetScissorRects(1, &s);
      constants(seed, 0, t.w, t.h);
      c->DrawInstanced(3, 1, 0, 0);
      return;
    }
    const D3D12_CPU_DESCRIPTOR_HANDLE h{dsvs->GetCPUDescriptorHandleForHeapStart().ptr};
    D3D12_DEPTH_STENCIL_VIEW_DESC v{ed, D3D12_DSV_DIMENSION_TEXTURE2D, D3D12_DSV_FLAG_NONE, {}};
    d->CreateDepthStencilView(t.r.Get(), &v, h);
    to(t, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    if (!part) c->ClearDepthStencilView(h, D3D12_CLEAR_FLAG_DEPTH, 0, 0, 0, nullptr);
    begin(edgeDepth.Get(), {}, &h);
    const D3D12_VIEWPORT all{0, 0, float(t.w), float(t.h), 0, 1};
    c->RSSetViewports(1, &all);
    c->RSSetScissorRects(1, &s);
    constants(seed, 0, t.w, t.h);
    c->DrawInstanced(3, 1, 0, 0);
  }
  // Blended layers with depth over a part of the target. A depth target gets one new value there.
  void sprites(Pair &x, UINT slot, UINT ways, Random &rnd) {
    const D3D12_CPU_DESCRIPTOR_HANDLE h{dsvs->GetCPUDescriptorHandleForHeapStart().ptr};
    D3D12_DEPTH_STENCIL_VIEW_DESC v{deepFormat, D3D12_DSV_DIMENSION_TEXTURE2D, D3D12_DSV_FLAG_NONE, {}};
    Tex &t = x.into, &z = ed ? t : deep[slot];
    d->CreateDepthStencilView(z.r.Get(), &v, h);
    to(z, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    if (ways & Shape && (ed || ef == P)) begin(edgeCrowd.Get(), {ed ? &paint[slot][0] : &t, &paint[slot][1]}, &h);
    else begin(edgeCrowd.Get(), {ed ? &paint[slot][0] : &t}, ways & NoTest ? nullptr : &h);
    for (UINT i = 0; i < (ways & Single ? 1u : ways & Opaque ? 5u : 4u); ++i) {
      if (ways & Shape) { // four crowds of 32 sprites each
        const UINT w = 40 + rnd(260), h2 = 40 + rnd(260), l = rnd(EW - w + 1), t2 = rnd(EH - h2 + 1);
        x.box = {l, t2, 0, l + w, t2 + h2, 1};
      }
      const D3D12_RECT s{LONG(x.box.left), LONG(x.box.top), LONG(x.box.right), LONG(x.box.bottom)};
      c->RSSetScissorRects(1, &s);
      if (ways & Opaque && i == (ways & Single ? 0u : 4u)) c->SetPipelineState(edgeLast.Get());
      const float at = (1 + rnd(65000)) / 65535.f;
      const D3D12_VIEWPORT all{0, 0, float(t.w), float(t.h), at, at};
      c->RSSetViewports(1, &all);
      constants(rnd(), 0, t.w, t.h);
      c->DrawInstanced(3, ways & Shape ? ways & Single ? 128 : 32 : 1, 0, 0);
    }
  }
  void compare(UINT slot) {
    const BYTE *p;
    OK(proof[slot]->Map(0, nullptr, (void **)&p));
    const UINT64 each = UINT64(pitch(EW, 4)) * EH;
    for (UINT i = 0; i < Pairs; ++i) {
      Pair &x = pairs[slot][i];
      if (!x.way) continue;
      ++checked;
      const auto row = [&](UINT y, UINT k) { return (const UINT *)(p + (i * 2 + k) * each + UINT64(y) * pitch(EW, 4)); };
      // A test whose writes change nothing would always pass.
      x.old.resize(size_t(EW) * EH);
      UINT news = 0;
      for (UINT y = 0; y < EH; ++y) for (UINT u = 0; u < EW; ++u) {
        UINT &o = x.old[size_t(y) * EW + u];
        if (y >= x.box.top && y < x.box.bottom && u >= x.box.left && u < x.box.right) news += o != row(y, 1)[u];
        if (row(y, 0)[u] != row(y, 1)[u]) { ++wrongPixels; oldPixels += row(y, 0)[u] == o; }
        o = row(y, 1)[u];
      }
      same += news < (x.box.right - x.box.left) * (x.box.bottom - x.box.top) / 2;
      std::set<std::pair<UINT, UINT>> bad;
      UINT pixels = 0;
      for (UINT y = 0; y < EH; ++y) if (std::memcmp(row(y, 0), row(y, 1), EW * 4))
        for (UINT u = 0; u < EW; ++u) if (row(y, 0)[u] != row(y, 1)[u]) { bad.insert({u / 16, y / 16}); ++pixels; }
      blocks += bad.size();
      if (!bad.empty()) std::printf("E %llu way %u box [%u,%u %u,%u] %u pixels in %u blocks of 16 x 16, first at %u,%u\n", (unsigned long long)x.frame, x.way, x.box.left, x.box.top,
                                    x.box.right, x.box.bottom, pixels, UINT(bad.size()), bad.begin()->first * 16, bad.begin()->second * 16);
    }
    proof[slot]->Unmap(0, nullptr);
  }
  void neighbours(UINT ways) {
    const UINT f = UINT(serial), slot = f % Slots;
    const auto C = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, T = ed ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL : ways & Compute ? C | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS : C;
    if (ways & Odd) { EW = 633; EH = 355; }
    if (ways & Large) { EW = 2432; EH = 1368; }
    if (ways & Small) { EW = 380; EH = 250; }
    const UINT count = ways & Large ? 2 : Pairs, bytes = er == DXGI_FORMAT_R16G16B16A16_FLOAT ? 8 : er == DXGI_FORMAT_R16_TYPELESS ? 2 : 4;
    const UINT64 each = UINT64(pitch(EW, 4)) * EH;
    if (!proof[slot]) {
      for (UINT i = 0; i < count; ++i) {
        Pair &x = pairs[slot][i];
        if (ways & Through) x.carry = buffer(D3D12_HEAP_TYPE_DEFAULT, UINT64(pitch(EW, bytes)) * EH);
        x.from = texture(EW, EH, er, T); x.into = texture(EW, EH, er, T); x.soon = texture(EW, EH, U1, C); x.later = texture(EW, EH, U1, C);
        x.plain = texture(EW, EH, er, D3D12_RESOURCE_FLAG_NONE);
        x.way = 0;
      }
      beside[slot] = texture(EW, EH, P, C);
      for (Tex &t : paint[slot]) t = texture(EW, EH, P, C);
      deep[slot] = texture(EW, EH, deepFormat == Z ? Z : DXGI_FORMAT_R32G8X24_TYPELESS, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL);
      proof[slot] = buffer(D3D12_HEAP_TYPE_READBACK, each * 2 * count);
    }
    if (done[slot]) waitFor(done[slot]);
    Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull ^ salt};
    at = slot * Part; rtvAt = slot * 64;
    // Everything of the last round is done for long. Read its targets again.
    OK(alloc[slot][0]->Reset());
    open(slot, 0);
    for (UINT i = 0; i < count; ++i) {
      Pair &x = pairs[slot][i];
      if (!x.way) continue;
      fullscreen(look.Get(), x.later, 0, &x.into);
      toBuffer(x.soon, proof[slot].Get(), i * 2 * each, 4);
      toBuffer(x.later, proof[slot].Get(), (i * 2 + 1) * each, 4);
    }
    OK(c->Close());
    ID3D12CommandList *first[] = {c};
    queue->ExecuteCommandLists(1, first);
    OK(queue->Signal(fence.Get(), ++serial));
    waitFor(serial);
    compare(slot);
    for (UINT i = 0; i < RingBytes / 4; ++i) ((UINT *)(ringPtr + UINT64(slot) * RingBytes))[i] = rnd() & 0x7fdffbff;
    OK(alloc[slot][1]->Reset());
    if (ways & Beside) { // Nobody waits for this queue, so it runs next to the other one.
      if (gate->GetCompletedValue() < besideDone[slot]) {
        OK(gate->SetEventOnCompletion(besideDone[slot], event));
        if (WaitForSingleObject(event, 30000)) fail("timeout");
      }
      OK(alloc[slot][2]->Reset());
      OK(async->Reset(alloc[slot][2].Get(), nullptr));
      c = async.Get();
      for (UINT i = 0; i < 40; ++i) {
        const auto from = inBuffer(ring.Get(), UINT64(slot) * RingBytes + 512ull * rnd(100), P, 256, 64, 4), into = whole(beside[slot].r.Get());
        to(beside[slot], DST);
        c->CopyTextureRegion(&into, rnd(EW - 255), rnd(EH - 63), 0, &from, nullptr);
      }
      to(beside[slot], COMMON);
      OK(async->Close());
      ID3D12CommandList *other[] = {async.Get()};
      side->ExecuteCommandLists(1, other);
      OK(side->Signal(gate.Get(), besideDone[slot] = ++besides));
    }
    open(slot, 1);
    for (UINT k = 0; k < count; ++k) {
      Pair &x = pairs[slot][k];
      UINT way = 0;
      do way = 1u << rnd(4); while (!(way & ways));
      x.way = way;
      x.frame = f;
      if (way == Draws) {
        const UINT w = 40 + rnd(EW - 40), h = 40 + rnd(EH - 40), l = rnd(EW - w + 1), t = rnd(EH - h + 1);
        x.box = ways & Inside ? D3D12_BOX{l, t, 0, l + w, t + h, 1} : D3D12_BOX{0, 0, 0, EW, EH, 1};
        if (ways & Crowd) sprites(x, slot, ways, rnd);
        else fill(x.into, rnd(), ways & Inside ? &x.box : nullptr, ways & Compute);
      }
      else {
        fill(x.from, rnd());
        if (way == FromPlain) { to(x.from, SRC); to(x.plain, DST); c->CopyResource(x.plain.r.Get(), x.from.r.Get()); }
        UINT w = ways & Whole ? UINT(EW) : 40 + rnd(way == FromWords ? 200 : EW - 40), h = ways & Whole ? UINT(EH) : 40 + rnd(way == FromWords ? 200 : EH - 40);
        UINT l = rnd(EW - w + 1), t = rnd(EH - h + 1), l2 = rnd(EW - w + 1), t2 = rnd(EH - h + 1);
        if (way == FromWords && ways & Whole) { w = 320; h = EH; l2 = 0; t2 = 0; }
        if (ways & Aligned) for (UINT *v : {&w, &h, &l, &t, &l2, &t2}) *v &= ~31u;
        x.box = {l2, t2, 0, l2 + w, t2 + h, 1};
        const D3D12_BOX box{l, t, 0, l + w, t + h, 1};
        const auto into = whole(x.into.r.Get());
        if (way == FromWords) {
          const auto from = inBuffer(ring.Get(), UINT64(slot) * RingBytes, P, w, h, 4);
          to(x.into, DST);
          c->CopyTextureRegion(&into, l2, t2, 0, &from, nullptr);
        } else {
          Tex &s = way == FromPlain ? x.plain : x.from;
          to(s, SRC); to(x.into, DST);
          const auto from = whole(s.r.Get());
          if (ways & Through) {
            const auto mid = inBuffer(x.carry.Get(), 0, ed ? ef : er, w, h, bytes);
            D3D12_RESOURCE_BARRIER b{};
            b.Transition = {x.carry.Get(), 0, COMMON, DST};
            c->ResourceBarrier(1, &b);
            c->CopyTextureRegion(&mid, 0, 0, 0, &from, ways & Whole ? nullptr : &box);
            b.Transition = {x.carry.Get(), 0, DST, SRC};
            c->ResourceBarrier(1, &b);
            c->CopyTextureRegion(&into, ways & Whole ? 0 : l2, ways & Whole ? 0 : t2, 0, &mid, nullptr);
            b.Transition = {x.carry.Get(), 0, SRC, COMMON};
            c->ResourceBarrier(1, &b);
          } else if (ways & Whole) c->CopyResource(x.into.r.Get(), s.r.Get()); else c->CopyTextureRegion(&into, l2, t2, 0, &from, &box);
          for (UINT n = 0; ways & Again && n < 3; ++n) {
            const UINT w2 = 40 + rnd(EW - 40), h2 = 40 + rnd(EH - 40), l3 = rnd(EW - w2 + 1), t3 = rnd(EH - h2 + 1), l4 = rnd(EW - w2 + 1), t4 = rnd(EH - h2 + 1);
            const D3D12_BOX next{l3, t3, 0, l3 + w2, t3 + h2, 1};
            c->CopyTextureRegion(&into, l4, t4, 0, &from, &next);
            x.box = {l4, t4, 0, l4 + w2, t4 + h2, 1};
          }
        }
      }
      if (ways & Strict) {
        OK(c->Close());
        ID3D12CommandList *part[] = {c};
        queue->ExecuteCommandLists(1, part);
        OK(queue->Signal(fence.Get(), ++serial));
        waitFor(serial);
        open(slot, 1);
      }
      fullscreen(look.Get(), x.soon, 0, &x.into);
    }
    OK(c->Close());
    ID3D12CommandList *ours[] = {c};
    queue->ExecuteCommandLists(1, ours);
    OK(queue->Signal(fence.Get(), ++serial));
    done[slot] = serial;
  }
  UINT64 besides = 0, besideDone[Slots]{};
  void stray(UINT kind) {
    const UINT f = UINT(serial), slot = f % Slots;
    if (done[slot]) {
      waitFor(done[slot]);
      report(*used[slot], slot, UINT(done[slot] - 1));
      trash[slot].clear();
    }
    Area &a = *area;
    for (auto &x : alloc[slot]) OK(x->Reset());
    at = slot * Part; rtvAt = slot * 64;
    Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull ^ salt};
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
    UINT counters[4]{};
    if (kind == 4) {
      constexpr auto T = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
      const auto from = staging->GetCPUDescriptorHandleForHeapStart();
      const D3D12_CPU_DESCRIPTOR_HANDLE second{from.ptr + inc};
      u = {};
      u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
      u.Buffer.StructureByteStride = 4;
      u.Buffer.NumElements = 1;
      for (UINT &x : counters) { x = at; at += 3; }
      const auto empty = [&](D3D12_CPU_DESCRIPTOR_HANDLE h) { structured(nullptr, 0, 0, 16, rnd, h); };
      // A copy, a copy over a null view for reading, a copy through a slot and a heap that held such views, and a
      // buffer view without a counter over one.
      d->CreateUnorderedAccessView(nullptr, nullptr, &u, from);
      d->CopyDescriptorsSimple(1, cpuAt(counters[0]), from, T);
      empty(second);
      d->CopyDescriptorsSimple(1, cpuAt(counters[1]), second, T);
      d->CopyDescriptorsSimple(1, cpuAt(counters[1]), from, T);
      const D3D12_DESCRIPTOR_HEAP_DESC h{T, 4, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
      ComPtr<ID3D12DescriptorHeap> other;
      OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&other)));
      const auto middle = other->GetCPUDescriptorHandleForHeapStart();
      empty(middle);
      d->CopyDescriptorsSimple(1, second, middle, T);
      d->CreateUnorderedAccessView(nullptr, nullptr, &u, second);
      d->CopyDescriptorsSimple(1, middle, second, T);
      d->CopyDescriptorsSimple(1, cpuAt(counters[2]), middle, T);
      empty(second);
      d->CreateUnorderedAccessView(a.gpu[slot].Get(), nullptr, &u, second);
      d->CopyDescriptorsSimple(1, cpuAt(counters[3]), second, T);
    }
    c->SetPipelineState(kind == 4 ? tally.Get() : make.Get());
    c->SetComputeRootDescriptorTable(3, gpuAt(writes));
    for (UINT i = 0; i < 40; ++i) {
      if (kind == 4) c->SetComputeRootDescriptorTable(3, gpuAt(counters[i & 3]));
      constants(rnd(), f, a.w, a.h, 1, 0, 0, true);
      c->Dispatch(512, 1, 1);
    }
    OK(async->Close());
    open(slot, 1);
    if (kind == 3) {
      begin(routes.Get(), {&a.none});
      for (UINT k = 0; k < Ways; ++k) {
        const UINT table = way(k, slot, a, rnd);
        const D3D12_RECT part{0, LONG(k * a.h / Ways), LONG(a.w), LONG((k + 1) * a.h / Ways)};
        c->RSSetScissorRects(1, &part);
        constants(rnd(), f, a.w, a.h);
        c->SetGraphicsRootDescriptorTable(1, gpuAt(table));
        c->SetGraphicsRootDescriptorTable(2, gpuAt(table + 7));
        c->DrawInstanced(3, 1, 0, 0);
      }
    }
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
    if (kind != 3) begin(nothing.Get(), {&a.none}, &z, black);
    for (UINT i = 0; i < (kind == 3 ? 0u : 40u); ++i) {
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
    if (byWay) for (UINT k = 0; k < Ways; ++k) {
      UINT lit[4]{}, sample[4]{};
      for (UINT y = k * a.h / Ways; y < (k + 1) * a.h / Ways; ++y) {
        const UINT *q = (const UINT *)(p + a.noneAt + UINT64(y) * pitch(a.w, 16));
        for (UINT x = 0; x < a.w * 4; ++x) if (q[x]) { ++lit[x % 4]; sample[x % 4] = q[x]; }
      }
      static const char *const kinds[4] = {"start of a record", "end of a record", "raw or typed", "texture or size"};
      for (UINT i = 0; i < 4; ++i) if (lit[i]) std::printf("N %u %u pixels 0x%08x %s, view %s\n", number, lit[i], sample[i], kinds[i], ways[k]);
    }
    else nonzero(a, p, number);
    a.back[slot]->Unmap(0, nullptr);
    std::fflush(stdout); // The driver writes to the same log. A full buffer would end inside a line.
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

  // ---- Passes that may or may not change depth ----
  // Every case draws blended layers over two targets with depth and stencil. The small tiles of patch 68 are fine only where
  // nothing can change depth or stencil. Afterwards the next pass reads the depth, and it is read again later.
  static constexpr const char *shapes[] = {"only tests", "writes last", "writes first", "tests stencil", "writes stencil in between", "stencil behind a mask of 0",
    "a copy in between, then writes", "the next list writes", "cleared right before", "an indirect draw writes", "targets set again, then writes", "targets set again after a write",
    "a writing pipeline without a draw", "writes only stencil, last", "cleared, with a barrier behind"};
  // Whether a pass of the frame may get small tiles. An indirect draw excludes them in any case, and setting the same targets
  // again does not end a pass.
  static constexpr UINT expect[] = {1, 0, 0, 1, 0, 1, 1, 1, 0, 0, 0, 0, 1, 0, 1};
  void layouts(UINT count, UINT which) {
    const auto D = D3D12_RESOURCE_STATE_DEPTH_WRITE;
    Tex z = texture(EW, EH, er, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL), a = texture(EW, EH, P, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET), b = texture(EW, EH, P, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET),
        soon = texture(EW, EH, U1, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET), later = texture(EW, EH, U1, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET), spare = texture(EW, EH, P, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET);
    const auto pso = [&](bool writes, int stencil) { return draws("vs_full", "ps_edge2", {P, P}, true, 1, true, ed, writes, stencil); };
    const auto tests = pso(false, 0), changes = pso(true, 0), looks = pso(false, 1), counts = pso(false, 2), masked = pso(false, 3);
    D3D12_INDIRECT_ARGUMENT_DESC arg{};
    arg.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    const D3D12_COMMAND_SIGNATURE_DESC sd{sizeof(D3D12_DRAW_ARGUMENTS), 1, &arg, 0};
    ComPtr<ID3D12CommandSignature> sig;
    OK(d->CreateCommandSignature(&sd, nullptr, IID_PPV_ARGS(&sig)));
    const D3D12_DRAW_ARGUMENTS one3{3, 1, 0, 0};
    std::memcpy(ringPtr, &one3, sizeof(one3));
    const UINT64 each = UINT64(pitch(EW, 4)) * EH;
    Buf back2 = buffer(D3D12_HEAP_TYPE_READBACK, each * 4);
    UINT64 hash = 0;
    UINT wrong = 0;
    for (UINT f = 0; f < count; ++f) {
      Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull ^ salt};
      OK(alloc[0][0]->Reset()); OK(alloc[0][1]->Reset());
      open(0, 0);
      at = 0; rtvAt = 0;
      const D3D12_CPU_DESCRIPTOR_HANDLE h{dsvs->GetCPUDescriptorHandleForHeapStart().ptr};
      if (f % 8 == 0) { fill(z, rnd()); fullscreen(edge2.Get(), a, rnd()); fullscreen(edge2.Get(), b, rnd()); }
      D3D12_DEPTH_STENCIL_VIEW_DESC v{ed, D3D12_DSV_DIMENSION_TEXTURE2D, D3D12_DSV_FLAG_NONE, {}};
      d->CreateDepthStencilView(z.r.Get(), &v, h);
      to(z, D);
      const auto draw = [&](const ComPtr<ID3D12PipelineState> &p, UINT n = 1, bool indirect = false) {
        c->SetPipelineState(p.Get());
        for (UINT i = 0; i < n; ++i) {
          const UINT w = 40 + rnd(EW - 40), hh = 40 + rnd(EH - 40), x = rnd(EW - w + 1), y = rnd(EH - hh + 1);
          const D3D12_RECT s{LONG(x), LONG(y), LONG(x + w), LONG(y + hh)};
          const float depth = (1 + rnd(65000)) / 65535.f;
          const D3D12_VIEWPORT all{0, 0, float(EW), float(EH), depth, depth};
          c->RSSetScissorRects(1, &s); c->RSSetViewports(1, &all);
          constants(rnd(), 0, EW, EH);
          if (indirect) c->ExecuteIndirect(sig.Get(), 1, ring.Get(), 0, nullptr, 0); else c->DrawInstanced(3, 1, 0, 0);
        }
      };
      const auto pass = [&](const ComPtr<ID3D12PipelineState> &p) { begin(p.Get(), {&a, &b}, &h); };
      if (which == 8) { to(a, RT); to(b, RT); }
      if (which == 14) { to(a, READ); to(b, READ); }
      if (which == 8 || which == 14) c->ClearDepthStencilView(h, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, .5f, 3, 0, nullptr);
      pass(tests);
      if (which == 2) { draw(changes); draw(tests, 4); }
      else if (which == 3) draw(looks, 5);
      else if (which == 5) draw(masked, 5);
      else if (which == 11) { draw(tests, 2); draw(changes); pass(tests); draw(tests, 4); }
      else draw(tests, 4);
      if (which == 1) draw(changes);
      if (which == 4) { draw(counts); draw(tests, 2); }
      if (which == 13) draw(counts);
      if (which == 9) draw(changes, 1, true);
      if (which == 12) c->SetPipelineState(changes.Get());
      if (which == 6) { to(a, SRC); to(spare, DST); c->CopyResource(spare.r.Get(), a.r.Get()); }
      ID3D12CommandList *ours[] = {list[0].Get(), list[1].Get()};
      if (which == 7) { OK(c->Close()); open(0, 1); }
      if (which == 6 || which == 7 || which == 10) { pass(changes); draw(changes, 3); draw(tests); }
      fullscreen(look.Get(), soon, 0, &z);
      toBuffer(soon, back2.Get(), 0, 4);
      OK(c->Close());
      queue->ExecuteCommandLists(which == 7 ? 2 : 1, ours);
      OK(queue->Signal(fence.Get(), ++serial));
      waitFor(serial);
      OK(alloc[0][0]->Reset());
      open(0, 0);
      fullscreen(look.Get(), later, 0, &z);
      toBuffer(later, back2.Get(), each, 4); toBuffer(a, back2.Get(), each * 2, 4); toBuffer(b, back2.Get(), each * 3, 4);
      OK(c->Close());
      queue->ExecuteCommandLists(1, ours);
      OK(queue->Signal(fence.Get(), ++serial));
      waitFor(serial);
      const BYTE *p;
      OK(back2->Map(0, nullptr, (void **)&p));
      wrong += std::memcmp(p, p + each, each) != 0;
      hash = mix(hash, p + each, each * 3);
      back2->Unmap(0, nullptr);
    }
    std::printf("LAYOUT %u frames %u wrong %u hash %016llx expect %u %s\n", which, count, wrong, (unsigned long long)hash, expect[which], shapes[which]);
    std::fflush(stdout);
  }

  // ---- Copies against a result that the CPU makes ----
  struct Kind { DXGI_FORMAT resource, words; UINT bytes, plane; D3D12_RESOURCE_FLAGS flags; const char *name; };
  void cuts(UINT count, bool spoil) {
    const auto C = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, D = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
    const Kind kinds[] = {{DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_R16G16B16A16_FLOAT, 8, 0, C, "RGBA16F"}, {DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_B8G8R8A8_UNORM, 4, 0, C, "BGRA8"},
      {DXGI_FORMAT_R16G16_FLOAT, DXGI_FORMAT_R16G16_FLOAT, 4, 0, C, "RG16F"}, {DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_R32_FLOAT, 4, 0, C, "R32F"}, {P, P, 4, 0, C, "RG11B10F"},
      {DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_R8G8B8A8_UNORM, 4, 0, C, "RGBA8"}, {DXGI_FORMAT_R32_TYPELESS, DXGI_FORMAT_R32_FLOAT, 4, 0, D, "D32F"},
      {DXGI_FORMAT_R16_TYPELESS, DXGI_FORMAT_R16_UNORM, 2, 0, D, "D16"}, {DXGI_FORMAT_R32G8X24_TYPELESS, DXGI_FORMAT_R32_TYPELESS, 4, 0, D, "D32FS8 depth"},
      {DXGI_FORMAT_R32G8X24_TYPELESS, DXGI_FORMAT_R8_TYPELESS, 1, 1, D, "D32FS8 stencil"}, {DXGI_FORMAT_BC1_UNORM, DXGI_FORMAT_BC1_UNORM, 8, 0, D3D12_RESOURCE_FLAG_NONE, "BC1"},
      {DXGI_FORMAT_R16G16B16A16_FLOAT, DXGI_FORMAT_R16G16B16A16_FLOAT, 8, 0, C, "RGBA16F 3D"}};
    constexpr UINT Kinds = sizeof(kinds) / sizeof(*kinds);
    UINT64 copies[Kinds]{}, bad[Kinds]{}, across = 0, within = 0, buffers = 0;
    for (UINT f = 0; f < count; ++f) {
      Random rnd{(UINT64(f) + 1) * 0x9e3779b97f4a7c15ull ^ salt};
      const UINT k = rnd(Kinds);
      const Kind &K = kinds[k];
      const UINT cell = k == 10 ? 4 : 1;
      const bool volume = k == 11;
      struct Part { Tex t; UINT levels, slices; } part[2];
      for (Part &x : part) {
        const UINT w = cell * 4 * (1 + rnd(120)) + (cell == 1 ? rnd(4) : 0), h = cell * 4 * (1 + rnd(80)) + (cell == 1 ? rnd(4) : 0);
        x.levels = 1;
        while (x.levels < 5 && std::max(w, h) >> x.levels && rnd(3)) ++x.levels;
        if (cell > 1) x.levels = 1;
        x.slices = volume ? 2 + rnd(7) : rnd(3) ? 1 : 2 + rnd(3);
        auto r = describe(w, h, K.resource, K.flags);
        r.MipLevels = UINT16(x.levels); r.DepthOrArraySize = UINT16(x.slices);
        if (volume) r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE3D;
        x.t = Tex{nullptr, K.resource, w, h, COMMON};
        const D3D12_HEAP_PROPERTIES hp{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
        OK(d->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &r, COMMON, nullptr, IID_PPV_ARGS(&x.t.r)));
      }
      const bool own = !volume && rnd(3) == 0; // from another subresource of the same texture
      struct Sub { Part *x; UINT level, slice, w, h; std::vector<BYTE> data; UINT row; UINT64 at; };
      const auto sub = [&](Part &x) {
        Sub o{&x, rnd(x.levels), 0, 0, 0, {}, 0, 0};
        o.w = std::max(x.t.w >> o.level, 1u); o.h = std::max(x.t.h >> o.level, 1u);
        o.slice = rnd(volume ? std::max(x.slices >> o.level, 1u) : x.slices);
        o.row = pitch((o.w + cell - 1) / cell, K.bytes);
        o.data.resize(size_t(o.row) * ((o.h + cell - 1) / cell));
        for (size_t i = 0; i + 4 <= o.data.size(); i += 4) { // no NaN in any of the formats
          const UINT v = rnd() & (k == 9 || k == 10 || k == 7 || k == 1 || k == 5 ? ~0u : k == 4 ? 0x7fdffbffu : k == 3 || k == 6 || k == 8 ? 0x3f7fffffu : 0x7bff7bffu);
          std::memcpy(&o.data[i], &v, 4);
        }
        return o;
      };
      Sub from = sub(part[0]), into = sub(own ? part[0] : part[1]);
      if (own && from.level == into.level && from.slice == into.slice) continue;
      const UINT64 half = align(from.data.size()) , total = half + align(into.data.size());
      Buf up = buffer(D3D12_HEAP_TYPE_UPLOAD, total * 2), down = buffer(D3D12_HEAP_TYPE_READBACK, total);
      from.at = 0; into.at = half;
      std::vector<BYTE> loose(from.data.size() + 4); // what copies from a buffer read
      for (size_t i = 0; i < from.data.size(); ++i) loose[i] = from.data[(i + 4 * 1023) % from.data.size()];
      BYTE *p;
      OK(up->Map(0, nullptr, (void **)&p));
      std::memcpy(p, from.data.data(), from.data.size()); std::memcpy(p + half, into.data.data(), into.data.size()); std::memcpy(p + total, loose.data(), from.data.size());
      up->Unmap(0, nullptr);
      const auto index = [&](const Sub &o) { return o.level + (volume ? 0 : o.slice) * o.x->levels + K.plane * o.x->levels * o.x->slices; };
      const auto place = [&](const Sub &o) { auto l = whole(o.x->t.r.Get()); l.SubresourceIndex = index(o); return l; };
      const auto footprint = [&](ID3D12Resource *r, UINT64 at2, UINT w, UINT h, UINT row) {
        D3D12_TEXTURE_COPY_LOCATION l{};
        l.pResource = r; l.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        l.PlacedFootprint = {at2, {K.words, (w + cell - 1) / cell * cell, (h + cell - 1) / cell * cell, 1, row}};
        return l;
      };
      const auto state = [&](const Sub &o, D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
        D3D12_RESOURCE_BARRIER x{};
        x.Transition = {o.x->t.r.Get(), index(o), a, b};
        c->ResourceBarrier(1, &x);
      };
      OK(alloc[0][0]->Reset());
      open(0, 0);
      for (Sub *o : {&from, &into}) {
        state(*o, COMMON, DST);
        const auto a = footprint(up.Get(), o->at, o->w, o->h, o->row), b = place(*o);
        c->CopyTextureRegion(&b, 0, 0, volume ? o->slice : 0, &a, nullptr);
      }
      state(from, DST, SRC);
      const UINT number = 1 + rnd(4);
      for (UINT n = 0; n < number; ++n) {
        const bool raw = rnd(2);
        const auto cells = [&](UINT v) { return (v + cell - 1) / cell; };
        const UINT w = 1 + rnd(std::min(cells(from.w), cells(into.w))), h = 1 + rnd(std::min(cells(from.h), cells(into.h)));
        UINT x = rnd(cells(into.w) - w + 1), y = rnd(cells(into.h) - h + 1);
        if (rnd(4) == 0) x &= ~15u;
        if (rnd(4) == 0) y &= ~15u;
        if (rnd(4) == 0) x = cells(into.w) - w;
        if (rnd(4) == 0) y = cells(into.h) - h;
        const UINT l = rnd(cells(from.w) - w + 1), t = rnd(cells(from.h) - h + 1);
        const D3D12_BOX box{l * cell, t * cell, volume && !raw ? from.slice : 0, (l + w) * cell, (t + h) * cell, (volume && !raw ? from.slice : 0) + 1};
        const auto b = place(into);
        const auto a = raw ? footprint(up.Get(), total, from.w, from.h, from.row) : place(from);
        c->CopyTextureRegion(&b, x * cell, y * cell, volume ? into.slice : 0, &a, &box);
        const std::vector<BYTE> &src = raw ? loose : from.data;
        for (UINT i = 0; i < h; ++i) std::memcpy(&into.data[size_t(y + i) * into.row + x * K.bytes], &src[size_t(t + i) * from.row + l * K.bytes], w * K.bytes);
        if (spoil) into.data[size_t(y) * into.row + x * K.bytes] ^= 1;
        ++copies[k]; (raw ? buffers : own ? within : across)++;
      }
      state(into, DST, SRC);
      for (Sub *o : {&from, &into}) {
        const auto a = footprint(down.Get(), o->at, o->w, o->h, o->row), b = place(*o);
        const D3D12_BOX box{0, 0, o->slice, std::max(o->w, cell), std::max(o->h, cell), o->slice + 1};
        c->CopyTextureRegion(&a, 0, 0, 0, &b, volume ? &box : nullptr);
      }
      OK(c->Close());
      ID3D12CommandList *ours[] = {c};
      queue->ExecuteCommandLists(1, ours);
      OK(queue->Signal(fence.Get(), ++serial));
      waitFor(serial);
      const BYTE *q;
      OK(down->Map(0, nullptr, (void **)&q));
      bool wrong = false;
      for (Sub *o : {&from, &into}) for (UINT i = 0; i < (o->h + cell - 1) / cell; ++i)
        wrong |= std::memcmp(q + o->at + UINT64(i) * o->row, &o->data[size_t(i) * o->row], size_t((o->w + cell - 1) / cell) * K.bytes) != 0;
      down->Unmap(0, nullptr);
      if (wrong && ++bad[k] <= 3) std::printf("C %u %s %ux%u level %u slice %u, %u copies, %s\n", f, K.name, into.w, into.h, into.level, into.slice, number, own ? "same texture" : "two textures");
    }
    for (UINT k = 0; k < Kinds; ++k) std::printf("CUTS %s copies %llu wrong %llu\n", kinds[k].name, (unsigned long long)copies[k], (unsigned long long)bad[k]);
    std::printf("CUTS ways between textures %llu within one %llu from buffers %llu\n", (unsigned long long)across, (unsigned long long)within, (unsigned long long)buffers);
    std::fflush(stdout);
  }
  static UINT64 align(UINT64 v) { return (v + 511) & ~511ull; }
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
    if (mode == "layouts") g.format(DXGI_FORMAT_D32_FLOAT_S8X24_UINT);
    if (mode == "edge") {
      if (argc > 4) g.format(UINT(std::atoi(argv[4])));
      g.flavor = early;
      if (!(early & 15) || (g.er != P && early & Game::FromWords)) fail("ways");
    } else if (argc > 4) g.label = argv[4];
    for (int i = 5; i < argc; ++i) g.wanted.insert(UINT(std::atoi(argv[i])));
    if (std::FILE *e = g.label.empty() ? nullptr : std::fopen("C:\\evening\\expected.txt", "rb")) {
      char line[1024];
      while (std::fgets(line, sizeof(line), e)) if (line[0] == 'F') g.expected.push_back(std::string(line, std::strcspn(line, "\r\n")));
      std::fclose(e);
    }
    g.start(window);
    if (mode == "edge") {
      for (UINT f = 0; f < count; ++f) g.neighbours(early);
      g.waitFor(g.serial);
      std::printf("EDGE format %u ways %u pairs %llu wrong blocks %llu same %llu pixels %llu old %llu\n", UINT(g.ed ? g.ed : g.ef), early, (unsigned long long)g.checked, (unsigned long long)g.blocks,
                  (unsigned long long)g.same, (unsigned long long)g.wrongPixels, (unsigned long long)g.oldPixels);
      for (auto &x : g.done) x = 0;
    } else if (mode == "layouts") {
      if (early >= sizeof(Game::shapes) / sizeof(*Game::shapes)) fail("case");
      g.layouts(count, early);
    } else if (mode == "cuts") {
      g.cuts(count, early);
    } else if (mode == "stray" || mode == "routes") {
      g.byWay = mode == "routes";
      g.change(640, 360);
      for (UINT f = 0; f < count; ++f) g.stray(g.byWay ? 3 : early);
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
          g.change(sizes[(k + n) % 3][0], sizes[(k + n) % 3][1]);
          for (UINT f = 0; f < 5; ++f) g.frame(k >= early, f == 3);
        }
        if (k % 8 == 7) {
          g.idle();
          g.area.reset();
          g.change(64, 64);
          for (UINT f = 0; f < 6; ++f) g.frame(k >= early, false); // Every allocator has started again.
          g.idle();
          std::printf("M %u %.1f\n", k + 1, g.usage());
          std::fflush(stdout);
          Sleep(600); // check_evening.py reads the footprint of the process now.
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
