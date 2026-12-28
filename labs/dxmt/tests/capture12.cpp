// SPDX-License-Identifier: LGPL-2.1-or-later
// DX12 window with 125 invented passes a frame, for the pass recorder.
// No files, assets, input or hooks. check58_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr UINT Width = 2400, Height = 1350, Slots = 3, Lists = 4, Passes = 125, Shaders = 8;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "CAPTURE12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static const char source[] = R"HLSL(
cbuffer Scene : register(b0) { uint rounds; uint base; };
struct V { float4 p : SV_Position; float2 u : TEXCOORD0; };
V vs(uint v : SV_VertexID, uint i : SV_InstanceID) {
  float2 c = float2(v % 3 == 1, v % 3 == 2);
  uint t = v / 3 * 7 + i * 13 + base;
  V r;
  r.p = float4(float2(t % 31, t % 29) / 16.0 - 1.0 + c / 8.0, (t % 97) / 97.0, 1.0);
  r.u = c;
  return r;
}
V full(uint v : SV_VertexID) {
  float2 c = float2(v == 1, v == 2);
  V r;
  r.p = float4(c * 4.0 - 1.0, 0.5, 1.0);
  r.u = c;
  return r;
}
float4 ps(V v) : SV_Target0 {
  float4 a = v.u.xyxy + VARIANT * 0.01;
  for (uint i = 0; i < rounds; ++i) a = frac(a * 1.7 + a.wzxy * 0.3);
  return a / 8.0;
}
RWByteAddressBuffer data : register(u0);
[numthreads(64, 1, 1)] void cs(uint i : SV_DispatchThreadID) { data.Store(i * 4, i * 2654435761u); }
)HLSL";

struct Image { ComPtr<ID3D12Resource> resource; D3D12_CPU_DESCRIPTOR_HANDLE view{}; UINT width, height; DXGI_FORMAT format; };
struct Slot { ComPtr<ID3D12CommandAllocator> alloc[Lists]; ComPtr<ID3D12GraphicsCommandList> list[Lists]; UINT64 last = 0; };

