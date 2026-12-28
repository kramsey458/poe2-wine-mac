// SPDX-License-Identifier: LGPL-2.1-or-later
// What the first use of DX12 memory costs, path by path, against memory that was used before.
// Offscreen. No files, assets, input or hooks. check66_wine.py runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr UINT64 MiB = 1 << 20;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "FRESH12 error %s 0x%08lx\n", where, (unsigned long)hr);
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
// The kernel's own counters of this process. Wine does not pass them on. Two plain macOS calls, getrusage and proc_info.
static int64_t darwin(uint64_t number, uint64_t a, uint64_t b = 0, uint64_t c = 0, uint64_t d = 0, uint64_t e = 0, uint64_t f = 0) {
  register uint64_t r10 __asm__("r10") = d, r8 __asm__("r8") = e, r9 __asm__("r9") = f;
  uint64_t out = 0x2000000 | number;
  __asm__ volatile("syscall" : "+a"(out), "+D"(a), "+S"(b), "+d"(c), "+r"(r10), "+r"(r8), "+r"(r9) : : "rcx", "r11", "cc", "memory");
  return int64_t(out);
}
struct Mark { double time, user, system; int64_t faults, footprint, pageins; };
static Mark mark() {
  Mark m{};
  struct { struct { int64_t s; int32_t us, pad; } user, system; int64_t rest[14]; } use{};
  darwin(117, 0, uint64_t(&use));
  uint64_t info[64]{};
  static const uint64_t pid = uint64_t(darwin(20, 0));
  darwin(336, 9, pid, 4, 0, uint64_t(info), 0);
  m.user = double(use.user.s) * 1e3 + use.user.us / 1e3;
  m.system = double(use.system.s) * 1e3 + use.system.us / 1e3;
  m.faults = use.rest[4] + use.rest[5];
  m.pageins = int64_t(info[6]);
  m.footprint = int64_t(info[9]);
  m.time = now();
  return m;
}

static ComPtr<ID3D12Device> device;
static ComPtr<ID3D12CommandQueue> queue;
struct Lane { // one thread's own way to the GPU
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> list;
  ComPtr<ID3D12Fence> fence;
  HANDLE event = nullptr;
  UINT64 last = 0;
  void init() {
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&list)));
    OK(list->Close());
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  }
  void run(const std::function<void(ID3D12GraphicsCommandList *)> &record) {
    OK(alloc->Reset());
    OK(list->Reset(alloc.Get(), nullptr));
    record(list.Get());
    OK(list->Close());
    ID3D12CommandList *one = list.Get();
    queue->ExecuteCommandLists(1, &one);
    OK(queue->Signal(fence.Get(), ++last));
    OK(fence->SetEventOnCompletion(last, event));
    if (WaitForSingleObject(event, 20000) != WAIT_OBJECT_0) fail("GPU wait");
  }
};

enum Path { Own, UploadCommitted, UploadPlaced, DefaultCommitted, DefaultPlaced, Readback, Texture, Paths };
static const char *const names[Paths] = {"VirtualAlloc", "upload-committed", "upload-placed", "default-committed", "default-placed", "readback-committed",
                                         "texture-committed"};
