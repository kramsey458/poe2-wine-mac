// SPDX-License-Identifier: LGPL-2.1-or-later
// Two DX12 cases for patch 63 that residency12.cpp leaves out. Offscreen. check63_release.py runs it.
//
// burst  One thread created everything, so with the option all of it is in one residency set.
//        Then several threads release it at once, as at a change of map, while one thread goes on
//        drawing with small buffers of its own. Prints the longest call of the thread that draws.
// views  Loading threads create textures, placed textures, buffers, descriptor heaps and indirect
//        arguments at the same time. A shader reaches them only through a table, by ExecuteIndirect,
//        on another queue than the one that filled them, and also on queues made during the load.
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
#include <cstring>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "RELEASE12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)
static double now() {
  static const double rate = [] { LARGE_INTEGER f; QueryPerformanceFrequency(&f); return 1e3 / double(f.QuadPart); }();
  LARGE_INTEGER t;
  QueryPerformanceCounter(&t);
  return double(t.QuadPart) * rate;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(80000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}

static ComPtr<ID3D12Device> device;
static D3D12_RESOURCE_DESC bufferShape(UINT64 size, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
  D3D12_RESOURCE_DESC b{};
  b.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  b.Width = size; b.Height = b.DepthOrArraySize = b.MipLevels = 1; b.SampleDesc.Count = 1;
  b.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  b.Flags = flags;
  return b;
}
static D3D12_RESOURCE_DESC textureShape(UINT side) {
  D3D12_RESOURCE_DESC t{};
  t.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
  t.Width = t.Height = side; t.DepthOrArraySize = t.MipLevels = 1; t.SampleDesc.Count = 1;
  t.Format = DXGI_FORMAT_R32_UINT;
  return t;
}
static ComPtr<ID3D12Resource> committed(const D3D12_RESOURCE_DESC &desc, D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state) {
  D3D12_HEAP_PROPERTIES heap{};
  heap.Type = type;
  ComPtr<ID3D12Resource> out;
  OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&out)));
  return out;
}
static ComPtr<ID3D12Resource> upload(UINT64 size) { return committed(bufferShape(size), D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ); }
template <typename T> static T *map(ID3D12Resource *r) {
  void *p = nullptr;
  OK(r->Map(0, nullptr, &p));
  return static_cast<T *>(p);
}

struct List {
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> list;
  ComPtr<ID3D12Fence> fence;
  UINT64 value = 0;
  List() {
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&list)));
    OK(list->Close());
  }
  ID3D12GraphicsCommandList *open() {
    wait();
    OK(alloc->Reset());
    OK(list->Reset(alloc.Get(), nullptr));
    return list.Get();
  }
  void run(ID3D12CommandQueue *queue) {
    OK(list->Close());
    ID3D12CommandList *lists[] = {list.Get()};
    queue->ExecuteCommandLists(1, lists);
    OK(queue->Signal(fence.Get(), ++value));
  }
  void wait() {
    if (fence->GetCompletedValue() < value) OK(fence->SetEventOnCompletion(value, nullptr));
  }
};
static ComPtr<ID3D12CommandQueue> newQueue() {
  const D3D12_COMMAND_QUEUE_DESC direct{};
  ComPtr<ID3D12CommandQueue> q;
  OK(device->CreateCommandQueue(&direct, IID_PPV_ARGS(&q)));
  return q;
}

