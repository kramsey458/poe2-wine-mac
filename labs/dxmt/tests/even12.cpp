// DX12 passes for even starts (patch 81) and drawn clears (patch 92). All data and shaders are synthetic.
// check81_wine.py, check91_wine.py and check92_wine.py run it.
// even12.exe                offscreen: every mode on a queue of its own
// even12.exe window FRAMES  one mode with a real Present after each frame, in a small, nearly black window without input
// even12.exe clears FRAMES LOOPS VERTICES  the same with a clear that no draw follows, in the middle of each frame. The pass
//                           behind it has that many more vertices. The window is never shown.
//
// A frame is a chain of passes. The pixels of each one read what the pass in front drew, so one image at the end
// holds the result of all. In the middle, a pass draws nothing but depth and the next one uses that depth and
// clears its only color. The rule starts there. The other modes change one thing, and it must not start.
// Some modes instead clear a target of its own there and draw nothing into it. A later pass reads its color.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <map>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
using List = ID3D12GraphicsCommandList;
using Words = std::array<UINT, 4>;
constexpr DXGI_FORMAT words = DXGI_FORMAT_R32G32B32A32_UINT, shown = DXGI_FORMAT_R8G8B8A8_UNORM;
constexpr UINT side = 64, frames = 3, slots = 3, pitch = side * 16, imageBytes = side * pitch;
static UINT loops = 300, shownWidth = 128, shownHeight = 128;  // The size in the window. Only the last pass has it.
// For patch 91: one frame ahead at most, each one begins up to so many us later, and it also signals in front of its present.
static UINT spread = 0;
static bool silent = false, queued = false;  // The same without that signal, or with as many frames ahead as patch 80 lets through.
static UINT many = 0;  // More vertices for the pass behind the clear. They lie outside the picture and calculate nearly nothing.
static bool copies = false;  // Each frame first submits a copy of its own. In every fifth frame, it is a long one.
constexpr UINT64 bulkBytes = 48 << 20;
constexpr D3D12_RESOURCE_STATES target = D3D12_RESOURCE_STATE_RENDER_TARGET, src = D3D12_RESOURCE_STATE_COPY_SOURCE;
constexpr D3D12_RESOURCE_STATES reads = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;

static void check(HRESULT hr, const char *what, int line) {
  if (SUCCEEDED(hr)) return;
  std::fprintf(stderr, "FAIL even12 line %d %08x %s\n", line, UINT(hr), what);
  std::exit(1);
}
#define OK(x) check((x), #x, __LINE__)
static void require(bool ok, const char *what) { if (!ok) check(E_FAIL, what, 0); }

static const char hlsl[] = R"(
cbuffer Constants : register(b0) { uint seed, loops; };
#if defined(PS_LOOK)
Texture2D<float4> light : register(t0);
#else
Texture2D<uint4> before : register(t0);
#endif
struct V { float4 position : SV_Position; nointerpolation uint4 data : DATA; };
uint spin(uint v) { [loop] for (uint i = 0; i < loops; ++i) v = v * 1664525u + 1013904223u; return v; }
#if !defined(PS_LOOK)
uint4 next(V v) {
  uint2 at = (uint2)v.position.xy;
  uint4 old = before.Load(int3(at, 0));
  return uint4(spin(old.x + seed), old.yzw * 3 + seed + at.xyx) + v.data;
}
#endif
#if defined(PS_LOOK)
uint4 main(V v) : SV_Target0 {
  return asuint(light.Load(int3((int2)v.position.xy, 0))) + uint4(0, (uint2)v.position.xy, seed);
}
#elif defined(PS_ONE)
uint4 main(V v) : SV_Target0 { return next(v); }
#elif defined(PS_TWO)
void main(V v, out uint4 a : SV_Target0, out uint4 b : SV_Target1) { a = next(v); b = a + 1; }
#elif defined(PS_SHOW)
// Nearly black and always the same, because it is on somebody's screen. The work is as before.
float4 main(V v) : SV_Target0 { return min(next(v).x, 1u) * 0.03; }
#else
V main(uint id : SV_VertexID) {
  V v;
#if defined(VS_NEAR)
  const float z = 0.25;
#else
  const float z = 0.5;
#endif
  v.position = float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, z, 1.0);
#if defined(VS_READ)
  v.data = before.Load(int3(9, 11, 0));
#else
  v.data = 0;
#endif
#if defined(VS_MANY)
  v.position.xy += 8.0 + (float)(id & 7);
