// Headless D3D12 concurrency control for synchronized DXMT texture views.
// viewthreads.exe [1|4|8]. All threads share one texture per case.
// Command lists are recorded concurrently and submitted in worker order.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <initializer_list>
#include <algorithm>
#include <atomic>
#include <cstring>
#include <vector>
using Microsoft::WRL::ComPtr;
using Tick = LONGLONG;
constexpr DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM;
constexpr UINT side = 8, pitch = 256, slot = pitch * side, maxKeys = 512, maxPeers = 8,
               maxSamples = maxKeys + maxPeers;
static_assert(slot % 512 == 0);
static void require(bool pass, const char *what) {
  if (!pass) {
    std::fprintf(stderr, "FAIL viewthreads %s\n", what);
    std::exit(1);
  }
}
#define OK(call)                                                                                        \
  do {                                                                                                  \
    HRESULT r_ = (call);                                                                                \
    if (r_ != S_OK) {                                                                                   \
      std::fprintf(stderr, "FAIL viewthreads %08x %s\n", UINT(r_), #call);                              \
      std::exit(1);                                                                                     \
    }                                                                                                   \
  } while (0)
static Tick now() {
  LARGE_INTEGER c{};
  require(QueryPerformanceCounter(&c) != 0, "clock");
  return c.QuadPart;
}
constexpr UINT blocks = 96, batch = 128, mips = 4, timeout = 15000;
struct Span {
  Tick start = 0, stop = 0;
  Tick duration() const { return stop - start; }
};
struct Gate {
  std::atomic<UINT> arrivals{0};
  HANDLE go = CreateEventW(nullptr, TRUE, FALSE, nullptr);
  bool meet(UINT count) {
    if (++arrivals == count && !SetEvent(go))
      return false;
    return WaitForSingleObject(go, timeout) == WAIT_OBJECT_0;
  }
  ~Gate() {
    if (go)
      CloseHandle(go);
  }
};
struct Round {
  UINT workers, n, step, serial;
  bool same;
  ID3D12Device *device;
  ID3D12Resource *target, *output;
  Gate gates[5]{};
  UINT primary(UINT id) const { return n - 1 - (same ? 0 : id); }
  UINT general() const { return n - (same ? 1 : workers); }
  std::array<BYTE, 4> tag(UINT key, UINT id) const {
    return {BYTE(key), BYTE(1 + (key >> 8)), BYTE(1 + serial * maxPeers + id), 255};
  }
};
struct Peer {
  Round *r;
  UINT id;
  ID3D12GraphicsCommandList *cmd;
  D3D12_CPU_DESCRIPTOR_HANDLE first;
  Span cold, publish, registration;
  Span clean[blocks], mixed[blocks];
  HRESULT closed = E_FAIL;
  static DWORD WINAPI record(void *context) {
    auto &p = *static_cast<Peer *>(context);
    const UINT me = p.id;
    auto &r = *p.r;
    auto *cmd = p.cmd;
    auto handle = [&](UINT key) {
      return D3D12_CPU_DESCRIPTOR_HANDLE{p.first.ptr + SIZE_T(key) * r.step};
    };
    auto install = [&](UINT key) {
      D3D12_RENDER_TARGET_VIEW_DESC desc{};
      desc.Format = format;
      desc.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2DARRAY;
      desc.Texture2DArray = {key % mips, key / mips, 1, 0};
      r.device->CreateRenderTargetView(r.target, &desc, handle(key));
    };
    auto bind = [&](UINT key) {
      auto h = handle(key);
      cmd->OMSetRenderTargets(1, &h, FALSE, nullptr);
    };
    const UINT primary = r.primary(me);
    auto hot = [&](Span(&rows)[blocks]) {
      for (auto &b : rows) {
        b.start = now();
        for (UINT i = 0; i < batch; ++i)
          bind(primary);
        b.stop = now();
      }
    };
    if (!r.gates[0].meet(r.workers))
      return 1;
    install(primary);
    if (!r.gates[1].meet(r.workers))
      return 2;
    p.cold.start = now();
    bind(primary);
    p.cold.stop = now();
    if (!r.gates[2].meet(r.workers))
      return 3;
    hot(p.clean);
    if (!r.gates[3].meet(r.workers))
      return 4;
    if (me == 0) {
      p.publish.start = now();
      for (UINT k = 0; k < r.n; ++k) {
        install(k);
        bind(k);
      }
      p.publish.stop = now();
    } else
      hot(p.mixed);
    if (!r.gates[4].meet(r.workers))
      return 5;
    // Every key now exists. Duplicate registration must preserve its ordinal.
    p.registration.start = now();
    for (UINT k = 0; k < 2 * r.n; ++k)
      install((k + me) % r.n);
    p.registration.stop = now();
    cmd->OMSetRenderTargets(0, nullptr, FALSE, nullptr);
    auto clear = [&](UINT key) {
      auto v = r.tag(key, me);
      float c[4];
      for (UINT i = 0; i < 4; ++i)
        c[i] = float(v[i]) / 255.f;
      cmd->ClearRenderTargetView(handle(key), c, 0, nullptr);
    };
    auto copy = [&](UINT key, UINT at) {
      const UINT wh = side >> (key % mips);
      D3D12_TEXTURE_COPY_LOCATION src{}, dst{};
      src.pResource = r.target;
      src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
      src.SubresourceIndex = key;
      dst.pResource = r.output;
      dst.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
      dst.PlacedFootprint = {UINT64(slot) * at, {format, wh, wh, 1, pitch}};
      cmd->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
    };
    // Snapshot each worker's own primary before a later worker can overwrite it.
    clear(primary);
    D3D12_RESOURCE_BARRIER barrier{};
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier.Transition = {r.target, primary, D3D12_RESOURCE_STATE_RENDER_TARGET,
                          D3D12_RESOURCE_STATE_COPY_SOURCE};
    cmd->ResourceBarrier(1, &barrier);
    copy(primary, r.n + me);
    std::swap(barrier.Transition.StateBefore, barrier.Transition.StateAfter);
    cmd->ResourceBarrier(1, &barrier);
    for (UINT k = me; k < r.general(); k += r.workers)
      clear(k);
    if (me + 1 == r.workers) {
      barrier.Transition = {r.target, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,
                            D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE};
      cmd->ResourceBarrier(1, &barrier);
      for (UINT k = 0; k < r.n; ++k)
        copy(k, k);
    }
    p.closed = cmd->Close();
    return 0;
  }
};
static void report(const Round &r, const Peer *p, UINT rep, double us, UINT bytes) {
  Tick last = p[0].cold.start, first = p[0].cold.stop, worst = 0, dup = 0;
  const auto &pub = p[0].publish;
  std::vector<Tick> clean, mixed, inside;
  for (UINT i = 0; i < r.workers; ++i) {
    last = std::max(last, p[i].cold.start);
    first = std::min(first, p[i].cold.stop);
    worst = std::max(worst, p[i].cold.duration());
    dup = std::max(dup, p[i].registration.duration());
    if (i || r.workers == 1)
      for (auto &b : p[i].clean)
        clean.push_back(b.duration());
    if (i)
      for (auto &b : p[i].mixed) {
        mixed.push_back(b.duration());
        if (b.start >= pub.start && b.stop <= pub.stop)
          inside.push_back(b.duration());
      }
  }
  auto p95 = [&](std::vector<Tick> &rows) {
    if (rows.empty())
      return -1.;
    std::sort(rows.begin(), rows.end());
    return us * rows[(rows.size() * 95 + 99) / 100 - 1];
  };
  const double mixed95 = p95(mixed);
  std::printf("THREADVIEWS rep=%u workers=%u views=%u same=%u cold_overlap=%u "
              "cold_max_us=%.2f publish_us=%.2f duplicate_max_us=%.2f clean_p95_us=%.2f "
              "mixed_p95_us=%.2f mixed_max_us=%.2f inside=%u inside_p95_us=%.2f bytes=%u\n",
              rep, r.workers, r.n, UINT(r.same), UINT(r.workers > 1 && last < first), worst * us,
              pub.duration() * us, dup * us, p95(clean), mixed95,
              mixed.empty() ? -1. : us * mixed.back(), UINT(inside.size()), p95(inside), bytes);
}
int main(int argc, char **argv) {
  require(argc == 1 || (argc == 2 && (!std::strcmp(argv[1], "1") || !std::strcmp(argv[1], "4") ||
                                      !std::strcmp(argv[1], "8"))),
          "expected [1|4|8]");
  const UINT workers = argc == 1 ? 4 : UINT(argv[1][0] - '0');
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
  LARGE_INTEGER freq{};
  require(QueryPerformanceFrequency(&freq) && freq.QuadPart > 0, "frequency");
  const double us = 1e6 / freq.QuadPart;
  ComPtr<IDXGIFactory1> factory;
  ComPtr<IDXGIAdapter1> adapter;
  ComPtr<ID3D12Device> d;
  ComPtr<ID3D12CommandQueue> q;
  ComPtr<ID3D12Fence> fence;
  OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
  OK(factory->EnumAdapters1(0, &adapter));
  DXGI_ADAPTER_DESC1 info{};
  OK(adapter->GetDesc1(&info));
  require(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) &&
              !(info.VendorId == 0x1414 && info.DeviceId == 0x8c),
          "hardware adapter required");
  OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
  D3D12_COMMAND_QUEUE_DESC qd{};
  qd.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
  OK(d->CreateCommandQueue(&qd, IID_PPV_ARGS(&q)));
  OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  HANDLE e = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  require(e != nullptr, "event");

  auto resource = [&](UINT layers, UINT mips) {
    const bool buffer = !layers;
    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = buffer ? D3D12_HEAP_TYPE_READBACK : D3D12_HEAP_TYPE_DEFAULT;
    hp.CreationNodeMask = hp.VisibleNodeMask = 1;
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = buffer ? D3D12_RESOURCE_DIMENSION_BUFFER : D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    desc.Width = buffer ? slot * maxSamples : side;
    desc.Height = buffer ? 1 : side;
    desc.DepthOrArraySize = buffer ? 1 : UINT16(layers);
    desc.MipLevels = buffer ? 1 : UINT16(mips);
    desc.Format = buffer ? DXGI_FORMAT_UNKNOWN : format;
    desc.SampleDesc.Count = 1;
    desc.Layout = buffer ? D3D12_TEXTURE_LAYOUT_ROW_MAJOR : D3D12_TEXTURE_LAYOUT_UNKNOWN;
    desc.Flags = buffer ? D3D12_RESOURCE_FLAG_NONE : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    const auto state = buffer ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_RENDER_TARGET;
    ComPtr<ID3D12Resource> res;
    OK(d->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&res)));
    return res;
  };
  const auto readback = resource(0, 0);
  const auto step = d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
  require(step != 0, "descriptor increment");
  UINT serial = 0;
  std::array<ComPtr<ID3D12CommandAllocator>, maxPeers> alloc;
  std::array<ComPtr<ID3D12GraphicsCommandList>, maxPeers> cmd;
  std::array<ComPtr<ID3D12DescriptorHeap>, maxPeers> heap;
  D3D12_DESCRIPTOR_HEAP_DESC hd{};
  hd.NumDescriptors = maxKeys;
  hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
  for (UINT i = 0; i < workers; ++i) {
    OK(d->CreateCommandAllocator(qd.Type, IID_PPV_ARGS(&alloc[i])));
    OK(d->CreateCommandList(0, qd.Type, alloc[i].Get(), nullptr, IID_PPV_ARGS(&cmd[i])));
    OK(cmd[i]->Close());
    OK(d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&heap[i])));
  }
  auto run = [&](UINT rep, UINT n, bool same) {
    auto target = resource(n / mips, mips);
    Round r{workers, n, step, ++serial, same, d.Get(), target.Get(), readback.Get()};
    Peer peers[maxPeers]{};
    HANDLE threads[maxPeers]{};
    for (auto &g : r.gates)
      require(g.go != nullptr, "gate");
    for (UINT i = 0; i < workers; ++i) {
      OK(alloc[i]->Reset());
      OK(cmd[i]->Reset(alloc[i].Get(), nullptr));
      peers[i].r = &r;
      peers[i].id = i;
      peers[i].cmd = cmd[i].Get();
      peers[i].first = heap[i]->GetCPUDescriptorHandleForHeapStart();
      threads[i] = CreateThread(nullptr, 0, Peer::record, &peers[i], 0, nullptr);
      require(threads[i] != nullptr, "thread");
    }
    require(WaitForMultipleObjects(workers, threads, TRUE, 30000) == WAIT_OBJECT_0, "record timeout");
    for (UINT i = 0; i < workers; ++i) {
      DWORD code = 1;
      require(GetExitCodeThread(threads[i], &code) && !code, "record gate timeout");
      CloseHandle(threads[i]);
      OK(peers[i].closed);
    }
    for (UINT i = 0; i < workers; ++i) {
      ID3D12CommandList *list = cmd[i].Get();
      q->ExecuteCommandLists(1, &list);
    }
    OK(q->Signal(fence.Get(), serial));
    OK(fence->SetEventOnCompletion(serial, e));
    require(WaitForSingleObject(e, timeout) == WAIT_OBJECT_0, "GPU timeout");
    OK(d->GetDeviceRemovedReason());
    require(fence->GetCompletedValue() == serial, "completion");
    D3D12_RANGE all{0, slot * (n + workers)}, none{};
    void *p = nullptr;
    OK(readback->Map(0, &all, &p));
    require(p != nullptr, "map");
    const auto *bytes = static_cast<const BYTE *>(p);
    UINT checked = 0;
    for (UINT j = 0; j < n + workers; ++j) {
      const UINT k = j < n ? j : r.primary(j - n);
      const UINT owner = j >= n ? j - n : k < r.general() ? k % workers : same ? workers - 1 : n - 1 - k;
      const auto expected = r.tag(k, owner);
      const UINT wh = side >> (k % mips);
      for (UINT y = 0; y < wh; ++y)
        for (UINT x = 0; x < wh; ++x)
          for (UINT c = 0; c < 4; ++c) {
            auto actual = bytes[j * slot + y * pitch + x * 4 + c];
            if (actual != expected[c]) {
              std::fprintf(stderr,
                           "FAIL viewthreads serial=%u slot=%u key=%u worker=%u "
                           "x=%u y=%u c=%u got=%u expected=%u\n",
                           serial, j, k, owner, x, y, c, UINT(actual), UINT(expected[c]));
              std::exit(1);
            }
            ++checked;
          }
    }
    readback->Unmap(0, &none);
    report(r, peers, rep, us, checked);
  };
  std::printf("THREADVIEWS qpc_hz=%lld batch=%u blocks=%u\n", freq.QuadPart, batch, blocks);
  run(0, 24, true);
  for (UINT rep = 1; rep <= 2; ++rep)
    for (UINT n : {24u, maxKeys}) {
      run(rep, n, rep == 1);
      run(rep, n, rep != 1);
    }
  CloseHandle(e);
  std::printf("PASS viewthreads workers=%u cases=%u lists=%u\n", workers, serial, workers * serial);
  std::fflush(stdout);
}
