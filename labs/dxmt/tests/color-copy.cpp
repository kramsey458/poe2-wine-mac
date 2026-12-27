// Raw texture copies must preserve bits even when shader arithmetic would
// canonicalize them. In particular R11G11B10 has many distinct NaN payloads.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;

static void require(bool ok, const char *what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL color-copy %s\n", what);
        std::exit(1);
    }
}
#define OK(call) require(SUCCEEDED(call), #call)

struct Layout { DXGI_FORMAT format; UINT bytes; };
constexpr Layout cases[] = {
    {DXGI_FORMAT_R11G11B10_FLOAT, 4}, {DXGI_FORMAT_R16G16B16A16_FLOAT, 8},
    {DXGI_FORMAT_R16G16_FLOAT, 4}, {DXGI_FORMAT_R32_FLOAT, 4},
    {DXGI_FORMAT_R8G8B8A8_UNORM, 4}, {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, 4},
    {DXGI_FORMAT_B8G8R8A8_UNORM, 4}, {DXGI_FORMAT_B8G8R8A8_UNORM_SRGB, 4},
    {DXGI_FORMAT_R8_UNORM, 1}
};
constexpr UINT count = sizeof(cases) / sizeof(cases[0]);
constexpr UINT w = 512, h = 128, pixels = w * h;

static void fill(BYTE *dst, Layout layout) {
    UINT seed = 127;
    for (UINT i = 0; i < pixels; ++i) {
        for (UINT lane = 0; lane < layout.bytes; lane += 2) {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            WORD value = WORD(i * 51913u + lane);
            if (layout.format == DXGI_FORMAT_R11G11B10_FLOAT || layout.format == DXGI_FORMAT_R32_FLOAT)
                value = WORD(seed);
            std::memcpy(dst + i * layout.bytes + lane, &value, layout.bytes == 1 ? 1 : 2);
        }
    }
}

int main() {
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> device;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0, &adapter));
    DXGI_ADAPTER_DESC1 props{};
    OK(adapter->GetDesc1(&props));
    require(!(props.Flags & DXGI_ADAPTER_FLAG_SOFTWARE), "hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Fence> fence;
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&alloc)));
    OK(device->CreateCommandList(0, q.Type, alloc.Get(), nullptr, IID_PPV_ARGS(&list)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));

    UINT size = 0;
    for (auto layout : cases) size += pixels * layout.bytes;
    auto create = [&](D3D12_HEAP_TYPE type, D3D12_RESOURCE_DESC desc, D3D12_RESOURCE_STATES state) {
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type = type;
        heap.CreationNodeMask = heap.VisibleNodeMask = 1;
        ComPtr<ID3D12Resource> res;
        OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&res)));
        return res;
    };
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = size;
    desc.Height = desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
    desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    auto up = create(D3D12_HEAP_TYPE_UPLOAD, desc, D3D12_RESOURCE_STATE_GENERIC_READ);
    auto down = create(D3D12_HEAP_TYPE_READBACK, desc, D3D12_RESOURCE_STATE_COPY_DEST);
    desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    desc.Width = w;
    desc.Height = h;
    desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    desc.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
    ComPtr<ID3D12Resource> textures[count];
    D3D12_RANGE none{}, all{0, size};
    void *input = nullptr;
    OK(up->Map(0, &none, &input));
    UINT offset = 0;
    for (UINT i = 0; i < count; ++i) {
        auto layout = cases[i];
        fill(static_cast<BYTE *>(input) + offset, layout);
        desc.Format = layout.format;
        textures[i] = create(D3D12_HEAP_TYPE_DEFAULT, desc, D3D12_RESOURCE_STATE_COPY_DEST);
        D3D12_TEXTURE_COPY_LOCATION tex{}, buf{};
        tex.pResource = textures[i].Get();
        tex.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        buf.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        buf.PlacedFootprint = {offset, {layout.format, w, h, 1, w * layout.bytes}};
        buf.pResource = up.Get();
        list->CopyTextureRegion(&tex, 0, 0, 0, &buf, nullptr);
        D3D12_RESOURCE_BARRIER barrier{};
        barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        barrier.Transition = {tex.pResource, 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE};
        list->ResourceBarrier(1, &barrier);
        buf.pResource = down.Get();
        list->CopyTextureRegion(&buf, 0, 0, 0, &tex, nullptr);
        offset += pixels * layout.bytes;
    }
    up->Unmap(0, &all);
    OK(list->Close());
    ID3D12CommandList *lists[] = {list.Get()};
    queue->ExecuteCommandLists(1, lists);
    OK(queue->Signal(fence.Get(), 1));
    HANDLE done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    require(done != nullptr, "event");
    OK(fence->SetEventOnCompletion(1, done));
    require(WaitForSingleObject(done, 30000) == WAIT_OBJECT_0 && fence->GetCompletedValue() == 1, "fence");
    CloseHandle(done);

    void *out = nullptr;
    OK(down->Map(0, &all, &out));
    std::vector<BYTE> expected(pixels * 8);
    offset = 0;
    for (auto layout : cases) {
        fill(expected.data(), layout);
        if (std::memcmp(expected.data(), static_cast<BYTE *>(out) + offset, pixels * layout.bytes)) {
            std::fprintf(stderr, "FAIL color-copy format=%u\n", UINT(layout.format));
            down->Unmap(0, &none);
            return 1;
        }
        offset += pixels * layout.bytes;
    }
    down->Unmap(0, &none);
    std::printf("PASS color-copy formats=%u pixels=%u\n", count, count * pixels);
}
