// SPDX-License-Identifier: LGPL-2.1-or-later
// DX12 window that causes one known pause at a time, for the stall recorder.
// No files but one temporary, no assets, input or hooks. check61_wine.py runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr UINT Width = 1280, Height = 720, Slots = 3, Every = 36;
constexpr double Pause = 70; // milliseconds
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "STALL12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static const char source[] = R"HLSL(
RWByteAddressBuffer data : register(u0);
cbuffer Scene : register(b0) { uint rounds; };
#ifdef HEAVY
[numthreads(64, 1, 1)] void cs(uint i : SV_DispatchThreadID) {
  uint x = i + 1;
  for (uint k = 0; k < rounds; ++k) { x ^= x << 13; x ^= x >> 17; x ^= x << 5; }
  data.Store((i & 4095) * 4, x);
}
#else
[numthreads(8, 1, 1)] void cs(uint i : SV_DispatchThreadID) {
  float4 a = float4(i, SEED, i * 0.5, 1);
  for (uint k = 0; k < rounds; ++k) {
    a = sin(a * 1.25 + a.yzwx) + cos(a.wxyz * 0.75);
    if (a.x > SEED * 0.001) a += sqrt(abs(a.zwxy)); else a = a.wzyx * 1.5 - frac(a);
    [unroll] for (uint j = 0; j < 12; ++j) a = a * a.yxwz + exp2(-abs(a)) * (j + 1);
  }
  data.Store4((i & 1023) * 16, asuint(a));
}
#endif
)HLSL";

static double now() {
  static const double rate = [] { LARGE_INTEGER f; QueryPerformanceFrequency(&f); return 1e3 / double(f.QuadPart); }();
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
static ComPtr<ID3DBlob> compile(const D3D_SHADER_MACRO *macros) {
  ComPtr<ID3DBlob> code, error;
  const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "stall", macros, nullptr, "cs", "cs_5_0",
                                D3DCOMPILE_OPTIMIZATION_LEVEL1, 0, &code, &error);
  if (FAILED(hr)) {
    if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
    fail("shader", hr);
  }
  return code;
}

