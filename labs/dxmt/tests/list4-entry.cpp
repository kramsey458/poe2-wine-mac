// Standalone offscreen stress test for DXMT's command-list entry lifetime.
// A single allocator deliberately records more lists than its inline capacity.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>

using Microsoft::WRL::ComPtr;
using List = ID3D12GraphicsCommandList;
constexpr UINT count = 257;
constexpr UINT stride = 16;
constexpr UINT bytes = count * stride;
constexpr auto type = D3D12_COMMAND_LIST_TYPE_COPY;
constexpr auto none = D3D12_COMMAND_LIST_FLAG_NONE;

#define EXPECT(expr, value) do { HRESULT hr_ = (expr); if (hr_ != (value)) { \
    std::fprintf(stderr, "FAIL line %d %s got 0x%08lx expected 0x%08lx\n", __LINE__, #expr, \
                 static_cast<unsigned long>(hr_), static_cast<unsigned long>(value)); return false; } } while (0)
#define OK(expr) EXPECT(expr, S_OK)

static bool buffer(ID3D12Device *device, D3D12_HEAP_TYPE heap, ID3D12Resource **out) {
    D3D12_HEAP_PROPERTIES p{};
    p.Type = heap;
    p.CreationNodeMask = p.VisibleNodeMask = 1;
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = bytes;
    desc.Height = desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
    desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    auto state = heap == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ : D3D12_RESOURCE_STATE_COPY_DEST;
    OK(device->CreateCommittedResource(&p, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(out)));
    return true;
}

static bool run() {
    ComPtr<ID3D12Device4> d;
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
    ComPtr<ID3D12CommandQueue> q;
    D3D12_COMMAND_QUEUE_DESC qdesc{};
    qdesc.Type = type;
    OK(d->CreateCommandQueue(&qdesc, IID_PPV_ARGS(&q)));
    ComPtr<ID3D12CommandAllocator> a;
    OK(d->CreateCommandAllocator(type, IID_PPV_ARGS(&a)));
    ComPtr<ID3D12Fence> fence;
    OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    struct Event {
        HANDLE h = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        ~Event() { if (h) CloseHandle(h); }
    } event;
    if (!event.h) {
        std::fprintf(stderr, "FAIL CreateEventW %lu\n", GetLastError());
        return false;
    }
    ComPtr<ID3D12Resource> src, dst;
    if (!buffer(d.Get(), D3D12_HEAP_TYPE_UPLOAD, src.GetAddressOf()) ||
        !buffer(d.Get(), D3D12_HEAP_TYPE_READBACK, dst.GetAddressOf()))
        return false;

    std::array<ComPtr<List>, count> lists;
    std::array<ID3D12CommandList *, count + 1> batch{};
    for (auto &list : lists)
        OK(d->CreateCommandList1(0, type, none, IID_PPV_ARGS(&list)));
    ComPtr<List> empty;
    OK(d->CreateCommandList1(0, type, none, IID_PPV_ARGS(&empty)));
    batch[count] = empty.Get();

    D3D12_RANGE empty_range{0, 0}, full{0, bytes};
    std::array<uint32_t, bytes / sizeof(uint32_t)> expected{};
    for (UINT round = 1; round <= 2; ++round) {
        for (UINT i = 0; i < expected.size(); ++i)
            expected[i] = 0x7c000000u ^ (round << 20) ^ (i * 0x9e3779b9u);
        void *mapped = nullptr;
        OK(src->Map(0, &empty_range, &mapped));
        std::memcpy(mapped, expected.data(), bytes);
        src->Unmap(0, &full);

        // Start with an empty list, then allow several vector reallocations.
        OK(empty->Reset(a.Get(), nullptr));
        OK(empty->Close());
        for (UINT i = 0; i < count; ++i) {
            auto &list = lists[i];
            OK(list->Reset(a.Get(), nullptr));
            if (i == 1) {
                // A failed reset must preserve the first list's recorded copy.
                EXPECT(lists[0]->Reset(a.Get(), nullptr), E_INVALIDARG);
                EXPECT(lists[0]->Close(), E_FAIL);
            }
            list->CopyBufferRegion(dst.Get(), i * stride, src.Get(), i * stride, stride);
            OK(list->Close());
            batch[round == 1 ? i : count - i - 1] = list.Get();
        }
        q->ExecuteCommandLists(static_cast<UINT>(batch.size()), batch.data());
        OK(q->Signal(fence.Get(), round));
        OK(fence->SetEventOnCompletion(round, event.h));
        DWORD wait = WaitForSingleObject(event.h, 15000);
        if (wait != WAIT_OBJECT_0 || fence->GetCompletedValue() != round) {
            std::fprintf(stderr, "FAIL fence round=%u wait=%lu\n", round, wait);
            return false;
        }
        OK(dst->Map(0, &full, &mapped));
        std::array<uint32_t, bytes / sizeof(uint32_t)> actual{};
        std::memcpy(actual.data(), mapped, bytes);
        dst->Unmap(0, &empty_range);
        for (UINT i = 0; i < expected.size(); ++i) {
            if (actual[i] != expected[i]) {
                std::fprintf(stderr, "FAIL round=%u list=%u word=%u got=%08x expected=%08x\n",
                             round, i / 4, i, actual[i], expected[i]);
                return false;
            }
        }
        OK(a->Reset());
        std::printf("PASS list4-entry round=%u copies=%u empty=1 bytes=%u\n", round, count, bytes);
    }
    // Releasing an unclosed list must also finish its pending blit pass.
    OK(lists[0]->Reset(a.Get(), nullptr));
    lists[0]->CopyBufferRegion(dst.Get(), 0, src.Get(), 0, stride);
    lists[0].Reset();
    OK(a->Reset());
    OK(d->GetDeviceRemovedReason());
    return true;
}

int main() {
    if (!run()) return 1;
    std::puts("PASS list4-entry");
    return 0;
}
