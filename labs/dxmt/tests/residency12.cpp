// SPDX-License-Identifier: LGPL-2.1-or-later
// Offscreen DX12 load for patch 63. Some threads create, fill and release large
// buffers while one thread keeps submitting frames, as in a game that streams.
// Shaders reach every new buffer through its bare GPU address and no command names
// it. Metal would otherwise make it resident by itself. check63_wine.py runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr UINT Slots = 3, Points = 16, PerFrame = 6, Binds = 100;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "RESIDENCY12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static const char source[] = R"HLSL(
ByteAddressBuffer upload : register(t0);
RWByteAddressBuffer result : register(u0);
ByteAddressBuffer fresh : register(t1);
RWByteAddressBuffer target : register(u1); // the same buffer
cbuffer Where : register(b0) { uint stride; uint base; uint key; };
[numthreads(16, 1, 1)] void fill(uint i : SV_DispatchThreadID) { target.Store(i * stride, key + i * stride / 4); }
[numthreads(16, 1, 1)] void read(uint i : SV_DispatchThreadID) {
  result.Store2(base + i * 8, uint2(fresh.Load(i * stride), upload.Load(i * stride)));
}
)HLSL";

static double now() {
  static const double rate = [] { LARGE_INTEGER f; QueryPerformanceFrequency(&f); return 1e3 / double(f.QuadPart); }();
  LARGE_INTEGER t;
  QueryPerformanceCounter(&t);
  return double(t.QuadPart) * rate;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(60000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}

struct Times {
  std::vector<double> all;
  template <typename Call> double run(Call &&call) {
    const double start = now();
    call();
    all.push_back(now() - start);
    return all.back();
  }
  void print(const char *name) {
    if (all.empty()) return;
    std::sort(all.begin(), all.end());
    std::printf("RESIDENCY12 %s n=%zu p50=%.4f p99=%.4f max=%.4f\n", name, all.size(), all[all.size() / 2],
                all[size_t(double(all.size()) * .99)], all.back());
  }
};
struct Frame {
  double total = 0, create = 0, release = 0, record = 0, execute = 0, at = 0;
};
struct Item {
  ComPtr<ID3D12Heap> heap;
  ComPtr<ID3D12Resource> fresh, upload;
  UINT stride = 0, key = 0;
};
struct Slot {
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> list;
  ComPtr<ID3D12Resource> result, readback, small;
  const UINT *seen = nullptr;
  std::vector<std::unique_ptr<Item>> items;
  ComPtr<ID3D12Fence> fence; // one per slot, because frames of different queues can end in any order
  UINT64 last = 0;
};

static ComPtr<ID3D12Device> device;
static D3D12_RESOURCE_DESC shape(UINT64 size, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
  D3D12_RESOURCE_DESC b{};
  b.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  b.Width = size; b.Height = b.DepthOrArraySize = b.MipLevels = 1; b.SampleDesc.Count = 1;
  b.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  b.Flags = flags;
  return b;
}
static ComPtr<ID3D12Resource> bytes(UINT64 size, D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state,
                                    D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
  D3D12_HEAP_PROPERTIES heap{};
  heap.Type = type;
  const auto desc = shape(size, flags);
  ComPtr<ID3D12Resource> out;
  OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&out)));
  return out;
}

