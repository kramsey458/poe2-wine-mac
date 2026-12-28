// SPDX-License-Identifier: LGPL-2.1-or-later
// Makes DX12 memory of known kinds and sizes, uses a little of it, waits, frees a part, and waits again. Offscreen.
// check66_wine.py compares the memory account of patch 66 with these numbers.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstring>

using Microsoft::WRL::ComPtr;
constexpr UINT64 MiB = 1 << 20;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "ACCOUNT12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static ComPtr<ID3D12Device> device;
static D3D12_RESOURCE_DESC plain(UINT64 bytes) {
  D3D12_RESOURCE_DESC d{};
  d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  d.Width = bytes;
  d.Height = d.DepthOrArraySize = d.MipLevels = 1;
  d.SampleDesc.Count = 1;
  d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  return d;
}
static D3D12_RESOURCE_DESC picture(UINT w, UINT h, UINT16 mips, DXGI_FORMAT format, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
  D3D12_RESOURCE_DESC d{};
  d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
  d.Width = w;
  d.Height = h;
  d.DepthOrArraySize = 1;
  d.MipLevels = mips;
  d.Format = format;
  d.SampleDesc.Count = 1;
  d.Flags = flags;
  return d;
}
static ComPtr<ID3D12Resource> commit(D3D12_HEAP_TYPE type, const D3D12_RESOURCE_DESC &desc) {
  ComPtr<ID3D12Resource> r;
  D3D12_HEAP_PROPERTIES props{};
  props.Type = type;
  const auto state = type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ
                                                    : type == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COMMON;
  OK(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&r)));
  return r;
}
static ComPtr<ID3D12Resource> place(ID3D12Heap *heap, UINT64 at, UINT64 bytes) {
  ComPtr<ID3D12Resource> r;
  const auto desc = plain(bytes);
  OK(device->CreatePlacedResource(heap, at, &desc, D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&r)));
  return r;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(30000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
int main() {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  D3D12_HEAP_DESC h{};
  h.SizeInBytes = 64 * MiB;
  h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
  h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS;
  ComPtr<ID3D12Heap> heap;
  OK(device->CreateHeap(&h, IID_PPV_ARGS(&heap)));
  auto first = place(heap.Get(), 0, 16 * MiB), second = place(heap.Get(), 8 * MiB, 16 * MiB); // They overlap: 24 MiB in use.
  auto upload = commit(D3D12_HEAP_TYPE_UPLOAD, plain(100 * MiB)), gpu = commit(D3D12_HEAP_TYPE_DEFAULT, plain(32 * MiB));
  auto texture = commit(D3D12_HEAP_TYPE_DEFAULT, picture(1024, 1024, 11, DXGI_FORMAT_BC7_UNORM));
  auto target = commit(D3D12_HEAP_TYPE_DEFAULT, picture(1920, 1080, 1, DXGI_FORMAT_R16G16B16A16_FLOAT, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET));
  D3D12_DESCRIPTOR_HEAP_DESC t{};
  t.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
  t.NumDescriptors = 65536;
  t.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
  ComPtr<ID3D12DescriptorHeap> table;
  OK(device->CreateDescriptorHeap(&t, IID_PPV_ARGS(&table)));
  ComPtr<ID3D12CommandAllocator> allocator;
  OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&allocator)));
  ComPtr<ID3D12CommandQueue> queue;
  D3D12_COMMAND_QUEUE_DESC q{};
  OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
  ComPtr<ID3D12GraphicsCommandList> list;
  OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator.Get(), nullptr, IID_PPV_ARGS(&list)));
  OK(list->Close());
  ComPtr<ID3D12Fence> fence;
  OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  UINT64 turn = 0;
  // One copy of 1 MiB. After the first GPU work, macOS gives real pages to everything that is registered, used or not.
  const auto copy = [&](ID3D12Resource *from) {
    OK(allocator->Reset());
    OK(list->Reset(allocator.Get(), nullptr));
    list->CopyBufferRegion(gpu.Get(), 0, from, 0, MiB);
    OK(list->Close());
    ID3D12CommandList *lists[] = {list.Get()};
    queue->ExecuteCommandLists(1, lists);
    OK(queue->Signal(fence.Get(), ++turn));
    while (fence->GetCompletedValue() < turn)
      Sleep(1);
  };
  void *data;
  OK(upload->Map(0, nullptr, &data));
  std::memset(data, 7, MiB);
  copy(upload.Get());
  Sleep(2500);
  second.Reset();
  texture.Reset();
  upload.Reset();
  copy(first.Get());
  Sleep(2500);
  std::printf("ACCOUNT12 end\n");
  std::fflush(stdout);
  ExitProcess(0);
}
