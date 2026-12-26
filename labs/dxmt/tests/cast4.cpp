// Offline x64 D3D12 regression probe. The only test data is a generated pattern.
// --base-only uses base creation entry points. The default also exercises Device4.
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_2.h>
#include <wrl/client.h>

#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>

using Microsoft::WRL::ComPtr;

static unsigned checks, objects;
static const char *phase = "startup";
static bool device4;

static void expect(HRESULT actual, HRESULT expected, const char *expr, int line) {
    ++checks;
    if (actual == expected)
        return;
    std::fprintf(stderr, "cast4 FAIL phase=%s line=%d expr=%s actual=%08lx expected=%08lx\n",
                 phase, line, expr, static_cast<unsigned long>(actual), static_cast<unsigned long>(expected));
    std::exit(1);
}
#define EXPECT(expr, hr) expect((expr), (hr), #expr, __LINE__)
#define OK(expr) EXPECT((expr), S_OK)
#define REQUIRE(expr) EXPECT((expr) ? S_OK : E_FAIL, S_OK)

template <typename T, typename U>
ComPtr<T> query(U *from) {
    ComPtr<T> result;
    OK(from->QueryInterface(IID_PPV_ARGS(&result)));
    REQUIRE(result.Get());
    return result;
}

template <typename Call>
void unsupported(Call call) {
    int sentinel;
    void *out = &sentinel;
    EXPECT(call(&out), E_NOINTERFACE);
    REQUIRE(out == nullptr);
}

// Check identity through each inherited interface. Only IUnknown has the
// pointer-identity guarantee. The returned reference survives the caller's.
template <typename Base, typename Extended, typename Wrong, typename Input>
ComPtr<Extended> inspect(ID3D12Device *device, Input *input) {
    REQUIRE(input);
    auto base = query<Base>(input);
    auto ext = query<Extended>(base.Get());
    auto back = query<Base>(ext.Get());
    auto pageable = query<ID3D12Pageable>(back.Get());
    auto child = query<ID3D12DeviceChild>(pageable.Get());
    auto object = query<ID3D12Object>(child.Get());
    auto again = query<Extended>(object.Get());
    auto identity = query<IUnknown>(input);
    for (IUnknown *p : std::array<IUnknown *, 7>{
             base.Get(), ext.Get(), back.Get(), pageable.Get(), child.Get(), object.Get(), again.Get()})
        REQUIRE(query<IUnknown>(p).Get() == identity.Get());

    ComPtr<ID3D12Device> owner;
    OK(ext->GetDevice(IID_PPV_ARGS(&owner)));
    REQUIRE(owner.Get() && query<IUnknown>(owner.Get()).Get() == query<IUnknown>(device).Get());
    EXPECT(ext->QueryInterface(__uuidof(Base), nullptr), E_POINTER);
    unsupported([&](void **out) { return ext->QueryInterface(__uuidof(Wrong), out); });

    // No protected session is created or passed to any API.
    int sentinel;
    void *session = &sentinel;
    EXPECT(ext->GetProtectedResourceSession(__uuidof(ID3D12ProtectedResourceSession), &session),
           DXGI_ERROR_NOT_FOUND);
    REQUIRE(session == nullptr);
    EXPECT(again->GetProtectedResourceSession(__uuidof(ID3D12ProtectedResourceSession), nullptr),
           DXGI_ERROR_NOT_FOUND);
    session = &sentinel;
    EXPECT(ext->GetProtectedResourceSession(__uuidof(IUnknown), &session), DXGI_ERROR_NOT_FOUND);
    REQUIRE(session == nullptr);
    ++objects;
    return ext;
}

// One object created through the base IID, one through the extended IID.
// Exercise the new vtable directly before performing any QueryInterface.
template <typename Base, typename Extended, typename Wrong, typename Create, typename Verify>
ComPtr<Extended> exercise(ID3D12Device *d, Create create, Verify verify) {
    EXPECT(create(__uuidof(Extended), nullptr), S_FALSE);
    unsupported([&](void **out) { return create(__uuidof(Wrong), out); });

    ComPtr<Base> legacy;
    OK(create(IID_PPV_ARGS(&legacy)));
    auto upgraded = inspect<Base, Extended, Wrong>(d, legacy.Get());
    legacy.Reset();
    verify(upgraded.Get());
    upgraded.Reset();

    ComPtr<Extended> direct;
    OK(create(IID_PPV_ARGS(&direct)));
    REQUIRE(direct.Get());
    verify(direct.Get());
    EXPECT(direct->GetProtectedResourceSession(__uuidof(ID3D12ProtectedResourceSession), nullptr),
           DXGI_ERROR_NOT_FOUND);
    auto result = inspect<Base, Extended, Wrong>(d, direct.Get());
    direct.Reset();
    verify(result.Get());
    return result;
}

