// Offscreen D3D12 regression for the waits of vertex stages (patch 76). All data and shaders are synthetic.
// Usage: vertex-waits.exe [mode] or vertex-waits.exe cost <frames> <pixel loops> <vertex loops> <draws> [neighbor]
//
// Each frame updates its inputs, fills an image slowly, clears another image
// and then draws. The vertices of that last draw read a buffer or a texture.
// In some modes this input is what the clear, or work next to it, has just
// written. Vertices that start too early then see the values of the frame before.
// Others read an older image, a neighbor on the same heap or an empty slot. They
// can start early, and the counts in run.py show that they do.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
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
using Words = std::array<UINT, 4>;
constexpr State target = D3D12_RESOURCE_STATE_RENDER_TARGET, uav = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
constexpr State reads = D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, depthWrite = D3D12_RESOURCE_STATE_DEPTH_WRITE;
constexpr State src = D3D12_RESOURCE_STATE_COPY_SOURCE, dst = D3D12_RESOURCE_STATE_COPY_DEST;
constexpr State common = D3D12_RESOURCE_STATE_COMMON;
constexpr DXGI_FORMAT words = DXGI_FORMAT_R32G32B32A32_UINT;
constexpr UINT side = 64, big = 256, frames = 4, rounds = 2, slices = 3, mips = 3;
constexpr UINT pitch = side * 16, imageBytes = side * pitch, frameBytes = 2 * imageBytes;
static_assert(pitch % 256 == 0 && imageBytes % 512 == 0);

static void require(bool ok, const char *why) {
    if (!ok) {
        std::fprintf(stderr, "FAIL vertex-waits %s\n", why);
        std::exit(1);
    }
}
static void check(HRESULT hr, const char *call, int line) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "FAIL vertex-waits line=%d hr=%08x %s\n", line, UINT(hr), call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call, __LINE__)

static const char hlsl[] = R"(
cbuffer Constants : register(b0) { uint4 seed; uint loops, count, level, spare; };
uint spin(uint v) { [loop] for (uint i = 0; i < loops; ++i) v = v * 1664525u + 1013904223u; return v; }
struct V { float4 position : SV_Position; nointerpolation uint4 data : DATA; };
#if defined(CS)
RWStructuredBuffer<uint4> result : register(u0);
[numthreads(1, 1, 1)] void main() { result[0] = seed + uint4(spin(seed.x), 0, 0, 0); }
#elif defined(PS_SLOW)
uint4 main(V v) : SV_Target0 { uint2 at = (uint2)v.position.xy; return uint4(spin(seed.x + at.x), at, seed.w); }
#elif defined(PS_FLAT)
uint4 main(V v) : SV_Target0 { uint2 at = (uint2)v.position.xy; return v.data + uint4(at.x + 64 * at.y, 0, 0, 0); }
#else
#if defined(VS_BUFFER)
StructuredBuffer<uint4> input : register(t0);
uint4 read() { return input[0]; }
#elif defined(VS_TEXTURE) || defined(VS_LOAD_TEXTURE)
Texture2D<uint4> input : register(t0);
uint4 read() { return input.Load(int3(9, 11, level)); }
#elif defined(VS_ARRAY)
Texture2DArray<uint4> input : register(t0);
uint4 read() { return input.Load(int4(9, 11, level, 0)); }
#elif defined(VS_DEPTH)
Texture2D<float> input : register(t0);
uint4 read() { return uint4(asuint(input.Load(int3(9, 11, 0))), 0, 0, 0); }
#elif defined(VS_LOAD)
StructuredBuffer<uint4> input : register(t0);
uint4 read() { return input[0]; }
#else
uint4 read() { return 0; }
#endif
V main(uint id : SV_VertexID) {
    V v;
    v.position = float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, 0.5, 1.0);
    v.data = read();
#if defined(VS_LOAD) || defined(VS_LOAD_TEXTURE)
    // Small triangles with real work, for the timed frame.
    uint t = id / 3, k = spin(id + v.data.x);
    float2 cell = float2((float)(t & 255), (float)((t >> 8) & 255)) / 128.0 - 1.0;
    v.position = float4(cell + float2((float)(k & 255), (float)((k >> 8) & 255)) * 0.00004, 0.5, 1.0);
#endif
    return v;
}
#endif
)";

struct Constants { Words seed{}; UINT loops = 0, count = 0, level = 0, spare = 0; };