static int burst(unsigned threads, unsigned count, unsigned rounds, bool share, unsigned mib, bool loaded) {
  auto queue = newQueue();
  List frame;
  auto target = committed(bufferShape(65536), D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COPY_DEST);
  std::vector<double> worst, lengths;
  unsigned over[3] = {};
  for (unsigned round = 0; round <= rounds; ++round) {
    // Three small textures for each buffer, all from this thread or all from one that loads. The buffers were written, so freeing them costs something.
    std::vector<ComPtr<ID3D12Resource>> all(count);
    const auto make = [&](unsigned i) {
      if (i % 4) {
        all[i] = committed(textureShape(128), D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COPY_DEST);
      } else {
        const UINT64 size = UINT64(mib) << 20;
        all[i] = upload(size);
        auto *p = map<volatile UINT>(all[i].Get());
        for (UINT64 at = 0; at < size / 4; at += 1024) p[at] = i;
      }
    };
    const auto makeAll = [&] { for (unsigned i = 0; i < count; ++i) make(i); };
    if (loaded) std::thread(makeAll).join();
    else makeAll();
    std::atomic<unsigned> next{0}, gone{0};
    std::atomic<bool> go{false};
    std::vector<std::thread> loaders;
    for (unsigned t = 0; t < threads; ++t)
      loaders.emplace_back([&] {
        while (!go) YieldProcessor();
        for (unsigned i; (i = next++) < count;) all[i] = nullptr;
        ++gone;
      });
    auto small = upload(65536);
    struct { double ms = 0; const char *what = ""; } longest;
    unsigned calls = 0, slow[3] = {};
    const auto timed = [&](const char *what, auto &&call) {
      const double start = now();
      call();
      const double ms = now() - start;
      ++calls;
      if (ms > longest.ms) longest = {ms, what};
      slow[0] += ms > 1, slow[1] += ms > 4, slow[2] += ms > 8;
    };
    Sleep(20);
    const double start = now();
    go = true;
    double end = start;
    while (gone < threads) {
      timed("release", [&] { small = nullptr; });
      timed("create", [&] { small = upload(65536); });
      // With "share" the thread that draws also releases a few of the old resources itself.
      if (share)
        for (unsigned k = 0, i; k < 4 && (i = next++) < count; ++k) timed("release old", [&] { all[i] = nullptr; });
      auto *list = frame.open();
      list->CopyBufferRegion(target.Get(), 0, small.Get(), 0, 65536);
      timed("submit", [&] { frame.run(queue.Get()); });
      frame.wait();
      end = now();
    }
    for (auto &t : loaders) t.join();
    if (!round) continue; // the first one also pays for everything that happens once
    std::printf("RELEASE12 burst round=%u length=%.2f longest=%.3f in %s calls=%u over1=%u over4=%u over8=%u\n", round, end - start, longest.ms,
                longest.what, calls, slow[0], slow[1], slow[2]);
    worst.push_back(longest.ms);
    lengths.push_back(end - start);
    for (int k = 0; k < 3; ++k) over[k] += slow[k];
  }
  std::sort(worst.begin(), worst.end());
  std::sort(lengths.begin(), lengths.end());
  std::printf("RELEASE12 end burst rounds=%zu length_p50=%.2f longest_p50=%.3f longest_max=%.3f over1=%u over4=%u over8=%u\n", worst.size(),
              lengths[lengths.size() / 2], worst[worst.size() / 2], worst.back(), over[0], over[1], over[2]);
  return 0;
}

static const char source[] = R"HLSL(
Texture2D<uint> own : register(t0);
Texture2D<uint> placed : register(t1);
ByteAddressBuffer bytes : register(t2);
RWByteAddressBuffer result : register(u0);
cbuffer Where : register(b0) { uint base; };
[numthreads(16, 1, 1)] void main(uint i : SV_DispatchThreadID) {
  const uint2 at = uint2(i * 37 % 256, i * 17);
  result.Store3(base + i * 12, uint3(own.Load(int3(at, 0)), placed.Load(int3(at, 0)), bytes.Load(i * 4096)));
}
)HLSL";

