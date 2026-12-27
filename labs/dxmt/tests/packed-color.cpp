// R11G11B10_FLOAT targets may lose the viewable Metal layout. Try to observe it.
// Raw copies must keep every NaN payload. A shader write may use any payload.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
using Words = std::vector<UINT>;

static void require(bool ok, const char *what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL packed-color %s\n", what);
        std::exit(1);
    }
}
#define OK(call) require(SUCCEEDED(call), #call)

constexpr UINT w = 512, h = 128, pixels = w * h, pitch = w * 4, slots = 24;
constexpr auto RT = D3D12_RESOURCE_STATE_RENDER_TARGET;
constexpr auto SRC = D3D12_RESOURCE_STATE_COPY_SOURCE;
constexpr auto DST = D3D12_RESOURCE_STATE_COPY_DEST;
constexpr auto UAV = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
constexpr auto READ = D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;
constexpr auto PACKED = DXGI_FORMAT_R11G11B10_FLOAT;

// Shared by the CPU reference and the shaders. A third of the words contain NaNs.
static UINT word(UINT i, UINT seed) {
    if (seed == 1 && i < 2048) return i | (2047 - i) << 11 | (i & 1023) << 22;
    UINT v = i * 2654435761u + seed * 40503u;
    v ^= v >> 15; v *= 2246822519u; v ^= v >> 13;
    if (i % 6 == 0) v |= 0x7c0;
    if (i % 6 == 3) v |= 0xf8000000u;
    return v;
}
static UINT finite(UINT i, UINT seed) { return word(i, seed) & 0x7fdffbffu; }
static UINT plain(UINT v) {
    auto c = [](UINT bits, UINT m) { return bits > 31u << m ? 63u << (m - 1) : bits; };
    return c(v & 2047, 6) | c(v >> 11 & 2047, 6) << 11 | c(v >> 22, 5) << 22;
}

struct Rig {
    ComPtr<ID3D12Device> device;
    ComPtr<ID3D12CommandQueue> queue, side;
    ComPtr<ID3D12Fence> fence;
    ComPtr<ID3D12DescriptorHeap> shader, cpu, rtv, dsv;
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> draw, depthDraw, add, store, load;
    ComPtr<ID3D12Resource> depth;
    std::vector<ComPtr<IUnknown>> keep;
    HANDLE done = nullptr;
    UINT64 ticket = 0;
    UINT srvStep = 0, rtvStep = 0;
    UINT64 hash = 14695981039346656037ull, checked = 0;

    struct List {
        ComPtr<ID3D12CommandAllocator> alloc;
        ComPtr<ID3D12GraphicsCommandList> list;
        ID3D12GraphicsCommandList *operator->() const { return list.Get(); }
    };

    ComPtr<ID3DBlob> compile(const char *source, const char *entry, const char *profile) {
        ComPtr<ID3DBlob> code, errors;
        HRESULT hr = D3DCompile(source, std::strlen(source), nullptr, nullptr, nullptr, entry, profile, 0, 0, &code, &errors);
        if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()), (const char *)errors->GetBufferPointer());
        OK(hr);
        return code;
    }

    Rig() {
        ComPtr<IDXGIFactory1> factory;
        ComPtr<IDXGIAdapter1> adapter;
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        OK(factory->EnumAdapters1(0, &adapter));
        OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
        D3D12_COMMAND_QUEUE_DESC q{};
        OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
        done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        D3D12_DESCRIPTOR_HEAP_DESC hd{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 2 * slots, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&shader)));
        hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&cpu)));
        hd = {D3D12_DESCRIPTOR_HEAP_TYPE_RTV, slots, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&rtv)));
        hd = {D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&dsv)));
        srvStep = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        rtvStep = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);

        D3D12_DESCRIPTOR_RANGE srv{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0}, uav{D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 0};
        D3D12_ROOT_PARAMETER p[4]{};
        p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        p[0].Constants = {0, 0, 4};
        p[1].DescriptorTable = {1, &srv};
        p[2].DescriptorTable = {1, &uav};
        p[3].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        p[3].Descriptor = {1, 0};
        D3D12_ROOT_SIGNATURE_DESC sig{};
        sig.NumParameters = 4;
        sig.pParameters = p;
        ComPtr<ID3DBlob> blob;
        OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
        OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));

        constexpr char hlsl[] = R"(
