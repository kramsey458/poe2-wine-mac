// Offscreen D3D12 binding lifetime and throughput probe. No window or presentation.
// 0 = direct controls, 1 = inherited indirect draw, 2 = direct and indirect DXBC geometry draws.
// 3 = inline 16/32-bit index views in indirect geometry draws.
#include <cstddef>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#ifndef BIND_PROBE
#define BIND_PROBE 0
#endif
static_assert(BIND_PROBE >= 0 && BIND_PROBE <= 3);
constexpr unsigned N = 1036, W = 128, H = 64, Pitch = W * 4, Bytes = Pitch * H, Page = N * 6 * 16;
constexpr unsigned First = BIND_PROBE ? 4 + BIND_PROBE : 0, Modes = BIND_PROBE ? 1 : 5, Warm = 4,
                   Measured = 16;
static_assert(N <= W * H / 4 && Pitch % 256 == 0);
struct Step {
  unsigned root, page, seed[4];
  bool bind, table, vertex, boundary, special;
};
using Plan = std::array<Step, N>;
using Image = std::array<unsigned char, Bytes>;
struct Vertex {
  float x, y, tag, cell;
};
static_assert(sizeof(Vertex) == 16);
static Vertex vertex(unsigned page, unsigned i, unsigned v) {
  constexpr unsigned xs[] = {0, 2, 0, 0, 2, 2}, ys[] = {0, 0, 2, 2, 0, 2};
  unsigned x = i % (W / 2) * 2 + xs[v], y = i / (W / 2) * 2 + ys[v];
  unsigned cell = (7 * i + 13) & 127;
  if constexpr (BIND_PROBE >= 2) {
    // Pack both legal raw vertex IDs. The indexed path fetches index 6*i+v+7 with base -7.
    static_assert(N * 6 + 6 < (1u << 14)); // all 24 bits are exact in float
    cell |= (v << 7) | ((6 * i + v + 7) << 10);
  }
  return {float(x) * 2 / W - 1, 1 - float(y) * 2 / H, float(page * 37 + 11), float(cell)};
}
static void prepare(Plan &plan, Image &expected, unsigned mode, unsigned frame) {
  expected.fill(0);
  unsigned rs = 0, tag = 0, page = 0;
  for (unsigned i = 0; i < N; ++i) {
    auto &s = plan[i];
    s.boundary = mode >= 4 && i && i % 256 == 0;
    s.special = mode >= 5 && i % 32 == 3; // inherit the last ordinary draw's state
    s.bind = !i || (mode >= 3 && i % 32 == 2);
    s.table = !i || (mode == 1 && i % 64 == 0) || (mode >= 2 && !s.special && !s.boundary);
    s.vertex = !i || (mode >= 3 && !s.special && !s.boundary);
    if (i && s.bind)
      rs ^= 1;
    if (s.table)
      tag = i + frame * 19;
    if (s.vertex)
      page = (page + 1) % 4;
    s.root = rs;
    s.page = page;
    s.seed[0] = (tag * 5 + 11) & 127;
    s.seed[1] = (tag * 7 + 17) & 127;
    s.seed[2] = (tag * 11 + 23) & 63;
    s.seed[3] = (tag * 3 + 53) & 127;
    unsigned values[] = {page * 37 + 14, s.seed[0] + 5,
                         s.seed[1] + s.seed[2] + (mode >= 6 && s.special ? s.seed[3] + 23 : 0),
                         ((7 * i + 13) & 127) + s.seed[3]};
    if (s.special && (mode == 7 || (mode == 6 && frame % 4 >= 2)))
      values[3] += 128;
    for (unsigned j = 0; j < 4; ++j) {
      unsigned x = i % (W / 2) * 2 + j % 2, y = i / (W / 2) * 2 + j / 2;
      for (unsigned c = 0; c < 4; ++c)
        expected[y * Pitch + 4 * x + c] = static_cast<unsigned char>(values[c]);
    }
  }
}
#if BIND_PROBE == 3
// R16 at [16,28), R32 at [32,56). Both windows fit even under a format bug.
constexpr unsigned FirstIndex = 8;
struct IndexRow {
  uint16_t pad[8], small[6], gap[2];
  uint32_t large[6], tail[2];
};
static_assert(sizeof(IndexRow) == 64 && offsetof(IndexRow, small) == 2 * FirstIndex &&
              offsetof(IndexRow, large) == 4 * FirstIndex);
