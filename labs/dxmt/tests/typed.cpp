// No presentation. All work, inputs, descriptor heaps and readbacks are local to this process.
#include <algorithm>
#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
// Set once on the main thread before any worker starts.
static unsigned workerCount = 1;
static unsigned clearViews = 0;
using U = uint32_t;
using Q = uint64_t;
constexpr U Pages = 16, Lanes = 4, Words = 1024, Bytes = Words * 4, Slots = 9, Dispatch = 32, Width = 64;
constexpr U Repeats = 32, Frames = 9, Guard = 0x4a7c1f3d, ClearU = 0x67abc123, ClearF = 0x3e800000;
constexpr U first(U page, U lane, U phase, U iteration) {
  return 16 + lane * 192 + (page % 4) * 8 + (phase ? iteration + phase : 0);
}
static_assert(first(Pages - 1, 3, 2, Repeats - 1) + Width <= Words);
constexpr U input(U page, U pos) {
  return 0x3f000000u | ((page * 0x10301u + pos * 0x4003u + 19) & 0x7fffffu);
}
static U expected(U page, U phase, U target, U word) {
  U last = phase ? Repeats - 1 : 0;
  if (!target) {
    if (word >= 4 * Dispatch)
      return Guard;
    return input(page, first(page, word % 4, phase, last) + word / 4);
  }
  for (U lane = 0; lane < Lanes; ++lane) {
    U j = word - first(page, lane, phase, last);
    if (j < Dispatch) {
      if (lane == 1)
        return 0x3f000000u + (j << 18); // 0.5 + j/64
      if (lane == 2)
        return 0x87654000u + j;
      return 0x12345670u + j;
    }
    if (clearViews && j < Width && lane < 2)
      return lane ? ClearF : ClearU;
  }
  return Guard;
}
static void require(bool ok, const char *label) {
  if (!ok) {
    std::fprintf(stderr, "FAIL typed %s\n", label);
    std::exit(1);
  }
}
struct Start {
  std::mutex m;
  std::condition_variable cv;
  U epoch = 0, pending = 0;
  void wait() {
    if (workerCount == 1)
      return;
    std::unique_lock<std::mutex> lock(m);
    U e = epoch;
    if (++pending == workerCount) {
      ++epoch;
      pending = 0;
      cv.notify_all();
      return;
    }
    require(cv.wait_for(lock, std::chrono::seconds(10), [&] { return epoch != e; }), "barrier");
  }
};
using Samples = std::array<std::array<Q, Pages * Lanes>, 3>;
template <class Issue, class Tick>
static void runBatch(U cohort, U phase, Issue issue, Tick tick, Samples &samples) {
  Start start;
  auto worker = [&](U thread) {
    for (U wave = 0; wave < Pages; ++wave)
      for (U kind = 0; kind < 3; ++kind) {
        start.wait();
        for (U lane = thread; lane < Lanes; lane += workerCount) {
          // Same set of (buffer,format) pairs. Distinct pages in each wave for control 0.
          U page = cohort ? wave : (wave + lane * (Pages / Lanes)) % Pages;
          auto t = tick();
          for (U j = 0; j < (phase ? Repeats : 1); ++j)
            issue(page, lane, kind, first(page, lane, phase, j));
          samples[kind][wave * Lanes + lane] = tick() - t;
        }
      }
  };
  if (workerCount == 1)
    worker(0);
  else {
    std::thread jobs[Lanes];
    for (U i = 0; i < Lanes; ++i)
      jobs[i] = std::thread(worker, i);
    for (auto &j : jobs)
      j.join();
  }
}
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
using Microsoft::WRL::ComPtr;
using Resource = ComPtr<ID3D12Resource>;
#define OK(call)                                                                                        \
  do {                                                                                                  \
    HRESULT h_ = (call);                                                                                \
    if (FAILED(h_)) {                                                                                   \
      std::fprintf(stderr, "FAIL typed line=%d hr=%08x\n", __LINE__, unsigned(h_));                     \
      std::exit(1);                                                                                     \
    }                                                                                                   \
  } while (0)
