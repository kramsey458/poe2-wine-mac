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
static double Pause = 70; // milliseconds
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

constexpr UINT Warm = 2000, Functions = 60000, FunctionSize = 512;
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
  ComPtr<ID3D12Fence> fence, late;
  Record slot[Slots], extra[Slots], job;
  D3D12_CPU_DESCRIPTOR_HANDLE view[Slots]{};
  std::vector<ComPtr<ID3DBlob>> shaders;
  std::vector<ComPtr<ID3D12PipelineState>> made;
  std::vector<ComPtr<IUnknown>> kept;
  std::atomic<unsigned> next{0};
  HANDLE event = nullptr, go = nullptr, done = nullptr;
  std::string task;
  std::atomic<ID3D12PipelineState *> fresh{nullptr}; // the next frame must use it
  UINT64 serial = 0, promised = 0;
  double base = 0; // the game's own work in every frame
  // For the owners of patch 65: memory nobody used, file pages nobody read, code nobody ran.
  const volatile char *pages = nullptr;
  UINT64 page = 0, page_count = 0;
  unsigned char *code = nullptr;
  std::atomic<UINT> function{Warm};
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
  static void fresh_memory(double milliseconds) {
    const SIZE_T size = 4ull << 30;
    char *data = static_cast<char *>(VirtualAlloc(nullptr, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    if (!data) fail("memory");
    const double start = now();
    for (SIZE_T i = 0; i < size && now() - start < milliseconds; i += 1 << 20) std::memset(data + i, 1, 1 << 20);
    VirtualFree(data, 0, MEM_RELEASE);
  }
  // A scattered order, so that reading ahead helps little. No page twice in one process.
  void file_pages(double milliseconds) {
    if (!pages) fail("C:\\stall12.map is missing");
    for (const double start = now(); now() - start < milliseconds; ++page) {
      if (page >= page_count) fail("out of unread pages");
      (void)pages[(page * 7919 % page_count) << 14];
    }
  }
  static UINT call(const unsigned char *f) { return reinterpret_cast<UINT (*)()>(reinterpret_cast<ULONG_PTR>(f))(); }
  void new_code(double milliseconds) {
    for (const double start = now(); now() - start < milliseconds;) {
      const UINT i = function.fetch_add(1);
      if (i >= Functions) fail("out of new code");
      call(code + size_t(i) * FunctionSize);
    }
  }
  void old_code(double milliseconds) {
    for (const double start = now(); now() - start < milliseconds;)
      for (UINT i = 0; i < Warm; ++i) call(code + size_t(i) * FunctionSize);
  }
  void make_code() {
    code = static_cast<unsigned char *>(VirtualAlloc(nullptr, size_t(Functions) * FunctionSize, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE));
    if (!code) fail("code");
    for (UINT f = 0; f < Functions; ++f) {
      unsigned char *p = code + size_t(f) * FunctionSize, *end = p + FunctionSize - 12;
      for (UINT k = f * 2654435761u; p < end; k = (k ^ k >> 7) * 1103515245u + 12345u) {
        *p++ = 0x05; std::memcpy(p, &k, 4); p += 4; // add eax, k
        *p++ = 0x35; std::memcpy(p, &k, 4); p += 4; // xor eax, k
      }
      *p = 0xc3;
    }
    for (int i = 0; i < 3; ++i) for (UINT f = 0; f < Warm; ++f) call(code + size_t(f) * FunctionSize);
  }
  void map_file() {
    HANDLE f = CreateFileW(L"C:\\stall12.map", GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    LARGE_INTEGER size{};
    if (f == INVALID_HANDLE_VALUE || !GetFileSizeEx(f, &size)) fail("C:\\stall12.map is missing");
    HANDLE m = CreateFileMappingW(f, nullptr, PAGE_READONLY, 0, 0, nullptr);
    pages = m ? static_cast<const volatile char *>(MapViewOfFile(m, FILE_MAP_READ, 0, 0, 0)) : nullptr;
    if (!pages) fail("mapping");
    page_count = UINT64(size.QuadPart) >> 14;
    if (page_count % 7919 == 0) fail("mapping size");
  }
  static void spin(double milliseconds) { for (const double start = now(); now() - start < milliseconds;) {} }
  Record &reset(Record &r) {
    OK(r.alloc->Reset());
    OK(r.list->Reset(r.alloc.Get(), nullptr));
    return r;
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
      } else if (task == "helper") {
        for (const double start = now(); now() - start < Pause;) kept.push_back(bytes(64 << 20, D3D12_HEAP_TYPE_DEFAULT));
      } else if (task == "short") {
        // The same with calls that are too short for a note each.
        for (const double start = now(); now() - start < Pause;)
          for (int i = 0; i < 100; ++i) device->CreateRenderTargetView(back[0].Get(), nullptr, view[0]);
      } else if (task == "code") {
        // The frame needs this list, but the time went to the game's own code.
        Record &r = reset(extra[0]);
        spin(Pause);
        OK(r.list->Close());
      } else if (task == "tiny") {
        Record &r = reset(extra[0]);
        for (const double start = now(); now() - start < Pause;) { r.list->ResourceBarrier(0, nullptr); spin(.04); }
        OK(r.list->Close());
      } else if (task == "early") {
        // Compiled in the background. The frame uses it, but it was ready long before.
        SetEvent(done);
        fresh = pipelines(Pause * .6);
        continue;
      } else if (task == "late" || task == "signal") {
        // A fence that waits for this thread while the GPU has nothing to do.
        const UINT64 value = promised;
        SetEvent(done);
        pipelines(Pause);
        OK(task == "late" ? queue->Signal(late.Get(), value) : late->Signal(value));
        continue;
      } else if (task == "touch") {
        SetEvent(done);
        void *data = VirtualAlloc(nullptr, 512u << 20, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (!data) fail("memory");
        std::memset(data, 1, 512u << 20);
        VirtualFree(data, 0, MEM_RELEASE);
        continue;
      } else if (task == "filler") {
        fresh_memory(Pause);
      } else if (task == "loader") {
        file_pages(Pause);
      } else if (task == "coder") {
        new_code(Pause);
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
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&late)));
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
    else if (name == "spin") spin(Pause);
    else if (name == "helper" || name == "short") { hand(name.c_str()); join(); }
    else if (name == "code" || name == "tiny") { hand(name.c_str()); join(); submit(extra[0]); }
    else if (name == "early") { hand("early"); join(); Sleep(DWORD(Pause * 1.2)); if (!fresh) fail("early"); }
    else if (name == "touch") { hand("touch"); join(); spin(Pause); }
    else if (name == "late" || name == "signal") {
      ++promised;
      hand(name.c_str());
      join();
      OK(late->SetEventOnCompletion(promised, event));
      if (WaitForSingleObject(event, 5000) != WAIT_OBJECT_0) fail("late fence");
    } else if (name == "crowd") {
      // Short-lived threads that call DXMT once each, more than the recorder has room for.
      for (int k = 0; k < 10; ++k) {
        HANDLE all[60];
        for (auto &h : all)
          h = CreateThread(nullptr, 0, [](void *p) -> DWORD { static_cast<App *>(p)->fence->GetCompletedValue(); return 0; }, this, 0, nullptr);
        if (WaitForMultipleObjects(60, all, TRUE, 10000) == WAIT_TIMEOUT) fail("crowd");
        for (auto &h : all) CloseHandle(h);
      }
    } else if (name == "new") {
      HANDLE h = CreateThread(nullptr, 0, [](void *p) -> DWORD {
        App &a = *static_cast<App *>(p);
        a.dispatch(a.extra[1], a.pipelines(Pause), 1, 1);
        return 0;
      }, this, 0, nullptr);
      if (WaitForSingleObject(h, 10000) != WAIT_OBJECT_0) fail("new thread");
      CloseHandle(h);
      submit(extra[1]);
    }
    else if (name == "fresh") fresh_memory(Pause);
    else if (name == "mapped") file_pages(Pause);
    else if (name == "newcode") new_code(Pause);
    else if (name == "oldcode") old_code(Pause);
    else if (name == "filler" || name == "loader" || name == "coder") { hand(name.c_str()); join(); }
    else if (name == "mixed") { fresh_memory(Pause / 2); file_pages(Pause / 2); }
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
    } else if (name == "fence" || name == "tail" || name == "block" || name == "slots" || name == "queue" || name == "gpu" || name == "more") {
      wait(job.last);
      dispatch(job, heavy.Get(), name == "more" ? UINT(rounds * .22) : rounds, 4096);
      submit(job);
      if (name == "fence" || name == "tail") wait(job.last);
      if (name == "tail") spin(6); // The game goes on for a while before it calls DXMT again.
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
      spin(base);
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
      if (ID3D12PipelineState *pso = fresh.exchange(nullptr)) {
        s.list->SetComputeRootSignature(root.Get());
        s.list->SetPipelineState(pso);
        s.list->SetComputeRoot32BitConstant(0, 1, 0);
        s.list->SetComputeRootUnorderedAccessView(1, buffer->GetGPUVirtualAddress());
        s.list->Dispatch(1, 1, 1);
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
  double base = 0;
  int x = 40, y = 60;
  for (int i = 1; i < argc; ++i) {
    if (!std::strncmp(argv[i], "base=", 5)) base = std::atof(argv[i] + 5);
    else if (!std::strncmp(argv[i], "pause=", 6)) Pause = std::atof(argv[i] + 6);
    else if (!std::strcmp(argv[i], "corner")) { // Covers four pixels of the screen, and still has display times.
      x = GetSystemMetrics(SM_CXSCREEN) - 2;
      y = GetSystemMetrics(SM_CYSCREEN) - 2;
    }
    else names.push_back(argv[i]);
  }
  if (names.empty() || names.size() > 64) fail("expected the pauses to cause");
  unsigned shaders = 0;
  bool code = false, map = false;
  for (const auto &n : names) {
    for (const char *one : {"pipeline", "maker", "list", "apart", "own", "ahead", "two", "early", "late", "signal", "new"}) if (n == one) shaders += 40;
    code |= n == "newcode" || n == "oldcode" || n == "coder";
    map |= n == "mapped" || n == "loader" || n == "mixed";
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
                                WS_POPUP | WS_CLIPCHILDREN, x, y, 480, 270, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window || !SetWindowPos(window, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER)) fail("window");
  {
    App app;
    app.base = base;
    if (code) app.make_code();
    if (map) app.map_file();
    app.init(window, shaders);
    app.run(window, names);
  }
  std::fflush(stdout);
  DestroyWindow(window);
  DeleteFileW(L"C:\\stall12.tmp");
  return 0;
}
