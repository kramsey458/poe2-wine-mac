// SPDX-License-Identifier: LGPL-2.1-or-later
// DX12 window that repeats the CPU and GPU times of recorded or invented frames,
// for the pacing after Present. No assets, input or hooks. check80_wine.py runs it.
// fight12.exe TRACE, one "need gpu gate" in microseconds per line. The last is not used.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr UINT Width = 2432, Height = 1368, Slots = 3, Small = 4, Passes = 96;
constexpr auto Format = DXGI_FORMAT_R8G8B8A8_UNORM;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "FIGHT12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

// The same arithmetic for every pixel. Each pass reads the one before.
static const char source[] = R"HLSL(
cbuffer Scene : register(b0) { uint rounds; float turn; };
Texture2D<float4> before : register(t0);
float4 vs(uint v : SV_VertexID) : SV_Position { return float4(float2((v << 1) & 2, v & 2) * 2 - 1, 0, 1); }
float4 ps(float4 p : SV_Position) : SV_Target0 {
  float4 a = frac(p.xyxy * float4(.0991, .0899, .0777, .0659) + turn);
  for (uint i = 0; i < rounds; ++i) {
    a = frac(a.wxyz * float4(1.19, 1.17, 1.23, 1.13) + a.zwxy * .379 + .113);
    a = frac(a * (2.37 - a) + a.yxwz * .177 + .071);
  }
  const float bar = saturate(4 - abs(p.x - frac(turn) * 2432) * .05);
  return float4(a.xyz * .1 + before.Load(int3(p.xy / 8, 0)).xyz * .1 + bar * .8, 1);
}
)HLSL";