static Q tick() {
  LARGE_INTEGER t;
  require(QueryPerformanceCounter(&t), "qpc");
  return t.QuadPart;
}
static constexpr D3D12_DESCRIPTOR_HEAP_TYPE Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
#ifndef VIEW_DXIL
static const char *shaders[] = {
    R"HLSL(
Buffer<uint> au : register(t0);
Buffer<float> af : register(t1);
Buffer<int> ai : register(t2);
Buffer<uint4> aq : register(t3);
RWByteAddressBuffer result : register(u0);
[numthreads(32,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {
    uint i=tid.x;
    uint4 q=aq[i];
    uint packed=q.x|(q.y<<8)|(q.z<<16)|(q.w<<24);
    result.Store4(16*i, uint4(au[i],asuint(af[i]),asuint(ai[i]),packed));
}
)HLSL",
    R"HLSL(
RWBuffer<uint> result : register(u0);
[numthreads(32,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {result[tid.x]=0x12345670u+tid.x;}
)HLSL",
    R"HLSL(
RWBuffer<float> result : register(u0);
[numthreads(32,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {result[tid.x]=0.5f+tid.x*(1.0f/64.0f);}
)HLSL",
    R"HLSL(
RWBuffer<int> result : register(u0);
[numthreads(32,1,1)]
void main(uint3 tid : SV_DispatchThreadID) {result[tid.x]=asint(0x87654000u+tid.x);}
)HLSL"};
#else
#include "typed.dxil.h"
#endif
struct Device {
  ComPtr<ID3D12Device> d;
  ComPtr<ID3D12CommandQueue> q;
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> cmd;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12PipelineState> pso[4];
  HANDLE event = nullptr;
  Q seq = 0, freq = 0;
  Device() {
    LARGE_INTEGER f;
    require(QueryPerformanceFrequency(&f) && f.QuadPart > 0, "frequency");
    freq = f.QuadPart;
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0, &adapter));
    DXGI_ADAPTER_DESC1 info{};
    OK(adapter->GetDesc1(&info));
    require(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) &&
                !(info.VendorId == 0x1414 && info.DeviceId == 0x8c),
            "GPU adapter");
    OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
    D3D12_COMMAND_QUEUE_DESC queue{};
    OK(d->CreateCommandQueue(&queue, IID_PPV_ARGS(&q)));
    OK(d->CreateCommandAllocator(queue.Type, IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList(0, queue.Type, alloc.Get(), nullptr, IID_PPV_ARGS(&cmd)));
    OK(cmd->Close());
    OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    require(event != nullptr, "event");
    D3D12_DESCRIPTOR_RANGE ranges[2] = {{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 4, 0, 0, 0},
                                        {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 0}};
    D3D12_ROOT_PARAMETER params[2]{};
    for (U i = 0; i < 2; ++i) {
      params[i].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
      params[i].DescriptorTable = {1, ranges + i};
    }
    D3D12_ROOT_SIGNATURE_DESC desc{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> sig;
    OK(D3D12SerializeRootSignature(&desc, D3D_ROOT_SIGNATURE_VERSION_1, &sig, nullptr));
    OK(d->CreateRootSignature(0, sig->GetBufferPointer(), sig->GetBufferSize(), IID_PPV_ARGS(&root)));
    for (U i = 0; i < 4; ++i) {
      D3D12_COMPUTE_PIPELINE_STATE_DESC p{};
      p.pRootSignature = root.Get();
#ifndef VIEW_DXIL
      ComPtr<ID3DBlob> blob, errors;
      auto hr = D3DCompile(shaders[i], std::strlen(shaders[i]), nullptr, nullptr, nullptr, "main",
                           "cs_5_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &blob, &errors);
      if (FAILED(hr))
        std::fprintf(stderr, "FAIL typed shader=%u\n", i);
      OK(hr);
      p.CS = {blob->GetBufferPointer(), blob->GetBufferSize()};
#else
      p.CS = shaders[i];
#endif
      OK(d->CreateComputePipelineState(&p, IID_PPV_ARGS(&pso[i])));
    }
  }
  ~Device() { CloseHandle(event); }
  Resource buffer(D3D12_HEAP_TYPE heap, U bytes, bool uav = false) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = heap;
    h.CreationNodeMask = h.VisibleNodeMask = 1;
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = bytes;
    r.Height = r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    if (uav)
      r.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    auto state = heap == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ
                                                : D3D12_RESOURCE_STATE_COPY_DEST;
    Resource result;
    OK(d->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &r, state, nullptr, IID_PPV_ARGS(&result)));
    return result;
  }
  void submit() {
    OK(cmd->Close());
    ID3D12CommandList *lists[] = {cmd.Get()};
    q->ExecuteCommandLists(1, lists);
    OK(q->Signal(fence.Get(), ++seq));
    OK(fence->SetEventOnCompletion(seq, event));
    require(WaitForSingleObject(event, 15000) == WAIT_OBJECT_0, "timeout");
    OK(d->GetDeviceRemovedReason());
    require(fence->GetCompletedValue() == seq, "fence");
  }
};
struct Data {
  Resource src[Pages], dst[Pages], check[Pages], upload, readback;
  ComPtr<ID3D12DescriptorHeap> staging, visible;
  D3D12_CPU_DESCRIPTOR_HANDLE cpu[2]{};
  D3D12_GPU_DESCRIPTOR_HANDLE gpu{};
  U stride;
  Device &dev;
  explicit Data(Device &v) : dev(v) {
    stride = dev.d->GetDescriptorHandleIncrementSize(Type);
    require(stride, "stride");
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = Type;
    hd.NumDescriptors = Slots * Pages;
    OK(dev.d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&staging)));
    hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(dev.d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&visible)));
    staging->GetCPUDescriptorHandleForHeapStart(cpu);
    visible->GetCPUDescriptorHandleForHeapStart(cpu + 1);
    visible->GetGPUDescriptorHandleForHeapStart(&gpu);
    for (U i = 0; i < Pages; ++i) {
      src[i] = dev.buffer(D3D12_HEAP_TYPE_DEFAULT, Bytes);
      dst[i] = dev.buffer(D3D12_HEAP_TYPE_DEFAULT, Bytes, true);
      check[i] = dev.buffer(D3D12_HEAP_TYPE_DEFAULT, Bytes, true);
      D3D12_UNORDERED_ACCESS_VIEW_DESC raw{};
      raw.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
      raw.Format = DXGI_FORMAT_R32_TYPELESS;
      raw.Buffer.NumElements = Words;
      raw.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
      dev.d->CreateUnorderedAccessView(check[i].Get(), nullptr, &raw, at(false, i, 8));
    }
    upload = dev.buffer(D3D12_HEAP_TYPE_UPLOAD, (Pages + 1) * Bytes);
    readback = dev.buffer(D3D12_HEAP_TYPE_READBACK, 2 * Pages * Bytes);
    void *memory = nullptr;
    D3D12_RANGE none{};
    OK(upload->Map(0, &none, &memory));
    require(memory, "upload");
    auto *u = static_cast<U *>(memory);
    for (U i = 0; i <= Pages; ++i)
      for (U j = 0; j < Words; ++j)
        u[i * Words + j] = i == Pages ? Guard : input(i, j);
    upload->Unmap(0, nullptr);
  }
  D3D12_CPU_DESCRIPTOR_HANDLE at(bool live, U i, U n) const {
    return {cpu[live].ptr + stride * (i * Slots + n)};
  }
  D3D12_GPU_DESCRIPTOR_HANDLE handle(U i, U n) const { return {gpu.ptr + stride * (i * Slots + n)}; }
  void issue(bool live, U i, U lane, U kind, U lo) const {
    constexpr DXGI_FORMAT srv[] = {DXGI_FORMAT_R32_UINT, DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_R32_SINT,
                                   DXGI_FORMAT_R8G8B8A8_UINT};
    constexpr DXGI_FORMAT uav[] = {DXGI_FORMAT_R32_UINT, DXGI_FORMAT_R32_FLOAT, DXGI_FORMAT_R32_SINT,
                                   DXGI_FORMAT_R32_UINT};
    if (kind < 2) {
      D3D12_SHADER_RESOURCE_VIEW_DESC d{};
      d.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
      d.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
      d.Buffer.NumElements = Dispatch;
      if (kind == 0) {
        d.Format = DXGI_FORMAT_R32_TYPELESS;
        d.Buffer.FirstElement = lo & ~3u;
        d.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_RAW;
      } else {
        d.Format = srv[lane];
        d.Buffer.FirstElement = lo;
      }
      dev.d->CreateShaderResourceView(src[i].Get(), &d, at(live, i, lane));
    } else {
      D3D12_UNORDERED_ACCESS_VIEW_DESC d{};
      d.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
      d.Format = uav[lane];
      d.Buffer.FirstElement = lo;
      d.Buffer.NumElements = Width;
      dev.d->CreateUnorderedAccessView(dst[i].Get(), nullptr, &d, at(live, i, 4 + lane));
    }
  }
  void configure(U cohort, U phase) {
    if (cohort == 2 && !phase)
      for (U i = 0; i < Pages; ++i)
        for (U kind : {1u, 2u})
          issue(false, i, 0, kind, first(i, 0, 0, 0));
    Samples samples{};
    runBatch(
        cohort, phase, [&](U i, U lane, U kind, U lo) { issue(phase == 2, i, lane, kind, lo); }, tick,
        samples);
    if (phase != 2) {
      dev.d->CopyDescriptorsSimple(Slots * Pages, cpu[1], cpu[0], Type);
    } else if (clearViews) {
      // The mirror for ClearUAV must describe the same range as the freshly written GPU slot.
      for (U i = 0; i < Pages; ++i)
        for (U l = 0; l < 2; ++l)
          issue(false, i, l, 2, first(i, l, phase, Repeats - 1));
    }
    for (U k = 0; k < samples.size(); ++k) {
      auto &s = samples[k];
      std::sort(s.begin(), s.end());
      Q sum = 0;
      for (auto t : s)
        sum += t;
      std::printf("LABTYPED %u %u %u %u %u %u %llu %llu %llu %llu %llu\n", workerCount, cohort, phase, k,
                  U(s.size()), phase ? Repeats : 1, dev.freq, sum, (s[31] + s[32]) / 2, s[60], s.back());
    }
    require(!std::fflush(stdout), "flush");
  }
  void verify(U cohort, U phase) {
    auto *cmd = dev.cmd.Get();
    OK(dev.alloc->Reset());
    OK(cmd->Reset(dev.alloc.Get(), nullptr));
    auto trans = [&](ID3D12Resource *r, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
      D3D12_RESOURCE_BARRIER b{};
      b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
      b.Transition.pResource = r;
      b.Transition.StateBefore = before;
      b.Transition.StateAfter = after;
      b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
      cmd->ResourceBarrier(1, &b);
    };
    auto order = [&](ID3D12Resource *r) {
      D3D12_RESOURCE_BARRIER b{};
      b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
      b.UAV.pResource = r;
      cmd->ResourceBarrier(1, &b);
    };
    ID3D12DescriptorHeap *heaps[] = {visible.Get()};
    cmd->SetDescriptorHeaps(1, heaps);
    for (U i = 0; i < Pages; ++i) {
      if (!phase) {
        cmd->CopyBufferRegion(src[i].Get(), 0, upload.Get(), i * Bytes, Bytes);
        trans(src[i].Get(), D3D12_RESOURCE_STATE_COPY_DEST,
              D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
      }
      for (auto *out : {check[i].Get(), dst[i].Get()}) {
        if (phase)
          trans(out, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COPY_DEST);
        cmd->CopyBufferRegion(out, 0, upload.Get(), Pages * Bytes, Bytes);
        trans(out, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
      }
    }
    if (clearViews)
      for (U i = 0; i < Pages; ++i) {
        const UINT u[4] = {ClearU, ClearU, ClearU, ClearU};
        const float f[4] = {0.25f, 0.25f, 0.25f, 0.25f};
        cmd->ClearUnorderedAccessViewUint(handle(i, 4), at(false, i, 4), dst[i].Get(), u, 0, nullptr);
        order(dst[i].Get());
        cmd->ClearUnorderedAccessViewFloat(handle(i, 5), at(false, i, 5), dst[i].Get(), f, 0, nullptr);
        order(dst[i].Get());
      }
    cmd->SetComputeRootSignature(dev.root.Get());
    for (U i = 0; i < Pages; ++i) {
      cmd->SetComputeRootDescriptorTable(0, handle(i, 0));
      auto dispatch = [&](U pipeline, U slot) {
        cmd->SetPipelineState(dev.pso[pipeline].Get());
        cmd->SetComputeRootDescriptorTable(1, handle(i, slot));
        cmd->Dispatch(1, 1, 1);
      };
      dispatch(0, 8);
      for (U l = 0; l < Lanes; ++l) {
        if (l)
          order(dst[i].Get());
        dispatch(l == 3 ? 1 : l + 1, 4 + l);
      }
    }
    for (U i = 0; i < Pages; ++i)
      for (U t = 0; t < 2; ++t) {
        auto *out = t ? dst[i].Get() : check[i].Get();
        trans(out, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
        cmd->CopyBufferRegion(readback.Get(), (2 * i + t) * Bytes, out, 0, Bytes);
      }
    dev.submit();
    void *mapped = nullptr;
    D3D12_RANGE whole{0, Pages * 2 * Bytes}, none{};
    OK(readback->Map(0, &whole, &mapped));
    require(mapped, "readback");
    auto *u = static_cast<const U *>(mapped);
    U bad[2]{};
    for (U i = 0; i < Pages; ++i)
      for (U t = 0; t < 2; ++t)
        for (U j = 0; j < Words; ++j) {
          U got = u[(2 * i + t) * Words + j], want = expected(i, phase, t, j);
          if (got != want && bad[t]++ == 0)
            std::fprintf(stderr, "TYPEDDIFF %u %u %u %u %u %08x %08x\n", cohort, phase, t, i, j, want,
                         got);
        }
    readback->Unmap(0, &none);
    std::printf("LABTYPED check %u %u %u %u\n", cohort, phase, bad[0], bad[1]);
    require(!std::fflush(stdout), "flush");
    require(!(bad[0] | bad[1]), "readback difference");
  }
};
int main(int argc, char **argv) {
  require(argc == 3 && (!std::strcmp(argv[1], "1") || !std::strcmp(argv[1], "4")) &&
              (!std::strcmp(argv[2], "0") || !std::strcmp(argv[2], "1")),
          "typed [1|4 workers] [0|1 clears]");
  workerCount = unsigned(argv[1][0] - '0');
  clearViews = unsigned(argv[2][0] - '0');
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
  Device dev;
  for (U c = 0; c < 3; ++c) {
    Data data(dev);
    for (U phase = 0; phase < 3; ++phase) {
      data.configure(c, phase);
      data.verify(c, phase);
    }
  }
  require(dev.seq == Frames, "frame count");
  dev.q.Reset();
  std::printf("PASS typed threads=%u clear=%u frames=%u bytes=%u\n", workerCount, clearViews, Frames,
              Pages * 2 * Bytes * Frames);
  require(!std::fflush(stdout), "flush");
}