cbuffer C : register(b0) { uint seed, keepNaN; float z, pad; };
Texture2D<float3> image : register(t0);
RWTexture2D<float3> target : register(u0);
RWStructuredBuffer<uint> result : register(u1);
uint word(uint i) {
    if (seed == 1 && i < 2048) return i | (2047 - i) << 11 | (i & 1023) << 22;
    uint v = i * 2654435761u + seed * 40503u;
    v ^= v >> 15; v *= 2246822519u; v ^= v >> 13;
    if (i % 6 == 0) v |= 0x7c0;
    if (i % 6 == 3) v |= 0xf8000000u;
    return keepNaN ? v : v & 0x7fdffbffu;
}
float channel(uint bits, uint m) {
    uint e = bits >> m, f = bits & ((1u << m) - 1);
    if (e == 31) return asfloat(0x7f800000u | f << (23 - m));
    return e ? asfloat((e + 112) << 23 | f << (23 - m)) : float(f) * (m == 6 ? 9.5367431640625e-7 : 1.9073486328125e-6);
}
float3 value(uint2 p) {
    uint v = word(p.y * 512 + p.x);
    return float3(channel(v & 2047, 6), channel(v >> 11 & 2047, 6), channel(v >> 22, 5));
}
float4 vs(uint id : SV_VertexID) : SV_Position { return float4(id == 1 ? 3 : -1, id == 2 ? 3 : -1, z, 1); }
float4 ps(float4 p : SV_Position) : SV_Target { return float4(value(uint2(p.xy)), 1); }
[numthreads(8,8,1)] void store(uint2 p : SV_DispatchThreadID) { target[p] = value(p); }
[numthreads(8,8,1)] void load(uint2 p : SV_DispatchThreadID) {
    uint3 v = asuint(image.Load(int3(p, 0)));
    uint at = 3 * (p.y * 512 + p.x);
    result[at] = v.x; result[at + 1] = v.y; result[at + 2] = v.z;
}
)";
        auto vs = compile(hlsl, "vs", "vs_5_0"), ps = compile(hlsl, "ps", "ps_5_0");
        D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
        g.pRootSignature = root.Get();
        g.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
        g.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
        g.SampleMask = ~0u;
        g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
        g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
        g.RasterizerState.DepthClipEnable = TRUE;
        g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
        g.NumRenderTargets = 1;
        g.RTVFormats[0] = PACKED;
        g.SampleDesc.Count = 1;
        auto &blend = g.BlendState.RenderTarget[0];
        blend.RenderTargetWriteMask = 15;
        OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&draw)));
        blend = {TRUE, FALSE, D3D12_BLEND_ONE, D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_BLEND_ONE, D3D12_BLEND_ONE,
                 D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, 15};
        OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&add)));
        blend = {};
        blend.RenderTargetWriteMask = 15;
        g.DSVFormat = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
        g.DepthStencilState.DepthEnable = g.DepthStencilState.StencilEnable = TRUE;
        g.DepthStencilState.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
        g.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_LESS;
        g.DepthStencilState.StencilReadMask = g.DepthStencilState.StencilWriteMask = 255;
        g.DepthStencilState.FrontFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_DECR_SAT, D3D12_STENCIL_OP_INCR, D3D12_COMPARISON_FUNC_ALWAYS};
        g.DepthStencilState.BackFace = g.DepthStencilState.FrontFace;
        OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&depthDraw)));
        auto compute = [&](const char *name, ComPtr<ID3D12PipelineState> &pso) {
            auto cs = compile(hlsl, name, "cs_5_0");
            D3D12_COMPUTE_PIPELINE_STATE_DESC c{};
            c.pRootSignature = root.Get();
            c.CS = {cs->GetBufferPointer(), cs->GetBufferSize()};
            OK(device->CreateComputePipelineState(&c, IID_PPV_ARGS(&pso)));
        };
        compute("store", store);
        compute("load", load);
    }

    ComPtr<ID3D12Resource> buffer(D3D12_HEAP_TYPE type, UINT64 bytes, bool uav = false) {
        D3D12_HEAP_PROPERTIES heap{type, {}, {}, 1, 1};
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        d.Width = bytes;
        d.Height = d.DepthOrArraySize = d.MipLevels = d.SampleDesc.Count = 1;
        d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        if (uav) d.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        ComPtr<ID3D12Resource> r;
        OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, type == D3D12_HEAP_TYPE_UPLOAD ?
            D3D12_RESOURCE_STATE_GENERIC_READ : uav ? UAV : DST, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }

    enum Kind { Target, TargetUAV, Placed, Mipped, Plain };
    ComPtr<ID3D12Resource> texture(Kind kind, D3D12_RESOURCE_STATES state, DXGI_FORMAT format = PACKED) {
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = w;
        d.Height = h;
        d.DepthOrArraySize = d.SampleDesc.Count = 1;
        d.MipLevels = kind == Mipped ? 2 : 1;
        d.Format = format;
        d.Flags = kind == Plain ? D3D12_RESOURCE_FLAG_NONE : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        if (kind == TargetUAV || kind == Placed) d.Flags |= D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        ComPtr<ID3D12Resource> r;
        if (kind == Placed) {
            auto info = device->GetResourceAllocationInfo(0, 1, &d);
            D3D12_HEAP_DESC hd{info.SizeInBytes, {D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1}, info.Alignment,
                               D3D12_HEAP_FLAG_ALLOW_ONLY_RT_DS_TEXTURES};
            ComPtr<ID3D12Heap> heap;
            OK(device->CreateHeap(&hd, IID_PPV_ARGS(&heap)));
            OK(device->CreatePlacedResource(heap.Get(), 0, &d, state, nullptr, IID_PPV_ARGS(&r)));
            keep.push_back(heap);
        } else {
            D3D12_HEAP_PROPERTIES heap{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
            OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
        }
        return r;
    }

    List begin() {
        List l;
        OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&l.alloc)));
        OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, l.alloc.Get(), nullptr, IID_PPV_ARGS(&l.list)));
        ID3D12DescriptorHeap *heaps[] = {shader.Get()};
        l->SetDescriptorHeaps(1, heaps);
        l->SetGraphicsRootSignature(root.Get());
        l->SetComputeRootSignature(root.Get());
        l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        D3D12_VIEWPORT view{0, 0, float(w), float(h), 0, 1};
        l->RSSetViewports(1, &view);
        return l;
    }
    void run(std::vector<ID3D12CommandList *> lists, ID3D12CommandQueue *on = nullptr) {
        (on ? on : queue.Get())->ExecuteCommandLists(UINT(lists.size()), lists.data());
    }
    void wait() {
        OK(queue->Signal(fence.Get(), ++ticket));
        OK(fence->SetEventOnCompletion(ticket, done));
        require(WaitForSingleObject(done, 30000) == WAIT_OBJECT_0, "fence");
        OK(device->GetDeviceRemovedReason());
    }
    void finish(List &l) {
        OK(l->Close());
        run({l.list.Get()});
        wait();
    }

    static void change(List &l, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
        l->ResourceBarrier(1, &b);
    }
    static D3D12_TEXTURE_COPY_LOCATION image(ID3D12Resource *r) {
        D3D12_TEXTURE_COPY_LOCATION at{};
        at.pResource = r;
        at.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        return at;
    }
    static D3D12_TEXTURE_COPY_LOCATION linear(ID3D12Resource *r, DXGI_FORMAT format = PACKED) {
        D3D12_TEXTURE_COPY_LOCATION at{};
        at.pResource = r;
        at.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        at.PlacedFootprint = {0, {format, w, h, 1, format == DXGI_FORMAT_R8_TYPELESS ? w : pitch}};
        return at;
    }
    ComPtr<ID3D12Resource> upload(UINT seed) {
        auto b = buffer(D3D12_HEAP_TYPE_UPLOAD, pixels * 4);
        fill(b.Get(), seed);
        return b;
    }
    static void fill(ID3D12Resource *b, UINT seed) {
        void *p = nullptr;
        D3D12_RANGE none{};
        OK(b->Map(0, &none, &p));
        for (UINT i = 0; i < pixels; ++i) static_cast<UINT *>(p)[i] = word(i, seed);
        b->Unmap(0, nullptr);
    }
    static void put(List &l, ID3D12Resource *dst, ID3D12Resource *up, const D3D12_BOX *box = nullptr) {
        auto to = image(dst), from = linear(up);
        l->CopyTextureRegion(&to, box ? box->left : 0, box ? box->top : 0, 0, &from, box);
    }
    static void get(List &l, ID3D12Resource *down, ID3D12Resource *src) {
        auto to = linear(down), from = image(src);
        l->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    }
    static Words read(ID3D12Resource *b, UINT count = pixels) {
        void *p = nullptr;
        D3D12_RANGE all{0, count * sizeof(UINT)}, none{};
        OK(b->Map(0, &all, &p));
        Words v(static_cast<UINT *>(p), static_cast<UINT *>(p) + count);
        b->Unmap(0, &none);
        return v;
    }

    D3D12_CPU_DESCRIPTOR_HANDLE target(ID3D12Resource *r, UINT slot) {
        auto at = rtv->GetCPUDescriptorHandleForHeapStart();
        at.ptr += slot * rtvStep;
        device->CreateRenderTargetView(r, nullptr, at);
        return at;
    }
    D3D12_GPU_DESCRIPTOR_HANDLE view(ID3D12Resource *r, UINT slot, bool uav) {
        auto at = shader->GetCPUDescriptorHandleForHeapStart();
        auto gpu = shader->GetGPUDescriptorHandleForHeapStart();
        auto host = cpu->GetCPUDescriptorHandleForHeapStart();
        slot = 2 * slot + uav;
        at.ptr += slot * srvStep;
        host.ptr += slot * srvStep;
        gpu.ptr += slot * srvStep;
        if (uav) {
            device->CreateUnorderedAccessView(r, nullptr, nullptr, at);
            device->CreateUnorderedAccessView(r, nullptr, nullptr, host);
        } else
            device->CreateShaderResourceView(r, nullptr, at);
        return gpu;
    }
    D3D12_CPU_DESCRIPTOR_HANDLE host(UINT slot) {
        auto at = cpu->GetCPUDescriptorHandleForHeapStart();
        at.ptr += (2 * slot + 1) * srvStep;
        return at;
    }
    void paint(List &l, D3D12_CPU_DESCRIPTOR_HANDLE at, ID3D12PipelineState *pso, UINT seed, bool nan, D3D12_RECT rect,
               const D3D12_CPU_DESCRIPTOR_HANDLE *ds = nullptr, float z = 0.5f) {
        l->OMSetRenderTargets(1, &at, FALSE, ds);
        l->SetPipelineState(pso);
        l->RSSetScissorRects(1, &rect);
        UINT constants[4] = {seed, nan, 0, 0};
        std::memcpy(&constants[2], &z, 4);
        l->SetGraphicsRoot32BitConstants(0, 4, constants, 0);
        l->DrawInstanced(3, 1, 0, 0);
    }

    // exact: every bit is specified. Otherwise a NaN only has to stay a NaN.
    void same(const char *name, const Words &got, const std::function<std::pair<UINT, bool>(UINT, UINT)> &want) {
        for (UINT i = 0; i < pixels; ++i) {
            const auto [value, exact] = want(i % w, i / w);
            const UINT a = exact ? got[i] : plain(got[i]), b = exact ? value : plain(value);
            if (a != b) {
                std::fprintf(stderr, "FAIL packed-color %s x=%u y=%u want=%08x got=%08x exact=%u\n",
                             name, i % w, i / w, b, a, unsigned(exact));
                std::exit(1);
            }
            hash = (hash ^ a) * 1099511628211ull;
        }
        checked += pixels;
        std::printf("OK %s\n", name);
    }
};