struct Record {
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> list;
  UINT64 last = 0;
};
struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<IDXGISwapChain3> swap;
  ComPtr<ID3D12DescriptorHeap> colors;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> heavy;
  ComPtr<ID3D12Resource> buffer, back[Slots];
  ComPtr<ID3D12Fence> fence;
  Record slot[Slots], extra[Slots], job;
  D3D12_CPU_DESCRIPTOR_HANDLE view[Slots]{};
  std::vector<ComPtr<ID3DBlob>> shaders;
  std::vector<ComPtr<ID3D12PipelineState>> made;
  std::vector<ComPtr<IUnknown>> kept;
  std::atomic<unsigned> next{0};
  HANDLE event = nullptr, go = nullptr, done = nullptr;
  std::string task;
  ID3D12PipelineState *fresh = nullptr; // this frame must use it
  UINT64 serial = 0;
  UINT rounds = 1000;

  Record make() {
    Record r;
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&r.alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, r.alloc.Get(), nullptr, IID_PPV_ARGS(&r.list)));
    OK(r.list->Close());
    return r;
  }
  ComPtr<ID3D12Resource> bytes(UINT64 size, D3D12_HEAP_TYPE type) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    D3D12_RESOURCE_DESC b{};
    b.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    b.Width = size; b.Height = b.DepthOrArraySize = b.MipLevels = 1; b.SampleDesc.Count = 1;
    b.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    if (type == D3D12_HEAP_TYPE_DEFAULT) b.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    ComPtr<ID3D12Resource> out;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &b, type == D3D12_HEAP_TYPE_DEFAULT ?
        D3D12_RESOURCE_STATE_UNORDERED_ACCESS : D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&out)));
    return out;
  }
  ComPtr<ID3D12PipelineState> pipeline(ID3DBlob *code) {
    D3D12_COMPUTE_PIPELINE_STATE_DESC c{};
    c.pRootSignature = root.Get();
    c.CS = {code->GetBufferPointer(), code->GetBufferSize()};
    ComPtr<ID3D12PipelineState> out;
    OK(device->CreateComputePipelineState(&c, IID_PPV_ARGS(&out)));
    return out;
  }
  // New shaders until the time is up. Returns the last pipeline.
  ID3D12PipelineState *pipelines(double milliseconds) {
    const double start = now();
    ID3D12PipelineState *last = nullptr;
    while (now() - start < milliseconds) {
      const unsigned i = next.fetch_add(1);
      if (i >= shaders.size()) fail("out of new shaders");
      made[i] = pipeline(shaders[i].Get());
      last = made[i].Get();
    }
    return last;
  }
  void dispatch(Record &r, ID3D12PipelineState *pso, UINT count, UINT groups) {
    OK(r.alloc->Reset());
    OK(r.list->Reset(r.alloc.Get(), pso));
    r.list->SetComputeRootSignature(root.Get());
    r.list->SetComputeRoot32BitConstant(0, count, 0);
    r.list->SetComputeRootUnorderedAccessView(1, buffer->GetGPUVirtualAddress());
    r.list->Dispatch(groups, 1, 1);
    OK(r.list->Close());
  }
  void submit(Record &r) {
    ID3D12CommandList *one = r.list.Get();
    queue->ExecuteCommandLists(1, &one);
    r.last = ++serial;
    OK(queue->Signal(fence.Get(), serial));
  }
  void wait(UINT64 value) {
    if (fence->GetCompletedValue() >= value) return;
    OK(fence->SetEventOnCompletion(value, event));
    if (WaitForSingleObject(event, 5000) != WAIT_OBJECT_0) fail("GPU wait");
  }
  static DWORD WINAPI worker(void *self) { static_cast<App *>(self)->work(); return 0; }
  void work() {
    unsigned n = 0;
    while (WaitForSingleObject(go, INFINITE) == WAIT_OBJECT_0) {
      if (task == "exit") return;
      if (task == "list") {
        Record &r = extra[n++ % Slots];
        dispatch(r, pipelines(Pause), 1, 1);
      } else if (task == "maker") {
        // Only creates. The frame thread records with the result.
        fresh = pipelines(Pause);
      } else if (task == "own") {
        // The frame thread waits for this with an event of its own and uses nothing of it.
        pipelines(Pause);
      } else if (task == "apart") {
        SetEvent(done);
        pipelines(Pause);
        continue;
      } else if (task == "queue") {
        // Fill the queue behind a long job while the frame thread submits.
        SetEvent(done);
        for (unsigned i = 0; i < 40; ++i) queue->ExecuteCommandLists(0, nullptr);
        continue;
      }
      SetEvent(done);
    }
  }
  void init(HWND window, unsigned count) {
    ComPtr<IDXGIFactory5> factory;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = Width; desc.Height = Height; desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    desc.BufferCount = Slots; desc.SampleDesc.Count = 1; desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD;
    desc.Scaling = DXGI_SCALING_STRETCH; desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
    ComPtr<IDXGISwapChain1> chain;
    OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &chain));
    OK(chain.As(&swap));
    D3D12_DESCRIPTOR_HEAP_DESC heap{};
    heap.NumDescriptors = Slots;
    heap.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    OK(device->CreateDescriptorHeap(&heap, IID_PPV_ARGS(&colors)));
    D3D12_ROOT_PARAMETER args[2]{};
    args[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    args[0].Constants = {0, 0, 1};
    args[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    D3D12_ROOT_SIGNATURE_DESC rs{};
    rs.NumParameters = 2; rs.pParameters = args;
    ComPtr<ID3DBlob> blob;
    OK(D3D12SerializeRootSignature(&rs, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    buffer = bytes(1 << 16, D3D12_HEAP_TYPE_DEFAULT);
    const D3D_SHADER_MACRO one[] = {{"HEAVY", "1"}, {nullptr, nullptr}};
    heavy = pipeline(compile(one).Get());
    // Different in every process, so no shader cache can know them.
    LARGE_INTEGER seed;
    QueryPerformanceCounter(&seed);
    for (unsigned i = 0; i < count; ++i) {
      const std::string text = std::to_string((seed.QuadPart / 1000 % 1000000) + i * 1000003ull) + ".0";
      const D3D_SHADER_MACRO macros[] = {{"SEED", text.c_str()}, {nullptr, nullptr}};
      shaders.push_back(compile(macros));
    }
    made.resize(count);
    for (UINT i = 0; i < Slots; ++i) {
      OK(swap->GetBuffer(i, IID_PPV_ARGS(&back[i])));
      view[i] = colors->GetCPUDescriptorHandleForHeapStart();
      view[i].ptr += i * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
      device->CreateRenderTargetView(back[i].Get(), nullptr, view[i]);
      slot[i] = make();
      extra[i] = make();
    }
    job = make();
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    go = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!event || !go || !done) fail("event");
    // Scale the long job to this GPU.
    for (int i = 0; i < 3; ++i) {
      dispatch(job, heavy.Get(), rounds, 4096);
      const double start = now();
      submit(job);
      wait(serial);
      const double t = now() - start;
      if (i < 2) rounds = UINT(std::min(4e6, rounds * std::min(50.0, 1.7 * Pause / t)));
    }
  }
  void hand(const char *name) { task = name; SetEvent(go); }
  void join() { if (WaitForSingleObject(done, 5000) != WAIT_OBJECT_0) fail("worker"); }

  // Everything here happens before this frame's own commands.
  void before(const std::string &name) {
    if (name == "pipeline") pipelines(Pause);
    else if (name == "maker") { hand("maker"); join(); }
    else if (name == "list") { hand("list"); join(); submit(extra[0]); }
    else if (name == "apart") { hand("apart"); join(); Sleep(DWORD(Pause)); }
    else if (name == "own") { hand("own"); join(); }
    else if (name == "ahead") { hand("apart"); join(); }
    else if (name == "sleep") Sleep(DWORD(Pause));
    else if (name == "spin") { for (const double start = now(); now() - start < Pause;) {} }
    else if (name == "two") { pipelines(Pause / 2); Sleep(DWORD(Pause / 2)); }
    else if (name == "heap") {
      for (const double start = now(); now() - start < Pause;) kept.push_back(bytes(64 << 20, D3D12_HEAP_TYPE_DEFAULT));
    } else if (name == "allocator") {
      for (const double start = now(); now() - start < Pause;) { Record r = make(); kept.push_back(r.alloc); }
    } else if (name == "upload") {
      auto b = bytes(512ull << 20, D3D12_HEAP_TYPE_UPLOAD);
      void *data = nullptr;
      OK(b->Map(0, nullptr, &data));
      std::memset(data, 1, 512ull << 20);
      kept.push_back(b);
    } else if (name == "file") {
      HANDLE f = CreateFileW(L"C:\\stall12.tmp", GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_FLAG_NO_BUFFERING, nullptr);
      if (f == INVALID_HANDLE_VALUE) fail("file");
      void *data = VirtualAlloc(nullptr, 1 << 20, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
      DWORD got = 1;
      for (const double start = now(); now() - start < Pause;) {
        if (!ReadFile(f, data, 1 << 20, &got, nullptr)) fail("read");
        if (!got) SetFilePointer(f, 0, nullptr, FILE_BEGIN);
      }
      VirtualFree(data, 0, MEM_RELEASE);
      CloseHandle(f);
    } else if (name == "fence" || name == "block" || name == "slots" || name == "queue" || name == "gpu") {
      wait(job.last);
      dispatch(job, heavy.Get(), rounds, 4096);
      submit(job);
      if (name == "fence") wait(job.last);
      if (name == "block") OK(fence->SetEventOnCompletion(job.last, nullptr));
      if (name == "slots") for (unsigned i = 0; i < 40; ++i) queue->ExecuteCommandLists(0, nullptr);
      if (name == "queue") { hand("queue"); join(); Sleep(5); }
    } else if (name != "none") fail(name.c_str());
  }
  void run(HWND window, const std::vector<std::string> &names) {
    CloseHandle(CreateThread(nullptr, 0, worker, this, 0, nullptr));
    const UINT frames = UINT(names.size() + 1) * Every;
    for (UINT i = 0; i < frames; ++i) {
      MSG m;
      while (PeekMessageW(&m, window, 0, 0, PM_REMOVE)) DispatchMessageW(&m);
      const UINT image = swap->GetCurrentBackBufferIndex();
      Record &s = slot[image];
      wait(s.last);
      if (i && i % Every == 0) {
        const std::string &name = names[i / Every - 1];
        const double start = now();
        before(name);
        std::printf("STALL12 %u %s %.1f\n", i + 1, name.c_str(), now() - start);
      }
      if (i % Every == Every / 2) kept.clear();
      OK(s.alloc->Reset());
      OK(s.list->Reset(s.alloc.Get(), nullptr));
      if (fresh) {
        s.list->SetComputeRootSignature(root.Get());
        s.list->SetPipelineState(fresh);
        s.list->SetComputeRoot32BitConstant(0, 1, 0);
        s.list->SetComputeRootUnorderedAccessView(1, buffer->GetGPUVirtualAddress());
        s.list->Dispatch(1, 1, 1);
        fresh = nullptr;
      }
      D3D12_RESOURCE_BARRIER b{};
      b.Transition = {back[image].Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET};
      s.list->ResourceBarrier(1, &b);
      const float color[4] = {float(i % 64) / 64, .2f, .3f, 1};
      s.list->ClearRenderTargetView(view[image], color, 0, nullptr);
      std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
      s.list->ResourceBarrier(1, &b);
      OK(s.list->Close());
      submit(s);
      OK(swap->Present(1, 0));
    }
    wait(serial);
    task = "exit";
    SetEvent(go);
    Sleep(200); // The last display times.
    OK(device->GetDeviceRemovedReason());
    std::printf("STALL12 end %u\n", frames);
  }
};

int main(int argc, char **argv) {
  std::vector<std::string> names;
  for (int i = 1; i < argc; ++i) names.push_back(argv[i]);
  if (names.empty() || names.size() > 64) fail("expected the pauses to cause");
  unsigned shaders = 0;
  for (const auto &n : names) {
    if (n == "pipeline" || n == "maker" || n == "list" || n == "apart" || n == "own" || n == "ahead" || n == "two") shaders += 40;
    if (n == "file") {
      HANDLE f = CreateFileW(L"C:\\stall12.tmp", GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_FLAG_NO_BUFFERING, nullptr);
      void *data = VirtualAlloc(nullptr, 1 << 20, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
      if (f == INVALID_HANDLE_VALUE || !data) fail("file");
      std::memset(data, 7, 1 << 20);
      DWORD put;
      for (unsigned i = 0; i < 128; ++i) if (!WriteFile(f, data, 1 << 20, &put, nullptr)) fail("write");
      CloseHandle(f);
    }
  }
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = proc;
  wc.lpszClassName = L"DXMTStall12";
  if (!RegisterClassW(&wc)) fail("class");
  // Takes neither focus nor input.
  HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST, wc.lpszClassName, L"Stall fixture",
                                WS_POPUP | WS_CLIPCHILDREN, 40, 60, 480, 270, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window || !SetWindowPos(window, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER)) fail("window");
  {
    App app;
    app.init(window, shaders);
    app.run(window, names);
  }
  std::fflush(stdout);
  DestroyWindow(window);
  DeleteFileW(L"C:\\stall12.tmp");
  return 0;
}