D3D12_HEAP_PROPERTIES properties(D3D12_HEAP_TYPE type) {
    D3D12_HEAP_PROPERTIES p{};
    p.Type = type;
    p.CreationNodeMask = p.VisibleNodeMask = 1;
    return p;
}

ComPtr<ID3D12Heap1> heap(ID3D12Device4 *d, D3D12_HEAP_FLAGS flags) {
    D3D12_HEAP_DESC desc{};
    desc.Properties = properties(D3D12_HEAP_TYPE_DEFAULT);
    desc.Flags = flags;
    desc.SizeInBytes = 1024 * 1024;
    desc.Alignment = D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT;
    return exercise<ID3D12Heap, ID3D12Heap1, ID3D12Resource1>(d, [&](REFIID iid, void **out) {
        return device4 ? d->CreateHeap1(&desc, nullptr, iid, out) : d->CreateHeap(&desc, iid, out);
    }, [&](ID3D12Heap1 *h) {
        const auto got = h->GetDesc();
        REQUIRE(got.SizeInBytes == desc.SizeInBytes && got.Alignment == desc.Alignment);
        REQUIRE(got.Properties.Type == desc.Properties.Type && got.Flags == flags);
    });
}

ComPtr<ID3D12Resource1> resource(ID3D12Device4 *d, D3D12_HEAP_TYPE type, D3D12_RESOURCE_DESC desc,
                               D3D12_RESOURCE_STATES initial, ID3D12Heap1 *place = nullptr) {
    const auto props = properties(type);
    return exercise<ID3D12Resource, ID3D12Resource1, ID3D12Heap1>(d, [&](REFIID iid, void **out) {
        if (place)
            return d->CreatePlacedResource(place, D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT,
                                           &desc, initial, nullptr, iid, out);
        if (device4)
            return d->CreateCommittedResource1(&props, D3D12_HEAP_FLAG_NONE, &desc, initial,
                                                nullptr, nullptr, iid, out);
        return d->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &desc, initial, nullptr, iid, out);
    }, [&](ID3D12Resource1 *r) {
        const auto got = r->GetDesc();
        REQUIRE(got.Dimension == desc.Dimension && got.Format == desc.Format);
        REQUIRE(got.Width == desc.Width && got.Height == desc.Height && got.DepthOrArraySize == desc.DepthOrArraySize);
        REQUIRE(got.MipLevels == desc.MipLevels && got.Layout == desc.Layout);
        REQUIRE((r->GetGPUVirtualAddress() != 0) == (desc.Dimension == D3D12_RESOURCE_DIMENSION_BUFFER));
        D3D12_HEAP_PROPERTIES p{};
        D3D12_HEAP_FLAGS flags{};
        OK(r->GetHeapProperties(&p, &flags));
        REQUIRE(p.Type == type && !(flags & D3D12_HEAP_FLAG_HARDWARE_PROTECTED));
        if (place)
            REQUIRE(flags == place->GetDesc().Flags);
    });
}

constexpr UINT pitch = 256, rows = 16, bytes = pitch * rows;
D3D12_RESOURCE_DESC description(bool image) {
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = image ? D3D12_RESOURCE_DIMENSION_TEXTURE2D : D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = image ? pitch / 4 : bytes;
    desc.Height = image ? rows : 1;
    desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
    desc.Format = image ? DXGI_FORMAT_R8G8B8A8_UNORM : DXGI_FORMAT_UNKNOWN;
    desc.Layout = image ? D3D12_TEXTURE_LAYOUT_UNKNOWN : D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return desc;
}