static bool in(const D3D12_RECT &r, UINT x, UINT y) {
    return LONG(x) >= r.left && LONG(x) < r.right && LONG(y) >= r.top && LONG(y) < r.bottom;
}

// Without its merge pipeline the driver keeps the viewable layout for this device.
static void functional(bool fallback) {
    Rig g;
    auto down = [&](UINT words = pixels) { return g.buffer(D3D12_HEAP_TYPE_READBACK, words * 4ull); };
    UINT next = 0;
    auto slot = [&] { require(next < slots, "descriptor slots"); return next++; };

    // Raw round trips for every allocation pattern, eligible or not.
    for (auto [kind, name] : {std::pair{Rig::Target, "copy-target"}, {Rig::TargetUAV, "copy-uav"},
                              {Rig::Placed, "copy-placed"}, {Rig::Mipped, "copy-mips"}, {Rig::Plain, "copy-plain"}}) {
        auto t = g.texture(kind, DST), up = g.upload(1), out = down();
        auto l = g.begin();
        g.put(l, t.Get(), up.Get());
        g.change(l, t.Get(), DST, SRC);
        g.get(l, out.Get(), t.Get());
        g.finish(l);
        g.same(name, g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 1), true}; });
    }

    // Payloads pass through chains of targets, in and out of an ordinary texture.
    {
        auto a = g.texture(Rig::TargetUAV, DST), b = g.texture(Rig::Target, DST), c = g.texture(Rig::Placed, DST),
             d = g.texture(Rig::TargetUAV, DST), up = g.upload(2), low = g.upload(3), out = down(), mid = down();
        auto l = g.begin();
        g.put(l, d.Get(), low.Get());
        g.put(l, a.Get(), up.Get());
        g.change(l, a.Get(), DST, SRC);
        l->CopyResource(b.Get(), a.Get());
        g.change(l, b.Get(), DST, SRC);
        l->CopyResource(c.Get(), b.Get());
        g.change(l, c.Get(), DST, SRC);
        const D3D12_BOX box{33, 5, 0, 301, 97, 1};
        auto from = g.image(c.Get()), to = g.image(d.Get());
        l->CopyTextureRegion(&to, 64, 17, 0, &from, &box);
        g.change(l, d.Get(), DST, SRC);
        g.get(l, out.Get(), d.Get());
        g.get(l, mid.Get(), b.Get());
        g.finish(l);
        g.same("chain-box", g.read(out.Get()), [](UINT x, UINT y) {
            const bool moved = x >= 64 && x < 64 + 268 && y >= 17 && y < 17 + 92;
            return std::pair{moved ? word((y - 12) * w + x - 31, 2) : word(y * w + x, 3), true};
        });
        g.same("chain-middle", g.read(mid.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 2), true}; });
    }

    // Shader writes after a raw copy. Kept words must not hide them, whether
    // they arrive by scissored draw, UAV or an equal value with fresh NaNs.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(4), out = down(), mixed = down(), again = down();
        const UINT s = slot();
        auto rt = g.target(t.Get(), s);
        auto uav = g.view(t.Get(), s, true);
        const D3D12_RECT part{37, 11, 290, 99}, box{200, 50, 400, 120};
        auto l = g.begin();
        g.put(l, t.Get(), up.Get());
        g.change(l, t.Get(), DST, RT);
        g.paint(l, rt, g.draw.Get(), 5, false, part);
        g.change(l, t.Get(), RT, SRC);
        g.get(l, out.Get(), t.Get());
        g.change(l, t.Get(), SRC, DST);
        const D3D12_BOX copy{200, 50, 0, 400, 120, 1};
        g.put(l, t.Get(), up.Get(), &copy);
        g.change(l, t.Get(), DST, SRC);
        g.get(l, mixed.Get(), t.Get());
        g.change(l, t.Get(), SRC, UAV);
        l->SetPipelineState(g.store.Get());
        const UINT constants[4] = {4, 1, 0, 0};
        l->SetComputeRoot32BitConstants(0, 4, constants, 0);
        l->SetComputeRootDescriptorTable(2, uav);
        l->Dispatch(w / 16, h / 8, 1);
        g.change(l, t.Get(), UAV, SRC);
        g.get(l, again.Get(), t.Get());
        g.finish(l);
        auto first = [=](UINT x, UINT y) {
            const UINT i = y * w + x;
            // The viewable layout loses payloads here. Loading and storing a
            // tile rewrites the NaNs of pixels that no draw has touched.
            return in(part, x, y) ? std::pair{finite(i, 5), true} : std::pair{word(i, 4), false};
        };
        auto second = [=](UINT x, UINT y) { return in(box, x, y) ? std::pair{word(y * w + x, 4), true} : first(x, y); };
        const auto drawn = g.read(out.Get()), copied = g.read(mixed.Get());
        g.same("draw-scissor", drawn, first);
        g.same("copy-over-draw", copied, second);
        // The kept words do better than the original driver.
        if (const char *on = std::getenv("DXMT_LAB_PACKED_COLOR"); !fallback && on && !std::strcmp(on, "1"))
            for (UINT i = 0; i < pixels; ++i)
                require(drawn[i] == first(i % w, i / w).first && copied[i] == second(i % w, i / w).first, "kept payloads");
        g.same("uav-over-copy", g.read(again.Get()), [=](UINT x, UINT y) {
            return x < w / 2 ? std::pair{word(y * w + x, 4), false} : second(x, y);
        });
    }

    // Both kinds of UAV clear, with rectangles, then an RTV clear and blending.
    {
        auto t = g.texture(Rig::TargetUAV, UAV), out = down(), after = down();
        const UINT s = slot();
        auto rt = g.target(t.Get(), s);
        auto uav = g.view(t.Get(), s, true);
        const UINT raw[4] = {0x7ea, 0xffff0000u | 0x7d5, 0x3e1, 9}, ordinary[4] = {0x001, 0x7c0, 0x3df, 0};
        const D3D12_RECT rects[] = {{3, 4, 77, 50}, {100, 0, 512, 9}, {60, 40, 90, 128}}, side{256, 64, 512, 128}, blend{0, 100, 512, 128};
        const float zero[4] = {}, half[4] = {0.5f, 2, 1.25f, 1};
        auto l = g.begin();
        l->ClearUnorderedAccessViewFloat(uav, g.host(s), t.Get(), zero, 0, nullptr);
        l->ClearUnorderedAccessViewUint(uav, g.host(s), t.Get(), raw, 3, rects);
        l->ClearUnorderedAccessViewUint(uav, g.host(s), t.Get(), ordinary, 1, &side);
        g.change(l, t.Get(), UAV, SRC);
        g.get(l, out.Get(), t.Get());
        g.change(l, t.Get(), SRC, RT);
        l->ClearRenderTargetView(rt, half, 0, nullptr);
        g.paint(l, rt, g.draw.Get(), 6, false, {0, 0, 512, 20});
        for (int k = 0; k < 2; ++k) g.paint(l, rt, g.add.Get(), 1, true, blend);
        g.change(l, t.Get(), RT, SRC);
        g.get(l, after.Get(), t.Get());
        g.finish(l);
        g.same("clear-uint", g.read(out.Get()), [&](UINT x, UINT y) {
            if (in(side, x, y)) return std::pair{0x001u | 0x7c0u << 11 | 0x3dfu << 22, true};
            const bool hit = in(rects[0], x, y) || in(rects[1], x, y) || in(rects[2], x, y);
            return std::pair{hit ? 0x7eau | 0x7d5u << 11 | 0x3e1u << 22 : 0u, true};
        });
        // Clear values are exact. Blending is checked between the two arms by hash.
        const auto got = g.read(after.Get());
        g.same("clear-target", got, [&](UINT x, UINT y) {
            if (y < 20) return std::pair{finite(y * w + x, 6), true};
            if (y >= 100) return std::pair{got[y * w + x], false};
            return std::pair{0x380u | 0x400u << 11 | 0x1e8u << 22, true};
        });
    }

    // A multisample resolve is not a raw write, yet it replaces every kept word.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(14), out = down();
        D3D12_HEAP_PROPERTIES heap{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
        auto d = t->GetDesc();
        d.Alignment = 0;
        d.SampleDesc.Count = 4;
        d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        ComPtr<ID3D12Resource> many;
        OK(g.device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, RT, nullptr, IID_PPV_ARGS(&many)));
        auto rt = g.target(many.Get(), slot());
        const float half[4] = {0.5f, 2, 1.25f, 1}, one[4] = {1, 1, 1, 1};
        const D3D12_RECT part{70, 9, 333, 101};
        auto l = g.begin();
        g.put(l, t.Get(), up.Get());
        l->ClearRenderTargetView(rt, half, 0, nullptr);
        l->ClearRenderTargetView(rt, one, 1, &part);
        g.change(l, many.Get(), RT, D3D12_RESOURCE_STATE_RESOLVE_SOURCE);
        g.change(l, t.Get(), DST, D3D12_RESOURCE_STATE_RESOLVE_DEST);
        l->ResolveSubresource(t.Get(), 0, many.Get(), 0, PACKED);
        g.change(l, t.Get(), D3D12_RESOURCE_STATE_RESOLVE_DEST, SRC);
        g.get(l, out.Get(), t.Get());
        g.finish(l);
        g.same("resolve", g.read(out.Get()), [=](UINT x, UINT y) {
            return std::pair{in(part, x, y) ? 0x3c0u | 0x3c0u << 11 | 0x1e0u << 22 : 0x380u | 0x400u << 11 | 0x1e8u << 22, true};
        });
    }

    // A shader sees the same values whichever layout holds them.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(1), out = down(3 * pixels),
             values = g.buffer(D3D12_HEAP_TYPE_DEFAULT, 12ull * pixels, true);
        auto srv = g.view(t.Get(), slot(), false);
        auto l = g.begin();
        g.put(l, t.Get(), up.Get());
        g.change(l, t.Get(), DST, READ);
        l->SetPipelineState(g.load.Get());
        l->SetComputeRootDescriptorTable(1, srv);
        l->SetComputeRootUnorderedAccessView(3, values->GetGPUVirtualAddress());
        l->Dispatch(w / 8, h / 8, 1);
        g.change(l, values.Get(), UAV, SRC);
        l->CopyResource(out.Get(), values.Get());
        g.finish(l);
        const auto got = g.read(out.Get(), 3 * pixels);
        Words back(pixels);
        for (UINT i = 0; i < pixels; ++i) {
            auto encode = [](UINT bits, UINT m) -> UINT {
                const UINT e = bits >> 23 & 255, f = bits & 0x7fffff;
                if (e == 255) return 31u << m | (f ? 1u << (m - 1) : 0);
                if (e >= 113) return (e - 112) << m | f >> (23 - m);
                return e ? (f | 0x800000) >> (23 - m + 113 - e) : 0;
            };
            back[i] = encode(got[3 * i], 6) | encode(got[3 * i + 1], 6) << 11 | encode(got[3 * i + 2], 5) << 22;
        }
        g.same("shader-load", back, [](UINT x, UINT y) { return std::pair{word(y * w + x, 1), false}; });
    }

    // Replay a closed list. The read is recorded first, before anything could
    // know that a payload will arrive, and one submission reverses the order.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(7), out = down(), late = down();
        auto reader = g.begin();
        g.change(reader, t.Get(), DST, SRC);
        g.get(reader, out.Get(), t.Get());
        g.change(reader, t.Get(), SRC, DST);
        OK(reader->Close());
        g.run({reader.list.Get()});
        g.wait();
        auto writer = g.begin();
        g.put(writer, t.Get(), up.Get());
        OK(writer->Close());
        g.run({writer.list.Get(), reader.list.Get()});
        g.wait();
        g.same("replay-first", g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 7), true}; });
        g.fill(up.Get(), 8);
        g.run({writer.list.Get()});
        g.run({reader.list.Get()});
        g.wait();
        g.same("replay-again", g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 8), true}; });
    }

    // Two lists draw to one target, so tile joining may apply. Depth and stencil too.
    {
        auto t = g.texture(Rig::TargetUAV, RT), out = down(), out32 = down(), out8 = g.buffer(D3D12_HEAP_TYPE_READBACK, pixels);
        const UINT s = slot();
        auto rt = g.target(t.Get(), s);
        D3D12_HEAP_PROPERTIES heap{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = w;
        d.Height = h;
        d.DepthOrArraySize = d.MipLevels = d.SampleDesc.Count = 1;
        d.Format = DXGI_FORMAT_R32G8X24_TYPELESS;
        d.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
        D3D12_CLEAR_VALUE clear{DXGI_FORMAT_D32_FLOAT_S8X24_UINT, {}};
        clear.DepthStencil = {1, 7};
        OK(g.device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_DEPTH_WRITE, &clear, IID_PPV_ARGS(&g.depth)));
        auto ds = g.dsv->GetCPUDescriptorHandleForHeapStart();
        D3D12_DEPTH_STENCIL_VIEW_DESC dv{};
        dv.Format = clear.Format;
        dv.ViewDimension = D3D12_DSV_DIMENSION_TEXTURE2D;
        g.device->CreateDepthStencilView(g.depth.Get(), &dv, ds);
        const float black[4] = {};
        const D3D12_RECT left{0, 0, 300, 128}, right{200, 30, 512, 128}, behind{100, 20, 450, 110};
        auto a = g.begin(), b = g.begin();
        a->ClearRenderTargetView(rt, black, 0, nullptr);
        a->ClearDepthStencilView(ds, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, 1, 7, 0, nullptr);
        g.paint(a, rt, g.depthDraw.Get(), 9, true, left, &ds, 0.5f);
        g.paint(b, rt, g.depthDraw.Get(), 10, true, right, &ds, 0.25f);
        g.paint(b, rt, g.depthDraw.Get(), 11, true, behind, &ds, 0.375f);
        g.change(b, t.Get(), RT, SRC);
        g.change(b, g.depth.Get(), D3D12_RESOURCE_STATE_DEPTH_WRITE, SRC);
        g.get(b, out.Get(), t.Get());
        for (UINT plane = 0; plane < 2; ++plane) {
            auto from = g.image(g.depth.Get());
            from.SubresourceIndex = plane;
            auto to = g.linear(plane ? out8.Get() : out32.Get(), plane ? DXGI_FORMAT_R8_TYPELESS : DXGI_FORMAT_R32_TYPELESS);
            b->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        }
        OK(a->Close());
        OK(b->Close());
        g.run({a.list.Get(), b.list.Get()});
        g.wait();
        auto owner = [=](UINT x, UINT y) { return in(right, x, y) ? 10u : in(behind, x, y) ? 11u : in(left, x, y) ? 9u : 0u; };
        g.same("split-lists", g.read(out.Get()), [=](UINT x, UINT y) {
            const UINT id = owner(x, y);
            return std::pair{id ? word(y * w + x, id) : 0u, false};
        });
        g.same("depth", g.read(out32.Get()), [=](UINT x, UINT y) {
            const UINT id = owner(x, y);
            const float z = id == 10 ? 0.25f : id == 11 ? 0.375f : id == 9 ? 0.5f : 1;
            UINT bits;
            std::memcpy(&bits, &z, 4);
            return std::pair{bits, true};
        });
        void *p = nullptr;
        OK(out8->Map(0, nullptr, &p));
        Words stencil(static_cast<BYTE *>(p), static_cast<BYTE *>(p) + pixels);
        g.same("stencil", stencil, [=](UINT x, UINT y) {
            UINT v = 7 + in(left, x, y) + in(right, x, y);
            if (in(behind, x, y)) v = in(right, x, y) ? v - 1 : v + 1;
            return std::pair{v, true};
        });
    }

    // D3D12 forbids copies between a depth plane and a color format, yet they
    // work here. The driver records two commands for each, through a buffer.
    {
        auto t = g.texture(Rig::TargetUAV, DST), s = g.texture(Rig::Target, DST), old = g.upload(15), up = g.upload(16),
             out = down(), back = down();
        auto from = g.image(g.depth.Get()), to = g.image(t.Get()), raw = g.image(s.Get()), plane = g.linear(back.Get(), DXGI_FORMAT_R32_TYPELESS);
        auto l = g.begin();
        g.put(l, t.Get(), old.Get());
        l->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);   // the depth that split-lists left behind
        g.change(l, t.Get(), DST, SRC);
        g.get(l, out.Get(), t.Get());
        g.put(l, s.Get(), up.Get());
        g.change(l, s.Get(), DST, SRC);
        g.change(l, g.depth.Get(), SRC, DST);
        l->CopyTextureRegion(&from, 0, 0, 0, &raw, nullptr);
        g.change(l, g.depth.Get(), DST, SRC);
        l->CopyTextureRegion(&plane, 0, 0, 0, &from, nullptr);
        g.finish(l);
        g.same("depth-to-color", g.read(out.Get()), [](UINT x, UINT y) {
            const bool right = x >= 200 && y >= 30, behind = x >= 100 && x < 450 && y >= 20 && y < 110;
            const float z = right ? 0.25f : behind ? 0.375f : x < 300 ? 0.5f : 1;
            UINT bits;
            std::memcpy(&bits, &z, 4);
            return std::pair{bits, true};
        });
        g.same("color-to-depth", g.read(back.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 16), true}; });
    }

    // Wait before signal. The reading queue is submitted while the raw write
    // has not even been recorded. Keep this last, since it is sticky.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(12), out = down();
        ComPtr<ID3D12Fence> gate;
        OK(g.device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&gate)));
        auto reader = g.begin();
        g.change(reader, t.Get(), DST, SRC);
        g.get(reader, out.Get(), t.Get());
        OK(reader->Close());
        OK(g.queue->Wait(gate.Get(), 1));
        g.run({reader.list.Get()});
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_COPY;
        OK(g.device->CreateCommandQueue(&q, IID_PPV_ARGS(&g.side)));
        Rig::List writer;
        OK(g.device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&writer.alloc)));
        OK(g.device->CreateCommandList(0, q.Type, writer.alloc.Get(), nullptr, IID_PPV_ARGS(&writer.list)));
        g.put(writer, t.Get(), up.Get());
        OK(writer->Close());
        g.run({writer.list.Get()}, g.side.Get());
        OK(g.side->Signal(gate.Get(), 1));
        g.wait();
        g.same("wait-ahead", g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 12), true}; });
    }

    // D3D12 forbids this cast. It must neither crash nor disturb the target.
    {
        auto t = g.texture(Rig::TargetUAV, DST), up = g.upload(13), out = down();
        auto at = g.shader->GetCPUDescriptorHandleForHeapStart();
        at.ptr += (2 * slots - 1) * g.srvStep;
        D3D12_UNORDERED_ACCESS_VIEW_DESC v{};
        v.Format = DXGI_FORMAT_R32_UINT;
        v.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
        g.device->CreateUnorderedAccessView(t.Get(), nullptr, &v, at);
        auto l = g.begin();
        g.put(l, t.Get(), up.Get());
        g.change(l, t.Get(), DST, SRC);
        g.get(l, out.Get(), t.Get());
        g.finish(l);
        g.same("invalid-cast", g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 13), true}; });
    }
    std::printf("PASS packed-color pixels=%llu hash=%016llx\n", g.checked, g.hash);
}