struct Item {
  ComPtr<ID3D12Heap> heap;
  ComPtr<ID3D12Resource> resource;
  char *data = nullptr;
};
static D3D12_RESOURCE_DESC describe(Path path, UINT64 size) {
  D3D12_RESOURCE_DESC d{};
  d.DepthOrArraySize = d.MipLevels = 1;
  d.SampleDesc.Count = 1;
  if (path == Texture) {
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = 2048;
    d.Height = UINT(size / (2048 * 4));
    d.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    return d;
  }
  d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  d.Width = size;
  d.Height = 1;
  d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  return d;
}
static void create(Item &item, Path path, UINT64 size) {
  if (path == Own) {
    item.data = static_cast<char *>(VirtualAlloc(nullptr, size, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE));
    if (!item.data) fail("VirtualAlloc");
    return;
  }
  const bool upload = path == UploadCommitted || path == UploadPlaced, placed = path == UploadPlaced || path == DefaultPlaced;
  const auto type = upload ? D3D12_HEAP_TYPE_UPLOAD : path == Readback ? D3D12_HEAP_TYPE_READBACK : D3D12_HEAP_TYPE_DEFAULT;
  const auto state = upload ? D3D12_RESOURCE_STATE_GENERIC_READ : path == Readback || path == Texture ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COMMON;
  const auto desc = describe(path, size);
  D3D12_HEAP_PROPERTIES props{};
  props.Type = type;
  if (placed) {
    D3D12_HEAP_DESC h{};
    h.SizeInBytes = size;
    h.Properties = props;
    h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS;
    OK(device->CreateHeap(&h, IID_PPV_ARGS(&item.heap)));
    OK(device->CreatePlacedResource(item.heap.Get(), 0, &desc, state, nullptr, IID_PPV_ARGS(&item.resource)));
  } else {
    OK(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&item.resource)));
  }
  if (type != D3D12_HEAP_TYPE_DEFAULT) OK(item.resource->Map(0, nullptr, reinterpret_cast<void **>(&item.data)));
}
static void destroy(Item &item) {
  if (!item.resource && item.data) VirtualFree(item.data, 0, MEM_RELEASE);
  item.resource.Reset();
  item.heap.Reset();
  item.data = nullptr;
}

static ComPtr<ID3D12Resource> warm; // an upload buffer as large as one item, used before
static ComPtr<ID3D12Resource> sink; // and a default buffer that takes copies
static void gpu(Lane &lane, std::vector<Item> &items, Path path, UINT64 size) {
  lane.run([&](ID3D12GraphicsCommandList *l) {
    for (auto &i : items) {
      if (path == UploadCommitted || path == UploadPlaced) {
        l->CopyBufferRegion(sink.Get(), 0, i.resource.Get(), 0, size);
      } else if (path == Texture) {
        D3D12_TEXTURE_COPY_LOCATION to{}, from{};
        to.pResource = i.resource.Get();
        to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        from.pResource = warm.Get();
        from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        from.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, 2048, UINT(size / 8192), 1, 8192};
        l->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
      } else {
        l->CopyBufferRegion(i.resource.Get(), 0, warm.Get(), 0, size);
      }
    }
  });
}
static const char pattern[1 << 20] = {1, 2, 3};
static void write(std::vector<Item> &items, UINT64 size) {
  for (auto &i : items)
    for (UINT64 o = 0; o < size; o += sizeof(pattern)) std::memcpy(i.data + o, pattern, size_t(std::min<UINT64>(sizeof(pattern), size - o)));
}

// Enter pages that exist already into this process's page table without changing a byte.
// 1 asks the kernel with madvise(MADV_WILLNEED), 2 with mlock and munlock. A larger number reads one byte in every so many bytes.
static void enter(std::vector<Item> &items, UINT64 size, UINT64 way) {
  for (auto &i : items) {
    if (way <= 2) {
      const auto at = uint64_t(i.data) & ~uint64_t(16383), end = (uint64_t(i.data) + size + 16383) & ~uint64_t(16383);
      if (way == 1 ? darwin(75, at, end - at, 3) : darwin(203, at, end - at) || darwin(204, at, end - at)) fail("enter pages");
    } else {
      for (UINT64 o = 0; o < size; o += way) (void)*const_cast<volatile char *>(i.data + o);
    }
  }
}

