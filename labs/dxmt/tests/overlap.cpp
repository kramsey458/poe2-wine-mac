// Offscreen D3D12 regression for frame overlap. All data and shaders are synthetic.
// Usage: overlap.exe [mode] or overlap.exe cost <frames> <main loops> <ui loops> <last loops>
//
// Each frame has the shape of a game frame. It clears a target, fills buffers
// in compute, draws depth from one of them, draws a main image, then draws a
// slow interface over a BGRA8 image and reads that image back in a last pass.
// Each mode moves one input so that the next frame's early work touches, or
// just misses, memory which the slow interface still uses. A wrong overlap
// changes pixels, because the interface reads its input after a long loop.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
using List = ID3D12GraphicsCommandList;
using Resource = ID3D12Resource;
using State = D3D12_RESOURCE_STATES;
constexpr State target = D3D12_RESOURCE_STATE_RENDER_TARGET, uav = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
constexpr State shader = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;
constexpr State src = D3D12_RESOURCE_STATE_COPY_SOURCE, dst = D3D12_RESOURCE_STATE_COPY_DEST;
constexpr State common = D3D12_RESOURCE_STATE_COMMON;
constexpr UINT side = 256, elements = side * side, strips = 8, slots = 5;
// The probes of an unfinished image read near its end, which is drawn last.
constexpr UINT64 heapStep = 1024 * 1024;

static void require(bool ok, const char *why) {
    if (!ok) {
        std::fprintf(stderr, "FAIL overlap %s\n", why);
        std::exit(1);
    }
}
static void check(HRESULT hr, const char *call, int line) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "FAIL overlap line=%d hr=%08x %s\n", line, UINT(hr), call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call, __LINE__)

static const char hlsl[] = R"(
cbuffer Constants : register(b0) { uint seed, loops, width, select, base, never, spare0, spare1; };
uint mix(uint v) { v ^= v >> 15; v *= 0x2c1b3c6du; v ^= v >> 12; return v; }
// A finite, normal float for every value. Views in two formats then agree.
uint value(uint i) { return (mix(seed + i) & 0x7fffffu) | 0x3f800000u; }
float4 color(uint v) { return float4(v & 255, (v >> 8) & 255, (v >> 16) & 255, v >> 24) / 255.0; }
uint packed(float4 c) { uint4 b = (uint4)(c * 255.0 + 0.5); return b.x | (b.y << 8) | (b.z << 16) | (b.w << 24); }