void transfer(ID3D12Device4 *d, ID3D12Resource1 *upload, ID3D12Resource1 *buffer,
              ID3D12Resource1 *image, ID3D12Resource1 *readback, bool placed, unsigned seed) {
    std::array<unsigned char, bytes> pattern{};
    for (unsigned i = 0; i < bytes; ++i)
        pattern[i] = static_cast<unsigned char>((i * 53) ^ (i >> 5) ^ (seed * 97));
    void *mapped = nullptr;
    const D3D12_RANGE none{}, all{0, bytes};
    OK(upload->Map(0, &none, &mapped));
    REQUIRE(mapped);
    std::memcpy(mapped, pattern.data(), bytes);
    upload->Unmap(0, &all);

    // The new public slot precedes DXMT's internal view methods. Exercise both
    // implementations of the first internal method through the public device.
    ComPtr<ID3D12DescriptorHeap> views;
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    hd.NumDescriptors = 2;
    OK(d->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&views)));
    auto handle = views->GetCPUDescriptorHandleForHeapStart();
    REQUIRE(handle.ptr);
    D3D12_SHADER_RESOURCE_VIEW_DESC srv{};
    srv.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
    srv.Format = DXGI_FORMAT_UNKNOWN;
    srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    srv.Buffer.StructureByteStride = 4;
    srv.Buffer.NumElements = bytes / 4;
    d->CreateShaderResourceView(buffer, &srv, handle);
    handle.ptr += d->GetDescriptorHandleIncrementSize(hd.Type);
    d->CreateShaderResourceView(image, nullptr, handle);

    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC qd{};
    qd.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(d->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(qd.Type, IID_PPV_ARGS(&allocator)));
    OK(d->CreateCommandList(0, qd.Type, allocator.Get(), nullptr, IID_PPV_ARGS(&list)));
    OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));

    const auto to_source = [&](ID3D12Resource *r) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition.pResource = r;
        b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST;
        b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
        list->ResourceBarrier(1, &b);
    };
    if (placed) {
        D3D12_RESOURCE_BARRIER activate[2]{};
        activate[0].Type = activate[1].Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
        activate[0].Aliasing.pResourceAfter = buffer;
        activate[1].Aliasing.pResourceAfter = image;
        list->ResourceBarrier(2, activate);
    }
    list->CopyBufferRegion(buffer, 0, upload, 0, bytes);
    to_source(buffer);
    D3D12_TEXTURE_COPY_LOCATION linear{}, tex{};
    linear.pResource = buffer;
    linear.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    linear.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, pitch / 4, rows, 1, pitch};
    tex.pResource = image;
    tex.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    tex.SubresourceIndex = 0;
    list->CopyTextureRegion(&tex, 0, 0, 0, &linear, nullptr);
    to_source(image);
    linear.pResource = readback;
    list->CopyTextureRegion(&linear, 0, 0, 0, &tex, nullptr);
    OK(list->Close());
    ID3D12CommandList *lists[] = {list.Get()};
    queue->ExecuteCommandLists(1, lists);
    OK(queue->Signal(fence.Get(), 1));
    const auto started = GetTickCount64();
    while (fence->GetCompletedValue() == 0 && GetTickCount64() - started < 15000)
        Sleep(1);
    REQUIRE(fence->GetCompletedValue() == 1);
    OK(d->GetDeviceRemovedReason());
    mapped = nullptr;
    OK(readback->Map(0, &all, &mapped));
    REQUIRE(mapped);
    const bool equal = std::memcmp(mapped, pattern.data(), bytes) == 0;
    readback->Unmap(0, &none);
    REQUIRE(equal);
    std::printf("cast4 OK phase=%s verified_bytes=%u\n", phase, bytes);
}

void run(ID3D12Device4 *d, bool extended) {
    device4 = extended;
    std::printf("cast4 begin creators=%s\n", device4 ? "Device4" : "base");
    phase = "upload";
    auto upload = resource(d, D3D12_HEAP_TYPE_UPLOAD, description(false), D3D12_RESOURCE_STATE_GENERIC_READ);
    phase = "readback";
    auto readback = resource(d, D3D12_HEAP_TYPE_READBACK, description(false), D3D12_RESOURCE_STATE_COPY_DEST);
    phase = "committed buffer";
    auto buf = resource(d, D3D12_HEAP_TYPE_DEFAULT, description(false), D3D12_RESOURCE_STATE_COPY_DEST);
    phase = "committed texture";
    auto tex = resource(d, D3D12_HEAP_TYPE_DEFAULT, description(true), D3D12_RESOURCE_STATE_COPY_DEST);
    phase = "committed copy";
    transfer(d, upload.Get(), buf.Get(), tex.Get(), readback.Get(), false, device4 ? 3 : 1);
    phase = "buffer heap";
    auto hb = heap(d, D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS);
    phase = "texture heap";
    auto ht = heap(d, D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES);
    phase = "placed buffer";
    auto placed_buf = resource(d, D3D12_HEAP_TYPE_DEFAULT, description(false), D3D12_RESOURCE_STATE_COPY_DEST, hb.Get());
    phase = "placed texture";
    auto placed_tex = resource(d, D3D12_HEAP_TYPE_DEFAULT, description(true), D3D12_RESOURCE_STATE_COPY_DEST, ht.Get());
    phase = "placed copy";
    transfer(d, upload.Get(), placed_buf.Get(), placed_tex.Get(), readback.Get(), true, device4 ? 4 : 2);
}

int main(int argc, char **argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc > 2 || (argc == 2 && std::strcmp(argv[1], "--base-only") != 0)) {
        std::fprintf(stderr, "Usage: cast4.exe [--base-only]\n");
        return 2;
    }
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device4> device;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0, &adapter));
    DXGI_ADAPTER_DESC1 desc{};
    OK(adapter->GetDesc1(&desc));
    REQUIRE(!(desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE));
    std::printf("cast4 hardware adapter=0 vendor=%04x device=%04x\n", desc.VendorId, desc.DeviceId);
    OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    run(device.Get(), false);
    if (argc == 1)
        run(device.Get(), true);
    REQUIRE(objects == (argc == 1 ? 32u : 16u));
    std::printf("cast4 PASS checks=%u objects=%u transfers=%u verified_bytes=%u\n",
                checks, objects, objects / 8, objects / 8 * bytes);
    return 0;
}