#endif
  return v;
}
#endif
)";

// The chain goes from A to B and back. Mark is what the marked pass draws into. A clear without a draw goes to one of the
// last four, in memory of its own, on a heap, in memory of its own but open to unordered access, or with four samples, which
// are then resolved into Quick. Seen gets its color. "signed" compares the bytes of Quick itself, because a shader does not
// see the sign of a NaN. Metal keeps that sign only if the target is compressed, so its count has a line of its own.
enum { A, B, Mark, Extra, Seen, Quick, Placed, Viewed, Samples, Images };
constexpr UINT Layer = Images + slots, Targets = Layer + 1;  // Behind the back buffers: Quick as an array of one image.
enum { Small, Large, Depths };       // 64 and 128 pixels wide
struct Step {
  enum Kind { Draw, Depth, Clear, Lone, Look } kind = Draw;
  int to = A, from = B;
  bool clear = false, two = false, read = false, apart = false, layer = false, busy = false, odd = false;
  int depth = -1;
  bool clearDepth = false, drawDepth = true;
  enum Cut { None, NewList, Submit } cut = None;
};
struct Mode { const char *name; UINT before, after; };
constexpr Mode modes[] = {
  {"plain", 9, 12}, {"soon", 2, 12}, {"lists", 9, 12}, {"submissions", 9, 12}, {"reader", 9, 12}, {"twice", 9, 12},
  {"kept", 9, 12}, {"two", 9, 12}, {"size", 9, 12}, {"colored", 9, 12}, {"cleared", 9, 12}, {"between", 9, 12},
  {"undrawn", 9, 12}, {"alone", 9, 12}, {"flat", 9, 12}, {"apart", 9, 12},
  {"quick", 9, 12}, {"layer", 9, 12}, {"both", 9, 12}, {"placed", 9, 12}, {"viewed", 9, 12}, {"samples", 9, 12},
  {"signed", 9, 12},
};
constexpr Mode windowed = {"window", 30, 26}, clears = {"quick", 30, 26};
static bool lone(const std::string &name) { return name == "quick" || name == "layer" || name == "both" || name == "placed" || name == "viewed" || name == "samples" || name == "signed"; }
static bool marks(const std::string &name) { return !lone(name) || name == "both"; }
static UINT compared(const std::string &name) { return 1 + UINT(marks(name)) + UINT(lone(name)); }  // The last image, Mark and Seen, if drawn.

static std::vector<Step> plan(const Mode &m) {
  const std::string name = m.name;
  std::vector<Step> steps;
  int last = B;
  auto chain = [&](bool read = false) {
    Step s;
    s.from = last;
    s.to = last = last == A ? B : A;
    s.read = read;
    steps.push_back(s);
  };
  Step start;  // Every frame starts from a color of its own.
  start.kind = Step::Clear;
  start.to = B;
  steps.push_back(start);
  for (int i : {int(Mark), int(Extra)}) if (name == "kept" || name == "two") start.to = i, steps.push_back(start);
  for (UINT i = 0; i < m.before; ++i) chain();
  auto marked = [&] {
    Step d;
    d.kind = Step::Depth;
    d.depth = Small;
    d.clearDepth = true;
    d.drawDepth = name != "undrawn";
    if (name == "colored") d.two = true;
    steps.push_back(d);
    if (name == "size") d.depth = Large, steps.push_back(d);
    if (name == "between") chain();
    Step s;
    s.from = last;
    s.to = last = Mark;
    s.clear = name != "kept";
    s.two = name == "two";
    s.depth = name == "flat" ? -1 : int(Small);
    s.clearDepth = name == "cleared";
    s.apart = name == "apart";
    if (name == "alone") s.kind = Step::Clear;
    if (name == "lists") s.cut = Step::NewList;
    if (name == "submissions") s.cut = Step::Submit;
    steps.push_back(s);
  };
  if (lone(name)) {
    Step c;
    c.kind = Step::Lone;
    c.to = name == "placed" ? Placed : name == "viewed" ? Viewed : name == "samples" ? Samples : Quick;
    c.layer = name == "layer";
    c.odd = name == "signed";
    steps.push_back(c);
    chain();
    steps.back().busy = true;
    c.kind = Step::Look;
    c.from = c.to == Samples ? int(Quick) : c.to;
    c.to = Seen;
    steps.push_back(c);
  }
  if (marks(name)) marked();
  for (UINT i = 0; i < m.after; ++i) {
    if (name == "twice" && i == 6) marked();
    chain(name == "reader" && i % 4 == 2);
  }
  return steps;
}