struct Mode {
    const char *name;
    enum Read { BUFFER, TEXTURE, ARRAY, DEPTH } read;
    // What the vertices read: data from before the slow image, what the clear writes, or the slow image.
    enum Source { APART, CLEARED, DRAWN } source;
    enum Extra { NONE, TWICE, MIP, SLICE, PLACED, COVERED, REBIND, UAV_BARRIER, ALIAS_BARRIER, SPLIT_BARRIER,
                 COMPUTE_BEFORE, COMPUTE_AFTER, COPY_AFTER, RECT, LISTS, SUBMISSIONS, RESEAL, QUERY, FOLD,
                 NEIGHBOR, SAME_BYTES, EMPTY, EMPTY_COPY, UNWRITTEN, UNWRITTEN_COPY, OLDER, REUSED } extra;
};
constexpr Mode modes[] = {
    {"buffer", Mode::BUFFER, Mode::APART, Mode::NONE},
    {"texture", Mode::TEXTURE, Mode::APART, Mode::NONE},
    {"twice", Mode::BUFFER, Mode::APART, Mode::TWICE},
    {"color", Mode::TEXTURE, Mode::CLEARED, Mode::NONE},
    {"color-twice", Mode::TEXTURE, Mode::CLEARED, Mode::TWICE},
    {"drawn", Mode::TEXTURE, Mode::DRAWN, Mode::NONE},
    {"mip", Mode::TEXTURE, Mode::CLEARED, Mode::MIP},
    {"slice", Mode::ARRAY, Mode::CLEARED, Mode::SLICE},
    {"depth", Mode::DEPTH, Mode::CLEARED, Mode::NONE},
    {"placed", Mode::BUFFER, Mode::APART, Mode::PLACED},
    {"placed-color", Mode::TEXTURE, Mode::CLEARED, Mode::PLACED},
    {"covered", Mode::BUFFER, Mode::APART, Mode::COVERED},
    {"rebind", Mode::TEXTURE, Mode::APART, Mode::REBIND},
    {"uav-barrier", Mode::BUFFER, Mode::APART, Mode::UAV_BARRIER},
    {"alias-barrier", Mode::BUFFER, Mode::APART, Mode::ALIAS_BARRIER},
    {"split-barrier", Mode::BUFFER, Mode::APART, Mode::SPLIT_BARRIER},
    {"compute-before", Mode::BUFFER, Mode::APART, Mode::COMPUTE_BEFORE},
    {"compute-after", Mode::BUFFER, Mode::APART, Mode::COMPUTE_AFTER},
    {"copy-after", Mode::BUFFER, Mode::APART, Mode::COPY_AFTER},
    {"rect", Mode::TEXTURE, Mode::CLEARED, Mode::RECT},
    {"lists", Mode::BUFFER, Mode::APART, Mode::LISTS},
    {"lists-color", Mode::TEXTURE, Mode::CLEARED, Mode::LISTS},
    {"reseal", Mode::TEXTURE, Mode::DRAWN, Mode::RESEAL},
    {"submissions", Mode::BUFFER, Mode::APART, Mode::SUBMISSIONS},
    {"query", Mode::BUFFER, Mode::APART, Mode::QUERY},
    {"fold", Mode::BUFFER, Mode::APART, Mode::FOLD},
    {"neighbor", Mode::TEXTURE, Mode::APART, Mode::NEIGHBOR},
    {"same-bytes", Mode::TEXTURE, Mode::CLEARED, Mode::SAME_BYTES},
    {"empty", Mode::TEXTURE, Mode::APART, Mode::EMPTY},
    {"empty-copy", Mode::TEXTURE, Mode::APART, Mode::EMPTY_COPY},
    {"unwritten", Mode::TEXTURE, Mode::APART, Mode::UNWRITTEN},
    {"unwritten-copy", Mode::TEXTURE, Mode::APART, Mode::UNWRITTEN_COPY},
    {"older", Mode::TEXTURE, Mode::DRAWN, Mode::OLDER},
    {"reused", Mode::TEXTURE, Mode::DRAWN, Mode::REUSED},
};

struct Probe {
    ComPtr<ID3D12Device> device;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12Fence> fence;
    HANDLE event = nullptr;
    ComPtr<ID3D12RootSignature> root;
    std::map<std::string, ComPtr<ID3D12PipelineState>> pipelines;
    ComPtr<ID3D12DescriptorHeap> views, staging, rtvs, dsvs;
    ComPtr<ID3D12QueryHeap> queries;
    ComPtr<ID3D12Heap> heap;
    ComPtr<Resource> upload, readback, input, still, cleared, spare, quick, slow, tail, output, covering, samples, beside;
    std::vector<ComPtr<List>> lists;
    UINT64 ticket = 0, checked = 0;
    UINT failures = 0, pixelLoops = 6000;