// No submission may wait for the merge shader. The runner makes its source
// unique, so that Metal has to compile it. Copy a payload in, then read it.
static void setup() {
    LARGE_INTEGER unit, t[8];
    QueryPerformanceFrequency(&unit);
    auto stamp = [&](int i) { QueryPerformanceCounter(&t[i]); };
    auto ms = [&](int i) { return 1e3 * double(t[i + 1].QuadPart - t[i].QuadPart) / double(unit.QuadPart); };
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> device;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0, &adapter));
    stamp(0);
    OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    stamp(1);
    Rig g;
    auto t0 = g.texture(Rig::TargetUAV, DST), up = g.upload(1), out = g.buffer(D3D12_HEAP_TYPE_READBACK, pixels * 4);
    auto writer = g.begin(), reader = g.begin(), again = g.begin();
    g.put(writer, t0.Get(), up.Get());
    g.finish(writer);
    for (auto *l : {&reader, &again}) {
        g.change(*l, t0.Get(), DST, SRC);
        g.get(*l, out.Get(), t0.Get());
        g.change(*l, t0.Get(), SRC, DST);
        OK((*l)->Close());
    }
    stamp(2);
    g.run({reader.list.Get()});
    stamp(3);
    g.wait();
    stamp(4);
    g.run({again.list.Get()});
    stamp(5);
    g.wait();
    g.same("setup", g.read(out.Get()), [](UINT x, UINT y) { return std::pair{word(y * w + x, 1), true}; });
    std::printf("PASS packed-setup device=%.3f first=%.3f second=%.3f\n", ms(0), ms(2), ms(4));
}