struct Probe {
  ComPtr<IDXGIFactory5> factory;
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12RootSignature> root;
  std::map<std::string, ComPtr<ID3D12PipelineState>> pipelines;
  ComPtr<ID3D12DescriptorHeap> views, rtvs, dsvs;
  ComPtr<ID3D12Resource> images[Images], depths[Depths], readback;
  ComPtr<ID3D12Heap> heap;
  ComPtr<ID3D12CommandAllocator> allocators[slots];
  std::vector<ComPtr<List>> lists;
  HANDLE event = nullptr;
  UINT64 ticket = 0, last[slots] = {};
  UINT signs = 0;  // NaN that kept theirs

  static D3D12_CPU_DESCRIPTOR_HANDLE handle(ID3D12Device *d, ID3D12DescriptorHeap *h, UINT i) {
    auto at = h->GetCPUDescriptorHandleForHeapStart();
    at.ptr += SIZE_T(i) * d->GetDescriptorHandleIncrementSize(h->GetDesc().Type);
    return at;
  }
  D3D12_CPU_DESCRIPTOR_HANDLE rtv(UINT i) { return handle(device.Get(), rtvs.Get(), i); }
  D3D12_CPU_DESCRIPTOR_HANDLE dsv(UINT i) { return handle(device.Get(), dsvs.Get(), i); }