static double now() {
  LARGE_INTEGER a, b;
  QueryPerformanceCounter(&a);
  QueryPerformanceFrequency(&b);
  return 1e6 * double(a.QuadPart) / double(b.QuadPart);
}
static DWORD WINAPI watchdog(void *) {
  Sleep(60000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
static LRESULT CALLBACK proc(HWND h, UINT msg, WPARAM w, LPARAM l) {
  if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
  if (msg == WM_ERASEBKGND) return 1;
  return DefWindowProcW(h, msg, w, l);
}
static ComPtr<ID3DBlob> compile(const char *entry, const char *profile, const char *variant) {
  ComPtr<ID3DBlob> code, error;
  const D3D_SHADER_MACRO macros[] = {{"VARIANT", variant}, {nullptr, nullptr}};
  const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "capture", macros, nullptr, entry, profile,
                                D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &error);
  if (FAILED(hr)) {
    if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
    fail(entry, hr);
  }
  return code;
}

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue, side;
  ComPtr<ID3D12Heap> heap;
  ComPtr<IDXGISwapChain3> swap;
  ComPtr<ID3D12DescriptorHeap> colors, depths;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> shadow, sprite[2][Shaders], light[Shaders], scene[Shaders], post, last, compute;
  ComPtr<ID3D12Resource> buffer;
  ComPtr<ID3D12Fence> fence, cross;
  Image shadows[4], sprites[4], lights[2], light_z[2], scenes[2], scene_z[2], posts[2], packed[2], back[Slots];
  Slot slot[Slots];
  HANDLE event = nullptr;
  UINT64 serial = 0;
  UINT color_count = 0, depth_count = 0, rounds = 0;
  bool printed = false;

  void view(Image &image) {
    const bool depth = image.format == DXGI_FORMAT_D32_FLOAT;
    auto &heap = depth ? depths : colors;
    image.view = heap->GetCPUDescriptorHandleForHeapStart();
    const auto type = depth ? D3D12_DESCRIPTOR_HEAP_TYPE_DSV : D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    image.view.ptr += (depth ? depth_count++ : color_count++) * device->GetDescriptorHandleIncrementSize(type);
    if (depth) device->CreateDepthStencilView(image.resource.Get(), nullptr, image.view);
    else device->CreateRenderTargetView(image.resource.Get(), nullptr, image.view);
  }
  Image make(DXGI_FORMAT format, UINT w, UINT h, bool placed = false) {
    Image image{nullptr, {}, w, h, format};
    const bool depth = format == DXGI_FORMAT_D32_FLOAT;
    D3D12_HEAP_PROPERTIES local{};
    local.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    desc.Width = w; desc.Height = h; desc.DepthOrArraySize = desc.MipLevels = 1;
    desc.Format = format; desc.SampleDesc.Count = 1;
    desc.Flags = depth ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    D3D12_CLEAR_VALUE clear{};
    clear.Format = format;
    if (depth) clear.DepthStencil.Depth = 1;
    if (placed) {
      D3D12_HEAP_DESC h{};
      h.SizeInBytes = device->GetResourceAllocationInfo(0, 1, &desc).SizeInBytes;
      h.Properties = local;
      h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_RT_DS_TEXTURES;
      OK(device->CreateHeap(&h, IID_PPV_ARGS(&heap)));
      OK(device->CreatePlacedResource(heap.Get(), 0, &desc, D3D12_RESOURCE_STATE_RENDER_TARGET, &clear, IID_PPV_ARGS(&image.resource)));
    } else OK(device->CreateCommittedResource(&local, D3D12_HEAP_FLAG_NONE, &desc,
        depth ? D3D12_RESOURCE_STATE_DEPTH_WRITE : D3D12_RESOURCE_STATE_RENDER_TARGET, &clear, IID_PPV_ARGS(&image.resource)));
    view(image);
    return image;
  }
  ComPtr<ID3D12PipelineState> pipeline(const char *vertex, unsigned variant, DXGI_FORMAT color, bool depth, bool blend) {
    char number[8];
    std::snprintf(number, sizeof(number), "%u", variant);
    auto vs = compile(vertex, "vs_5_0", "0"), ps = compile("ps", "ps_5_0", number);
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
    if (color) g.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
    g.SampleMask = ~0u;
    g.SampleDesc.Count = 1;
    if (color) { g.NumRenderTargets = 1; g.RTVFormats[0] = color; }
    if (depth) {
      g.DSVFormat = DXGI_FORMAT_D32_FLOAT;
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthWriteMask = blend ? D3D12_DEPTH_WRITE_MASK_ZERO : D3D12_DEPTH_WRITE_MASK_ALL;
      g.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_LESS_EQUAL;
    }
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.RasterizerState.DepthClipEnable = TRUE;
    auto &b = g.BlendState.RenderTarget[0];
    b.BlendEnable = blend;
    b.SrcBlend = b.SrcBlendAlpha = D3D12_BLEND_ONE;
    b.DestBlend = b.DestBlendAlpha = blend ? D3D12_BLEND_ONE : D3D12_BLEND_ZERO;
    b.BlendOp = b.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    b.LogicOp = D3D12_LOGIC_OP_NOOP;
    b.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
    ComPtr<ID3D12PipelineState> out;
    OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&out)));
    return out;
  }
  void init(HWND window) {
    ComPtr<IDXGIFactory5> factory;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&side)));
    if (window) {
      DXGI_SWAP_CHAIN_DESC1 desc{};
      desc.Width = Width; desc.Height = Height; desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
      desc.BufferCount = Slots; desc.SampleDesc.Count = 1; desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
      desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
      desc.Scaling = DXGI_SCALING_STRETCH; desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
      desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
      ComPtr<IDXGISwapChain1> chain;
      OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &chain));
      OK(chain.As(&swap));
    }
    D3D12_DESCRIPTOR_HEAP_DESC heap{};
    heap.NumDescriptors = 32;
    heap.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    OK(device->CreateDescriptorHeap(&heap, IID_PPV_ARGS(&colors)));
    heap.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV;
    OK(device->CreateDescriptorHeap(&heap, IID_PPV_ARGS(&depths)));
    D3D12_ROOT_PARAMETER args[2]{};
    args[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    args[0].Constants = {0, 0, 2};
    args[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    D3D12_ROOT_SIGNATURE_DESC rs{};
    rs.NumParameters = 2; rs.pParameters = args;
    ComPtr<ID3DBlob> bytes;
    OK(D3D12SerializeRootSignature(&rs, D3D_ROOT_SIGNATURE_VERSION_1, &bytes, nullptr));
    OK(device->CreateRootSignature(0, bytes->GetBufferPointer(), bytes->GetBufferSize(), IID_PPV_ARGS(&root)));
    for (auto &x : shadows) x = make(DXGI_FORMAT_D32_FLOAT, 1024, 1024);
    for (auto &x : sprites) x = make(DXGI_FORMAT_R8G8B8A8_UNORM, 512, 512);
    for (auto &x : lights) x = make(DXGI_FORMAT_R16G16B16A16_FLOAT, 1200, 675);
    for (auto &x : light_z) x = make(DXGI_FORMAT_D32_FLOAT, 1200, 675);
    for (auto &x : scenes) x = make(DXGI_FORMAT_R16G16B16A16_FLOAT, Width, Height);
    for (auto &x : scene_z) x = make(DXGI_FORMAT_D32_FLOAT, Width, Height);
    for (auto &x : posts) x = make(DXGI_FORMAT_R8_UNORM, 600, 338);
    for (UINT i = 0; i < 2; ++i) packed[i] = make(DXGI_FORMAT_R11G11B10_FLOAT, 512, 256, i == 0);
    shadow = pipeline("vs", 0, DXGI_FORMAT_UNKNOWN, true, false);
    for (unsigned i = 0; i < Shaders; ++i) {
      sprite[0][i] = pipeline("vs", i, DXGI_FORMAT_R8G8B8A8_UNORM, false, false);
      sprite[1][i] = pipeline("vs", i, DXGI_FORMAT_R8G8B8A8_UNORM, false, true);
      light[i] = pipeline("vs", 10 + i, DXGI_FORMAT_R16G16B16A16_FLOAT, true, i & 1);
      scene[i] = pipeline("vs", 20 + i, DXGI_FORMAT_R16G16B16A16_FLOAT, true, i & 1);
    }
    post = pipeline("full", 30, DXGI_FORMAT_R8_UNORM, false, false);
    last = pipeline("full", 31, DXGI_FORMAT_R8G8B8A8_UNORM, false, false);
    auto cs = compile("cs", "cs_5_0", "0");
    D3D12_COMPUTE_PIPELINE_STATE_DESC c{};
    c.pRootSignature = root.Get();
    c.CS = {cs->GetBufferPointer(), cs->GetBufferSize()};
    OK(device->CreateComputePipelineState(&c, IID_PPV_ARGS(&compute)));
    D3D12_HEAP_PROPERTIES local{};
    local.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC b{};
    b.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    b.Width = 1 << 20; b.Height = b.DepthOrArraySize = b.MipLevels = 1; b.SampleDesc.Count = 1;
    b.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR; b.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    OK(device->CreateCommittedResource(&local, D3D12_HEAP_FLAG_NONE, &b, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, nullptr, IID_PPV_ARGS(&buffer)));
    for (UINT i = 0; i < Slots; ++i) {
      if (window) {
        OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i].resource)));
        back[i].width = Width; back[i].height = Height; back[i].format = DXGI_FORMAT_R8G8B8A8_UNORM;
        view(back[i]);
      } else back[i] = make(DXGI_FORMAT_R8G8B8A8_UNORM, Width, Height); // fight12.cpp shows nothing.
      for (UINT k = 0; k < Lists; ++k) {
        OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&slot[i].alloc[k])));
        OK(device->CreateCommandList(0, q.Type, slot[i].alloc[k].Get(), nullptr, IID_PPV_ARGS(&slot[i].list[k])));
        OK(slot[i].list[k]->Close());
      }
    }
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&cross)));
    if (!(event = CreateEventW(nullptr, FALSE, FALSE, nullptr))) fail("event");
  }
  void wait(UINT64 value) {
    if (fence->GetCompletedValue() >= value) return;
    OK(fence->SetEventOnCompletion(value, event));
    if (WaitForSingleObject(event, 5000) != WAIT_OBJECT_0) fail("GPU wait");
  }
  void pass(ID3D12GraphicsCommandList *list, UINT index, const Image *color, const Image *depth, bool clear, UINT cost,
            std::initializer_list<ID3D12PipelineState *> pipelines, UINT draws, UINT triangles) {
    const Image &any = color ? *color : *depth;
    list->OMSetRenderTargets(color != nullptr, color ? &color->view : nullptr, FALSE, depth ? &depth->view : nullptr);
    const D3D12_VIEWPORT viewport{0, 0, float(any.width), float(any.height), 0, 1};
    const D3D12_RECT scissor{0, 0, LONG(any.width), LONG(any.height)};
    list->RSSetViewports(1, &viewport);
    list->RSSetScissorRects(1, &scissor);
    const float black[4]{};
    if (clear && color) list->ClearRenderTargetView(color->view, black, 0, nullptr);
    if (clear && depth) list->ClearDepthStencilView(depth->view, D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
    for (auto *pso : pipelines) {
      list->SetPipelineState(pso);
      for (UINT i = 0; i < draws; ++i) {
        const UINT constants[2] = {cost, index * 31 + i};
        list->SetGraphicsRoot32BitConstants(0, 2, constants, 0);
        list->DrawInstanced(3 * triangles, 1 + (i & 1), 0, 0);
      }
    }
    if (!printed)
      std::printf("PASS12 %u %u %u %u %u %u %u\n", index, any.width, any.height, color != nullptr, depth != nullptr,
                  UINT(draws * pipelines.size()), UINT(pipelines.size()));
  }
  static D3D12_RESOURCE_BARRIER change(const Image &image, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {image.resource.Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
    return b;
  }
  // Two discards, one aliasing barrier, a clear and a full copy of a packed target.
  void hints(ID3D12GraphicsCommandList *list) {
    D3D12_RESOURCE_BARRIER alias{};
    alias.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
    alias.Aliasing.pResourceAfter = packed[0].resource.Get();
    list->ResourceBarrier(1, &alias);
    for (auto &x : packed) list->DiscardResource(x.resource.Get(), nullptr);
    const float grey[4] = {.5f, .5f, .5f, 1};
    list->ClearRenderTargetView(packed[0].view, grey, 0, nullptr);
    D3D12_RESOURCE_BARRIER b[2] = {change(packed[0], D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE),
                                   change(packed[1], D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_DEST)};
    list->ResourceBarrier(2, b);
    list->CopyResource(packed[1].resource.Get(), packed[0].resource.Get());
    for (auto &x : b) std::swap(x.Transition.StateBefore, x.Transition.StateAfter);
    list->ResourceBarrier(2, b);
  }
  void record(Slot &s, const Image &target) {
    UINT n = 0;
    for (UINT k = 0; k < Lists; ++k) {
      OK(s.alloc[k]->Reset());
      auto *list = s.list[k].Get();
      OK(list->Reset(s.alloc[k].Get(), nullptr));
      list->SetGraphicsRootSignature(root.Get());
      list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
      if (k == 0) for (UINT i = 0; i < 64; ++i, ++n)
        pass(list, n, nullptr, &shadows[i % 4], i < 4, 0, {shadow.Get()}, 14, 20);
      if (k == 1) for (UINT i = 0; i < 32; ++i, ++n)
        pass(list, n, &sprites[i % 4], nullptr, i < 4, 2, {sprite[i & 1][i % Shaders].Get(), sprite[i & 1][(i + 1) % Shaders].Get()}, 4, 10);
      if (k == 2) {
        list->SetComputeRootSignature(root.Get());
        list->SetPipelineState(compute.Get());
        list->SetComputeRootUnorderedAccessView(1, buffer->GetGPUVirtualAddress());
        list->Dispatch(1024, 1, 1);
        if (!printed) std::printf("DISPATCH12 %u\n", n);
        for (UINT i = 0; i < 16; ++i, ++n)
          pass(list, n, &lights[i % 2], &light_z[i % 2], i < 2, 4, {light[i % Shaders].Get(), light[(i + 1) % Shaders].Get()}, 2, 50);
      }
      if (k == 3) {
        for (UINT i = 0; i < 8; ++i, ++n)
          pass(list, n, &scenes[i % 2], &scene_z[i % 2], i < 2, rounds,
               {scene[0].Get(), scene[1].Get(), scene[2].Get(), scene[3].Get(), scene[4].Get(), scene[5].Get(), scene[6].Get(), scene[7].Get()}, 9, 40);
        hints(list);
        for (UINT i = 0; i < 4; ++i, ++n) pass(list, n, &posts[i % 2], nullptr, false, 8, {post.Get()}, 1, 1);
        D3D12_RESOURCE_BARRIER b{};
        b.Transition = {target.resource.Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET};
        list->ResourceBarrier(1, &b);
        pass(list, n++, &target, nullptr, false, 8, {last.Get()}, 1, 1);
        std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
        list->ResourceBarrier(1, &b);
      }
      OK(list->Close());
    }
    if (n != Passes) fail("pass count");
    printed = true;
  }
  void run(HWND window, UINT frames, UINT interval) {
    struct Stamp { double begin, ready, recorded, submitted, presented; };
    std::vector<Stamp> stamps(frames);
    for (UINT i = 0; i < frames; ++i) {
      MSG m;
      while (PeekMessageW(&m, window, 0, 0, PM_REMOVE)) DispatchMessageW(&m);
      Stamp &t = stamps[i];
      t.begin = now();
      const UINT image = swap->GetCurrentBackBufferIndex();
      Slot &s = slot[image];
      wait(s.last);
      t.ready = now();
      record(s, back[image]);
      t.recorded = now();
      // Every eighth frame waits for a value before any queue was told to signal it.
      const bool early = i % 8 == 7;
      if (!early) OK(side->Signal(cross.Get(), i + 1));
      OK(queue->Wait(cross.Get(), i + 1));
      if (early) OK(side->Signal(cross.Get(), i + 1));
      for (auto &list : s.list) {
        ID3D12CommandList *one = list.Get();
        queue->ExecuteCommandLists(1, &one);
      }
      t.submitted = now();
      OK(swap->Present(interval, interval ? 0 : DXGI_PRESENT_ALLOW_TEARING));
      t.presented = now();
      s.last = ++serial;
      OK(queue->Signal(fence.Get(), serial));
    }
    wait(serial);
    OK(device->GetDeviceRemovedReason());
    for (const auto &t : stamps)
      std::printf("FRAME12 %.1f %.1f %.1f %.1f %.1f\n", t.begin, t.ready - t.begin, t.recorded - t.ready, t.submitted - t.recorded, t.presented - t.submitted);
    std::printf("CAPTURE12 end %u\n", frames);
  }
};

int main(int argc, char **argv) {
  const bool corner = argc == 5 && !std::strcmp(argv[4], "corner"); // covers four pixels of the screen
  if (argc != 4 && !corner) fail("expected frames, rounds and a sync interval");
  const UINT frames = std::strtoul(argv[1], nullptr, 10), rounds = std::strtoul(argv[2], nullptr, 10), interval = std::strtoul(argv[3], nullptr, 10);
  if (!frames || frames > 20000 || rounds > 4096 || interval > 1) fail("arguments");
  static char output[1 << 16];
  std::setvbuf(stdout, output, _IOFBF, sizeof(output));
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = proc;
  wc.lpszClassName = L"DXMTCapture12";
  if (!RegisterClassW(&wc)) fail("class");
  // Takes neither focus nor input.
  HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST, wc.lpszClassName, L"Capture fixture",
                                WS_POPUP | WS_CLIPCHILDREN, corner ? GetSystemMetrics(SM_CXSCREEN) - 2 : 40,
                                corner ? GetSystemMetrics(SM_CYSCREEN) - 2 : 60, 480, 270, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window || !SetWindowPos(window, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER)) fail("window");
  {
    App app;
    app.rounds = rounds;
    app.init(window);
    app.run(window, frames, interval);
  }
  std::fflush(stdout);
  DestroyWindow(window);
  return 0;
}