static int views(unsigned threads, unsigned count) {
  constexpr UINT Side = 256, Pitch = Side * 4, Bytes = 1 << 20, Each = 16 * 12;
  struct Item {
    ComPtr<ID3D12Heap> heap;
    ComPtr<ID3D12Resource> own, placed, bytes, fill, arguments;
    ComPtr<ID3D12DescriptorHeap> table;
    UINT key = 0;
  };
  D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 3, 0, 0, 0};
  D3D12_ROOT_PARAMETER p[3]{};
  p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
  p[0].DescriptorTable = {1, &range};
  p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
  p[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
  p[2].Constants.Num32BitValues = 1;
  const D3D12_ROOT_SIGNATURE_DESC rd{3, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
  ComPtr<ID3DBlob> blob, error, code;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
  ComPtr<ID3D12RootSignature> root;
  OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  if (const HRESULT hr = D3DCompile(source, sizeof(source) - 1, "views", nullptr, nullptr, "main", "cs_5_0", 0, 0, &code, &error); FAILED(hr)) {
    if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr);
    fail("shader", hr);
  }
  D3D12_COMPUTE_PIPELINE_STATE_DESC pd{};
  pd.pRootSignature = root.Get();
  pd.CS = {code->GetBufferPointer(), code->GetBufferSize()};
  ComPtr<ID3D12PipelineState> pipeline;
  OK(device->CreateComputePipelineState(&pd, IID_PPV_ARGS(&pipeline)));
  D3D12_INDIRECT_ARGUMENT_DESC argument{};
  argument.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH;
  const D3D12_COMMAND_SIGNATURE_DESC sd{sizeof(D3D12_DISPATCH_ARGUMENTS), 1, &argument, 0};
  ComPtr<ID3D12CommandSignature> signature;
  OK(device->CreateCommandSignature(&sd, nullptr, IID_PPV_ARGS(&signature)));

  const auto shape = textureShape(Side);
  std::mutex lock;
  std::deque<std::unique_ptr<Item>> ready;
  std::vector<std::unique_ptr<Item>> used;
  std::atomic<unsigned> next{0};
  std::vector<std::thread> loaders;
  for (unsigned t = 0; t < threads; ++t)
    loaders.emplace_back([&] {
      for (unsigned i; (i = next++) < count;) {
        auto item = std::make_unique<Item>();
        item->key = (i + 1) * 0x9e3779b9u;
        // Keeps this thread in Metal for a while, so that the others need other sets.
        auto bulk = upload(16 << 20);
        item->own = committed(shape, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COPY_DEST);
        D3D12_HEAP_DESC h{};
        h.SizeInBytes = 4 << 20;
        h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
        h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES;
        OK(device->CreateHeap(&h, IID_PPV_ARGS(&item->heap)));
        OK(device->CreatePlacedResource(item->heap.Get(), 1 << 20, &shape, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&item->placed)));
        item->fill = upload(2 * Pitch * Side);
        auto *f = map<UINT>(item->fill.Get());
        for (UINT k = 0; k < 2 * Side * Side; ++k) f[k] = item->key + k;
        item->bytes = upload(Bytes);
        auto *b = map<UINT>(item->bytes.Get());
        for (UINT k = 0; k < Bytes / 4; ++k) b[k] = item->key ^ k;
        item->arguments = upload(65536);
        *map<D3D12_DISPATCH_ARGUMENTS>(item->arguments.Get()) = {1, 1, 1};
        const D3D12_DESCRIPTOR_HEAP_DESC td{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 3, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
        OK(device->CreateDescriptorHeap(&td, IID_PPV_ARGS(&item->table)));
        auto at = item->table->GetCPUDescriptorHandleForHeapStart();
        const UINT step = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        for (auto *texture : {item->own.Get(), item->placed.Get()}) {
          device->CreateShaderResourceView(texture, nullptr, at);
          at.ptr += step;
        }
        D3D12_SHADER_RESOURCE_VIEW_DESC v{};
        v.Format = DXGI_FORMAT_R32_TYPELESS;
        v.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
        v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        v.Buffer.NumElements = Bytes / 4;
        v.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_RAW;
        device->CreateShaderResourceView(item->bytes.Get(), &v, at);
        bulk = nullptr;
        std::lock_guard<std::mutex> guard(lock);
        ready.push_back(std::move(item));
      }
    });

  auto filler = newQueue();
  std::vector<ComPtr<ID3D12CommandQueue>> readers{newQueue()};
  List fill, read;
  auto result = committed(bufferShape(Each, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS), D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
  auto readback = committed(bufferShape(Each), D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
  const auto *seen = map<const UINT>(readback.Get());
  unsigned checked = 0, wrong = 0;
  const auto move = [](ID3D12GraphicsCommandList *list, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    list->ResourceBarrier(1, &b);
  };
  for (unsigned done = 0; done < count;) {
    std::unique_ptr<Item> item;
    {
      std::lock_guard<std::mutex> guard(lock);
      if (!ready.empty()) {
        item = std::move(ready.front());
        ready.pop_front();
      }
    }
    if (!item) {
      Sleep(1);
      continue;
    }
    if (++done % 16 == 0 && readers.size() < 6) readers.push_back(newQueue());
    auto *list = fill.open();
    for (UINT k = 0; k < 2; ++k) {
      auto *texture = k ? item->placed.Get() : item->own.Get();
      D3D12_TEXTURE_COPY_LOCATION to{}, from{};
      to.pResource = texture;
      from.pResource = item->fill.Get();
      from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
      from.PlacedFootprint = {UINT64(k) * Pitch * Side, {DXGI_FORMAT_R32_UINT, Side, Side, 1, Pitch}};
      list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
      move(list, texture, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
    }
    fill.run(filler.Get());
    fill.wait();
    list = read.open();
    ID3D12DescriptorHeap *heaps[] = {item->table.Get()};
    list->SetDescriptorHeaps(1, heaps);
    list->SetComputeRootSignature(root.Get());
    list->SetPipelineState(pipeline.Get());
    list->SetComputeRootDescriptorTable(0, item->table->GetGPUDescriptorHandleForHeapStart());
    list->SetComputeRootUnorderedAccessView(1, result->GetGPUVirtualAddress());
    list->SetComputeRoot32BitConstant(2, 0, 0);
    list->ExecuteIndirect(signature.Get(), 1, item->arguments.Get(), 0, nullptr, 0);
    move(list, result.Get(), D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
    list->CopyBufferRegion(readback.Get(), 0, result.Get(), 0, Each);
    move(list, result.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    read.run(readers[done % readers.size()].Get());
    read.wait();
    for (UINT i = 0; i < 16; ++i) {
      const UINT texel = i * 17 * Side + i * 37 % 256;
      const UINT want[3] = {item->key + texel, item->key + Side * Side + texel, item->key ^ (i * 1024)};
      for (UINT k = 0; k < 3; ++k, ++checked) wrong += seen[i * 3 + k] != want[k];
    }
    // Keep some alive, so that later items reuse handles and addresses of earlier ones in mixed order.
    used.push_back(std::move(item));
    if (used.size() > 24) used.erase(used.begin() + (done * 7) % 24);
  }
  for (auto &t : loaders) t.join();
  std::printf("RELEASE12 end views checked=%u wrong=%u queues=%zu\n", checked, wrong, readers.size() + 1);
  return wrong != 0;
}

int main(int argc, char **argv) {
  CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr);
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  int result = 2;
  if (argc == 8 && !std::strcmp(argv[1], "burst")) result = burst(unsigned(std::atoi(argv[2])), unsigned(std::atoi(argv[3])), unsigned(std::atoi(argv[4])), std::atoi(argv[5]) != 0, unsigned(std::atoi(argv[6])), std::atoi(argv[7]) != 0);
  else if (argc == 4 && !std::strcmp(argv[1], "views")) result = views(unsigned(std::atoi(argv[2])), unsigned(std::atoi(argv[3])));
  else fail("burst threads count rounds share MiB loaded | views threads count");
  std::fflush(stdout);
  return result;
}
