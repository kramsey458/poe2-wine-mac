// Headless D3D12 Texture::view publication discriminator. No shaders or window.
// Re-run the same binary in separate processes for stock, eager and demand.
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
using Microsoft::WRL::ComPtr;
using Tick = LONGLONG;
constexpr DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM;
constexpr UINT side = 8, pitch = 256, slot = pitch * side, hot = 8192, maxSamples = 5;
static_assert(slot % 512 == 0);
static void require(bool pass, const char *what) {
  if (!pass) {
    std::fprintf(stderr, "FAIL views %s\n", what);
    std::exit(1);
  }
}
#define OK(call)                                                                                        \
  do {                                                                                                  \
    HRESULT r_ = (call);                                                                                \
    if (r_ != S_OK) {                                                                                   \
      std::fprintf(stderr, "FAIL views %08x %s\n", UINT(r_), #call);                                    \
      std::exit(1);                                                                                     \
    }                                                                                                   \
  } while (0)
static Tick now() {
  LARGE_INTEGER c{};
  require(QueryPerformanceCounter(&c) != 0, "clock");
  return c.QuadPart;
}
int main() {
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
  auto run = [&](UINT rep, UINT layers, bool dense) {
    ++serial;
    const UINT mips = layers == 1 ? 1 : 4, n = mips * layers, used = layers == 1 ? 1 : maxSamples;
    const std::array<UINT, maxSamples> keys = {n - 1, 0, n / 2, n - mips, 1};
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    OK(d->CreateCommandAllocator(qd.Type, IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList(0, qd.Type, alloc.Get(), nullptr, IID_PPV_ARGS(&cmd)));
    auto target = resource(layers, mips);
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    hd.NumDescriptors = n;
    ComPtr<ID3D12DescriptorHeap> heap;
    OK(d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&heap)));
    auto first = heap->GetCPUDescriptorHandleForHeapStart();
    auto handle = [&](UINT i) { return D3D12_CPU_DESCRIPTOR_HANDLE{first.ptr + SIZE_T(i) * step}; };
    auto bind = [&](UINT i) {
      auto h = handle(i);
      cmd->OMSetRenderTargets(1, &h, FALSE, nullptr);
    };
    D3D12_RENDER_TARGET_VIEW_DESC v{};
    v.Format = format;
    v.ViewDimension = layers == 1 ? D3D12_RTV_DIMENSION_TEXTURE2D : D3D12_RTV_DIMENSION_TEXTURE2DARRAY;
    auto t0 = now();
    for (UINT i = 0; i < n; ++i) {
      if (layers != 1)
        v.Texture2DArray = {i % mips, i / mips, 1, 0};
      else
        v.Texture2D = {0, 0};
      d->CreateRenderTargetView(target.Get(), &v, handle(i));
    }
    auto t1 = now();
    bind(keys[0]);
    auto t2 = now();
    for (UINT i = 1; i < used; ++i)
      bind(keys[i]);
    auto t3 = now();
    for (UINT i = 0; i < hot; ++i)
      bind(keys[i % used]);
    auto t4 = now();
    if (dense)
      for (UINT i = 0; i < n; ++i)
        bind(i);
    auto t5 = now();
    cmd->OMSetRenderTargets(0, nullptr, FALSE, nullptr);
    // Distinct exact endpoint colors on multiple slices and mips. Rotate on every
    // submit to expose stale readback when the shared readback buffer is reused.
    auto bit = [&](UINT i, UINT c) { return ((1 + (serial + 2 * i) % 15) >> c) & 1u; };
    for (UINT i = 0; i < used; ++i) {
      float color[4];
      for (UINT c = 0; c < 4; ++c)
        color[c] = float(bit(i, c));
      cmd->ClearRenderTargetView(handle(keys[i]), color, 0, nullptr);
    }
    D3D12_RESOURCE_BARRIER barrier{};
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier.Transition = {target.Get(), D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,
                          D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE};
    cmd->ResourceBarrier(1, &barrier);
    for (UINT i = 0; i < used; ++i) {
      const UINT wh = side >> (keys[i] % mips);
      D3D12_TEXTURE_COPY_LOCATION src{}, dst{};
      src.pResource = target.Get();
      src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
      src.SubresourceIndex = keys[i];
      dst.pResource = readback.Get();
      dst.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
      dst.PlacedFootprint = {UINT64(i) * slot, {format, wh, wh, 1, pitch}};
      cmd->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
    }
    OK(cmd->Close());
    ID3D12CommandList *lists[] = {cmd.Get()};
    q->ExecuteCommandLists(1, lists);
    OK(q->Signal(fence.Get(), serial));
    OK(fence->SetEventOnCompletion(serial, e));
    require(WaitForSingleObject(e, 15000) == WAIT_OBJECT_0, "timeout");
    OK(d->GetDeviceRemovedReason());
    require(fence->GetCompletedValue() == serial, "completion");
    D3D12_RANGE all{0, slot * used}, none{};
    void *p = nullptr;
    OK(readback->Map(0, &all, &p));
    require(p != nullptr, "map");
    const auto *bytes = static_cast<const BYTE *>(p);
    UINT checked = 0;
    for (UINT i = 0; i < used; ++i) {
      const UINT wh = side >> (keys[i] % mips);
      for (UINT y = 0; y < wh; ++y)
        for (UINT x = 0; x < wh; ++x)
          for (UINT c = 0; c < 4; ++c) {
            const auto actual = bytes[i * slot + y * pitch + x * 4 + c];
            if (actual != 255 * bit(i, c)) {
              std::fprintf(stderr, "FAIL views layers=%u key=%u x=%u y=%u c=%u got=%u expected=%u\n",
                           layers, keys[i], x, y, c, UINT(actual), 255 * bit(i, c));
              std::exit(1);
            }
            ++checked;
          }
    }
    readback->Unmap(0, &none);
    auto t6 = now();
    cmd.Reset();
    alloc.Reset();
    heap.Reset();
    target.Reset();
    auto t7 = now();
    std::printf("RTVSET rep=%u views=%u dense=%u used=%u register_us=%.2f cold_us=%.2f "
                "sparse_us=%.2f hot8192_us=%.2f catchup_us=%.2f release_us=%.2f bytes=%u\n",
                rep, n, UINT(dense), used, (t1 - t0) * us, (t2 - t1) * us, (t3 - t1) * us,
                (t4 - t3) * us, dense ? (t5 - t4) * us : 0., (t7 - t6) * us, checked);
  };
  std::printf("RTVSET qpc_hz=%lld\n", freq.QuadPart);
  run(0, 6, false); // warm device and command paths, skip in comparisons
  for (UINT r = 1; r <= 3; ++r) {
    run(r, 1, false);
    for (UINT layers : {6u, 128u, 2048u}) {
      run(r, layers, (r & 1) == 0);
      run(r, layers, (r & 1) != 0);
    }
  }
  CloseHandle(e);
  std::puts("PASS views 22 submissions");
  std::fflush(stdout);
}