  void pipeline(const char *name, const char *vs, const char *ps, UINT colors, bool depth, bool test, DXGI_FORMAT format = words) {
    auto compile = [](const char *define, const char *profile) {
      const D3D_SHADER_MACRO macros[] = {{define, "1"}, {nullptr, nullptr}};
      ComPtr<ID3DBlob> blob, errors;
      const HRESULT hr = D3DCompile(hlsl, sizeof hlsl - 1, nullptr, macros, nullptr, "main", profile, 0, 0, &blob, &errors);
      if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()), (const char *)errors->GetBufferPointer());
      OK(hr);
      return blob;
    };
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    auto v = compile(vs, "vs_5_0");
    ComPtr<ID3DBlob> f;
    if (ps) f = compile(ps, "ps_5_0"), p.PS = {f->GetBufferPointer(), f->GetBufferSize()};
    p.pRootSignature = root.Get();
    p.VS = {v->GetBufferPointer(), v->GetBufferSize()};
    for (UINT i = 0; i < colors; ++i) {
      auto &blend = p.BlendState.RenderTarget[i];
      blend.SrcBlend = blend.SrcBlendAlpha = D3D12_BLEND_ONE;
      blend.DestBlend = blend.DestBlendAlpha = D3D12_BLEND_ZERO;
      blend.BlendOp = blend.BlendOpAlpha = D3D12_BLEND_OP_ADD;
      blend.LogicOp = D3D12_LOGIC_OP_NOOP;
      blend.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
      p.RTVFormats[i] = format;
    }
    p.NumRenderTargets = colors;
    p.SampleMask = ~0u;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.RasterizerState.DepthClipEnable = TRUE;
    p.DepthStencilState.DepthEnable = depth;
    p.DepthStencilState.DepthWriteMask = test ? D3D12_DEPTH_WRITE_MASK_ZERO : D3D12_DEPTH_WRITE_MASK_ALL;
    p.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_LESS_EQUAL;
    if (depth) p.DSVFormat = DXGI_FORMAT_D32_FLOAT;
    p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    p.SampleDesc.Count = 1;
    OK(device->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pipelines[name])));
  }

  void setup() {
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    for (auto &a : allocators) OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&a)));
    D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
    D3D12_ROOT_PARAMETER params[2]{};
    params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    params[0].Constants = {0, 0, 2};
    params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    params[1].DescriptorTable = {1, &range};
    D3D12_ROOT_SIGNATURE_DESC sig{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> bytes;
    OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &bytes, nullptr));
    OK(device->CreateRootSignature(0, bytes->GetBufferPointer(), bytes->GetBufferSize(), IID_PPV_ARGS(&root)));
    pipeline("draw", "VS_FAR", "PS_ONE", 1, false, false);
    pipeline("read", "VS_READ", "PS_ONE", 1, false, false);
    pipeline("many", "VS_MANY", "PS_ONE", 1, false, false);
    pipeline("test", "VS_FAR", "PS_ONE", 1, true, true);
    pipeline("test-two", "VS_FAR", "PS_TWO", 2, true, true);
    pipeline("depth", "VS_NEAR", nullptr, 0, true, false);
    pipeline("depth-color", "VS_NEAR", "PS_ONE", 1, true, false);
    pipeline("look", "VS_FAR", "PS_LOOK", 1, false, false);
    pipeline("show", "VS_FAR", "PS_SHOW", 1, false, false, shown);

    D3D12_DESCRIPTOR_HEAP_DESC h{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Images, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&views)));
    h = {D3D12_DESCRIPTOR_HEAP_TYPE_RTV, Targets, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtvs)));
    h = {D3D12_DESCRIPTOR_HEAP_TYPE_DSV, Depths, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsvs)));
    D3D12_HEAP_PROPERTIES memory{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = d.Height = side;
    d.DepthOrArraySize = d.MipLevels = 1;
    d.SampleDesc.Count = 1;
    d.Format = words;
    d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    for (UINT i = 0; i < Images; ++i) {
      if (i == Quick) d.Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
      if (i == Viewed) d.Flags |= D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
      if (i == Samples) d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, d.SampleDesc.Count = 4;
      if (i == Placed) {
        const D3D12_HEAP_DESC room{1 << 20, memory, 0, D3D12_HEAP_FLAG_ALLOW_ONLY_RT_DS_TEXTURES};
        OK(device->CreateHeap(&room, IID_PPV_ARGS(&heap)));
        OK(device->CreatePlacedResource(heap.Get(), 0, &d, target, nullptr, IID_PPV_ARGS(&images[i])));
      } else {
        OK(device->CreateCommittedResource(&memory, D3D12_HEAP_FLAG_NONE, &d, target, nullptr, IID_PPV_ARGS(&images[i])));
      }
      device->CreateRenderTargetView(images[i].Get(), nullptr, rtv(i));
      device->CreateShaderResourceView(images[i].Get(), nullptr, handle(device.Get(), views.Get(), i));
    }
    D3D12_RENDER_TARGET_VIEW_DESC layer{};
    layer.Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
    layer.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2DARRAY;
    layer.Texture2DArray.ArraySize = 1;
    device->CreateRenderTargetView(images[Quick].Get(), &layer, rtv(Layer));
    d.SampleDesc.Count = 1;
    d.Format = DXGI_FORMAT_D32_FLOAT;
    d.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
    for (UINT i = 0; i < Depths; ++i) {
      d.Width = d.Height = side << i;
      OK(device->CreateCommittedResource(&memory, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_DEPTH_WRITE, nullptr, IID_PPV_ARGS(&depths[i])));
      device->CreateDepthStencilView(depths[i].Get(), nullptr, dsv(i));
    }
    d = {};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = frames * 3 * imageBytes;
    d.Height = d.DepthOrArraySize = d.MipLevels = 1;
    d.SampleDesc.Count = 1;
    d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    memory.Type = D3D12_HEAP_TYPE_READBACK;
    OK(device->CreateCommittedResource(&memory, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&readback)));
  }
  void newQueue() {
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
  }

  static void transition(List *cmd, ID3D12Resource *r, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
    cmd->ResourceBarrier(1, &b);
  }
  List *begin(UINT slot) {
    if (!lists.empty()) OK(lists.back()->Close());  // One allocator serves one open list.
    ComPtr<List> cmd;
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocators[slot].Get(), nullptr, IID_PPV_ARGS(&cmd)));
    lists.push_back(cmd);
    ID3D12DescriptorHeap *heaps[] = {views.Get()};
    cmd->SetDescriptorHeaps(1, heaps);
    cmd->SetGraphicsRootSignature(root.Get());
    cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    return cmd.Get();
  }
  void submit() {
    std::vector<ID3D12CommandList *> set;
    OK(lists.back()->Close());
    for (auto &l : lists) set.push_back(l.Get());
    queue->ExecuteCommandLists(UINT(set.size()), set.data());
    lists.clear();
  }
  void wait(UINT64 value) {
    if (fence->GetCompletedValue() < value) {
      OK(fence->SetEventOnCompletion(value, event));
      require(WaitForSingleObject(event, 15000) == WAIT_OBJECT_0, "GPU completion (15 s limit)");
    }
    OK(device->GetDeviceRemovedReason());
  }
  void finish() { OK(queue->Signal(fence.Get(), ++ticket)); wait(ticket); }

  static UINT seed(UINT frame, UINT step) { return 1000 * frame + 7 * step + 5; }
  // The color of a clear without a draw. A half float holds it exactly. odd: a draw in the pass would lose one of the signs.
  static std::array<FLOAT, 4> light(UINT frame, UINT step, bool odd) {
    const UINT n = seed(frame, step) % 997;
    if (!odd) return {FLOAT(n) / 4, FLOAT(n % 61) / 2, -.75f, FLOAT(n % 13)};
    if (frame % 3 == 2) return {.5f, -std::numeric_limits<FLOAT>::quiet_NaN(), 1.f, -2.f};
    return {frame % 3 ? 0.f : -0.f, -0.f, frame % 3 ? 0.f : -0.f, frame % 3 ? 0.f : -0.f};
  }
  static UINT bits(FLOAT v) { UINT n; std::memcpy(&n, &v, 4); return n; }
  // For the values that light gives. Every NaN becomes one of two, with or without its sign.
  static uint16_t half(FLOAT v) {
    const UINT n = bits(v), sign = n >> 16 & 0x8000, rest = n & 0x7fffffff;
    return uint16_t(sign | (rest > 0x7f800000 ? 0x7e00 : rest ? (rest >> 13) - (112 << 10) : 0));
  }
  static Words tint(UINT frame, UINT step) { const UINT n = seed(frame, step); return {n, n + 1, 2 * n, 3 * n}; }

  void draw(List *cmd, const char *pso, int from, UINT frame, UINT step, UINT size, UINT width) {
    const D3D12_VIEWPORT port{0, 0, float(std::max(size, width)), float(size), 0, 1};
    const D3D12_RECT part{0, 0, LONG(width), LONG(size)};
    const UINT c[] = {seed(frame, step), loops};
    cmd->SetPipelineState(pipelines.at(pso).Get());
    cmd->RSSetViewports(1, &port);
    cmd->RSSetScissorRects(1, &part);
    cmd->SetGraphicsRoot32BitConstants(0, 2, c, 0);
    auto table = views->GetGPUDescriptorHandleForHeapStart();
    table.ptr += UINT64(from) * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    cmd->SetGraphicsRootDescriptorTable(1, table);
    cmd->DrawInstanced(3, 1, 0, 0);
    // Patch 91 only holds frames with 256 draws or more. One corner draws nothing.
    for (UINT n = 0; spread && n < 5; ++n) cmd->DrawInstanced(1, 1, 0, 0);
  }
  // Records and submits one frame. shows: the back buffer that gets the last image.
  void frame(const std::vector<Step> &steps, UINT f, UINT slot, int copy, ID3D12Resource *shows = nullptr) {
    auto *cmd = begin(slot);
    int result = B;
    for (UINT i = 0; i < steps.size(); ++i) {
      const Step &s = steps[i];
      if (s.cut == Step::Submit) submit();
      if (s.cut) cmd = begin(slot);
      const Words t = tint(f, i);
      const FLOAT color[] = {FLOAT(t[0]), FLOAT(t[1]), FLOAT(t[2]), FLOAT(t[3])};
      const D3D12_CPU_DESCRIPTOR_HANDLE to[] = {rtv(s.kind == Step::Depth ? int(Extra) : s.to), rtv(Extra)};
      const auto deep = dsv(s.depth < 0 ? 0 : UINT(s.depth));
      if (s.kind == Step::Clear) {
        cmd->ClearRenderTargetView(to[0], color, 0, nullptr);
        result = s.to;
        continue;
      }
      if (s.kind == Step::Lone) {
        cmd->ClearRenderTargetView(s.layer ? rtv(Layer) : to[0], light(f, i, s.odd).data(), 0, nullptr);
        if (s.to == Samples) {
          auto *quick = images[Quick].Get(), *samples = images[Samples].Get();
          transition(cmd, samples, target, D3D12_RESOURCE_STATE_RESOLVE_SOURCE);
          transition(cmd, quick, target, D3D12_RESOURCE_STATE_RESOLVE_DEST);
          cmd->ResolveSubresource(quick, 0, samples, 0, DXGI_FORMAT_R16G16B16A16_FLOAT);
          transition(cmd, samples, D3D12_RESOURCE_STATE_RESOLVE_SOURCE, target);
          transition(cmd, quick, D3D12_RESOURCE_STATE_RESOLVE_DEST, reads);
        } else {
          transition(cmd, images[s.to].Get(), target, reads);
        }
        continue;
      }
      if (s.kind == Step::Look) {
        cmd->OMSetRenderTargets(1, to, FALSE, nullptr);
        draw(cmd, "look", s.from, f, i, side, side);
        transition(cmd, images[s.from].Get(), reads, target);
        continue;
      }
      if (s.clearDepth) cmd->ClearDepthStencilView(deep, D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
      if (s.kind == Step::Depth) {
        // Only the left half is near.
        const UINT size = side << s.depth;
        if (s.two) {
          transition(cmd, images[A].Get(), target, reads);
          cmd->OMSetRenderTargets(1, to, FALSE, &deep);
          draw(cmd, "depth-color", A, f, i, size, size / 2);
          transition(cmd, images[A].Get(), reads, target);
        } else if (s.drawDepth) {
          cmd->OMSetRenderTargets(0, nullptr, FALSE, &deep);
          draw(cmd, "depth", A, f, i, size, size / 2);
        }
        continue;
      }
      // With a barrier in between, the driver keeps the clear in a pass of its own.
      if (!s.apart) transition(cmd, images[s.from].Get(), target, reads);
      if (s.clear) for (UINT n = 0; n <= UINT(s.two); ++n) cmd->ClearRenderTargetView(to[n], color, 0, nullptr);
      if (s.apart) transition(cmd, images[s.from].Get(), target, reads);
      cmd->OMSetRenderTargets(1 + UINT(s.two), to, FALSE, s.depth < 0 ? nullptr : &deep);
      draw(cmd, s.depth < 0 ? (s.read ? "read" : "draw") : s.two ? "test-two" : "test", s.from, f, i, side, side);
      if (s.busy && many) {
        cmd->SetPipelineState(pipelines.at("many").Get());
        cmd->DrawInstanced(many, 1, 0, 0);
      }
      transition(cmd, images[s.from].Get(), reads, target);
      result = s.to;
    }
    if (shows) {
      const auto to = rtv(Images + slot);
      transition(cmd, shows, D3D12_RESOURCE_STATE_PRESENT, target);
      transition(cmd, images[result].Get(), target, reads);
      cmd->OMSetRenderTargets(1, &to, FALSE, nullptr);
      draw(cmd, "show", result, f, 0, shownHeight, shownWidth);
      transition(cmd, images[result].Get(), reads, target);
      transition(cmd, shows, target, D3D12_RESOURCE_STATE_PRESENT);
    }
    for (UINT n = 0; copy >= 0 && n < 3; ++n) {
      const bool odd = n == 2 && std::any_of(steps.begin(), steps.end(), [](const Step &s) { return s.odd; });
      ID3D12Resource *image = images[odd ? int(Quick) : n == 2 ? int(Seen) : n ? int(Mark) : result].Get();
      transition(cmd, image, target, src);
      D3D12_TEXTURE_COPY_LOCATION from{}, to{};
      from.pResource = image;
      from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
      to.pResource = readback.Get();
      to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
      to.PlacedFootprint = {UINT64(3 * copy + n) * imageBytes, {odd ? DXGI_FORMAT_R16G16B16A16_FLOAT : words, side, side, 1, pitch}};
      cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
      transition(cmd, image, src, target);
    }
    submit();
  }

  // The same frame on the CPU. The images keep what the frame before left in them.
  using Image = std::vector<Words>;
  static int simulate(const std::vector<Step> &steps, UINT f, std::vector<Image> &im) {
    UINT mul = 1, add = 0;
    for (UINT i = 0; i < loops; ++i) mul *= 1664525u, add = add * 1664525u + 1013904223u;
    bool near_[side] = {};  // columns of the small depth image that hold a near surface
    int result = B;
    for (UINT i = 0; i < steps.size(); ++i) {
      const Step &s = steps[i];
      const Words t = tint(f, i);
      const UINT n = seed(f, i);
      if (s.kind == Step::Depth) {
        if (s.depth == Small) for (UINT x = 0; x < side; ++x) near_[x] = s.drawDepth && x < side / 2;
        continue;  // Nothing reads what "colored" draws next to its depth.
      }
      if (s.kind == Step::Lone || s.kind == Step::Look) {
        const auto c = light(f, i - 2, s.odd);  // The clear is two steps in front of the pass that reads it.
        for (UINT y = 0; s.kind == Step::Look && y < side; ++y)
          for (UINT x = 0; x < side; ++x) im[Seen][y * side + x] = {bits(c[0]), bits(c[1]) + x, bits(c[2]) + y, bits(c[3]) + n};
        if (s.odd) im[Quick].assign(side * side, {half(c[0]), half(c[1]), half(c[2]), half(c[3])});
        continue;
      }
      if (s.kind == Step::Clear || s.clear) im[size_t(s.to)].assign(side * side, t);
      if (s.kind == Step::Clear) { result = s.to; continue; }
      const Image old = im[size_t(s.from)];
      const Words data = s.read ? old[11 * side + 9] : Words{};
      for (UINT y = 0; y < side; ++y)
        for (UINT x = 0; x < side; ++x) {
          if (s.depth >= 0 && !s.clearDepth && near_[x]) continue;
          const Words &v = old[y * side + x];
          im[size_t(s.to)][y * side + x] = {(v[0] + n) * mul + add + data[0], v[1] * 3 + n + x + data[1], v[2] * 3 + n + y + data[2], v[3] * 3 + n + x + data[3]};
        }
      result = s.to;
    }
    return result;
  }
  UINT compare(const char *name, UINT f, UINT copy, const std::vector<Image> &im, int result) {
    const BYTE *p = nullptr;
    const D3D12_RANGE all{0, frames * 3 * imageBytes}, none{0, 0};
    OK(readback->Map(0, &all, (void **)&p));
    UINT wrong = 0;
    for (UINT n = 0; n < 3; ++n) {
      if ((n == 1 && !marks(name)) || (n == 2 && !lone(name))) continue;
      const bool odd = n == 2 && !std::strcmp(name, "signed");
      const Image &want = im[size_t(odd ? int(Quick) : n == 2 ? int(Seen) : n ? int(Mark) : result)];
      for (UINT i = 0; i < side * side; ++i) {
        Words got;
        const BYTE *image = p + (3 * copy + n) * imageBytes;
        if (odd) {
          uint16_t v[4];
          std::memcpy(v, image + i / side * pitch + i % side * 8, 8);
          for (UINT k = 0; k < 4; ++k) {
            const bool nan = (v[k] & 0x7fff) > 0x7c00;
            got[k] = nan ? 0xfe00 : v[k];
            signs += nan && v[k] & 0x8000;
          }
        } else {
          std::memcpy(got.data(), image + 16 * i, 16);
        }
        if (got != want[i] && wrong++ < 3)
          std::printf("wrong %s frame %u image %u at %u,%u: %u %u %u %u instead of %u %u %u %u\n", name, f, n, i % side, i / side,
                      got[0], got[1], got[2], got[3], want[i][0], want[i][1], want[i][2], want[i][3]);
      }
    }
    readback->Unmap(0, &none);
    return wrong;
  }

  UINT offscreen(const Mode &m) {
    newQueue();
    for (auto &a : allocators) OK(a->Reset());
    const auto steps = plan(m);
    for (UINT f = 0; f < frames; ++f) frame(steps, f, f % slots, int(f));
    finish();
    UINT wrong = 0;
    std::vector<Image> im(Images, Image(side * side));
    for (UINT f = 0; f < frames; ++f) {
      const int result = simulate(steps, f, im);
      wrong += compare(m.name, f, f, im, result);
    }
    if (steps[m.before + 1].odd) std::printf("EVEN12 signs of NaN kept %u of %u\n", signs, side * side);
    std::printf("EVEN12 %s pixels %u wrong %u\n", m.name, frames * compared(m.name) * side * side, wrong);
    std::fflush(stdout);
    queue.Reset();  // The driver writes its counts now, after this line.
    return wrong;
  }

  UINT window(HWND hwnd, UINT count, const Mode &mode) {
    newQueue();
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = shownWidth;
    desc.Height = shownHeight;
    desc.Format = shown;
    desc.BufferCount = slots;
    desc.SampleDesc.Count = 1;
    desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    ComPtr<IDXGISwapChain1> chain;
    ComPtr<IDXGISwapChain3> swap;
    OK(factory->CreateSwapChainForHwnd(queue.Get(), hwnd, &desc, nullptr, nullptr, &chain));
    OK(chain.As(&swap));
    ComPtr<ID3D12Resource> back[slots];
    for (UINT i = 0; i < slots; ++i) {
      OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
      device->CreateRenderTargetView(back[i].Get(), nullptr, rtv(Images + i));
    }
    ComPtr<ID3D12Resource> bulk[2];
    for (UINT i = 0; copies && i < 2; ++i) {
      const D3D12_HEAP_PROPERTIES memory{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
      const D3D12_RESOURCE_DESC d{D3D12_RESOURCE_DIMENSION_BUFFER, 0, bulkBytes, 1, 1, 1, DXGI_FORMAT_UNKNOWN, {1, 0}, D3D12_TEXTURE_LAYOUT_ROW_MAJOR, D3D12_RESOURCE_FLAG_NONE};
      OK(device->CreateCommittedResource(&memory, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&bulk[i])));
    }
    const auto steps = plan(mode);
    UINT64 recent[2] = {};
    for (UINT f = 0; f < count; ++f) {
      MSG m;
      while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&m);
      const UINT slot = swap->GetCurrentBackBufferIndex();
      wait(last[slot]);
      OK(allocators[slot]->Reset());
      if (spread) {
        if (!queued) wait(recent[f % 2]);  // The frame in front of the latest one is done, so the GPU has just begun with that.
        LARGE_INTEGER rate, start, now;
        QueryPerformanceFrequency(&rate);
        QueryPerformanceCounter(&start);
        const LONGLONG later = LONGLONG((f * 2654435761u >> 12) % spread) * rate.QuadPart / 1000000;
        do QueryPerformanceCounter(&now); while (now.QuadPart - start.QuadPart < later);
      }
      if (copies) {
        begin(slot)->CopyBufferRegion(bulk[0].Get(), 0, bulk[1].Get(), 0, f % 5 ? 256 : bulkBytes);
        submit();
      }
      frame(steps, f, slot, f + 1 == count ? 0 : -1, back[slot].Get());
      if (spread && !silent) OK(queue->Signal(fence.Get(), ++ticket));
      OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
      OK(queue->Signal(fence.Get(), last[slot] = ++ticket));
      recent[f % 2] = ticket;
    }
    finish();
    std::vector<Image> im(Images, Image(side * side));
    const int result = simulate(steps, count - 1, im);
    const UINT wrong = compare(mode.name, count - 1, 0, im, result);
    std::printf("EVEN12 window pixels %u wrong %u\n", compared(mode.name) * side * side, wrong);
    std::fflush(stdout);
    for (auto &b : back) b.Reset();
    swap.Reset();
    chain.Reset();
    queue.Reset();
    return wrong;
  }
};