// Offscreen cost at a game-like size. The driver reports the GPU interval of
// every submission. The shape follows a trace, but the shading is synthetic.
static void bench(UINT rounds) {
    Rig g;
    constexpr UINT W = 2432, H = 1368;
    constexpr char hlsl[] = R"(
cbuffer C : register(b0) { uint seed, taps; float z, pad; };
Texture2D<float3> image : register(t0);
float4 vs(uint id : SV_VertexID) : SV_Position { return float4(id == 1 ? 3 : -1, id == 2 ? 3 : -1, z, 1); }
struct Out { float3 a : SV_Target0, b : SV_Target1, c : SV_Target2; };
float3 scene(float2 p, float k) {
    return 0.4 + 0.2 * sin(p.x * 0.013 + k) * cos(p.y * 0.017) + 0.05 * sin(float3(p.x, p.y, p.x + p.y) * (0.31 + k * 0.1));
}
Out ps(float4 p : SV_Position) { Out o; o.a = scene(p.xy, seed); o.b = scene(p.yx, 1 + seed); o.c = scene(p.xy * 0.5, 2 + seed); return o; }
float4 post(float4 p : SV_Position) : SV_Target {
    float3 sum = 0;
    for (uint i = 0; i < taps; ++i) sum += image.Load(int3(p.xy, 0) + int3(i % 3, i / 3, 0) * 2);
    return float4(sum / taps * 0.99, 1);
}
)";
    auto vs = g.compile(hlsl, "vs", "vs_5_0"), ps = g.compile(hlsl, "ps", "ps_5_0"), post = g.compile(hlsl, "post", "ps_5_0");
    ComPtr<ID3D12PipelineState> scene, light, filter;
    D3D12_GRAPHICS_PIPELINE_STATE_DESC d{};
    d.pRootSignature = g.root.Get();
    d.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
    d.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
    d.SampleMask = ~0u;
    d.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    d.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    d.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    d.NumRenderTargets = 3;
    d.SampleDesc.Count = 1;
    for (UINT i = 0; i < 3; ++i) {
        d.RTVFormats[i] = PACKED;
        d.BlendState.RenderTarget[i].RenderTargetWriteMask = 15;
    }
    OK(g.device->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(&scene)));
    d.BlendState.RenderTarget[0] = {TRUE, FALSE, D3D12_BLEND_ONE, D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_BLEND_ONE,
                                    D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, 15};
    OK(g.device->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(&light)));
    d.PS = {post->GetBufferPointer(), post->GetBufferSize()};
    d.NumRenderTargets = 1;
    d.RTVFormats[1] = d.RTVFormats[2] = DXGI_FORMAT_UNKNOWN;
    d.BlendState.RenderTarget[0].BlendEnable = FALSE;
    OK(g.device->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(&filter)));

    D3D12_HEAP_PROPERTIES heap{D3D12_HEAP_TYPE_DEFAULT, {}, {}, 1, 1};
    D3D12_RESOURCE_DESC t{};
    t.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    t.Width = W;
    t.Height = H;
    t.DepthOrArraySize = t.MipLevels = t.SampleDesc.Count = 1;
    t.Format = PACKED;
    t.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    ComPtr<ID3D12Resource> color[4];
    D3D12_CPU_DESCRIPTOR_HANDLE rt[4];
    D3D12_GPU_DESCRIPTOR_HANDLE srv[4];
    for (UINT i = 0; i < 4; ++i) {
        OK(g.device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &t, RT, nullptr, IID_PPV_ARGS(&color[i])));
        rt[i] = g.target(color[i].Get(), i);
        srv[i] = g.view(color[i].Get(), i, false);
    }
    auto l = g.begin();
    D3D12_VIEWPORT view{0, 0, float(W), float(H), 0, 1};
    D3D12_RECT all{0, 0, LONG(W), LONG(H)};
    l->RSSetViewports(1, &view);
    l->RSSetScissorRects(1, &all);
    auto draw = [&](ID3D12PipelineState *pso, UINT count, const D3D12_CPU_DESCRIPTOR_HANDLE *to, UINT seed, UINT taps) {
        const UINT constants[4] = {seed, taps, 0, 0};
        l->OMSetRenderTargets(count, to, FALSE, nullptr);
        l->SetPipelineState(pso);
        l->SetGraphicsRoot32BitConstants(0, 4, constants, 0);
        l->DrawInstanced(3, 1, 0, 0);
    };
    draw(scene.Get(), 3, rt, 1, 0);
    draw(filter.Get(), 1, &rt[3], 0, 1);   // splits the passes, as the game does
    draw(light.Get(), 3, rt, 2, 0);
    for (UINT k = 0; k < 6; ++k) {         // six fixed single-draw passes
        const UINT from = k % 2 ? 3 : 0, to = k % 2 ? 0 : 3;
        g.change(l, color[from].Get(), RT, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        l->SetGraphicsRootDescriptorTable(1, srv[from]);
        draw(filter.Get(), 1, &rt[to], 0, k % 3 ? 4 : 1);
        g.change(l, color[from].Get(), D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE, RT);
    }
    OK(l->Close());
    for (UINT i = 0; i < rounds; ++i) {
        g.run({l.list.Get()});
        g.wait();
    }
    std::printf("PASS packed-bench rounds=%u\n", rounds);
}

int main(int argc, char **argv) {
    const std::string mode = argc > 1 ? argv[1] : "";
    if (mode == "--bench") bench(150);
    else if (mode == "--setup") setup();
    else functional(mode == "--fallback");
}