static IndexRow indices(unsigned i, bool wide) {
  IndexRow r{};
  for (unsigned lane = 0; lane < 6; ++lane) {
    // IA sentinel (i == N) and wrong-width entries resolve to vertex 7 - 7 = 0.
    unsigned good = i < N ? i * 6 + lane + 7 : 7;
    r.small[lane] = uint16_t(wide ? 7 : good);
    r.large[lane] = wide ? good : 7;
  }
  return r;
}
#endif
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
using Microsoft::WRL::ComPtr;
constexpr auto format = DXGI_FORMAT_R8G8B8A8_UINT;
static void require(bool ok, const char *why) {
  if (!ok) {
    std::fprintf(stderr, "FAIL bindings %s\n", why);
    std::exit(1);
  }
}
#define OK(call)                                                                                        \
  do {                                                                                                  \
    HRESULT hr = (call);                                                                                \
    if (FAILED(hr)) {                                                                                   \
      std::fprintf(stderr, "FAIL bindings line=%d hr=%08x %s\n", __LINE__, unsigned(hr), #call);        \
      std::exit(1);                                                                                     \
    }                                                                                                   \
  } while (0)
static uint64_t tick() {
  LARGE_INTEGER q;
  OK(QueryPerformanceCounter(&q) ? S_OK : E_FAIL);
  return q.QuadPart;
}
#if BIND_PROBE >= 2
static const char vs[] = R"HLSL(
cbuffer P : register(b0) { uint4 seed; };
struct V { float4 pos : SV_Position; float4 data : TEXCOORD0; };
V main(float4 v : POSITION, uint id : SV_VertexID) {
    uint cell = (uint)v.w;
    uint tag = id == ((cell >> 7) & 7) ? 0 : (id == (cell >> 10) ? 128 : 64);
    V o; o.pos=float4(v.xy,0.5,1); o.data=float4(v.z,seed.x,seed.y,(cell & 127)+tag); return o;
}
)HLSL";
#else
static const char vs[] = R"HLSL(
cbuffer P : register(b0) { uint4 seed; };
struct V { float4 pos : SV_Position; float4 data : TEXCOORD0; };
V main(float4 v : POSITION) {
    V o; o.pos=float4(v.xy,0.5,1); o.data=float4(v.z,seed.x,seed.y,v.w); return o;
}
)HLSL";
#endif
static const char ps[] = R"HLSL(
cbuffer P : register(b0) { uint4 seed; };
uint4 main(float4 pos:SV_Position,float4 value:TEXCOORD0):SV_Target0 {
    return ((uint4)(value+0.5)+uint4(3,5,seed.z,seed.w)) & 255;
}
)HLSL";
#if BIND_PROBE >= 2
static const char gs[] = R"HLSL(
cbuffer P : register(b0) { uint4 seed; };
struct V { float4 pos : SV_Position; float4 data : TEXCOORD0; };
[maxvertexcount(3)]
void main(triangle V tri[3], inout TriangleStream<V> outputStream) {
    V v=tri[0]; v.data.z+=seed.w+23; outputStream.Append(v);
    v=tri[1]; v.data.z+=seed.w+23; outputStream.Append(v);
    v=tri[2]; v.data.z+=seed.w+23; outputStream.Append(v);
}
)HLSL";
#endif
static ComPtr<ID3DBlob> compile(const char *source, const char *profile) {
  ComPtr<ID3DBlob> code, error;
  HRESULT hr = D3DCompile(source, std::strlen(source), nullptr, nullptr, nullptr, "main", profile,
                          D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &error);
  if (FAILED(hr)) {
    std::fprintf(stderr, "FAIL bindings compile %s hr=%08x\n", profile, unsigned(hr));
    std::exit(1);
  }
  return code;
}
int main() {
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
  LARGE_INTEGER freq;
  require(QueryPerformanceFrequency(&freq) && freq.QuadPart > 0, "qpc");
  auto us = [&](uint64_t dt) { return (dt * 1000000 + freq.QuadPart / 2) / freq.QuadPart; };
  ComPtr<IDXGIFactory1> factory;
  ComPtr<IDXGIAdapter1> adapter;
  ComPtr<ID3D12Device> d;
  OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
  OK(factory->EnumAdapters1(0, &adapter));
  DXGI_ADAPTER_DESC1 info{};
  OK(adapter->GetDesc1(&info));
  require(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) &&
              !(info.VendorId == 0x1414 && info.DeviceId == 0x8c),
          "hardware adapter");
  OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
  ComPtr<ID3D12CommandQueue> q;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> cmds[2];
  D3D12_COMMAND_QUEUE_DESC queue{};
  OK(d->CreateCommandQueue(&queue, IID_PPV_ARGS(&q)));
  OK(d->CreateCommandAllocator(queue.Type, IID_PPV_ARGS(&alloc)));
  for (unsigned arm = 0; arm != 2; ++arm) {
#ifdef BIND_OFFSETS
    require(SetEnvironmentVariableW(L"DXMT_LAB_NO_LAZY_MESH", L"0"), "defer mesh");
    require(SetEnvironmentVariableW(L"DXMT_LAB_DRAW_OFFSETS", arm ? L"1" : L"0"), "offset policy");
#else
    require(SetEnvironmentVariableW(L"DXMT_LAB_NO_LAZY_MESH", arm ? L"0" : L"1"), "policy");
#endif
    OK(d->CreateCommandList(0, queue.Type, alloc.Get(), nullptr, IID_PPV_ARGS(&cmds[arm])));
    OK(cmds[arm]->Close());
  }
  OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  require(event != nullptr, "event");
  auto make = [&](D3D12_HEAP_TYPE heap, unsigned bytes) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = heap;
    h.CreationNodeMask = h.VisibleNodeMask = 1;
    D3D12_RESOURCE_DESC r{};
    r.Width = bytes ? bytes : W;
    r.Height = bytes ? 1 : H;
    r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Dimension = bytes ? D3D12_RESOURCE_DIMENSION_BUFFER : D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Layout = bytes ? D3D12_TEXTURE_LAYOUT_ROW_MAJOR : D3D12_TEXTURE_LAYOUT_UNKNOWN;
    if (!bytes) {
      r.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
      r.Format = format;
    }
    auto state = !bytes                           ? D3D12_RESOURCE_STATE_RENDER_TARGET
                 : heap == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ
                                                  : D3D12_RESOURCE_STATE_COPY_DEST;
    ComPtr<ID3D12Resource> result;
    OK(d->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &r, state, nullptr, IID_PPV_ARGS(&result)));
    return result;
  };
  auto target = make(D3D12_HEAP_TYPE_DEFAULT, 0), out = make(D3D12_HEAP_TYPE_READBACK, Bytes);
  auto vb = make(D3D12_HEAP_TYPE_UPLOAD, 4 * Page);
  void *memory = nullptr;
  D3D12_RANGE none{0, 0}, whole{0, Bytes};
  OK(vb->Map(0, &none, &memory));
  require(memory, "VB mapping");
  D3D12_VERTEX_BUFFER_VIEW views[4]{};
  for (UINT p = 0; p < 4; ++p) {
    views[p] = {vb->GetGPUVirtualAddress() + p * Page, Page, sizeof(Vertex)};
    for (UINT i = 0; i < N; ++i)
      for (UINT v = 0; v < 6; ++v)
        static_cast<Vertex *>(memory)[(p * N + i) * 6 + v] = vertex(p, i, v);
  }
  vb->Unmap(0, nullptr);