static DWORD WINAPI watchdog(void *) {
  Sleep(75000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
static LRESULT CALLBACK proc(HWND h, UINT msg, WPARAM w, LPARAM l) {
  if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
  if (msg == WM_ERASEBKGND) return 1;
  return DefWindowProcW(h, msg, w, l);
}

int main(int argc, char **argv) {
  std::setvbuf(stdout, nullptr, _IOFBF, 4096);  // The driver writes to the same log. A line must go out in one piece.
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  Probe probe;
  probe.setup();
  UINT wrong = 0;
  const bool cleared = argc >= 3 && !std::strcmp(argv[1], "clears");
  if (cleared || (argc >= 3 && !std::strcmp(argv[1], "window"))) {
    if (argc >= 5) (cleared ? many : spread) = UINT(std::atoi(argv[4]));  // Behind spread: large, silent, queued or copies.
    silent = argc == 6 && !std::strcmp(argv[5], "silent");
    queued = argc == 6 && !std::strcmp(argv[5], "queued");
    copies = argc == 6 && !std::strcmp(argv[5], "copies");
    const bool large = !cleared && (argc == 4 || (argc == 6 && !silent));
    if (argc >= 4) loops = UINT(std::atoi(argv[3]));
    if (large) shownWidth = 2432, shownHeight = 1368;  // The picture and window that patch 80 accepts.
    WNDCLASSW wc{};
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.lpfnWndProc = proc;
    wc.lpszClassName = L"DXMTEven12";
    require(RegisterClassW(&wc) != 0, "RegisterClass");
    const HWND hwnd = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST, wc.lpszClassName, L"DXMT even", WS_POPUP, 24, 56, large ? 416 : 128, large ? 234 : 128,
                                      nullptr, nullptr, wc.hInstance, nullptr);
    require(hwnd != nullptr, "window");
    if (!cleared) ShowWindow(hwnd, SW_SHOWNOACTIVATE);
    wrong = probe.window(hwnd, UINT(std::atoi(argv[2])), cleared ? clears : windowed);
  } else {
    require(argc == 1, "arguments");
    for (const auto &m : modes) wrong += probe.offscreen(m);
  }
  std::printf("EVEN12 end %s\n", wrong ? "FAIL" : "PASS");
  std::fflush(stdout);
  ExitProcess(wrong ? 2 : 0);
}