static double now() { // microseconds
  static const double rate = [] { LARGE_INTEGER f; QueryPerformanceFrequency(&f); return 1e6 / double(f.QuadPart); }();
  LARGE_INTEGER t;
  QueryPerformanceCounter(&t);
  return double(t.QuadPart) * rate;
}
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
static ComPtr<ID3DBlob> compile(const char *entry, const char *profile) {
  ComPtr<ID3DBlob> code, error;
  const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "fight", nullptr, nullptr, entry, profile, D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &error);
  if (FAILED(hr)) {
    if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
    fail(entry, hr);
  }
  return code;
}

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<IDXGISwapChain3> swap;
  ComPtr<ID3D12DescriptorHeap> colors, views;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> pso;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12Resource> back[Slots], step[2];
  ComPtr<ID3D12CommandAllocator> alloc[Slots];
  ComPtr<ID3D12GraphicsCommandList> list[Slots];
  UINT64 last[Slots] = {}, serial = 0;
  UINT color = 0, view = 0;
  HANDLE event = nullptr;

  D3D12_CPU_DESCRIPTOR_HANDLE target(UINT i) {
    auto h = colors->GetCPUDescriptorHandleForHeapStart();
    h.ptr += i * color;
    return h;
  }
  void init(HWND window) {
    ComPtr<IDXGIFactory5> factory;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = Width; desc.Height = Height; desc.Format = Format;
    desc.BufferCount = Slots; desc.SampleDesc.Count = 1; desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    desc.Scaling = DXGI_SCALING_STRETCH; desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
    desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    ComPtr<IDXGISwapChain1> chain;
    OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &chain));
    OK(chain.As(&swap));
    D3D12_DESCRIPTOR_HEAP_DESC heap{};
    heap.NumDescriptors = Slots + 2;
    heap.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    OK(device->CreateDescriptorHeap(&heap, IID_PPV_ARGS(&colors)));
    heap.NumDescriptors = 2;
    heap.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    heap.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(device->CreateDescriptorHeap(&heap, IID_PPV_ARGS(&views)));
    color = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    view = device->GetDescriptorHandleIncrementSize(heap.Type);
    D3D12_HEAP_PROPERTIES memory{};
    memory.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC t{};
    t.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    t.Width = Width / Small; t.Height = Height / Small; t.DepthOrArraySize = t.MipLevels = 1; t.SampleDesc.Count = 1;
    t.Format = Format; t.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    for (UINT i = 0; i < 2; ++i) {
      OK(device->CreateCommittedResource(&memory, D3D12_HEAP_FLAG_NONE, &t, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE, nullptr, IID_PPV_ARGS(&step[i])));
      device->CreateRenderTargetView(step[i].Get(), nullptr, target(Slots + i));
      auto h = views->GetCPUDescriptorHandleForHeapStart();
      h.ptr += i * view;
      device->CreateShaderResourceView(step[i].Get(), nullptr, h);
    }
    for (UINT i = 0; i < Slots; ++i) {
      OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
      device->CreateRenderTargetView(back[i].Get(), nullptr, target(i));
      OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&alloc[i])));
      OK(device->CreateCommandList(0, q.Type, alloc[i].Get(), nullptr, IID_PPV_ARGS(&list[i])));
      OK(list[i]->Close());
    }
    D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
    D3D12_ROOT_PARAMETER args[2]{};
    args[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    args[0].Constants = {0, 0, 2};
    args[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    args[1].DescriptorTable = {1, &range};
    args[0].ShaderVisibility = args[1].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    D3D12_ROOT_SIGNATURE_DESC rs{};
    rs.NumParameters = 2; rs.pParameters = args;
    ComPtr<ID3DBlob> blob;
    OK(D3D12SerializeRootSignature(&rs, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    const auto vs = compile("vs", "vs_5_0"), ps = compile("ps", "ps_5_0");
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
    g.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
    g.SampleMask = ~0u; g.SampleDesc.Count = 1; g.NumRenderTargets = 1; g.RTVFormats[0] = Format;
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.BlendState.RenderTarget[0].RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
    OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&pso)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!event) fail("event");
  }
  void wait(UINT64 value) {
    if (fence->GetCompletedValue() >= value) return;
    OK(fence->SetEventOnCompletion(value, event));
    if (WaitForSingleObject(event, 5000) != WAIT_OBJECT_0) fail("GPU wait");
  }
  static void turn(ID3D12GraphicsCommandList *l, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    l->ResourceBarrier(1, &b);
  }
  // Every pass but the last covers a sixteenth of the pixels, so it runs 16 times the rounds.
  void submit(UINT slot, UINT image, UINT rounds, float angle) {
    wait(last[slot]);
    auto *l = list[slot].Get();
    OK(alloc[slot]->Reset());
    OK(l->Reset(alloc[slot].Get(), pso.Get()));
    l->SetGraphicsRootSignature(root.Get());
    ID3D12DescriptorHeap *heap = views.Get();
    l->SetDescriptorHeaps(1, &heap);
    l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    for (UINT p = 0; p <= Passes; ++p) {
      const bool end = p == Passes;
      ID3D12Resource *out = end ? back[image].Get() : step[p % 2].Get();
      const auto idle = end ? D3D12_RESOURCE_STATE_PRESENT : D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
      const UINT scale = end ? 1 : Small;
      turn(l, out, idle, D3D12_RESOURCE_STATE_RENDER_TARGET);
      const auto rtv = target(end ? image : Slots + p % 2);
      l->OMSetRenderTargets(1, &rtv, FALSE, nullptr);
      const D3D12_VIEWPORT port{0, 0, float(Width / scale), float(Height / scale), 0, 1};
      const D3D12_RECT all{0, 0, LONG(Width / scale), LONG(Height / scale)};
      l->RSSetViewports(1, &port);
      l->RSSetScissorRects(1, &all);
      struct { UINT rounds; float angle; } c{end ? 4 : rounds, angle};
      l->SetGraphicsRoot32BitConstants(0, 2, &c, 0);
      auto h = views->GetGPUDescriptorHandleForHeapStart();
      h.ptr += (p + 1) % 2 * view;
      l->SetGraphicsRootDescriptorTable(1, h);
      l->DrawInstanced(3, 1, 0, 0);
      turn(l, out, D3D12_RESOURCE_STATE_RENDER_TARGET, idle);
    }
    OK(l->Close());
    ID3D12CommandList *one = l;
    queue->ExecuteCommandLists(1, &one);
  }
  void signal(UINT slot) {
    last[slot] = ++serial;
    OK(queue->Signal(fence.Get(), serial));
  }
  double probe(UINT rounds) {
    const double start = now();
    const UINT image = swap->GetCurrentBackBufferIndex();
    for (UINT k = 0; k < 12; ++k) { submit(k % Slots, image, rounds, 0); signal(k % Slots); }
    wait(serial);
    return (now() - start) / 12;
  }
  void run(const std::vector<std::pair<int, int>> &frames) {
    // Two workloads give the fixed part of a frame and the cost of a round.
    probe(40);
    double slow = 1e9, fast = 1e9;
    for (int i = 0; i < 3; ++i) { slow = std::min(slow, probe(160)); fast = std::min(fast, probe(40)); }
    const double each = (slow - fast) / 120, fixed = fast - 40 * each;
    std::fprintf(stderr, "FIGHT12 begin %zu fixed %.0f us, round %.2f us\n", frames.size(), fixed, each);
    if (each <= 0) fail("calibration");
    struct Stamp { double returned, call, left; };
    std::vector<Stamp> stamps;
    stamps.reserve(frames.size());
    const double begin = now();
    double returned = begin;
    for (const auto &frame : frames) {
      MSG m;
      while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&m);
      // The state of the scene is read here, right after the last Present came back.
      const float angle = float((returned - begin) / 2e6);
      while (now() - returned < frame.first - 250) {}
      const UINT image = swap->GetCurrentBackBufferIndex();
      submit(image, image, UINT(std::clamp((frame.second - fixed) / each, 1., 1e5)), angle);
      while (now() - returned < frame.first) {}
      const double call = now();
      OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
      const double left = now();
      signal(image);
      stamps.push_back({returned, call, left});
      returned = left;
    }
    wait(serial);
    OK(device->GetDeviceRemovedReason());
    for (size_t i = 0; i < stamps.size(); ++i)
      std::printf("FIGHT12 %zu %.0f %.0f %.0f\n", i + 1, stamps[i].returned, stamps[i].call, stamps[i].left);
    std::printf("FIGHT12 end\n");
    std::fflush(stdout);
  }
};

int main(int argc, char **argv) {
  if (argc != 2) fail("arguments");
  std::vector<std::pair<int, int>> frames;
  std::FILE *file = std::fopen(argv[1], "r");
  if (!file) fail("trace");
  char line[128];
  int need, gpu;
  while (std::fgets(line, sizeof line, file))
    if (std::sscanf(line, "%d %d", &need, &gpu) == 2) frames.emplace_back(need, gpu);
  std::fclose(file);
  if (frames.empty() || frames.size() > 5000) fail("trace length");
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = proc;
  wc.lpszClassName = L"DXMTFight12";
  wc.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
  if (!RegisterClassW(&wc)) fail("RegisterClass");
  const HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST, wc.lpszClassName, L"DXMT fight", WS_POPUP, 24, 56, 416, 234,
                                      nullptr, nullptr, wc.hInstance, nullptr);
  if (!window) fail("window");
  ShowWindow(window, SW_SHOWNOACTIVATE);
  App app;
  app.init(window);
  app.run(frames);
  std::fflush(stderr);
  ExitProcess(0);
}