#if BIND_PROBE == 3
  struct Packet {
    D3D12_INDEX_BUFFER_VIEW view;
    D3D12_DRAW_INDEXED_ARGUMENTS draw;
    UINT pad;
  };
  static_assert(sizeof(Packet) == 40 && offsetof(Packet, draw) == 16);
  ComPtr<ID3D12CommandSignature> signature;
  D3D12_INDIRECT_ARGUMENT_DESC indirect[2]{};
  indirect[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_INDEX_BUFFER_VIEW;
  indirect[1].Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW_INDEXED;
  D3D12_COMMAND_SIGNATURE_DESC desc{sizeof(Packet), 2, indirect, 0};
  OK(d->CreateCommandSignature(&desc, nullptr, IID_PPV_ARGS(&signature)));
  auto ib = make(D3D12_HEAP_TYPE_UPLOAD, (2 * N + 1) * sizeof(IndexRow));
  auto args = make(D3D12_HEAP_TYPE_UPLOAD, 2 * N * sizeof(Packet));
  auto view = [&](unsigned row, bool wide) -> D3D12_INDEX_BUFFER_VIEW {
    return {ib->GetGPUVirtualAddress() + row * sizeof(IndexRow), sizeof(IndexRow),
            wide ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R16_UINT};
  };
  const D3D12_INDEX_BUFFER_VIEW sentinelIB[] = {view(2 * N, false), view(2 * N, true)};
  OK(ib->Map(0, &none, &memory));
  require(memory, "IB mapping");
  for (unsigned r = 0; r <= 2 * N; ++r) {
    IndexRow row = indices(r / 2, bool(r & 1));
    std::memcpy(static_cast<unsigned char *>(memory) + r * sizeof(row), &row, sizeof(row));
  }
  ib->Unmap(0, nullptr);
  OK(args->Map(0, &none, &memory));
  require(memory, "indirect mapping");
  for (unsigned r = 0; r < 2 * N; ++r) {
    Packet packet{view(r, bool(r & 1)), {6, 1, FirstIndex, -7, 0}, 0};
    std::memcpy(static_cast<unsigned char *>(memory) + r * sizeof(packet), &packet, sizeof(packet));
  }
  args->Unmap(0, nullptr);
  unsigned failures[4]{}, other = 0;
#elif BIND_PROBE >= 1
  ComPtr<ID3D12CommandSignature> signature;
  D3D12_INDIRECT_ARGUMENT_DESC indirect{};
  indirect.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
  D3D12_COMMAND_SIGNATURE_DESC desc{sizeof(D3D12_DRAW_ARGUMENTS), 1, &indirect, 0};
  OK(d->CreateCommandSignature(&desc, nullptr, IID_PPV_ARGS(&signature)));
  auto args = make(D3D12_HEAP_TYPE_UPLOAD, N * sizeof(D3D12_DRAW_ARGUMENTS));
  OK(args->Map(0, &none, &memory));
  require(memory, "indirect mapping");
  for (UINT i = 0; i < N; ++i)
    static_cast<D3D12_DRAW_ARGUMENTS *>(memory)[i] = {6, 1, i * 6, 0};
  args->Unmap(0, nullptr);
#endif
#if BIND_PROBE == 2
  auto smallIndices = make(D3D12_HEAP_TYPE_UPLOAD, (N * 6 + 1) * sizeof(uint16_t));
  auto largeIndices = make(D3D12_HEAP_TYPE_UPLOAD, (N * 6 + 1) * sizeof(uint32_t));
  OK(smallIndices->Map(0, &none, &memory));
  for (unsigned i = 0; i <= N * 6; ++i)
    static_cast<uint16_t *>(memory)[i] = i ? i + 6 : 55;
  smallIndices->Unmap(0, nullptr);
  OK(largeIndices->Map(0, &none, &memory));
  for (unsigned i = 0; i <= N * 6; ++i)
    static_cast<uint32_t *>(memory)[i] = i ? i + 6 : 55;
  largeIndices->Unmap(0, nullptr);
  const D3D12_INDEX_BUFFER_VIEW shortView{smallIndices->GetGPUVirtualAddress(),
                                          (N * 6 + 1) * sizeof(uint16_t), DXGI_FORMAT_R16_UINT};
  const D3D12_INDEX_BUFFER_VIEW longView{largeIndices->GetGPUVirtualAddress(),
                                         (N * 6 + 1) * sizeof(uint32_t), DXGI_FORMAT_R32_UINT};
#endif
  ComPtr<ID3D12DescriptorHeap> rtvs;
  D3D12_DESCRIPTOR_HEAP_DESC hd{};
  hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
  hd.NumDescriptors = 1;
  OK(d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&rtvs)));
  auto rtv = rtvs->GetCPUDescriptorHandleForHeapStart();
  D3D12_RENDER_TARGET_VIEW_DESC tv{};
  tv.Format = format;
  tv.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
  d->CreateRenderTargetView(target.Get(), &tv, rtv);
  auto vertexCode = compile(vs, "vs_5_0"), pixelCode = compile(ps, "ps_5_0");