#if defined(FILL_ROOT)
RWByteAddressBuffer result : register(u0);
[numthreads(64, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { result.Store(id.x * 4, value(id.x)); }
#elif defined(FILL_TABLE)
RWByteAddressBuffer result : register(u2);
[numthreads(64, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { result.Store(id.x * 4, value(id.x)); }
#elif defined(FILL_IMAGE)
RWTexture2D<uint> result : register(u1);
[numthreads(8, 8, 1)] void main(uint3 id : SV_DispatchThreadID) { result[id.xy] = value(id.y * 256 + id.x); }
#elif defined(FILL_UNKNOWN)
// The second view is legal to leave unwritten, as no thread reads it.
RWByteAddressBuffer result : register(u0);
Texture2D<uint> spare : register(t1);
[numthreads(64, 1, 1)] void main(uint3 id : SV_DispatchThreadID) {
    uint v = value(id.x);
    if (never) v ^= spare.Load(int3(0, 0, 0));
    result.Store(id.x * 4, v);
}
#elif defined(SCAN)
RWByteAddressBuffer result : register(u0);
Texture2D<float4> screen : register(t3);
[numthreads(64, 1, 1)] void main(uint3 id : SV_DispatchThreadID) {
    result.Store(base + id.x * 4, packed(screen.Load(int3(id.x % 256 + width / 2, id.x / 256 + 100, 0))));
}
#elif defined(VS_FULL)
float4 main(uint id : SV_VertexID) : SV_Position {
    return float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, 0.5, 1.0);
}
#elif defined(VS_MANY)
// Many small triangles, to give the timed frame a real vertex load.
ByteAddressBuffer input : register(t0);
float4 main(uint id : SV_VertexID) : SV_Position {
    uint t = id / 3, v = input.Load(((id * 7 + select) & 65535) * 4);
    float2 cell = float2((float)((select * 37 + t) & 63), (float)((select * 11 + t / 64) & 63)) / 32.0 - 1.0;
    return float4(cell + float2((float)(v & 255), (float)((v >> 8) & 255)) * 0.0004, (float)((v >> 16) & 63) / 64.0, 1.0);
}
#elif defined(VS_DEPTH) || defined(VS_SCREEN)
// Six vertices for each strip. One value read here decides its depth.
#if defined(VS_DEPTH)
ByteAddressBuffer input : register(t0);
uint read(uint i) { return input.Load(i * 4); }
#else
Texture2D<float4> screen : register(t3);
uint read(uint i) { return packed(screen.Load(int3(width / 2 + i, 310, 0))); }
#endif
float4 main(uint id : SV_VertexID) : SV_Position {
    uint strip = select, corner = id % 6;
    float x = (float)(strip + (corner == 1 || corner == 2 || corner == 4 ? 1 : 0)) * 0.25 - 1.0;
    float y = corner == 2 || corner == 4 || corner == 5 ? -1.0 : 1.0;
    return float4(x, y, (float)((read(strip) & 255) + 1) / 1024.0, 1.0);
}
#else
#if defined(PS_MAIN) || defined(READ_ROOT)
ByteAddressBuffer input : register(t0);
uint read(uint i) { return input.Load(i * 4); }
#elif defined(READ_TABLE)
ByteAddressBuffer input : register(t2);
uint read(uint i) { return input.Load(i * 4); }
#elif defined(READ_IMAGE)
Texture2D<float> input : register(t1);
uint read(uint i) { return asuint(input.Load(int3(i % 256, i / 256, 0))); }
#elif defined(READ_EITHER)
Texture2D<uint> image : register(t1);
ByteAddressBuffer input : register(t2);
uint read(uint i) { if (select) return image.Load(int3(i % 256, i / 256, 0)); return input.Load(i * 4); }
#elif defined(PS_BASE)
Texture2D<uint> image : register(t1);
#elif defined(PS_LAST)
Texture2D<float4> screen : register(t3);
#endif
uint spin(uint v) { [loop] for (uint i = 0; i < loops; ++i) v = v * 1664525u + 1013904223u; return v; }
#if defined(PS_MAIN)
uint main(float4 p : SV_Position) : SV_Target0 {
    uint2 at = (uint2)p.xy;
    uint v = spin(seed + at.x);
    return mix(read((at.y * width + at.x + (v & 1023)) & 65535) ^ v);
}
#elif defined(PS_BASE)
float4 main(float4 p : SV_Position) : SV_Target0 { return color(image.Load(int3(p.xy, 0))); }
#elif defined(PS_LAST)
float4 main(float4 p : SV_Position) : SV_Target0 {
    return color(packed(screen.Load(int3(p.xy * select, 0))) ^ spin(seed + (uint)p.x));
}
#else
float4 main(float4 p : SV_Position) : SV_Target0 {
    uint2 at = (uint2)p.xy;
    uint v = spin(seed + at.x);
    return color(mix(read((at.y * width + at.x + (v & 1023)) & 65535) ^ v));
}
#endif
#endif
)";

struct Constants { UINT seed = 0, loops = 0, width = 0, select = 0, base = 0, never = 0, spare[2] = {}; };

static UINT mix(UINT v) { v ^= v >> 15; v *= 0x2c1b3c6du; v ^= v >> 12; return v; }
static UINT value(UINT seed, UINT i) { return (mix(seed + i) & 0x7fffffu) | 0x3f800000u; }

enum Input { ROOT, TABLE, IMAGE, EITHER };
struct Mode {
    const char *name;
    Input input;
    bool shared;  // The next frame writes the memory which this interface reads.
    enum Extra { NONE, PLACED, SCAN, CLEAR, COPY, RESOLVE, INDIRECT, UNKNOWN, QUEUE, READBACK, VERTEX, SPLIT, FLIP, PRESENT } extra;
};
constexpr Mode modes[] = {
    {"root-apart", ROOT, false, Mode::NONE},      {"root-shared", ROOT, true, Mode::NONE},
    {"table-apart", TABLE, false, Mode::NONE},    {"table-shared", TABLE, true, Mode::NONE},
    {"image-apart", IMAGE, false, Mode::NONE},    {"image-shared", IMAGE, true, Mode::NONE},
    {"heap-apart", EITHER, false, Mode::PLACED},  {"heap-alias", EITHER, true, Mode::PLACED},
    {"target-read", ROOT, false, Mode::SCAN},     {"image-clear", IMAGE, true, Mode::CLEAR},
    {"copy", ROOT, true, Mode::COPY},             {"resolve", ROOT, false, Mode::RESOLVE},
    {"indirect", ROOT, true, Mode::INDIRECT},     {"unknown", ROOT, false, Mode::UNKNOWN},
    {"queue", ROOT, true, Mode::QUEUE},           {"readback", ROOT, false, Mode::READBACK},
    {"vertex", ROOT, false, Mode::VERTEX},        {"split", ROOT, false, Mode::SPLIT},
    {"replay", TABLE, true, Mode::FLIP},          {"present", ROOT, false, Mode::PRESENT},
    {"present-shared", ROOT, true, Mode::PRESENT},
};

struct Probe {
    UINT W = 640, H = 360, frames = 6, ring = 6, mainLoops = 8, uiLoops = 3000, lastLoops = 0, lastScale = 2, fills = 1;
    bool timing = false;
    ComPtr<ID3D12Device> device;
    ComPtr<ID3D12CommandQueue> queue, other;
    ComPtr<ID3D12CommandAllocator> allocator, otherAllocator;
    ComPtr<ID3D12Fence> fence, passed;
    HANDLE event = nullptr;
    ComPtr<ID3D12RootSignature> root;
    std::map<std::string, ComPtr<ID3D12PipelineState>> pipelines;
    ComPtr<ID3D12CommandSignature> indirect;
    ComPtr<ID3D12DescriptorHeap> views, rtvs, dsvs;
    UINT view = 0, rtv = 0, dsv = 0, viewStep = 0;
    std::vector<ComPtr<List>> lists;
    UINT64 ticket = 0;
    UINT failures = 0;
    UINT64 checked = 0;

    struct Frame {
        ComPtr<Resource> screen, last, depth;
        D3D12_CPU_DESCRIPTOR_HANDLE screenRtv, lastRtv, dsv;
    };
    std::vector<Frame> targets;
    ComPtr<Resource> inputs[2], images[2], geometry, scans, upload, readback, small, mainImage, samples, single;
    ComPtr<ID3D12Heap> heap;
    D3D12_CPU_DESCRIPTOR_HANDLE smallRtv{}, mainRtv{}, imageRtv[2]{};

    UINT pitch() const { return (W * 4 + 255) & ~255u; }
    UINT64 image() const { return UINT64(pitch()) * H; }

    static D3D12_RESOURCE_DESC buffer(UINT64 bytes, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
        D3D12_RESOURCE_DESC r{};
        r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        r.Width = bytes;
        r.Height = r.DepthOrArraySize = r.MipLevels = 1;
        r.SampleDesc.Count = 1;
        r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        r.Flags = flags;
        return r;
    }
    static D3D12_RESOURCE_DESC texture(UINT w, UINT h, DXGI_FORMAT f, UINT flags, UINT samples = 1) {
        D3D12_RESOURCE_DESC r{};
        r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        r.Width = w;
        r.Height = h;
        r.DepthOrArraySize = r.MipLevels = 1;
        r.SampleDesc.Count = samples;
        r.Format = f;
        r.Flags = D3D12_RESOURCE_FLAGS(flags);
        return r;
    }
    ComPtr<Resource> make(const D3D12_RESOURCE_DESC &d, State state, D3D12_HEAP_TYPE type = D3D12_HEAP_TYPE_DEFAULT) {
        D3D12_HEAP_PROPERTIES h{};
        h.Type = type;
        h.CreationNodeMask = h.VisibleNodeMask = 1;
        ComPtr<Resource> r;
        OK(device->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }
    ComPtr<Resource> place(const D3D12_RESOURCE_DESC &d, State state, UINT64 offset) {
        ComPtr<Resource> r;
        OK(device->CreatePlacedResource(heap.Get(), offset, &d, state, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }

    ComPtr<ID3DBlob> compile(const char *macro, const char *profile) {
        const D3D_SHADER_MACRO macros[] = {{macro, "1"}, {nullptr, nullptr}};
        ComPtr<ID3DBlob> blob, errors;
        HRESULT hr = D3DCompile(hlsl, std::strlen(hlsl), nullptr, macros, nullptr, "main", profile, 0, 0, &blob, &errors);
        if (FAILED(hr) && errors)
            std::fprintf(stderr, "%s: %.*s\n", macro, int(errors->GetBufferSize()),
                         static_cast<const char *>(errors->GetBufferPointer()));
        OK(hr);
        return blob;
    }
    void compute(const char *name) {
        auto cs = compile(name, "cs_5_0");
        D3D12_COMPUTE_PIPELINE_STATE_DESC p{};
        p.pRootSignature = root.Get();
        p.CS = {cs->GetBufferPointer(), cs->GetBufferSize()};
        OK(device->CreateComputePipelineState(&p, IID_PPV_ARGS(&pipelines[name])));
    }
    void graphics(const char *name, const char *vsName, const char *psName, DXGI_FORMAT format) {
        auto vs = compile(vsName, "vs_5_0");
        ComPtr<ID3DBlob> ps;
        D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
        p.pRootSignature = root.Get();
        p.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
        if (psName) {
            ps = compile(psName, "ps_5_0");
            p.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
            p.NumRenderTargets = 1;
            p.RTVFormats[0] = format;
        } else {
            p.DSVFormat = format;
            auto &d = p.DepthStencilState;
            d.DepthEnable = d.StencilEnable = TRUE;
            d.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
            d.DepthFunc = D3D12_COMPARISON_FUNC_LESS;
            d.StencilReadMask = d.StencilWriteMask = 255;
            d.FrontFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_REPLACE, D3D12_COMPARISON_FUNC_ALWAYS};
            d.BackFace = d.FrontFace;
        }
        auto &blend = p.BlendState.RenderTarget[0];
        blend.SrcBlend = blend.SrcBlendAlpha = D3D12_BLEND_ONE;
        blend.DestBlend = blend.DestBlendAlpha = D3D12_BLEND_ZERO;
        blend.BlendOp = blend.BlendOpAlpha = D3D12_BLEND_OP_ADD;
        blend.LogicOp = D3D12_LOGIC_OP_NOOP;
        blend.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
        p.SampleMask = ~0u;
        p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
        p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
        p.RasterizerState.DepthClipEnable = TRUE;
        p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
        p.SampleDesc.Count = 1;
        OK(device->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pipelines[name])));
    }

    void setup() {
        ComPtr<IDXGIFactory1> factory;
        ComPtr<IDXGIAdapter1> adapter;
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        OK(factory->EnumAdapters1(0, &adapter));
        OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
        event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        require(event != nullptr, "CreateEventW");
        D3D12_DESCRIPTOR_RANGE srvs{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 3, 1, 0, 0}, uavs{D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 2, 1, 0, 0};
        D3D12_ROOT_PARAMETER p[5]{};
        p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        p[0].Constants = {0, 0, sizeof(Constants) / 4};
        p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
        p[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        p[3].ParameterType = p[4].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        p[3].DescriptorTable = {1, &srvs};
        p[4].DescriptorTable = {1, &uavs};
        D3D12_ROOT_SIGNATURE_DESC sig{};
        sig.NumParameters = 5;
        sig.pParameters = p;
        ComPtr<ID3DBlob> bytes;
        OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &bytes, nullptr));
        OK(device->CreateRootSignature(0, bytes->GetBufferPointer(), bytes->GetBufferSize(), IID_PPV_ARGS(&root)));
        for (auto name : {"FILL_ROOT", "FILL_TABLE", "FILL_IMAGE", "FILL_UNKNOWN", "SCAN"}) compute(name);
        graphics("depth", "VS_DEPTH", nullptr, DXGI_FORMAT_D32_FLOAT_S8X24_UINT);
        if (timing) graphics("many", "VS_MANY", nullptr, DXGI_FORMAT_D32_FLOAT_S8X24_UINT);
        graphics("depth-screen", "VS_SCREEN", nullptr, DXGI_FORMAT_D32_FLOAT_S8X24_UINT);
        graphics("main", "VS_FULL", "PS_MAIN", DXGI_FORMAT_R32_UINT);
        for (auto name : {"PS_BASE", "PS_LAST", "READ_ROOT", "READ_TABLE", "READ_IMAGE", "READ_EITHER"})
            graphics(name, "VS_FULL", name, DXGI_FORMAT_B8G8R8A8_UNORM);
        D3D12_INDIRECT_ARGUMENT_DESC arg{};
        arg.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH;
        D3D12_COMMAND_SIGNATURE_DESC cs{sizeof(D3D12_DISPATCH_ARGUMENTS), 1, &arg, 0};
        OK(device->CreateCommandSignature(&cs, nullptr, IID_PPV_ARGS(&indirect)));
        viewStep = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);

        const UINT color = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, write = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        const auto store = buffer(elements * 4, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
        small = make(texture(512, 512, DXGI_FORMAT_R32_UINT, color), target);
        mainImage = make(texture(W, H, DXGI_FORMAT_R32_UINT, color), shader);
        samples = make(texture(side, side, DXGI_FORMAT_R8G8B8A8_UNORM, color, 4), D3D12_RESOURCE_STATE_RESOLVE_SOURCE);
        single = make(texture(side, side, DXGI_FORMAT_R8G8B8A8_UNORM, color), D3D12_RESOURCE_STATE_RESOLVE_DEST);
        geometry = make(store, common);
        scans = make(buffer(UINT64(elements) * 4 * frames, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS), common);
        for (auto &r : inputs) r = make(store, common);
        for (auto &r : images) r = make(texture(side, side, DXGI_FORMAT_R32_TYPELESS, color | write), common);
        targets.resize(ring);
        for (auto &t : targets) {
            t.screen = make(texture(W, H, DXGI_FORMAT_B8G8R8A8_UNORM, color), target);
            t.last = make(texture(W / lastScale, H / lastScale, DXGI_FORMAT_B8G8R8A8_UNORM, color), target);
            t.depth = make(texture(W, H, DXGI_FORMAT_R32G8X24_TYPELESS, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL),
                           D3D12_RESOURCE_STATE_DEPTH_WRITE);
        }
        upload = make(buffer(UINT64(elements) * 4 * frames + 256), D3D12_RESOURCE_STATE_GENERIC_READ, D3D12_HEAP_TYPE_UPLOAD);
        BYTE *data = nullptr;
        const D3D12_RANGE none{0, 0};
        OK(upload->Map(0, &none, reinterpret_cast<void **>(&data)));
        for (UINT f = 0; f < frames; ++f)
            for (UINT i = 0; i < elements; ++i) reinterpret_cast<UINT *>(data)[f * elements + i] = value(inputSeed(f), i);
        const UINT groups[] = {elements / 64, 1, 1};
        std::memcpy(data + UINT64(elements) * 4 * frames, groups, sizeof(groups));
        upload->Unmap(0, nullptr);
        readback = make(buffer(readBytes()), dst, D3D12_HEAP_TYPE_READBACK);
        D3D12_HEAP_DESC h{};
        h.SizeInBytes = 4 * heapStep;
        h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
        OK(device->CreateHeap(&h, IID_PPV_ARGS(&heap)));

        D3D12_DESCRIPTOR_HEAP_DESC d{};
        d.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
        d.NumDescriptors = 2 * ring + 4;
        OK(device->CreateDescriptorHeap(&d, IID_PPV_ARGS(&rtvs)));
        d.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV;
        d.NumDescriptors = ring;
        OK(device->CreateDescriptorHeap(&d, IID_PPV_ARGS(&dsvs)));
        auto rt = [&](Resource *r, DXGI_FORMAT f = DXGI_FORMAT_UNKNOWN) {
            auto handle = rtvs->GetCPUDescriptorHandleForHeapStart();
            handle.ptr += rtv++ * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
            D3D12_RENDER_TARGET_VIEW_DESC v{};
            v.Format = f;
            v.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
            device->CreateRenderTargetView(r, f ? &v : nullptr, handle);
            return handle;
        };
        smallRtv = rt(small.Get());
        mainRtv = rt(mainImage.Get());
        for (UINT i = 0; i < 2; ++i) imageRtv[i] = rt(images[i].Get(), DXGI_FORMAT_R32_UINT);
        for (auto &t : targets) {
            t.screenRtv = rt(t.screen.Get());
            t.lastRtv = rt(t.last.Get());
            t.dsv = dsvs->GetCPUDescriptorHandleForHeapStart();
            t.dsv.ptr += dsv++ * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
            D3D12_DEPTH_STENCIL_VIEW_DESC v{};
            v.Format = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
            v.ViewDimension = D3D12_DSV_DIMENSION_TEXTURE2D;
            device->CreateDepthStencilView(t.depth.Get(), &v, t.dsv);
        }
    }

    static UINT inputSeed(UINT f) { return 0x1000193u * (f + 3); }
    static UINT geometrySeed(UINT f) { return 0x9e3779b1u * (f + 1); }
    static UINT mainSeed(UINT f) { return 0x3301u * (f + 1); }
    static UINT screenSeed(UINT f) { return 0x71u * (f + 5); }
    static UINT lastSeed(UINT f) { return 0x01030507u * (f + 1); }
    // Screens, last images, then two depth planes per frame, the scans, and one clear.
    UINT64 frameBytes() const { return image() * 4; }
    UINT64 readBytes() const { return frameBytes() * ring + UINT64(elements) * 4 * frames + 2048 * 512; }

    static void barrier(List *cmd, Resource *r, State before, State after) {
        if (before == after) return;
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
        cmd->ResourceBarrier(1, &b);
    }

    // One block of three SRVs and two UAVs. Anything not named stays null.
    struct Block { D3D12_GPU_DESCRIPTOR_HANDLE srv, uav; UINT at; };
    struct Views {
        Resource *image = nullptr, *data = nullptr, *screen = nullptr, *writeImage = nullptr, *writeData = nullptr;
        DXGI_FORMAT format = DXGI_FORMAT_R32_UINT;
        bool leave = false;
    };
    void describe(UINT at, const Views &v) {
        auto cpu = [&](UINT i) {
            auto h = views->GetCPUDescriptorHandleForHeapStart();
            h.ptr += UINT64(at + i) * viewStep;
            return h;
        };
        D3D12_SHADER_RESOURCE_VIEW_DESC s{};
        s.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        s.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        s.Texture2D.MipLevels = 1;
        s.Format = v.format;
        if (!v.leave) device->CreateShaderResourceView(v.image, &s, cpu(0));
        s.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        device->CreateShaderResourceView(v.screen, &s, cpu(2));
        s.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
        s.Format = DXGI_FORMAT_R32_TYPELESS;
        s.Buffer = {0, elements, 0, D3D12_BUFFER_SRV_FLAG_RAW};
        device->CreateShaderResourceView(v.data, &s, cpu(1));
        D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
        u.Format = DXGI_FORMAT_R32_UINT;
        u.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
        device->CreateUnorderedAccessView(v.writeImage, nullptr, &u, cpu(3));
        u.Format = DXGI_FORMAT_R32_TYPELESS;
        u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
        u.Buffer = {0, elements, 0, 0, D3D12_BUFFER_UAV_FLAG_RAW};
        device->CreateUnorderedAccessView(v.writeData, nullptr, &u, cpu(4));
    }
    Block block(const Views &v) {
        const UINT at = view;
        view += slots;
        describe(at, v);
        auto gpu = views->GetGPUDescriptorHandleForHeapStart();
        gpu.ptr += UINT64(at) * viewStep;
        return {gpu, {gpu.ptr + 3ull * viewStep}, at};
    }

    List *open(ID3D12CommandAllocator *a, D3D12_COMMAND_LIST_TYPE type = D3D12_COMMAND_LIST_TYPE_DIRECT) {
        ComPtr<List> cmd;
        OK(device->CreateCommandList(0, type, a, nullptr, IID_PPV_ARGS(&cmd)));
        if (type != D3D12_COMMAND_LIST_TYPE_COPY) {
            ID3D12DescriptorHeap *heaps[] = {views.Get()};
            cmd->SetDescriptorHeaps(1, heaps);
            cmd->SetComputeRootSignature(root.Get());
        }
        if (type == D3D12_COMMAND_LIST_TYPE_DIRECT) {
            cmd->SetGraphicsRootSignature(root.Get());
            cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        }
        lists.push_back(cmd);
        return cmd.Get();
    }
    void raster(List *cmd, UINT w, UINT h, D3D12_RECT rect) {
        D3D12_VIEWPORT v{0, 0, float(w), float(h), 0, 1};
        cmd->RSSetViewports(1, &v);
        cmd->RSSetScissorRects(1, &rect);
    }
    D3D12_RECT inner() const { return {LONG(W / 8), LONG(H / 8), LONG(W - W / 8), LONG(H - H / 8)}; }

    // One dispatch that replaces the whole input of this frame's interface.
    void fill(List *cmd, const Mode &mode, UINT f, const Block &b, Resource *data, bool image) {
        Constants c{inputSeed(f)};
        const char *name = mode.extra == Mode::UNKNOWN ? "FILL_UNKNOWN" : image ? "FILL_IMAGE" :
                           mode.input == ROOT ? "FILL_ROOT" : "FILL_TABLE";
        cmd->SetPipelineState(pipelines[name].Get());
        cmd->SetComputeRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        cmd->SetComputeRootDescriptorTable(3, b.srv);
        cmd->SetComputeRootDescriptorTable(4, b.uav);
        if (data) cmd->SetComputeRootUnorderedAccessView(2, data->GetGPUVirtualAddress());
        if (mode.extra == Mode::INDIRECT)
            cmd->ExecuteIndirect(indirect.Get(), 1, upload.Get(), UINT64(elements) * 4 * frames, nullptr, 0);
        else if (image)
            cmd->Dispatch(side / 8, side / 8, 1);
        else
            cmd->Dispatch(elements / 64, 1, 1);
    }

    struct Recorded { List *head, *tail, *last; Block write, read; };
    std::array<ComPtr<Resource>, 4> aliases;

    // The input of frame f. Apart uses two sets of memory in turn.
    Recorded record(const Mode &mode, UINT f) {
        const auto &t = targets[f % ring];
        const UINT which = mode.shared ? 0 : f & 1;
        const bool placed = mode.extra == Mode::PLACED;
        const bool image = mode.input == IMAGE || (placed && f & 1);
        Resource *data = placed ? aliases[2 * which].Get() : inputs[which].Get();
        Resource *picture = placed ? aliases[2 * which + 1].Get() : images[which].Get();
        Views write, read;
        (image ? write.writeImage : write.writeData) = image ? picture : data;
        write.leave = mode.extra == Mode::UNKNOWN;
        write.screen = targets[(f + ring - 1) % ring].screen.Get();
        if (mode.input == IMAGE) read.format = DXGI_FORMAT_R32_FLOAT;
        read.image = mode.input == IMAGE || placed ? picture : nullptr;
        read.data = data;
        read.screen = t.screen.Get();
        Views first;
        first.image = mainImage.Get();
        Recorded out{};
        out.write = block(write);
        out.read = block(read);
        const Block base = block(first);

        List *cmd = out.head = open(allocator.Get());
        if (mode.extra == Mode::RESOLVE) cmd->ResolveSubresource(single.Get(), 0, samples.Get(), 0, DXGI_FORMAT_R8G8B8A8_UNORM);
        const float value4[] = {float(f + 1), 0, 0, 0};
        // A game can clear first. That pass may have to wait for the rasterizer,
        // along with everything behind it. This hides a wrong overlap, but
        // shows whether the first vertex stage still waits for late compute.
        const bool clearFirst = timing || mode.extra == Mode::SPLIT;
        if (clearFirst) cmd->ClearRenderTargetView(smallRtv, value4, 0, nullptr);
        Resource *made = image ? picture : data;
        if (placed) {
            D3D12_RESOURCE_BARRIER b{};
            b.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
            b.Aliasing = {nullptr, made};
            cmd->ResourceBarrier(1, &b);
        }
        if (mode.extra == Mode::CLEAR) {
            // Clear the interface's image instead of computing it.
            barrier(cmd, picture, common, target);
            const float wide[] = {float(clearValue(f)), 0, 0, 0};
            cmd->ClearRenderTargetView(imageRtv[which], wide, 0, nullptr);
            barrier(cmd, picture, target, shader);
        } else if (mode.extra == Mode::COPY) {
            barrier(cmd, data, common, dst);
            cmd->CopyBufferRegion(data, 0, upload.Get(), UINT64(elements) * 4 * f, elements * 4);
            barrier(cmd, data, dst, shader);
        } else if (mode.extra != Mode::QUEUE) {
            barrier(cmd, made, common, uav);
            fill(cmd, mode, f, out.write, data, image);
            barrier(cmd, made, uav, shader);
        }
        {
            Constants c{geometrySeed(f)};
            cmd->SetPipelineState(pipelines["FILL_ROOT"].Get());
            cmd->SetComputeRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
            cmd->SetComputeRootUnorderedAccessView(2, geometry->GetGPUVirtualAddress());
            barrier(cmd, geometry.Get(), common, uav);
            for (UINT i = 0; i < fills; ++i) {
                if (i && i % 6 == 0) {
                    D3D12_RESOURCE_BARRIER b{};
                    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
                    cmd->ResourceBarrier(1, &b);
                }
                cmd->Dispatch(i ? 160 : elements / 64, 1, 1);
            }
            barrier(cmd, geometry.Get(), uav, shader);
        }
        if (mode.extra == Mode::SCAN && f) {
            Constants c{};
            c.width = W;
            c.base = f * elements * 4;
            cmd->SetPipelineState(pipelines["SCAN"].Get());
            cmd->SetComputeRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
            cmd->SetComputeRootDescriptorTable(3, out.write.srv);
            cmd->SetComputeRootUnorderedAccessView(2, scans->GetGPUVirtualAddress());
            cmd->Dispatch(elements / 64, 1, 1);
        }

        if (!clearFirst && (mode.extra != Mode::VERTEX || f + 1 == frames))
            cmd->ClearRenderTargetView(smallRtv, value4, 0, nullptr);

        // The first pass with a vertex stage. It reads the new geometry, or
        // the image which the previous frame has only just drawn.
        const bool lookBack = mode.extra == Mode::VERTEX && f;
        Constants c{};
        c.width = W;
        cmd->OMSetRenderTargets(0, nullptr, FALSE, &t.dsv);
        cmd->ClearDepthStencilView(t.dsv, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, 1.0f, 0, 0, nullptr);
        raster(cmd, W, H, {0, 0, LONG(W), LONG(H)});
        cmd->SetPipelineState(pipelines[timing ? "many" : lookBack ? "depth-screen" : "depth"].Get());
        cmd->SetGraphicsRootShaderResourceView(1, geometry->GetGPUVirtualAddress());
        cmd->SetGraphicsRootDescriptorTable(3, out.write.srv);
        for (UINT i = 0; i < (timing ? 1045 : strips); ++i) {
            c.select = i;
            cmd->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
            cmd->OMSetStencilRef(i * 7 + f + 1);
            cmd->DrawInstanced(timing ? 3000 : 6, 1, 0, 0);
        }
        barrier(cmd, mainImage.Get(), shader, target);
        cmd->OMSetRenderTargets(1, &mainRtv, FALSE, nullptr);
        c = {mainSeed(f), mainLoops, W};
        cmd->SetPipelineState(pipelines["main"].Get());
        cmd->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        cmd->DrawInstanced(3, 1, 0, 0);
        barrier(cmd, mainImage.Get(), target, shader);
        if (mode.extra == Mode::FLIP || mode.extra == Mode::SPLIT) {
            OK(cmd->Close());
            out.tail = cmd = open(allocator.Get());
        }

        // The end of the frame. The interface covers only part of the image.
        if (mode.extra == Mode::PRESENT) barrier(cmd, t.screen.Get(), common, target);
        cmd->OMSetRenderTargets(1, &t.screenRtv, FALSE, nullptr);
        raster(cmd, W, H, {0, 0, LONG(W), LONG(H)});
        cmd->SetPipelineState(pipelines["PS_BASE"].Get());
        cmd->SetGraphicsRootDescriptorTable(3, base.srv);
        cmd->DrawInstanced(3, 1, 0, 0);
        raster(cmd, W, H, inner());
        c = {screenSeed(f), uiLoops, W, UINT(image)};
        constexpr const char *readers[] = {"READ_ROOT", "READ_TABLE", "READ_IMAGE", "READ_EITHER"};
        cmd->SetPipelineState(pipelines[readers[mode.input]].Get());
        cmd->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        cmd->SetGraphicsRootShaderResourceView(1, data->GetGPUVirtualAddress());
        cmd->SetGraphicsRootDescriptorTable(3, out.read.srv);
        cmd->DrawInstanced(3, 1, 0, 0);
        if (mode.extra == Mode::PRESENT) {
            barrier(cmd, t.screen.Get(), target, common);
            barrier(cmd, made, shader, common);
            barrier(cmd, geometry.Get(), shader, common);
            OK(cmd->Close());
            return out;
        }
        barrier(cmd, t.screen.Get(), target, shader);
        if (timing) {
            OK(cmd->Close());
            out.last = cmd = open(allocator.Get());
        }
        cmd->OMSetRenderTargets(1, &t.lastRtv, FALSE, nullptr);
        raster(cmd, W / lastScale, H / lastScale, {0, 0, LONG(W / lastScale), LONG(H / lastScale)});
        c = {lastSeed(f), lastLoops, W, lastScale};
        cmd->SetPipelineState(pipelines["PS_LAST"].Get());
        cmd->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        cmd->SetGraphicsRootDescriptorTable(3, out.read.srv);
        cmd->DrawInstanced(3, 1, 0, 0);
        // Leave shared resources where the next frame's lists expect them.
        if (mode.extra != Mode::QUEUE) barrier(cmd, made, shader, common);
        barrier(cmd, geometry.Get(), shader, common);
        if (mode.extra == Mode::READBACK) barrier(cmd, t.screen.Get(), shader, common);
        if (timing || mode.extra == Mode::FLIP) barrier(cmd, t.screen.Get(), shader, target);
        OK(cmd->Close());
        return out;
    }
    static UINT clearValue(UINT f) { return 0x3f800000u + (f + 1) * 0x10000u; }

    void submit(ID3D12CommandQueue *q, std::initializer_list<List *> run) {
        std::vector<ID3D12CommandList *> all;
        for (auto *l : run)
            if (l) all.push_back(l);
        q->ExecuteCommandLists(UINT(all.size()), all.data());
    }
    void wait(ID3D12CommandQueue *q) {
        OK(q->Signal(fence.Get(), ++ticket));
        OK(fence->SetEventOnCompletion(ticket, event));
        require(WaitForSingleObject(event, 20000) == WAIT_OBJECT_0, "GPU completion (20s limit)");
        OK(device->GetDeviceRemovedReason());
    }

    D3D12_TEXTURE_COPY_LOCATION at(UINT64 offset, DXGI_FORMAT f, UINT w, UINT h, UINT row) {
        D3D12_TEXTURE_COPY_LOCATION l{};
        l.pResource = readback.Get();
        l.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        l.PlacedFootprint = {offset, {f, w, h, 1, row}};
        return l;
    }
    static D3D12_TEXTURE_COPY_LOCATION of(Resource *r, UINT plane = 0) {
        D3D12_TEXTURE_COPY_LOCATION l{};
        l.pResource = r;
        l.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        l.SubresourceIndex = plane;
        return l;
    }
    void copyScreen(List *cmd, UINT f) {
        auto to = at(frameBytes() * f, DXGI_FORMAT_B8G8R8A8_UNORM, W, H, pitch());
        auto from = of(targets[f].screen.Get());
        cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    }
    List *collect(const Mode &mode, bool flip) {
        List *cmd = open(allocator.Get());
        for (UINT f = 0; f < ring; ++f) {
            auto &t = targets[f];
            if (mode.extra != Mode::READBACK) {
                barrier(cmd, t.screen.Get(), mode.extra == Mode::PRESENT ? common : flip ? target : shader, src);
                copyScreen(cmd, f);
                barrier(cmd, t.screen.Get(), src, target);
            }
            barrier(cmd, t.last.Get(), target, src);
            auto to = at(frameBytes() * f + image(), DXGI_FORMAT_B8G8R8A8_UNORM, W / 2, H / 2, pitch());
            auto from = of(t.last.Get());
            cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
            barrier(cmd, t.last.Get(), src, target);
            barrier(cmd, t.depth.Get(), D3D12_RESOURCE_STATE_DEPTH_WRITE, src);
            to = at(frameBytes() * f + 2 * image(), DXGI_FORMAT_R32_TYPELESS, W, H, pitch());
            from = of(t.depth.Get());
            cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
            to = at(frameBytes() * f + 3 * image(), DXGI_FORMAT_R8_TYPELESS, W, H, pitch());
            from = of(t.depth.Get(), 1);
            cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
            barrier(cmd, t.depth.Get(), src, D3D12_RESOURCE_STATE_DEPTH_WRITE);
        }
        cmd->CopyBufferRegion(readback.Get(), frameBytes() * ring, scans.Get(), 0, UINT64(elements) * 4 * frames);
        barrier(cmd, small.Get(), target, src);
        auto to = at(frameBytes() * ring + UINT64(elements) * 4 * frames, DXGI_FORMAT_R32_UINT, 512, 512, 2048);
        auto from = of(small.Get());
        cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        barrier(cmd, small.Get(), src, target);
        OK(cmd->Close());
        return cmd;
    }

    void verify(const Mode &mode, UINT count, UINT round) {
        BYTE *data = nullptr;
        const D3D12_RANGE whole{0, SIZE_T(readBytes())}, none{0, 0};
        OK(readback->Map(0, &whole, reinterpret_cast<void **>(&data)));
        UINT64 pixels = 0, digest = 1469598103934665603ull;
        UINT bad[5]{}, shown = 0;
        auto test = [&](UINT kind, UINT f, UINT x, UINT y, UINT want, UINT got) {
            digest = (digest ^ got) * 1099511628211ull;
            ++pixels;
            if (want == got) return;
            ++bad[kind];
            if (shown++ < 6)
                std::printf("pixel kind=%u frame=%u x=%u y=%u expected=%08x got=%08x\n", kind, f, x, y, want, got);
        };
        auto bgra = [](UINT v) { return (v & 0xff00ff00) | ((v & 255) << 16) | ((v >> 16) & 255); };
        auto spin = [](UINT v, UINT loops) {
            for (UINT i = 0; i < loops; ++i) v = v * 1664525u + 1013904223u;
            return v;
        };
        const auto rect = inner();
        std::vector<UINT> before(size_t(W) * H), screen(size_t(W) * H);
        for (UINT f = 0; f < count; ++f) {
            const BYTE *base = data + frameBytes() * f;
            for (UINT x = 0; x < W; ++x) {
                const UINT a = spin(mainSeed(f) + x, mainLoops), b = spin(screenSeed(f) + x, uiLoops);
                for (UINT y = 0; y < H; ++y) {
                    UINT v = mix(value(geometrySeed(f), (y * W + x + (a & 1023)) & 65535) ^ a);
                    if (LONG(x) >= rect.left && LONG(x) < rect.right && LONG(y) >= rect.top && LONG(y) < rect.bottom) {
                        const UINT i = (y * W + x + (b & 1023)) & 65535;
                        v = mix((mode.extra == Mode::CLEAR ? clearValue(f) : value(inputSeed(f), i)) ^ b);
                    }
                    screen[size_t(y) * W + x] = v;
                }
            }
            for (UINT y = 0; y < H; ++y)
                for (UINT x = 0; x < W; ++x) {
                    const UINT at = y * pitch() + x * 4;
                    test(0, f, x, y, bgra(screen[size_t(y) * W + x]), *reinterpret_cast<const UINT *>(base + at));
                    const UINT strip = x * strips / W;
                    UINT seen = value(geometrySeed(f), strip);
                    if (mode.extra == Mode::VERTEX && f) seen = before[size_t(310) * W + W / 2 + strip];
                    const float z = float((seen & 255) + 1) / 1024.0f;
                    UINT bits;
                    std::memcpy(&bits, &z, 4);
                    test(2, f, x, y, bits, *reinterpret_cast<const UINT *>(base + 2 * image() + at));
                    test(3, f, x, y, strip * 7 + f + 1, base[3 * image() + y * pitch() + x]);
                }
            for (UINT y = 0; y < H / 2 && mode.extra != Mode::PRESENT; ++y)
                for (UINT x = 0; x < W / 2; ++x)
                    // Pixel centers of the half-size image land between texels.
                    test(1, f, x, y, bgra(screen[size_t(2 * y + 1) * W + 2 * x + 1] ^ (lastSeed(f) + x)),
                         *reinterpret_cast<const UINT *>(base + image() + y * pitch() + x * 4));
            if (mode.extra == Mode::SCAN && f)
                for (UINT i = 0; i < elements; ++i)
                    test(4, f, i, 0, before[size_t(i / 256 + 100) * W + i % 256 + W / 2],
                         reinterpret_cast<const UINT *>(data + frameBytes() * ring)[f * elements + i]);
            before.swap(screen);
        }
        const auto *cleared = reinterpret_cast<const UINT *>(data + frameBytes() * ring + UINT64(elements) * 4 * frames);
        for (UINT i = 0; i < 512 * 512; ++i) test(4, count, i, 0, count, cleared[i]);
        readback->Unmap(0, &none);
        checked += pixels;
        const UINT wrong = bad[0] + bad[1] + bad[2] + bad[3] + bad[4];
        std::printf("mode=%s round=%u values=%llu digest=%016llx screen=%u last=%u depth=%u stencil=%u other=%u\n", mode.name,
                    round, (unsigned long long)pixels, (unsigned long long)digest, bad[0], bad[1], bad[2], bad[3], bad[4]);
        if (wrong) ++failures;
    }

    // Real back buffers on a window that is never shown. One for each frame,
    // so every image can be read after all of them were presented.
    struct Screen {
        HWND window = nullptr;
        ComPtr<IDXGISwapChain1> chain;
        std::vector<ComPtr<Resource>> offscreen;
    } screen;
    void attach() {
        WNDCLASSW c{};
        c.lpfnWndProc = DefWindowProcW;
        c.hInstance = GetModuleHandleW(nullptr);
        c.lpszClassName = L"overlap";
        RegisterClassW(&c);
        screen.window = CreateWindowExW(0, c.lpszClassName, L"", WS_POPUP, 0, 0, W, H, nullptr, nullptr, c.hInstance, nullptr);
        require(screen.window != nullptr, "CreateWindowExW");
        ComPtr<IDXGIFactory2> factory;
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        DXGI_SWAP_CHAIN_DESC1 d{};
        d.Width = W;
        d.Height = H;
        d.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        d.SampleDesc.Count = 1;
        d.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT | DXGI_USAGE_SHADER_INPUT;
        d.BufferCount = ring;
        d.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        OK(factory->CreateSwapChainForHwnd(queue.Get(), screen.window, &d, nullptr, nullptr, &screen.chain));
        for (UINT i = 0; i < ring; ++i) {
            screen.offscreen.push_back(targets[i].screen);
            targets[i].screen.Reset();
            OK(screen.chain->GetBuffer(i, IID_PPV_ARGS(&targets[i].screen)));
            device->CreateRenderTargetView(targets[i].screen.Get(), nullptr, targets[i].screenRtv);
        }
    }
    void detach() {
        for (UINT i = 0; i < ring; ++i) {
            targets[i].screen = screen.offscreen[i];
            device->CreateRenderTargetView(targets[i].screen.Get(), nullptr, targets[i].screenRtv);
        }
        lists.clear();
        screen.chain.Reset();
        DestroyWindow(screen.window);
        screen = {};
    }

    void fresh() {
        lists.clear();
        queue.Reset();
        other.Reset();
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
        allocator.Reset();
        OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&allocator)));
        fence.Reset();
        passed.Reset();
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&passed)));
        ticket = 0;
        view = 0;
        // Fresh descriptors. An unwritten one must not look like an old one.
        views.Reset();
        D3D12_DESCRIPTOR_HEAP_DESC d{};
        d.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        d.NumDescriptors = slots * 3 * (frames + 2);
        d.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        OK(device->CreateDescriptorHeap(&d, IID_PPV_ARGS(&views)));
    }

    void run(const Mode &mode) {
        fresh();
        std::printf("begin mode=%s\n", mode.name);
        if (mode.extra == Mode::PLACED) {
            // A buffer and an image share each piece of the heap. Frames
            // use one of the two in turn, in two pieces or in the same one.
            const auto store = buffer(elements * 4, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
            const auto picture = texture(side, side, DXGI_FORMAT_R32_UINT, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
            for (UINT i = 0; i < 2; ++i) {
                aliases[2 * i] = place(store, common, i * heapStep);
                aliases[2 * i + 1] = place(picture, common, i * heapStep);
            }
        }
        const auto kind = mode.extra == Mode::READBACK ? D3D12_COMMAND_LIST_TYPE_COPY : D3D12_COMMAND_LIST_TYPE_COMPUTE;
        const bool pair = mode.extra == Mode::QUEUE || mode.extra == Mode::READBACK;
        if (pair) {
            D3D12_COMMAND_QUEUE_DESC q{};
            q.Type = kind;
            OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&other)));
            otherAllocator.Reset();
            OK(device->CreateCommandAllocator(kind, IID_PPV_ARGS(&otherAllocator)));
        }
        if (mode.extra == Mode::FLIP) return replay(mode);
        if (mode.extra == Mode::PRESENT) attach();
        std::vector<Recorded> all;
        std::vector<List *> beside;
        for (UINT f = 0; f < frames; ++f) all.push_back(record(mode, f));
        for (UINT f = 0; f < frames && pair; ++f) {
            List *cmd = open(otherAllocator.Get(), kind);
            if (mode.extra == Mode::QUEUE)
                fill(cmd, mode, f, all[f].write, inputs[0].Get(), false);
            else
                copyScreen(cmd, f);
            OK(cmd->Close());
            beside.push_back(cmd);
        }
        List *end = collect(mode, false);
        for (UINT f = 0; f < frames; ++f) {
            if (mode.extra == Mode::QUEUE) {
                // Another queue replaces the input, only after this one is done.
                OK(other->Wait(fence.Get(), ticket));
                submit(other.Get(), {beside[f]});
                OK(other->Signal(passed.Get(), f + 1));
                OK(queue->Wait(passed.Get(), f + 1));
            }
            if (mode.extra == Mode::SPLIT) {
                submit(queue.Get(), {all[f].head});
                submit(queue.Get(), {all[f].tail});
            } else {
                submit(queue.Get(), {all[f].head, all[f].tail});
            }
            if (mode.extra == Mode::PRESENT) OK(screen.chain->Present(0, 0));
            if (pair) OK(queue->Signal(fence.Get(), ++ticket));
            if (mode.extra == Mode::READBACK) {
                // Read the finished image elsewhere while this queue moves on.
                OK(other->Wait(fence.Get(), ticket));
                submit(other.Get(), {beside[f]});
                OK(other->Signal(passed.Get(), f + 1));
            }
        }
        if (mode.extra == Mode::READBACK) OK(queue->Wait(passed.Get(), frames));
        submit(queue.Get(), {end});
        wait(queue.Get());
        verify(mode, frames, 1);
        if (mode.extra == Mode::PRESENT) detach();
    }

    // The same closed lists, with their tables rewritten in between.
    void replay(const Mode &mode) {
        Recorded r = record(mode, 0);
        List *end = collect(mode, true);
        for (UINT round = 1; round <= 3; ++round) {
            // The early work writes what the interface reads, then other
            // memory, then what the interface now reads instead.
            Views write, read;
            write.writeData = inputs[round > 1].Get();
            read.data = inputs[round > 2].Get();
            read.screen = targets[0].screen.Get();
            write.screen = targets[ring - 1].screen.Get();
            describe(r.write.at, write);
            describe(r.read.at, read);
            for (UINT n = 0; n < 4; ++n) {
                submit(queue.Get(), {r.head});
                submit(queue.Get(), {r.tail});
            }
            // Nothing in flight may see the next round's views.
            submit(queue.Get(), {end});
            wait(queue.Get());
            verify(mode, 1, round);
        }
    }

    void cost(UINT measured) {
        const Mode mode{"cost", ROOT, false, Mode::NONE};
        fresh();
        std::vector<Recorded> all;
        for (UINT f = 0; f < frames; ++f) all.push_back(record(mode, f));
        LARGE_INTEGER tick, now, start{};
        QueryPerformanceFrequency(&tick);
        const UINT warm = 12;
        for (UINT n = 0; n < measured + warm; ++n) {
            // Two frames in flight, like a game with a waitable swapchain.
            if (ticket > 2 && fence->GetCompletedValue() < ticket - 2) {
                OK(fence->SetEventOnCompletion(ticket - 2, event));
                require(WaitForSingleObject(event, 20000) == WAIT_OBJECT_0, "GPU completion (20s limit)");
            }
            if (n == warm) QueryPerformanceCounter(&start);
            const auto &r = all[n % frames];
            submit(queue.Get(), {r.head});
            submit(queue.Get(), {r.last});
            OK(queue->Signal(fence.Get(), ++ticket));
        }
        QueryPerformanceCounter(&now);
        wait(queue.Get());
        std::printf("cost frames=%u cpu_period_us=%.1f\n", measured,
                    double(now.QuadPart - start.QuadPart) * 1e6 / double(tick.QuadPart) / measured);
    }
};

int main(int argc, char **argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    Probe probe;
    if (argc == 6 && !std::strcmp(argv[1], "cost")) {
        probe.W = 2432;
        probe.H = 1368;
        probe.frames = probe.ring = 2;
        probe.timing = true;
        probe.fills = 68;
        probe.lastScale = 1;
        probe.mainLoops = std::strtoul(argv[3], nullptr, 10);
        probe.uiLoops = std::strtoul(argv[4], nullptr, 10);
        probe.lastLoops = std::strtoul(argv[5], nullptr, 10);
        probe.setup();
        probe.cost(std::strtoul(argv[2], nullptr, 10));
        return 0;
    }
    probe.setup();
    unsigned ran = 0;
    for (const auto &mode : modes) {
        if (argc > 1 && std::strcmp(argv[1], mode.name)) continue;
        probe.run(mode);
        ++ran;
    }
    probe.lists.clear();
    probe.queue.Reset();
    require(ran > 0, "unknown mode");
    std::printf("%s overlap modes=%u checked=%llu failed=%u\n", probe.failures ? "FAIL" : "PASS", ran,
                (unsigned long long)probe.checked, probe.failures);
    return probe.failures ? 2 : 0;
}