int main(int argc, char **argv) {
  if (argc != 3) fail("residency12 threads milliseconds");
  const unsigned threads = unsigned(std::atoi(argv[1]));
  const double length = std::atof(argv[2]);
  CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr);
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  const D3D12_COMMAND_QUEUE_DESC direct{};
  std::vector<ComPtr<ID3D12CommandQueue>> queues(1);
  OK(device->CreateCommandQueue(&direct, IID_PPV_ARGS(&queues[0])));

  D3D12_ROOT_PARAMETER p[5]{};
  p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
  p[1].ParameterType = p[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
  p[2].Descriptor.ShaderRegister = 1;
  p[3].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
  p[3].Constants.Num32BitValues = 3;
  p[4].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
  p[4].Descriptor.ShaderRegister = 1;
  const D3D12_ROOT_SIGNATURE_DESC rd{5, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT};
  ComPtr<ID3DBlob> blob, error, code;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
  ComPtr<ID3D12RootSignature> root;
  OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  ComPtr<ID3D12PipelineState> pipeline[2];
  for (int i = 0; i < 2; ++i) {
    const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "residency", nullptr, nullptr, i ? "read" : "fill", "cs_5_0", 0, 0, &code, &error);
    if (FAILED(hr)) {
      if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
      fail("shader", hr);
    }
    D3D12_COMPUTE_PIPELINE_STATE_DESC pd{};
    pd.pRootSignature = root.Get();
    pd.CS = {code->GetBufferPointer(), code->GetBufferSize()};
    OK(device->CreateComputePipelineState(&pd, IID_PPV_ARGS(&pipeline[i])));
  }

  constexpr UINT Row = Points * 8, Table = Row * PerFrame;
  Slot slot[Slots];
  for (auto &s : slot) {
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&s.fence)));
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&s.alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, s.alloc.Get(), nullptr, IID_PPV_ARGS(&s.list)));
    OK(s.list->Close());
    s.result = bytes(Table, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
    s.readback = bytes(Table, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    void *map = nullptr;
    OK(s.readback->Map(0, nullptr, &map));
    s.seen = static_cast<const UINT *>(map);
  }

  std::mutex lock;
  std::deque<std::unique_ptr<Item>> fresh, used;
  std::atomic<bool> go{false}, stop{false};
  std::atomic<UINT> key{1};
  std::atomic<UINT64> loaded{0};
  std::vector<std::thread> loaders;
  Times load[Slots * 8];
  if (threads > Slots * 8) fail("too many threads");
  for (unsigned t = 0; t < threads; ++t)
    loaders.emplace_back([&, t] {
      UINT random = 77 + t;
      while (!go) Sleep(1);
      while (!stop) {
        random = random * 1664525 + 1013904223;
        const UINT64 size = 4ull << (20 + (random >> 24) % 5); // 4 to 64 MiB
        auto item = std::make_unique<Item>();
        item->key = key.fetch_add(1) * 0x9e3779b9u;
        item->stride = UINT((size / 4 - 1) / (Points - 1)) * 4;
        load[t].run([&] { item->upload = bytes(size, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ); });
        void *map = nullptr;
        OK(item->upload->Map(0, nullptr, &map));
        for (UINT i = 0; i < size / 4; ++i) static_cast<UINT *>(map)[i] = item->key + i;
        item->upload->Unmap(0, nullptr);
        if ((random >> 20) & 1) {
          D3D12_HEAP_DESC h{};
          h.SizeInBytes = size;
          h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
          h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS;
          const auto desc = shape(size, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
          load[t].run([&] { OK(device->CreateHeap(&h, IID_PPV_ARGS(&item->heap))); });
          OK(device->CreatePlacedResource(item->heap.Get(), 0, &desc, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, nullptr,
                                                IID_PPV_ARGS(&item->fresh)));
        } else {
          load[t].run([&] { item->fresh = bytes(size, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS,
                                                 D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS); });
        }
        loaded += 2 * size;
        std::unique_ptr<Item> old;
        for (bool sent = false; !sent && !stop;) {
          {
            std::lock_guard<std::mutex> guard(lock);
            if (fresh.size() < 8) {
              fresh.push_back(std::move(item));
              sent = true;
            }
            if (!old && !used.empty()) {
              old = std::move(used.front());
              used.pop_front();
            }
          }
          old = nullptr; // released on a loading thread
          if (!sent) Sleep(1);
        }
      }
    });

  SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
  Times bind, create, release, record, execute, frame;
  std::vector<Frame> frames;
  UINT64 serial = 0;
  unsigned checked = 0, wrong = 0;
  const auto finish = [&](Slot &s) {
    if (s.fence->GetCompletedValue() < s.last) OK(s.fence->SetEventOnCompletion(s.last, nullptr));
    for (size_t i = 0; i < s.items.size(); ++i)
      for (UINT k = 0; k < Points; ++k, ++checked) {
        const UINT want = s.items[i]->key + k * s.items[i]->stride / 4, *got = s.seen + i * Row / 4 + k * 2;
        if (got[0] != want || got[1] != want) ++wrong;
      }
  };
  // The first GPU work of a process and the first call of everything are slow once. Get them over with first.
  constexpr UINT Quiet = 60;
  double begin = now();
  for (double next = begin; !go || now() - begin < length; next += 4) {
    Slot &s = slot[++serial % Slots];
    if (serial == Quiet) {
      for (auto *times : {&bind, &create, &release, &record, &execute, &frame}) times->all.clear();
      frames.clear();
      go = true;
      begin = now();
    }
    finish(s);
    // Queues that appear during a load also need every resident resource.
    if (serial % 100 == 0 && queues.size() < 4) {
      queues.emplace_back();
      OK(device->CreateCommandQueue(&direct, IID_PPV_ARGS(&queues.back())));
    }
    Frame f;
    f.at = now();
    // Release some large ones here and leave the rest to the loading threads.
    if (!s.items.empty() && serial % 4 == 0) {
      f.release += release.run([&] { s.items.pop_back(); });
    }
    {
      std::lock_guard<std::mutex> guard(lock);
      for (auto &item : s.items) used.push_back(std::move(item));
      s.items.clear();
      while (!fresh.empty() && s.items.size() < PerFrame) {
        s.items.push_back(std::move(fresh.front()));
        fresh.pop_front();
      }
    }
    if (s.small) f.release += release.run([&] { s.small = nullptr; });
    f.create = create.run([&] { s.small = bytes(65536, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ); });
    const double recording = now();
    OK(s.alloc->Reset());
    OK(s.list->Reset(s.alloc.Get(), nullptr));
    s.list->SetComputeRootSignature(root.Get());
    for (auto &step : pipeline) {
      s.list->SetPipelineState(step.Get());
      for (size_t i = 0; i < s.items.size(); ++i) {
        auto &item = *s.items[i];
        const UINT where[3] = {item.stride, UINT(i) * Row, item.key};
        s.list->SetComputeRootShaderResourceView(0, item.upload->GetGPUVirtualAddress());
        s.list->SetComputeRootUnorderedAccessView(1, s.result->GetGPUVirtualAddress());
        s.list->SetComputeRootUnorderedAccessView(2, item.fresh->GetGPUVirtualAddress());
        s.list->SetComputeRoot32BitConstants(3, 3, where, 0);
        s.list->SetComputeRootShaderResourceView(4, item.fresh->GetGPUVirtualAddress());
        s.list->Dispatch(1, 1, 1);
      }
      D3D12_RESOURCE_BARRIER all{};
      all.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
      s.list->ResourceBarrier(1, &all);
    }
    for (UINT i = 0; i < Binds; ++i) {
      const D3D12_INDEX_BUFFER_VIEW view{s.small->GetGPUVirtualAddress() + i * 64, 64, DXGI_FORMAT_R16_UINT};
      bind.run([&] { s.list->IASetIndexBuffer(&view); });
    }
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {s.result.Get(), 0, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE};
    s.list->ResourceBarrier(1, &b);
    s.list->CopyResource(s.readback.Get(), s.result.Get());
    std::swap(b.Transition.StateBefore, b.Transition.StateAfter);
    s.list->ResourceBarrier(1, &b);
    OK(s.list->Close());
    record.all.push_back(f.record = now() - recording);
    auto *queue = queues[serial / 25 % queues.size()].Get();
    ID3D12CommandList *lists[] = {s.list.Get()};
    f.execute = execute.run([&] { queue->ExecuteCommandLists(1, lists); });
    s.last = serial;
    OK(queue->Signal(s.fence.Get(), serial));
    frame.all.push_back(f.total = now() - f.at);
    frames.push_back(f);
    while (now() < next + 4 && next + 4 - now() < 5) Sleep(1);
    next = std::max(next, now() - 4);
  }
  const double seconds = (now() - begin) / 1000;
  stop = true;
  for (auto &t : loaders) t.join();
  for (UINT i = 1; i <= Slots; ++i) finish(slot[(serial + i) % Slots]);
  bind.print("bind");
  create.print("create");
  release.print("release");
  record.print("record");
  execute.print("execute");
  frame.print("frame");
  for (unsigned t = 1; t < threads; ++t) load[0].all.insert(load[0].all.end(), load[t].all.begin(), load[t].all.end());
  load[0].print("load");
  std::sort(frames.begin(), frames.end(), [](const Frame &a, const Frame &b) { return a.total > b.total; });
  for (size_t i = 0; i < 3 && i < frames.size(); ++i) {
    const auto &f = frames[i];
    std::printf("RESIDENCY12 slow frame=%.2f create=%.2f release=%.2f record=%.2f execute=%.2f at=%.1f thread=%lu\n", f.total,
                f.create, f.release, f.record, f.execute, f.at, (unsigned long)GetCurrentThreadId());
  }
  std::printf("RESIDENCY12 end checked=%u wrong=%u queues=%zu loaded=%.1f\n", checked, wrong, queues.size(),
              double(loaded) / seconds / 1073741824);
  if (device->GetDeviceRemovedReason() != S_OK) fail("device removed");
  return wrong != 0;
}