#if BIND_PROBE >= 2
  auto geometryCode = compile(gs, "gs_5_0");
#endif
  ComPtr<ID3D12RootSignature> roots[2];
  ComPtr<ID3D12PipelineState> pipe[2][2];
  D3D12_INPUT_ELEMENT_DESC input{"POSITION", 0, DXGI_FORMAT_R32G32B32A32_FLOAT,
                                 0,          0, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA,
                                 0};
  for (UINT r = 0; r < 2; ++r) {
    D3D12_ROOT_PARAMETER params[2]{};
    for (UINT j = 0; j <= r; ++j) {
      params[j].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
      params[j].Constants = {r - j, 0, 4};
    }
    D3D12_STATIC_SAMPLER_DESC s{};
    s.Filter = D3D12_FILTER_MIN_MAG_MIP_POINT;
    s.AddressU = s.AddressV = s.AddressW =
        r ? D3D12_TEXTURE_ADDRESS_MODE_WRAP : D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
    s.MaxAnisotropy = 1;
    s.ComparisonFunc = D3D12_COMPARISON_FUNC_ALWAYS;
    s.MaxLOD = D3D12_FLOAT32_MAX;
    D3D12_ROOT_SIGNATURE_DESC rs{r + 1, params, 1, &s,
                                 D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT};
    ComPtr<ID3DBlob> blob;
    OK(D3D12SerializeRootSignature(&rs, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
    OK(d->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(),
                              IID_PPV_ARGS(&roots[r])));
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature = roots[r].Get();
    p.InputLayout = {&input, 1};
    p.VS = {vertexCode->GetBufferPointer(), vertexCode->GetBufferSize()};
    p.PS = {pixelCode->GetBufferPointer(), pixelCode->GetBufferSize()};
    p.SampleMask = ~0u;
    p.SampleDesc.Count = 1;
    p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.RasterizerState.DepthClipEnable = TRUE;
    p.NumRenderTargets = 1;
    p.RTVFormats[0] = format;
    auto &b = p.BlendState.RenderTarget[0];
    b.SrcBlend = b.SrcBlendAlpha = D3D12_BLEND_ONE;
    b.DestBlend = b.DestBlendAlpha = D3D12_BLEND_ZERO;
    b.BlendOp = b.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    b.LogicOp = D3D12_LOGIC_OP_NOOP;
    b.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
    OK(d->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pipe[r][0])));