// One step on all threads at once. Every thread starts at the same time, and the step ends with the last one.
static unsigned threads = 1;
static SYNCHRONIZATION_BARRIER barrier;
struct Job { std::function<void(unsigned)> *run = nullptr; bool stop = false; } job;
static DWORD WINAPI worker(void *index) {
  for (;;) {
    EnterSynchronizationBarrier(&barrier, SYNCHRONIZATION_BARRIER_FLAGS_BLOCK_ONLY);
    if (job.stop) return 0;
    (*job.run)(unsigned(uintptr_t(index)));
    EnterSynchronizationBarrier(&barrier, SYNCHRONIZATION_BARRIER_FLAGS_BLOCK_ONLY);
  }
}
static void step(const char *path, const char *name, double mib, std::function<void(unsigned)> run) {
  job.run = &run;
  const Mark a = mark();
  if (threads > 1) EnterSynchronizationBarrier(&barrier, SYNCHRONIZATION_BARRIER_FLAGS_BLOCK_ONLY);
  run(0);
  if (threads > 1) EnterSynchronizationBarrier(&barrier, SYNCHRONIZATION_BARRIER_FLAGS_BLOCK_ONLY);
  const Mark b = mark();
  std::printf("FRESH12 %s %s %.4f %.4f %.4f %.1f %.3f %lld\n", path, name, (b.time - a.time) / mib, (b.user - a.user) / mib, (b.system - a.system) / mib,
              double(b.faults - a.faults) / mib, double(b.footprint - a.footprint) / MiB / mib, (long long)(b.pageins - a.pageins));
}

static DWORD WINAPI watchdog(void *) {
  Sleep(60000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
int main(int argc, char **argv) { // size in KiB, items for each thread, threads, rounds, how to enter pages first
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  const UINT64 size = (argc > 1 ? std::strtoull(argv[1], nullptr, 10) : 32768) << 10;
  const unsigned count = argc > 2 ? std::atoi(argv[2]) : 4, rounds = argc > 4 ? std::atoi(argv[4]) : 2;
  threads = argc > 3 ? std::atoi(argv[3]) : 1;
  const UINT64 way = argc > 5 ? std::strtoull(argv[5], nullptr, 10) : 0;
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  D3D12_COMMAND_QUEUE_DESC q{};
  OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
  std::vector<Lane> lanes(threads);
  for (auto &l : lanes) l.init();
  Item w, s;
  create(w, UploadCommitted, size);
  create(s, DefaultCommitted, size);
  std::memset(w.data, 5, size_t(size));
  warm = w.resource;
  sink = s.resource;
  lanes[0].run([&](ID3D12GraphicsCommandList *l) { l->CopyBufferRegion(sink.Get(), 0, warm.Get(), 0, size); });
  InitializeSynchronizationBarrier(&barrier, LONG(threads), -1);
  std::vector<HANDLE> others;
  for (unsigned t = 1; t < threads; ++t) others.push_back(CreateThread(nullptr, 0, worker, reinterpret_cast<void *>(uintptr_t(t)), 0, nullptr));
  const double mib = double(size) * count * threads / MiB;
  std::vector<std::vector<Item>> items(threads, std::vector<Item>(count));
  for (unsigned r = 0; r < rounds; ++r)
    for (unsigned k = 0; k < Paths; ++k) {
      const Path path = Path(r & 1 ? Paths - 1 - k : k);
      const char *name = names[path];
      const bool mapped = path == Own || path == UploadCommitted || path == UploadPlaced || path == Readback;
      const auto make = [&](unsigned t) { for (auto &i : items[t]) create(i, path, size); };
      const auto drop = [&](unsigned t) { for (auto &i : items[t]) destroy(i); };
      const auto fill = [&](unsigned t) { write(items[t], size); };
      const auto use = [&](unsigned t) { gpu(lanes[t], items[t], path, size); };
      step(name, "create", mib, make);
      if (mapped) {
        if (way) step(name, "enter", mib, [&](unsigned t) { enter(items[t], size, way); });
        step(name, "write-first", mib, fill);
        step(name, "write-again", mib, fill);
      }
      if (path != Own) {
        step(name, "gpu-first", mib, use);
        step(name, "gpu-again", mib, use);
      }
      step(name, "release", mib, drop);
      step(name, "create-again", mib, make);
      if (mapped) step(name, "write-after", mib, fill);
      drop(0);
      for (unsigned t = 1; t < threads; ++t) drop(t);
    }
  job.stop = true;
  if (threads > 1) EnterSynchronizationBarrier(&barrier, SYNCHRONIZATION_BARRIER_FLAGS_BLOCK_ONLY);
  for (HANDLE h : others) WaitForSingleObject(h, 5000);
  std::printf("FRESH12 end\n");
  std::fflush(stdout);
  ExitProcess(0);
}
