// Raw texture copies must preserve bits even when shader arithmetic would
// canonicalize them. In particular R11G11B10 has many distinct NaN payloads.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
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
            // Distinct bytes make swapped UINT input bindings observable.
            if (layout.format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB) value ^= 0x96a5;
            if (layout.format == DXGI_FORMAT_R8_UNORM) value ^= 0x3c;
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
    HANDLE done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    require(done != nullptr, "event");
    auto submit = [&](UINT ticket) {
        OK(list->Close());
        ID3D12CommandList *lists[] = {list.Get()};
        queue->ExecuteCommandLists(1, lists);
        OK(queue->Signal(fence.Get(), ticket));
        OK(fence->SetEventOnCompletion(ticket, done));
        require(WaitForSingleObject(done, 30000) == WAIT_OBJECT_0 &&
                fence->GetCompletedValue() == ticket, "fence");
        OK(device->GetDeviceRemovedReason());
    };
    submit(1);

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

    // Fully typed RT allocations above must also be readable through a UINT
    // view when OPTIONS3 advertises casting. Create the views after first use.
    D3D12_FEATURE_DATA_D3D12_OPTIONS3 options{};
    OK(device->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS3, &options, sizeof(options)));
    require(options.CastingFullyTypedFormatSupported, "fully typed views unsupported");
    constexpr UINT inputIndex[] = {4, 5, 8};
    static_assert(cases[4].format == DXGI_FORMAT_R8G8B8A8_UNORM &&
                  cases[5].format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB &&
                  cases[8].format == DXGI_FORMAT_R8_UNORM && h == 128 && w % 8 == 0);
    constexpr UINT pitch = w * 4 * sizeof(UINT), resultBytes = 3 * h * pitch;
    static_assert(pitch % D3D12_TEXTURE_DATA_PITCH_ALIGNMENT == 0);
    constexpr auto uav = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
    constexpr auto src = D3D12_RESOURCE_STATE_COPY_SOURCE;
    constexpr auto read = D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;
    desc.Height = 3 * h;
    desc.Format = DXGI_FORMAT_R32G32B32A32_UINT;
    desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    auto result = create(D3D12_HEAP_TYPE_DEFAULT, desc, uav);
    D3D12_RESOURCE_DESC buf{};
    buf.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    buf.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    buf.Width = resultBytes;
    buf.Height = buf.DepthOrArraySize = buf.MipLevels = buf.SampleDesc.Count = 1;
    auto castDown = create(D3D12_HEAP_TYPE_READBACK, buf, D3D12_RESOURCE_STATE_COPY_DEST);

    ComPtr<ID3D12DescriptorHeap> heap;
    D3D12_DESCRIPTOR_HEAP_DESC hd{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 4,
                                   D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
    OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&heap)));
    auto handle = heap->GetCPUDescriptorHandleForHeapStart();
    for (UINT index : inputIndex) {
        D3D12_SHADER_RESOURCE_VIEW_DESC view{};
        view.Format = cases[index].bytes == 1 ? DXGI_FORMAT_R8_UINT : DXGI_FORMAT_R8G8B8A8_UINT;
        view.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        view.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        view.Texture2D.MipLevels = 1;
        device->CreateShaderResourceView(textures[index].Get(), &view, handle);
        handle.ptr += device->GetDescriptorHandleIncrementSize(hd.Type);
    }
    D3D12_UNORDERED_ACCESS_VIEW_DESC dst{};
    dst.Format = desc.Format;
    dst.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
    device->CreateUnorderedAccessView(result.Get(), nullptr, &dst, handle);

    D3D12_DESCRIPTOR_RANGE ranges[] = {{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 3, 0, 0, 0},
                                       {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 3}};
    D3D12_ROOT_PARAMETER param{};
    param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    param.DescriptorTable = {2, ranges};
    D3D12_ROOT_SIGNATURE_DESC sig{};
    sig.NumParameters = 1;
    sig.pParameters = &param;
    ComPtr<ID3DBlob> blob, code, errors;
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pso;
    OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    constexpr char shader[] = R"(
Texture2D<uint4> linearRT : register(t0);
Texture2D<uint4> srgbRT : register(t1);
Texture2D<uint> redRT : register(t2);
RWTexture2D<uint4> outputRT : register(u0);
[numthreads(8,8,1)]
void main(uint3 tid : SV_DispatchThreadID) {
    int3 p = int3(tid.xy, 0);
    outputRT[tid.xy] = linearRT.Load(p);
    outputRT[tid.xy + uint2(0,128)] = srgbRT.Load(p);
    outputRT[tid.xy + uint2(0,256)] = uint4(redRT.Load(p), 7, 139, 253);
}
)";
    HRESULT hr = D3DCompile(shader, sizeof(shader)-1, nullptr, nullptr, nullptr, "main", "cs_5_0",
                            0, 0, &code, &errors);
    if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()),
                             static_cast<const char *>(errors->GetBufferPointer()));
    OK(hr);
    D3D12_COMPUTE_PIPELINE_STATE_DESC compute{};
    compute.pRootSignature = root.Get();
    compute.CS = {code->GetBufferPointer(), code->GetBufferSize()};
    OK(device->CreateComputePipelineState(&compute, IID_PPV_ARGS(&pso)));

    OK(alloc->Reset());
    OK(list->Reset(alloc.Get(), pso.Get()));
    auto change = [&](ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {r, 0, from, to};
        list->ResourceBarrier(1, &b);
    };
    for (UINT i : inputIndex) change(textures[i].Get(), src, read);
    ID3D12DescriptorHeap *heaps[] = {heap.Get()};
    list->SetDescriptorHeaps(1, heaps);
    list->SetComputeRootSignature(root.Get());
    list->SetComputeRootDescriptorTable(0, heap->GetGPUDescriptorHandleForHeapStart());
    list->Dispatch(w / 8, h / 8, 1);
    for (UINT i : inputIndex) change(textures[i].Get(), read, src);
    change(result.Get(), uav, src);
    D3D12_TEXTURE_COPY_LOCATION image{}, host{};
    image.pResource = result.Get();
    image.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    host.pResource = castDown.Get();
    host.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    host.PlacedFootprint = {0, {desc.Format, w, 3*h, 1, pitch}};
    list->CopyTextureRegion(&host, 0, 0, 0, &image, nullptr);
    change(result.Get(), src, uav);
    submit(2);
    CloseHandle(done);

    const D3D12_RANGE full{0, resultBytes};
    out = nullptr;
    OK(castDown->Map(0, &full, &out));
    require(out != nullptr, "integer view readback");
    const auto *words = static_cast<const UINT *>(out);
    constexpr UINT tags[] = {0, 7, 139, 253};
    for (UINT index : inputIndex) {
        const Layout layout = cases[index];
        fill(expected.data(), layout);
        for (UINT i = 0; i < pixels; ++i) for (UINT c = 0; c < 4; ++c) {
            UINT want = c < layout.bytes ? expected[i * layout.bytes + c] : tags[c];
            UINT got = *words++;
            if (got != want) {
                std::fprintf(stderr, "FAIL color-cast format=%u pixel=%u lane=%u expected=%u got=%u\n",
                             UINT(layout.format), i, c, want, got);
                castDown->Unmap(0, &none);
                return 1;
            }
        }
    }
    castDown->Unmap(0, &none);
    std::printf("PASS color-copy formats=%u pixels=%u casts=3 cast_pixels=%u\n", count, count * pixels, 3 * pixels);
}