#if BIND_PROBE >= 2
    p.GS = {geometryCode->GetBufferPointer(), geometryCode->GetBufferSize()};
    OK(d->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pipe[r][1])));
#endif
  }
  D3D12_TEXTURE_COPY_LOCATION from{}, to{};
  from.pResource = target.Get();
  from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
  to.pResource = out.Get();
  to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
  to.PlacedFootprint.Footprint = {format, W, H, 1, Pitch};
  D3D12_RESOURCE_BARRIER bar{};
  bar.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
  bar.Transition.pResource = target.Get();
  bar.Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
  bar.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
  const D3D12_VIEWPORT vp{0, 0, W, H, 0, 1};
  const D3D12_RECT rect{0, 0, W, H};
  const float zero[4]{};
  const UINT sentinel[] = {211, 197, 181, 163};
  struct Timing {
    uint64_t reset, record, execute, drain;
  };
  Timing samples[Modes][Measured][2]{};
  Plan plan;
  Image expected;
  uint64_t seq = 0;
  for (UINT round = 0; round < Warm + Measured; ++round)
    for (UINT j = 0; j < Modes; ++j) {
      UINT bucket = round % 2 ? Modes - 1 - j : j, mode = First + bucket;
      prepare(plan, expected, mode, round);
      // Keep the input, resources, allocator, GPU queue and data checks identical.
      // Reverse the pair every four rounds for each geometry draw variant.
      for (UINT k = 0; k != 2; ++k) {
        UINT arm = k ^ ((round ^ (round / 4) ^ mode) & 1u);
        auto *cmd = cmds[arm].Get();
        ID3D12CommandList *lists[] = {cmd};
        auto t0 = tick();
        OK(alloc->Reset());
        OK(cmd->Reset(alloc.Get(), nullptr));
        auto t1 = tick();
        cmd->ClearRenderTargetView(rtv, zero, 0, nullptr);
        cmd->OMSetRenderTargets(1, &rtv, FALSE, nullptr);
        cmd->RSSetViewports(1, &vp);
        cmd->RSSetScissorRects(1, &rect);
        cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ID3D12PipelineState *active = nullptr;
        for (UINT i = 0; i < N; ++i) {
          const auto &s = plan[i];
          if (s.boundary) {
            cmd->OMSetRenderTargets(0, nullptr, FALSE, nullptr);
            cmd->OMSetRenderTargets(1, &rtv, FALSE, nullptr);
          }
          if (s.bind) {
            cmd->SetGraphicsRootSignature(roots[s.root].Get());
            if (s.root)
              cmd->SetGraphicsRoot32BitConstants(0, 4, sentinel, 0);
          }
          auto *next = pipe[s.root][BIND_PROBE >= 2 && s.special].Get();
          if (next != active) {
            cmd->SetPipelineState(next);
            active = next;
          }
          if (s.table)
            cmd->SetGraphicsRoot32BitConstants(s.root, 4, s.seed, 0);
          if (s.vertex)
            cmd->IASetVertexBuffers(0, 1, &views[s.page]);
#if BIND_PROBE == 3
          if (s.special) {
            const unsigned wide = round & 1;
            const unsigned bound = wide ^ ((round >> 1) & 1);
            cmd->IASetIndexBuffer(&sentinelIB[bound]);
            cmd->ExecuteIndirect(signature.Get(), 1, args.Get(), (2 * i + wide) * sizeof(Packet),
                                 nullptr, 0);
            continue;
          }
#elif BIND_PROBE >= 1
#if BIND_PROBE == 2
          // Inherit the preceding normal draw's root arguments and vertex table.
          // Exercise both index widths, a negative base and a nonzero start.
          if (s.special && round % 4 >= 2) {
            cmd->IASetIndexBuffer(round % 4 == 2 ? &shortView : &longView);
            cmd->DrawIndexedInstanced(6, 1, i * 6 + 1, -7, 0);
            continue;
          }
#endif
          if (s.special && (BIND_PROBE == 1 || (round & 1u))) {
            cmd->ExecuteIndirect(signature.Get(), 1, args.Get(), i * sizeof(D3D12_DRAW_ARGUMENTS),
                                 nullptr, 0);
            continue;
          }
#endif
          cmd->DrawInstanced(6, 1, i * 6, 0);
        }
        cmd->ResourceBarrier(1, &bar);
        cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        std::swap(bar.Transition.StateBefore, bar.Transition.StateAfter);
        cmd->ResourceBarrier(1, &bar);
        std::swap(bar.Transition.StateBefore, bar.Transition.StateAfter);
        OK(cmd->Close());
        auto t2 = tick();
        q->ExecuteCommandLists(1, lists);
        auto t3 = tick();
        OK(q->Signal(fence.Get(), ++seq));
        OK(fence->SetEventOnCompletion(seq, event));
        require(WaitForSingleObject(event, 15000) == WAIT_OBJECT_0, "timeout");
        auto t4 = tick();
        OK(d->GetDeviceRemovedReason());
        require(fence->GetCompletedValue() == seq, "fence");
        if (round >= Warm)
          samples[bucket][round - Warm][arm] = {us(t1 - t0), us(t2 - t1), us(t3 - t2), us(t4 - t3)};
        OK(out->Map(0, &whole, &memory));
        require(memory, "readback");
        auto *pixels = static_cast<const unsigned char *>(memory);
#if BIND_PROBE == 3
        for (UINT k = 0; k < Bytes; k += 4) {
          if (!std::memcmp(pixels + k, expected.data() + k, 4))
            continue;
          auto cell = (k / Pitch / 2) * (W / 2) + (k / 4 % W) / 2;
          ++failures[round % 4];
          if (cell >= N || !plan[cell].special || pixels[k] || pixels[k + 1] || pixels[k + 2] ||
              pixels[k + 3])
            ++other;
        }
#else
        for (UINT k = 0; k < Bytes; ++k)
          if (pixels[k] != expected[k]) {
            std::fprintf(stderr,
                         "FAIL bindings mode=%u round=%u pixel=%u,%u channel=%u want=%u got=%u\n", mode,
                         round, (k / 4) % W, k / Pitch, k % 4, expected[k], pixels[k]);
            std::exit(1);
          }
#endif
        out->Unmap(0, &none);
      }
    }
  CloseHandle(event);
  q.Reset(); // Write the queue report before flushing the buffered sample lines.
#if BIND_PROBE == 3
  std::printf("LABINLINE %u %u %u %u %u\n", failures[0], failures[1], failures[2], failures[3], other);
  require(std::fflush(stdout) == 0, "matrix output");
  require(!(failures[0] | failures[1] | failures[2] | failures[3]), "inline indexed pixels");
#endif
  for (unsigned m = 0; m < Modes; ++m)
    for (unsigned i = 0; i < Measured; ++i)
      for (unsigned arm = 0; arm != 2; ++arm) {
        auto s = samples[m][i][arm];
        std::printf("LABBIND %u %u %u %llu %llu %llu %llu\n", First + m, i, arm, s.reset, s.record,
                    s.execute, s.drain);
      }
  std::printf("PASS bindings arm=%u frames=%llu draws=%u bytes=%llu\n", unsigned(BIND_PROBE), seq, N,
              seq * Bytes);
  require(std::fflush(stdout) == 0, "sample output");
}