    static D3D12_RESOURCE_DESC buffer(UINT64 bytes, bool writable = false) {
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        d.Width = bytes;
        d.Height = d.DepthOrArraySize = d.MipLevels = d.SampleDesc.Count = 1;
        d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        if (writable) d.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        return d;
    }
    static D3D12_RESOURCE_DESC image(UINT size, DXGI_FORMAT format, UINT layers = 1, UINT levels = 1) {
        D3D12_RESOURCE_DESC d{};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = d.Height = size;
        d.DepthOrArraySize = UINT16(layers);
        d.MipLevels = UINT16(levels);
        d.SampleDesc.Count = 1;
        d.Format = format;
        d.Flags = format == words ? D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET : D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
        return d;
    }
    ComPtr<Resource> make(const D3D12_RESOURCE_DESC &d, State state, D3D12_HEAP_TYPE type = D3D12_HEAP_TYPE_DEFAULT) {
        D3D12_HEAP_PROPERTIES h{};
        h.Type = type;
        h.CreationNodeMask = h.VisibleNodeMask = 1;
        ComPtr<Resource> r;
        OK(device->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }
    UINT64 allocation(const D3D12_RESOURCE_DESC &d) {
        const auto info = device->GetResourceAllocationInfo(0, 1, &d);
        return info.SizeInBytes;
    }
    ComPtr<Resource> place(const D3D12_RESOURCE_DESC &d, UINT64 offset, State state) {
        ComPtr<Resource> r;
        OK(device->CreatePlacedResource(heap.Get(), offset, &d, state, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }

    static ComPtr<ID3DBlob> compile(const char *define, const char *profile) {
        const D3D_SHADER_MACRO macros[] = {{define, "1"}, {nullptr, nullptr}};
        ComPtr<ID3DBlob> blob, errors;
        HRESULT hr = D3DCompile(hlsl, sizeof(hlsl) - 1, nullptr, macros, nullptr, "main", profile, 0, 0, &blob, &errors);
        if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()), (const char *)errors->GetBufferPointer());
        OK(hr);
        return blob;
    }
    void pipeline(const char *vs, const char *ps) {
        D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
        auto v = compile(vs, "vs_5_0"), f = compile(ps, "ps_5_0");
        p.pRootSignature = root.Get();
        p.VS = {v->GetBufferPointer(), v->GetBufferSize()};
        p.PS = {f->GetBufferPointer(), f->GetBufferSize()};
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
        p.NumRenderTargets = 1;
        p.RTVFormats[0] = words;
        p.SampleDesc.Count = 1;
        OK(device->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pipelines[std::string(vs) + ps])));
    }

    void setup() {
        ComPtr<IDXGIFactory1> factory;
        ComPtr<IDXGIAdapter1> adapter;
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        OK(factory->EnumAdapters1(0, &adapter));
        DXGI_ADAPTER_DESC1 a{};
        OK(adapter->GetDesc1(&a));
        require(!(a.Flags & DXGI_ADAPTER_FLAG_SOFTWARE), "hardware adapter required");
        OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
        OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&allocator)));
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
        event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        require(event != nullptr, "CreateEventW");

        D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
        D3D12_ROOT_PARAMETER params[3]{};
        params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        params[0].Constants = {0, 0, sizeof(Constants) / 4};
        params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        params[1].DescriptorTable = {1, &range};
        params[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        D3D12_ROOT_SIGNATURE_DESC sig{};
        sig.NumParameters = 3;
        sig.pParameters = params;
        ComPtr<ID3DBlob> bytes;
        OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &bytes, nullptr));
        OK(device->CreateRootSignature(0, bytes->GetBufferPointer(), bytes->GetBufferSize(), IID_PPV_ARGS(&root)));
        pipeline("VS_EMPTY", "PS_SLOW");
        for (const char *vs : {"VS_EMPTY", "VS_BUFFER", "VS_TEXTURE", "VS_ARRAY", "VS_DEPTH", "VS_LOAD", "VS_LOAD_TEXTURE"}) pipeline(vs, "PS_FLAT");
        auto cs = compile("CS", "cs_5_0");
        D3D12_COMPUTE_PIPELINE_STATE_DESC c{};
        c.pRootSignature = root.Get();
        c.CS = {cs->GetBufferPointer(), cs->GetBufferSize()};
        OK(device->CreateComputePipelineState(&c, IID_PPV_ARGS(&pipelines["CS"])));

        D3D12_DESCRIPTOR_HEAP_DESC h{};
        h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        h.NumDescriptors = 4;
        h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&views)));  // Nothing writes slot 3 of either heap.
        h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
        OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&staging)));
        h = {D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 8, D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
        OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtvs)));
        h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV;
        OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsvs)));
        D3D12_QUERY_HEAP_DESC q{D3D12_QUERY_HEAP_TYPE_OCCLUSION, 1, 0};
        OK(device->CreateQueryHeap(&q, IID_PPV_ARGS(&queries)));

        upload = make(buffer(frames * (imageBytes + 512)), D3D12_RESOURCE_STATE_GENERIC_READ, D3D12_HEAP_TYPE_UPLOAD);
        BYTE *p = nullptr;
        const D3D12_RANGE none{0, 0};
        OK(upload->Map(0, &none, (void **)&p));
        for (UINT f = 0; f < frames; ++f) {
            const Words v = data(f);
            for (UINT i = 0; i < imageBytes / 16; ++i) std::memcpy(p + f * imageBytes + 16 * i, v.data(), 16);
            for (UINT i = 0; i < 32; ++i) std::memcpy(p + frames * imageBytes + f * 512 + 16 * i, v.data(), 16);
        }
        upload->Unmap(0, nullptr);
        readback = make(buffer(frames * frameBytes), dst, D3D12_HEAP_TYPE_READBACK);
        input = make(buffer(512, true), common);
        samples = make(buffer(512), common);
        quick = make(image(side, words), target);
        slow = make(image(big, words), target);
        tail = make(image(big, words), target);
        output = make(image(side, words), target);
        still = make(image(side, words), reads);
        rtv(quick.Get(), 0);
        rtv(slow.Get(), 1);
        rtv(output.Get(), 2);
        rtv(tail.Get(), 5);
    }

    D3D12_CPU_DESCRIPTOR_HANDLE handle(ID3D12DescriptorHeap *h, UINT i) {
        auto at = h->GetCPUDescriptorHandleForHeapStart();
        at.ptr += SIZE_T(i) * device->GetDescriptorHandleIncrementSize(h->GetDesc().Type);
        return at;
    }
    void rtv(Resource *r, UINT i, UINT level = 0, UINT layer = 0) {
        D3D12_RENDER_TARGET_VIEW_DESC v{};
        v.Format = words;
        if (r->GetDesc().DepthOrArraySize > 1) {
            v.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2DARRAY;
            v.Texture2DArray = {level, layer, 1, 0};
        } else {
            v.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
            v.Texture2D.MipSlice = level;
        }
        device->CreateRenderTargetView(r, &v, handle(rtvs.Get(), i));
    }
    void srv(Resource *r, UINT i) {
        const auto d = r->GetDesc();
        D3D12_SHADER_RESOURCE_VIEW_DESC v{};
        v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        v.Format = d.Format == DXGI_FORMAT_R32_TYPELESS ? DXGI_FORMAT_R32_FLOAT : d.Format;
        if (d.Dimension == D3D12_RESOURCE_DIMENSION_BUFFER) {
            v.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
            v.Buffer = {0, 4, 16, D3D12_BUFFER_SRV_FLAG_NONE};
        } else if (d.DepthOrArraySize > 1) {
            v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2DARRAY;
            v.Texture2DArray = {0, d.MipLevels, 0, d.DepthOrArraySize, 0, 0};
        } else {
            v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
            v.Texture2D = {0, d.MipLevels, 0, 0};
        }
        device->CreateShaderResourceView(r, &v, handle(views.Get(), i));
    }

    static Words data(UINT f) { const UINT n = 100 * f + 7; return {n, 3 * n + 1, 5 * n + 2, 7 * n + 3}; }
    static Words tint(UINT f) { const UINT n = 90 * f + 5; return {n, 2 * n + 1, 4 * n + 1, 6 * n + 1}; }
    static float deep(UINT f) { return float(f + 1) / 16.0f; }
    static UINT spin(UINT v, UINT loops) { while (loops--) v = v * 1664525u + 1013904223u; return v; }
    static constexpr UINT computeLoops = 400000;

    static void transition(List *cmd, Resource *r, State before, State after,
                           D3D12_RESOURCE_BARRIER_FLAGS flags = D3D12_RESOURCE_BARRIER_FLAG_NONE) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Flags = flags;
        b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
        cmd->ResourceBarrier(1, &b);
    }
    static void barrier(List *cmd, D3D12_RESOURCE_BARRIER_TYPE type) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = type;
        cmd->ResourceBarrier(1, &b);
    }
    List *begin() {
        ComPtr<List> cmd;
        OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator.Get(), nullptr, IID_PPV_ARGS(&cmd)));
        lists.push_back(cmd);
        ID3D12DescriptorHeap *heaps[] = {views.Get()};
        cmd->SetDescriptorHeaps(1, heaps);
        cmd->SetGraphicsRootSignature(root.Get());
        cmd->SetComputeRootSignature(root.Get());
        cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        return cmd.Get();
    }
    void draw(List *cmd, const char *pso, UINT rtv, UINT size, const Constants &c, UINT vertices = 3, UINT slot = 0) {
        const auto view = handle(rtvs.Get(), rtv);
        const D3D12_VIEWPORT port{0, 0, float(size), float(size), 0, 1};
        const D3D12_RECT all{0, 0, LONG(size), LONG(size)};
        cmd->SetPipelineState(pipelines.at(pso).Get());
        cmd->OMSetRenderTargets(1, &view, FALSE, nullptr);
        cmd->RSSetViewports(1, &port);
        cmd->RSSetScissorRects(1, &all);
        cmd->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        auto table = views->GetGPUDescriptorHandleForHeapStart();
        table.ptr += UINT64(slot) * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        cmd->SetGraphicsRootDescriptorTable(1, table);
        cmd->DrawInstanced(vertices, 1, 0, 0);
    }
    void clear(List *cmd, UINT f, UINT rtv, const D3D12_RECT *rect = nullptr) {
        const Words t = tint(f);
        const FLOAT color[] = {FLOAT(t[0]), FLOAT(t[1]), FLOAT(t[2]), FLOAT(t[3])};
        cmd->ClearRenderTargetView(handle(rtvs.Get(), rtv), color, rect ? 1 : 0, rect);
    }
    void fill(List *cmd, UINT f) {
        transition(cmd, input.Get(), reads, uav);
        cmd->SetPipelineState(pipelines.at("CS").Get());
        Constants c;
        c.seed = data(f);
        c.loops = computeLoops;
        cmd->SetComputeRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
        cmd->SetComputeRootUnorderedAccessView(2, input->GetGPUVirtualAddress());
        cmd->Dispatch(1, 1, 1);
        transition(cmd, input.Get(), uav, reads);
    }
    void copyInput(List *cmd, UINT f, State before) {
        transition(cmd, input.Get(), before, dst);
        cmd->CopyBufferRegion(input.Get(), 0, upload.Get(), frames * imageBytes + f * 512, 512);
        transition(cmd, input.Get(), dst, reads);
    }
    void copyImage(List *cmd, Resource *r, UINT64 offset, bool in, State state, UINT sub = 0) {
        transition(cmd, r, state, in ? dst : src);
        D3D12_TEXTURE_COPY_LOCATION tex{}, buf{};
        tex.pResource = r;
        tex.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        tex.SubresourceIndex = sub;
        buf.pResource = in ? upload.Get() : readback.Get();
        buf.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        buf.PlacedFootprint = {offset, {words, side, side, 1, pitch}};
        const D3D12_BOX box{0, 0, 0, side, side, 1};
        cmd->CopyTextureRegion(in ? &tex : &buf, 0, 0, 0, in ? &buf : &tex, &box);
        transition(cmd, r, in ? dst : src, state);
    }

    void prepare(const Mode &m) {
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
        lists.clear();
        OK(allocator->Reset());
        cleared.Reset(); spare.Reset(); covering.Reset(); beside.Reset(); heap.Reset();
        const bool depth = m.read == Mode::DEPTH;
        const auto d = m.extra == Mode::MIP ? image(4 * side, words, 1, mips) : m.extra == Mode::SLICE ? image(side, words, slices) :
                       image(side, depth ? DXGI_FORMAT_R32_TYPELESS : words);
        if (m.extra == Mode::PLACED || m.extra == Mode::COVERED || m.extra == Mode::NEIGHBOR || m.extra == Mode::SAME_BYTES) {
            D3D12_HEAP_DESC h{};
            h.SizeInBytes = 4 * 1024 * 1024;
            h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
            h.Properties.CreationNodeMask = h.Properties.VisibleNodeMask = 1;
            OK(device->CreateHeap(&h, IID_PPV_ARGS(&heap)));
            // The image in the middle of the heap is cleared. Its neighbor ends where it begins.
            const UINT64 at = m.extra == Mode::NEIGHBOR ? 1024 * 1024 : 0;
            cleared = place(d, at, target);
            if (m.extra == Mode::NEIGHBOR) beside = place(d, at - allocation(d), reads);
            if (m.extra == Mode::SAME_BYTES) beside = place(d, at, reads);
        } else {
            cleared = make(d, depth ? depthWrite : target);
        }
        spare = make(image(side, words), target);
        if (depth) {
            D3D12_DEPTH_STENCIL_VIEW_DESC v{};
            v.Format = DXGI_FORMAT_D32_FLOAT;
            v.ViewDimension = D3D12_DSV_DIMENSION_TEXTURE2D;
            device->CreateDepthStencilView(cleared.Get(), &v, handle(dsvs.Get(), 0));
        } else {
            rtv(cleared.Get(), 3, m.extra == Mode::MIP ? 2 : 0, m.extra == Mode::SLICE ? 2 : 0);
        }
        rtv(spare.Get(), 4);
        srv(beside ? beside.Get() : m.source == Mode::CLEARED ? cleared.Get() : m.source == Mode::DRAWN ? slow.Get() :
            m.read == Mode::BUFFER ? input.Get() : still.Get(), 0);
        if (m.extra == Mode::EMPTY || m.extra == Mode::EMPTY_COPY) {
            D3D12_SHADER_RESOURCE_VIEW_DESC v{};
            v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
            v.Format = words;
            v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
            v.Texture2D.MipLevels = 1;
            const bool copy = m.extra == Mode::EMPTY_COPY;
            device->CreateShaderResourceView(nullptr, &v, handle((copy ? staging : views).Get(), 0));
            if (copy)
                device->CopyDescriptorsSimple(1, handle(views.Get(), 0), handle(staging.Get(), 0), D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        }
        if (m.extra == Mode::UNWRITTEN_COPY)
            device->CopyDescriptorsSimple(1, handle(views.Get(), 0), handle(staging.Get(), 3), D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    }

    void record(const Mode &m, UINT f) {
        auto *cmd = begin();
        const bool depth = m.read == Mode::DEPTH, extraLists = m.extra == Mode::LISTS || m.extra == Mode::SUBMISSIONS || m.extra == Mode::RESEAL;
        auto next = [&] {
            if (!extraLists) return;
            OK(cmd->Close());
            cmd = begin();
        };
        if (heap && !f) {
            D3D12_RESOURCE_BARRIER b{};
            b.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
            b.Aliasing.pResourceAfter = cleared.Get();
            cmd->ResourceBarrier(1, &b);
            cmd->DiscardResource(cleared.Get(), nullptr);
        }
        copyInput(cmd, f, f ? reads : common);
        copyImage(cmd, still.Get(), f * imageBytes, true, reads);
        if (m.extra == Mode::NEIGHBOR) copyImage(cmd, beside.Get(), f * imageBytes, true, reads);
        Constants c;
        draw(cmd, "VS_EMPTYPS_FLAT", 0, side, c);
        c.seed = data(f);
        c.loops = pixelLoops;
        if (m.extra == Mode::COMPUTE_BEFORE)
            fill(cmd, f);
        else
            draw(cmd, "VS_EMPTYPS_SLOW", 1, big, c);
        next();
        // A special barrier in front of the clear. Work before it is then older than the clear.
        if (m.extra == Mode::RESEAL) barrier(cmd, D3D12_RESOURCE_BARRIER_TYPE_ALIASING);
        if (m.extra == Mode::QUERY) cmd->BeginQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
        if (m.extra == Mode::OLDER) {
            // Another slow image on top. The vertices have to wait for the first one only.
            Constants more = c;
            more.seed[0] += 1;
            draw(cmd, "VS_EMPTYPS_SLOW", 5, big, more);
        }
        // More passes than the driver has fences. The one of the slow image is used again.
        if (m.extra == Mode::REUSED)
            for (UINT i = 0; i < 140; ++i) clear(cmd, f, 4);
        if (m.extra == Mode::TWICE) {
            // The same image twice. Only the second color may be seen.
            clear(cmd, f + 1, 3);
            clear(cmd, f, 4);
        }
        const D3D12_RECT inner{0, 0, side, side - 1};
        if (depth)
            cmd->ClearDepthStencilView(handle(dsvs.Get(), 0), D3D12_CLEAR_FLAG_DEPTH, deep(f), 0, 0, nullptr);
        else
            clear(cmd, f, m.extra == Mode::FOLD ? 2 : 3, m.extra == Mode::RECT ? &inner : nullptr);
        if (m.extra == Mode::UAV_BARRIER) barrier(cmd, D3D12_RESOURCE_BARRIER_TYPE_UAV);
        if (m.extra == Mode::ALIAS_BARRIER) barrier(cmd, D3D12_RESOURCE_BARRIER_TYPE_ALIASING);
        if (m.extra == Mode::SPLIT_BARRIER)
            transition(cmd, spare.Get(), target, src, D3D12_RESOURCE_BARRIER_FLAG_BEGIN_ONLY);
        if (m.extra == Mode::COMPUTE_AFTER) fill(cmd, f);
        if (m.extra == Mode::COPY_AFTER) copyInput(cmd, (f + 1) % frames, reads);
        const State write = depth ? depthWrite : target;
        Resource *made = m.source == Mode::DRAWN ? slow.Get() : cleared.Get();
        if (m.source != Mode::APART) transition(cmd, made, write, reads);
        next();
        static const char *const vs[] = {"VS_BUFFERPS_FLAT", "VS_TEXTUREPS_FLAT", "VS_ARRAYPS_FLAT", "VS_DEPTHPS_FLAT"};
        c = {};
        c.level = m.extra == Mode::MIP || m.extra == Mode::SLICE ? 2 : 0;
        draw(cmd, vs[m.read], 2, side, c, 3, m.extra == Mode::UNWRITTEN ? 3 : 0);
        if (m.extra == Mode::QUERY) {
            cmd->EndQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
            transition(cmd, samples.Get(), f ? src : common, dst);
            cmd->ResolveQueryData(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0, 1, samples.Get(), 0);
            transition(cmd, samples.Get(), dst, src);
        }
        if (m.extra == Mode::SPLIT_BARRIER) {
            transition(cmd, spare.Get(), target, src, D3D12_RESOURCE_BARRIER_FLAG_END_ONLY);
            transition(cmd, spare.Get(), src, target);
        }
        if (m.source != Mode::APART) transition(cmd, made, reads, write);
        copyImage(cmd, output.Get(), UINT64(f) * frameBytes, false, target);
        const UINT64 second = UINT64(f) * frameBytes + imageBytes;
        if (!depth && m.extra != Mode::FOLD)
            copyImage(cmd, cleared.Get(), second, false, target, c.level);
        else
            copyImage(cmd, slow.Get(), second, false, target);
        OK(cmd->Close());
    }

    // What the vertices must have read, for each pixel of the last draw.
    Words expected(const Mode &m, UINT f, UINT round) {
        Words v = data(f);
        if (m.extra == Mode::EMPTY || m.extra == Mode::EMPTY_COPY || m.extra == Mode::UNWRITTEN ||
            m.extra == Mode::UNWRITTEN_COPY) {
            v = {};
        } else if (m.read == Mode::DEPTH) {
            const float z = deep(f);
            v = {};
            std::memcpy(&v[0], &z, 4);
        } else if (m.source == Mode::DRAWN) {
            v = {spin(v[0] + 9, pixelLoops), 9, 11, v[3]};
        } else if (m.source == Mode::CLEARED || (m.extra == Mode::REBIND && round)) {
            v = tint(f);
        } else if (m.extra == Mode::COPY_AFTER) {
            v = data((f + 1) % frames);
        } else if (m.extra == Mode::COMPUTE_BEFORE || m.extra == Mode::COMPUTE_AFTER) {
            v[0] += spin(v[0], computeLoops);
        }
        return v;
    }
    void verify(const Mode &m, UINT round) {
        const BYTE *p = nullptr;
        const D3D12_RANGE all{0, frames * frameBytes}, none{0, 0};
        OK(readback->Map(0, &all, (void **)&p));
        UINT wrong = 0;
        auto compare = [&](UINT f, const char *what, UINT x, UINT y, UINT64 at, const Words &want) {
            Words got;
            std::memcpy(got.data(), p + at + y * pitch + x * 16, 16);
            checked += 4;
            if (got != want && wrong++ < 4)
                std::printf("wrong mode=%s round=%u frame=%u %s x=%u y=%u expected=%u,%u,%u,%u got=%u,%u,%u,%u\n", m.name, round, f, what,
                            x, y, want[0], want[1], want[2], want[3], got[0], got[1], got[2], got[3]);
        };
        std::array<UINT, side> column{};
        for (UINT f = 0; f < frames; ++f) {
            const Words base = expected(m, f, round), t = tint(f), d = data(f);
            const bool slowImage = m.read == Mode::DEPTH || m.extra == Mode::FOLD;
            if (slowImage)
                for (UINT x = 0; x < side; ++x) column[x] = spin(d[0] + x, pixelLoops);
            for (UINT y = 0; y < side; ++y)
                for (UINT x = 0; x < side; ++x) {
                    Words v = base;
                    v[0] += x + 64 * y;
                    compare(f, "draw", x, y, UINT64(f) * frameBytes, v);
                    v = slowImage ? Words{column[x], x, y, d[3]} : t;
                    if (m.extra == Mode::RECT && y == side - 1) continue;  // Outside the cleared part.
                    compare(f, slowImage ? "slow" : "clear", x, y, UINT64(f) * frameBytes + imageBytes, v);
                }
        }
        readback->Unmap(0, &none);
        std::printf("mode=%s round=%u wrong=%u\n", m.name, round, wrong);
        failures += wrong != 0;
    }
    void finish() {
        OK(queue->Signal(fence.Get(), ++ticket));
        OK(fence->SetEventOnCompletion(ticket, event));
        const DWORD status = WaitForSingleObject(event, 15000);
        OK(device->GetDeviceRemovedReason());
        require(status == WAIT_OBJECT_0 && fence->GetCompletedValue() == ticket, "GPU completion (15s limit)");
    }

    void run(const Mode &m) {
        prepare(m);
        for (UINT f = 0; f < frames; ++f) record(m, f);
        const UINT per = UINT(lists.size()) / frames, batch = m.extra == Mode::SUBMISSIONS ? 1 : per;
        for (UINT round = 0; round < rounds; ++round) {
            // The closed lists run twice. In between, their table can point
            // elsewhere, or a buffer can take the memory of the cleared image.
            if (round && m.extra == Mode::REBIND) srv(cleared.Get(), 0);
            if (round && m.extra == Mode::COVERED) covering = place(buffer(65536), 0, common);
            for (UINT i = 0; i < lists.size(); i += batch) {
                ID3D12CommandList *set[4]{};
                for (UINT n = 0; n < batch; ++n) set[n] = lists[i + n].Get();
                queue->ExecuteCommandLists(batch, set);
            }
            finish();
            verify(m, round);
        }
        std::printf("end mode=%s\n", m.name);
        queue.Reset();  // Its counters follow this line.
    }

    // A slow image, a clear, then many small triangles. Few loops and many draws are limited by geometry.
    // With neighbor, the vertices read an image that lies next to the cleared one on its heap.
    void cost(UINT count, UINT pixels, UINT vertices, UINT draws, bool neighbor) {
        const Mode *mode = modes;
        while (neighbor && mode->extra != Mode::NEIGHBOR) ++mode;
        prepare(*mode);
        auto *cmd = begin();
        copyInput(cmd, 0, common);
        if (neighbor) copyImage(cmd, beside.Get(), 0, true, reads);
        OK(cmd->Close());
        cmd = begin();
        Constants c;
        draw(cmd, "VS_EMPTYPS_FLAT", 0, side, c);
        c.loops = pixels;
        draw(cmd, "VS_EMPTYPS_SLOW", 1, big, c);
        clear(cmd, 0, 3);
        c.loops = vertices;
        for (UINT i = 0; i < draws; ++i) draw(cmd, neighbor ? "VS_LOAD_TEXTUREPS_FLAT" : "VS_LOADPS_FLAT", 2, side, c, 3 * 65536);
        OK(cmd->Close());
        ID3D12CommandList *first = lists[0].Get(), *frame = lists[1].Get();
        queue->ExecuteCommandLists(1, &first);
        for (UINT i = 0; i < count; ++i) {
            queue->ExecuteCommandLists(1, &frame);
            if (i % 8 == 7) finish();
        }
        finish();
        std::printf("end mode=cost\n");
        queue.Reset();
    }
};

int main(int argc, char **argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    Probe probe;
    probe.setup();
    if ((argc == 6 || (argc == 7 && !std::strcmp(argv[6], "neighbor"))) && !std::strcmp(argv[1], "cost")) {
        probe.cost(UINT(std::atoi(argv[2])), UINT(std::atoi(argv[3])), UINT(std::atoi(argv[4])), UINT(std::atoi(argv[5])), argc == 7);
        return 0;
    }
    UINT count = 0;
    for (const auto &m : modes)
        if (argc == 1 || (argc == 2 && !std::strcmp(argv[1], m.name))) {
            probe.run(m);
            ++count;
        }
    require(count > 0, "usage: vertex-waits.exe [mode]");
    CloseHandle(probe.event);
    std::printf("%s vertex-waits modes=%u checked=%llu failures=%u\n", probe.failures ? "FAIL" : "PASS", count,
                (unsigned long long)probe.checked, probe.failures);
    return probe.failures ? 2 : 0;
}
