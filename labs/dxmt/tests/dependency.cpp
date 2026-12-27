// Offscreen D3D12 render dependency regression. All data and shaders are synthetic.
// Usage: lead.exe [joined|split|barrier|alias]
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
#include <vector>

using Microsoft::WRL::ComPtr;
using List = ID3D12GraphicsCommandList;
using Resource = ID3D12Resource;
using Words = std::array<UINT, 4>;
using State = D3D12_RESOURCE_STATES;
constexpr State rt = D3D12_RESOURCE_STATE_RENDER_TARGET;
constexpr State vsRead = D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE;
constexpr State src = D3D12_RESOURCE_STATE_COPY_SOURCE, dst = D3D12_RESOURCE_STATE_COPY_DEST;
constexpr State common = D3D12_RESOURCE_STATE_COMMON;
constexpr auto format = DXGI_FORMAT_R8G8B8A8_UINT;
constexpr UINT W = 317, H = 193, pitch = 1280, guard = 512;
constexpr UINT stride = (guard + H * pitch + guard + 511) & ~511u;
constexpr UINT frames = 6, images = 3, records = 3, rounds = 2;
#ifdef TEST_TEXTURE_LEAD
constexpr UINT textureOffset = 2;
#else
constexpr UINT textureOffset = 0;
#endif
constexpr UINT frameBytes = records * 512, readBytes = frames * images * stride;
constexpr D3D12_RANGE none{0, 0}, whole{0, readBytes};
constexpr D3D12_VIEWPORT viewport{0, 0, W, H, 0, 1};
constexpr D3D12_RECT full{0, 0, W, H}, left{0, 0, 181, H}, right{137, 0, W, H};
constexpr D3D12_RECT corner{240, 125, W, H};
static_assert(sizeof(UINT) == 4 && pitch >= W * 4 && pitch % 256 == 0);
static_assert((stride | guard) % 512 == 0);
enum Mode { JOINED, SPLIT, BARRIER, ALIAS, MODES };
constexpr const char *modeName[] = {"joined", "split", "barrier", "alias"};
constexpr const char *imageName[] = {"writer", "mixed", "indexed"};
enum Kind { WRITER, TEXTURE, BUFFER };

static void require(bool ok, const char *why) {
    if (!ok) {
        std::fprintf(stderr, "FAIL dependency %s\n", why);
        std::exit(1);
    }
}
static void check(HRESULT hr, const char *call, int line) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "FAIL dependency line=%d hr=%08x %s\n", line, UINT(hr), call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call, __LINE__)

// Compiled separately so that only TEXTURE declares a vertex texture read.
// Each triangle has one constant payload. The index's low bits form the
// full-screen triangle and the high bits independently identify the update.
static const char vertex[] = R"(
#if KIND == 1
Texture2D<uint4> previous : register(t0);
#elif KIND == 2
cbuffer Constants : register(b0) { uint4 seed; };
StructuredBuffer<uint4> fields : register(t0);
#endif
struct V { float4 position : SV_Position; float4 data : TEXCOORD0; };
V main(uint id : SV_VertexID) {
    V v;
    v.position = float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, 0.5, 1.0);
#if KIND == 0
    v.data = 0;
#elif KIND == 1
    uint4 a = previous.Load(int3(7, 4, 0));
    uint4 b = previous.Load(int3(171, 97, 0));
    uint4 c = previous.Load(int3(309, 187, 0));
    v.data = float4(a.x, b.y, c.z, a.w + b.w + c.w);
#else
    uint4 f = fields[0];
    uint tag = id >> 2;
    v.data = float4(seed.x, f.y, tag, seed.w + f.w + tag);
#endif
    return v;
}
)";
static const char pixel[] = R"(
#if KIND == 0
cbuffer Constants : register(b0) { uint4 seed; };
#endif
uint4 main(float4 position : SV_Position, float4 data : TEXCOORD0) : SV_Target0 {
    uint x = (uint)position.x;
    uint y = (uint)position.y;
#if KIND == 0
    uint4 v = seed;
#else
    uint4 v = (uint4)(data + 0.5);
#endif
    return (v + uint4(x+y*3, y+x*7, x*5+y*11, x*13+y*17)) & 255;
}
)";

static ComPtr<ID3DBlob> compile(const char *source, const char *profile, UINT kind) {
    const char *defines[] = {"0", "1", "2"};
    const D3D_SHADER_MACRO macros[] = {{"KIND", defines[kind]}, {nullptr, nullptr}};
    ComPtr<ID3DBlob> blob, errors;
    std::printf("compile profile=%s kind=%u\n", profile, kind);
    HRESULT result = D3DCompile(source, std::strlen(source), nullptr, macros, nullptr, "main", profile,
                                0, 0, &blob, &errors);
    if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()),
                             static_cast<const char *>(errors->GetBufferPointer()));
    OK(result);
    require(blob != nullptr, "missing shader bytecode");
    return blob;
}

struct Pipeline {
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pso;

    void create(ID3D12Device *d, Kind kind, ID3DBlob *ps) {
        D3D12_DESCRIPTOR_RANGE ranges[] = {
            {D3D12_DESCRIPTOR_RANGE_TYPE_CBV, 1, 0, 0, 0},
            {D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, D3D12_DESCRIPTOR_RANGE_OFFSET_APPEND}
        };
        D3D12_ROOT_PARAMETER param{};
        param.ShaderVisibility = D3D12_SHADER_VISIBILITY_VERTEX;
        if (kind == WRITER) {
            param.ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
            param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
            param.Constants = {0, 0, 4};
        } else {
            param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
            if (kind == TEXTURE) ranges[1].OffsetInDescriptorsFromTableStart = textureOffset;
            param.DescriptorTable = kind == TEXTURE ? D3D12_ROOT_DESCRIPTOR_TABLE{1, &ranges[1]}
                                                    : D3D12_ROOT_DESCRIPTOR_TABLE{2, ranges};
        }
        D3D12_ROOT_SIGNATURE_DESC sig{};
        sig.NumParameters = 1;
        sig.pParameters = &param;
        sig.Flags = D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT;
        ComPtr<ID3DBlob> bytes;
        OK(D3D12SerializeRootSignature(&sig, D3D_ROOT_SIGNATURE_VERSION_1, &bytes, nullptr));
        OK(d->CreateRootSignature(0, bytes->GetBufferPointer(), bytes->GetBufferSize(), IID_PPV_ARGS(&root)));
        auto vs = compile(vertex, "vs_5_0", kind);
        D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
        p.pRootSignature = root.Get();
        p.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
        p.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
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
        p.RTVFormats[0] = format;
        p.SampleDesc.Count = 1;
#ifdef TEST_CACHE_REPLAY
        if (kind == TEXTURE) {
            // Release every priming PSO. Only the sixth, final PSO is used for
            // draws after the descriptor is rebound and the original lists replay.
            for (unsigned i = 0; i < 5; ++i) {
                ComPtr<ID3D12PipelineState> previous;
                OK(d->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&previous)));
                require(previous != nullptr, "missing priming PSO");
            }
        }
#endif
        OK(d->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&pso)));
    }
};

static Words seed(UINT frame, UINT sweep) {
    UINT n = (frame + 1) * 23 + sweep * 17;
    return {n, 3*n + 1, 5*n + 2, 7*n + 3};
}
static UINT tag(UINT frame, UINT slot) { return (1 + frame * records + slot) * 11; }
static void writeInputs(BYTE *upload, UINT frame, UINT slot) {
    const UINT t = tag(frame, slot);
    BYTE *record = upload + frameBytes * frame + 512 * slot;
    const UINT cb[] = {3*t + 11, 101, 102, t + 5};
    const UINT srv[] = {201, 5*t + 19, 202, 2*t + 9};
    const UINT indices[] = {4*t, 4*t + 1, 4*t + 2};
    std::memcpy(record, cb, sizeof(cb));
    std::memcpy(record + 256, srv, sizeof(srv));
    std::memcpy(record + 320, indices, sizeof(indices));
}

static Words shade(const Words &v, UINT x, UINT y) {
    return {(v[0]+x+3*y)&255, (v[1]+y+7*x)&255, (v[2]+5*x+11*y)&255, (v[3]+13*x+17*y)&255};
}
static Words writerPixel(UINT frame, UINT x, UINT y) {
    return shade(seed(frame, x >= 240 && y >= 125 ? 3 : 2), x, y);
}
static Words fromTexture(UINT frame) {
    const auto a = writerPixel(frame, 7, 4), b = writerPixel(frame, 171, 97), c = writerPixel(frame, 309, 187);
    return {a[0], b[1], c[2], a[3]+b[3]+c[3]};
}
static Words fromBuffer(UINT frame, UINT slot) {
    UINT t = tag(frame, slot);
    return {3*t+11, 5*t+19, t, 4*t+14};
}
static UINT expected(UINT frame, UINT target, UINT x, UINT y) {
    const bool rhs = x >= 137;
    const bool texture = (frame & 1) == UINT(rhs);
    Words v;
    if (target == 0) v = writerPixel(frame, x, y);
    if (target == 1) v = shade(texture ? fromTexture(frame) : fromBuffer(frame, 0), x, y);
    if (target == 2) v = shade(fromBuffer(frame, rhs ? 2 : 1), x, y);
    return v[0] | (v[1] << 8) | (v[2] << 16) | (v[3] << 24);
}

static void transition(List *cmd, Resource *r, State before, State after) {
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
    cmd->ResourceBarrier(1, &b);
}
static void *map(Resource *r, const D3D12_RANGE &range) {
    void *p = nullptr;
    OK(r->Map(0, &range, &p));
    require(p != nullptr, "null mapping");
    return p;
}

struct Probe {
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> device;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12Fence> fence;
    HANDLE event = nullptr;
    ComPtr<ID3D12Heap> overlap, targetHeap;
    static constexpr UINT64 heapSlot = 1024 * 1024;
    ComPtr<Resource> inputs[3], upload, readback, targets[images];
    ComPtr<ID3D12DescriptorHeap> views, rtvs;
    D3D12_CPU_DESCRIPTOR_HANDLE rtv[images]{};
    D3D12_GPU_DESCRIPTOR_HANDLE textureView{}, tables[3][records]{};
    Pipeline pipelines[3];
    std::vector<ComPtr<List>> lists;
    UINT ticket = 0, submits = 0, checked = 0, failures = 0;
    std::vector<UINT> baseline;

    static D3D12_RESOURCE_DESC desc(UINT bytes) {
        D3D12_RESOURCE_DESC r{};
        r.Dimension = bytes ? D3D12_RESOURCE_DIMENSION_BUFFER : D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        r.Width = bytes ? bytes : W;
        r.Height = bytes ? 1 : H;
        r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
        r.Format = bytes ? DXGI_FORMAT_UNKNOWN : format;
        r.Layout = bytes ? D3D12_TEXTURE_LAYOUT_ROW_MAJOR : D3D12_TEXTURE_LAYOUT_UNKNOWN;
        if (!bytes) r.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        return r;
    }
    ComPtr<Resource> resource(D3D12_HEAP_TYPE type, State state, UINT bytes = 0) {
        D3D12_HEAP_PROPERTIES h{};
        h.Type = type;
        h.CreationNodeMask = h.VisibleNodeMask = 1;
        auto d = desc(bytes);
        ComPtr<Resource> r;
        OK(device->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
        return r;
    }
    void setup(bool withAlias) {
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        OK(factory->EnumAdapters1(0, &adapter));
        DXGI_ADAPTER_DESC1 p{};
        OK(adapter->GetDesc1(&p));
        require(!(p.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) && !(p.VendorId == 0x1414 && p.DeviceId == 0x8c),
                "hardware adapter required");
        OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
        OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&allocator)));
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
        event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        require(event != nullptr, "CreateEventW");

        for (Kind kind : {WRITER, TEXTURE, BUFFER}) {
            auto ps = compile(pixel, "ps_5_0", kind);
            pipelines[kind].create(device.Get(), kind, ps.Get());
        }
        upload = resource(D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ, frames * frameBytes);
        auto *data = static_cast<BYTE *>(map(upload.Get(), none));
        std::memset(data, 0xcd, frames * frameBytes);
        for (UINT frame = 0; frame < frames; ++frame)
            for (UINT slot = 0; slot < records; ++slot) writeInputs(data, frame, slot);
        upload->Unmap(0, nullptr);
        readback = resource(D3D12_HEAP_TYPE_READBACK, dst, readBytes);
        inputs[0] = resource(D3D12_HEAP_TYPE_DEFAULT, common, frameBytes);
        if (withAlias) {
            D3D12_HEAP_DESC h{};
            h.SizeInBytes = D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT;
            h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
            h.Properties.CreationNodeMask = h.Properties.VisibleNodeMask = 1;
            h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_BUFFERS;
            OK(device->CreateHeap(&h, IID_PPV_ARGS(&overlap)));
            const auto d = desc(frameBytes);
            for (UINT i : {1u, 2u})
                OK(device->CreatePlacedResource(overlap.Get(), 0, &d, common, nullptr, IID_PPV_ARGS(&inputs[i])));
        }
        D3D12_DESCRIPTOR_HEAP_DESC hd{};
        hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
        hd.NumDescriptors = images;
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&rtvs)));
#ifdef TEST_PLACEMENT
        D3D12_HEAP_DESC storage{};
        storage.SizeInBytes = (images + 1) * heapSlot;
        storage.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
        storage.Properties.CreationNodeMask = storage.Properties.VisibleNodeMask = 1;
        OK(device->CreateHeap(&storage, IID_PPV_ARGS(&targetHeap)));
#endif
        for (UINT i = 0; i < images; ++i) {
            if (targetHeap) {
                const auto d = desc(0);
                OK(device->CreatePlacedResource(targetHeap.Get(), i * heapSlot, &d, rt, nullptr,
                                                IID_PPV_ARGS(&targets[i])));
            } else {
                targets[i] = resource(D3D12_HEAP_TYPE_DEFAULT, rt);
            }
            rtv[i] = rtvs->GetCPUDescriptorHandleForHeapStart();
            rtv[i].ptr += i * device->GetDescriptorHandleIncrementSize(hd.Type);
            D3D12_RENDER_TARGET_VIEW_DESC view{};
            view.Format = format;
            view.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
            device->CreateRenderTargetView(targets[i].Get(), &view, rtv[i]);
        }
        hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        hd.NumDescriptors = 1 + textureOffset + 2*records*(withAlias ? 3 : 1);
        hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&views)));
        auto cpu = views->GetCPUDescriptorHandleForHeapStart();
        auto gpu = views->GetGPUDescriptorHandleForHeapStart();
        const UINT inc = device->GetDescriptorHandleIncrementSize(hd.Type);
        auto next = [&]() { cpu.ptr += inc; gpu.ptr += inc; };
        textureView = gpu;
        for (UINT j = 0; j < textureOffset; ++j) next();
        D3D12_SHADER_RESOURCE_VIEW_DESC td{};
        td.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        td.Format = format;
        td.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        td.Texture2D.MipLevels = 1;
        device->CreateShaderResourceView(targets[0].Get(), &td, cpu);
        next();
        for (UINT i = 0; i < (withAlias ? 3u : 1u); ++i) {
            for (UINT slot = 0; slot < records; ++slot) {
                tables[i][slot] = gpu;
                const UINT offset = 512*slot;
                D3D12_CONSTANT_BUFFER_VIEW_DESC cb{inputs[i]->GetGPUVirtualAddress() + offset, 256};
                device->CreateConstantBufferView(&cb, cpu);
                next();
                D3D12_SHADER_RESOURCE_VIEW_DESC s{};
                s.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
                s.Format = DXGI_FORMAT_UNKNOWN;
                s.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
                s.Buffer.FirstElement = (offset + 256) / 16;
                s.Buffer.StructureByteStride = 16;
                s.Buffer.NumElements = 1;
                device->CreateShaderResourceView(inputs[i].Get(), &s, cpu);
                next();
            }
        }
    }

    List *begin() {
        ComPtr<List> cmd;
        OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator.Get(), nullptr,
                                     IID_PPV_ARGS(&cmd)));
        lists.push_back(cmd);
        return cmd.Get();
    }
    void bind(List *cmd, Kind kind, UINT target, D3D12_RECT clip) {
        auto &pipeline = pipelines[kind];
        cmd->SetPipelineState(pipeline.pso.Get());
        cmd->SetGraphicsRootSignature(pipeline.root.Get());
        if (kind != WRITER) {
            ID3D12DescriptorHeap *heaps[] = {views.Get()};
            cmd->SetDescriptorHeaps(1, heaps);
        }
        cmd->OMSetRenderTargets(1, &rtv[target], FALSE, nullptr);
        cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        cmd->RSSetViewports(1, &viewport);
        cmd->RSSetScissorRects(1, &clip);
    }
    void draw(Kind kind, UINT target, UINT input, UINT slot, D3D12_RECT clip, bool breakPass) {
        auto *cmd = begin();
#ifdef TEST_TEXTURE_LEAD
        if (target == 2 && slot == 1) transition(cmd, targets[2].Get(), vsRead, rt);
#endif
        if (breakPass) {
            // Keep the same attachment contents but force an incompatible boundary.
            transition(cmd, targets[target].Get(), rt, src);
            transition(cmd, targets[target].Get(), src, rt);
        }
        bind(cmd, kind, target, clip);
        if (kind == TEXTURE) {
            cmd->SetGraphicsRootDescriptorTable(0, textureView);
            cmd->DrawInstanced(3, 1, 0, 0);
        } else {
            cmd->SetGraphicsRootDescriptorTable(0, tables[input][slot]);
            const D3D12_INDEX_BUFFER_VIEW ib{inputs[input]->GetGPUVirtualAddress() + slot*512 + 320,
                                             12, DXGI_FORMAT_R32_UINT};
            cmd->IASetIndexBuffer(&ib);
            cmd->DrawIndexedInstanced(3, 1, 0, 0, 0);
        }
        OK(cmd->Close());
    }

    void paint(List *cmd, UINT target, UINT frame) {
        bind(cmd, WRITER, target, full);
        for (UINT sweep = 0; sweep < 4; ++sweep) {
            const auto v = seed(frame, sweep);
            if (sweep == 3) cmd->RSSetScissorRects(1, &corner);
            cmd->SetGraphicsRoot32BitConstants(0, 4, v.data(), 0);
            cmd->DrawInstanced(3, 1, 0, 0);
        }
        transition(cmd, targets[target].Get(), rt, vsRead);
    }

#ifdef TEST_TEXTURE_LEAD
    void rebind(Mode mode, UINT replay) {
        // The original lists carry the same GPU handle for both runs.
        // Exercise both a direct descriptor edit and a copy from a heap
        // released before submission, in both dependency orders.
        const bool earlier = (replay == 1) != (mode == ALIAS);
        const auto type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        auto slot = views->GetCPUDescriptorHandleForHeapStart();
        slot.ptr += textureOffset * device->GetDescriptorHandleIncrementSize(type);
        D3D12_SHADER_RESOURCE_VIEW_DESC td{};
        td.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        td.Format = format;
        td.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        td.Texture2D.MipLevels = 1;
        Resource *texture = targets[earlier ? 2 : 0].Get();
        if (replay == 1) {
            D3D12_DESCRIPTOR_HEAP_DESC hd{};
            hd.Type = type;
            hd.NumDescriptors = 1;
            ComPtr<ID3D12DescriptorHeap> staging;
            OK(device->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&staging)));
            auto cpu = staging->GetCPUDescriptorHandleForHeapStart();
            device->CreateShaderResourceView(texture, &td, cpu);
            device->CopyDescriptorsSimple(1, slot, cpu, type);
        } else {
            device->CreateShaderResourceView(texture, &td, slot);
        }
    }
#endif

    static constexpr UINT perFrame = 7;
    void record(Mode mode, UINT frame) {
        const UINT input = mode == ALIAS ? 1 + (frame & 1) : 0;
        auto *buffer = inputs[input].Get();
        auto *copy = begin();
#ifdef TEST_TEXTURE_LEAD
        // Write the same image before the copy. Its fence is sufficient
        // for this texture, while the subsequent writer still requires
        // a fragment wait. Both images change on every frame.
        paint(copy, 2, frame);
#endif
        if (targetHeap && !frame) {
            // Activate each placed texture with a full clear before any draw.
            const FLOAT black[4]{};
            for (UINT i = 0; i < images; ++i) {
                D3D12_RESOURCE_BARRIER b{};
                b.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
                b.Aliasing.pResourceAfter = targets[i].Get();
                copy->ResourceBarrier(1, &b);
                copy->ClearRenderTargetView(rtv[i], black, 0, nullptr);
            }
        }
        if (mode == ALIAS) {
            // Both placed buffers cover heap offset zero. Activate the next one,
            // then initialize every byte. No reliance on alias data inheritance.
            D3D12_RESOURCE_BARRIER b{};
            b.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
            b.Aliasing.pResourceBefore = frame ? inputs[3-input].Get() : nullptr;
            b.Aliasing.pResourceAfter = buffer;
            copy->ResourceBarrier(1, &b);
        }
        // Each frame is submitted separately. Buffers decay to COMMON at the
        // ExecuteCommandLists boundary. Split draws implicitly promote reads.
        transition(copy, buffer, common, dst);
        copy->CopyBufferRegion(buffer, 0, upload.Get(), frame * frameBytes, frameBytes);
        transition(copy, buffer, dst, vsRead | D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER |
                                      D3D12_RESOURCE_STATE_INDEX_BUFFER);
        OK(copy->Close());

        auto *writer = begin();
        paint(writer, 0, frame);
        OK(writer->Close());

        // The late texture draw on odd frames must still wait for the writer,
        // even when a merge begins with a buffer-only pipeline. Overlapping
        // scissors make a reversed order visible in the middle 44 columns.
        const bool late = frame & 1;
        draw(late ? BUFFER : TEXTURE, 1, input, 0, left, false);
        draw(late ? TEXTURE : BUFFER, 1, input, 0, right, mode == BARRIER);
        draw(BUFFER, 2, input, 1, left, false);
        draw(BUFFER, 2, input, 2, right, mode == BARRIER);

        auto *capture = begin();
        for (UINT i = 0; i < images; ++i) {
            auto *r = targets[i].Get();
            transition(capture, r, i ? rt : vsRead, src);
            D3D12_TEXTURE_COPY_LOCATION from{}, to{};
            from.pResource = r;
            from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
            to.pResource = readback.Get();
            to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
            to.PlacedFootprint.Offset = (frame*images+i)*stride + guard;
            to.PlacedFootprint.Footprint = {format, W, H, 1, pitch};
            capture->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
            transition(capture, r, src, rt);
        }
        OK(capture->Close());
        require(lists.size() == (frame+1)*perFrame, "unexpected list count");
    }

    void verify(Mode mode, UINT replay, BYTE poison) {
        const auto *bytes = static_cast<const BYTE *>(map(readback.Get(), whole));
        const bool first = baseline.empty();
        if (first) baseline.resize(frames * images * W * H);
        UINT wrong = 0, changed = 0, diff = 0;
        uint64_t digest = 14695981039346656037ull;
        for (UINT frame = 0; frame < frames; ++frame) {
            for (UINT i = 0; i < images; ++i) {
                const auto *p = bytes + (frame*images+i)*stride;
                auto guards = [&](UINT start, UINT end) {
                    for (UINT pos = start; pos < end; ++pos) {
                        if (p[pos] != poison && changed++ == 0)
                            std::printf("guard frame=%u image=%s offset=%u expected=%02x got=%02x\n",
                                        frame, imageName[i], pos, UINT(poison), UINT(p[pos]));
                    }
                };
                guards(0, guard);
                UINT bad = 0;
                for (UINT y = 0; y < H; ++y) {
                    UINT row = guard + pitch*y;
                    for (UINT x = 0; x < W; ++x) {
                        UINT got;
                        std::memcpy(&got, p + row + x*4, 4);
                        const UINT want = expected(frame, i, x, y);
                        UINT &base = baseline[((frame*images+i)*H+y)*W+x];
                        if (first) base = got;
                        if (got != base) ++diff;
                        if (got != want && bad++ == 0)
                            std::printf("pixel frame=%u image=%s x=%u y=%u expected=%08x got=%08x first=%08x\n",
                                        frame, imageName[i], x, y, want, got, base);
                        digest = (digest ^ got) * 1099511628211ull;
                    }
                    guards(row + W*4, row + pitch);
                }
                guards(guard + pitch*H, stride);
                if (bad) std::printf("frame=%u image=%s mismatches=%u\n", frame, imageName[i], bad);
                wrong += bad;
                checked += W*H;
            }
        }
        readback->Unmap(0, &none);
        std::printf("mode=%s replay=%u pixels=%u digest=%016llx mismatched=%u differential=%u guard_changed=%u\n",
                    modeName[mode], replay, frames*images*W*H, (unsigned long long)digest, wrong, diff, changed);
        if (wrong || diff || changed) ++failures;
    }

    void run(Mode mode) {
        std::printf("record mode=%s frames=%u\n", modeName[mode], frames);
        lists.clear();
        OK(allocator->Reset());
        for (UINT frame = 0; frame < frames; ++frame) record(mode, frame);
        for (UINT replay = 1; replay <= rounds; ++replay) {
#ifdef TEST_TEXTURE_LEAD
            rebind(mode, replay);
#endif
            const BYTE poison = replay == 1 ? 0xa5 : 0x5a;
            std::memset(map(readback.Get(), none), poison, readBytes);
            readback->Unmap(0, &whole);
            const UINT batch = mode == SPLIT ? 1 : perFrame;
            // No host fence between updates. Keep distinct command lists in
            // flight and retain the allocator through the final completion.
            for (UINT i = 0; i < lists.size(); i += batch) {
                ID3D12CommandList *commands[perFrame]{};
                for (UINT n = 0; n < batch; ++n) commands[n] = lists[i+n].Get();
                queue->ExecuteCommandLists(batch, commands);
                ++submits;
            }
            ++ticket;
            OK(queue->Signal(fence.Get(), ticket));
            OK(fence->SetEventOnCompletion(ticket, event));
            const DWORD status = WaitForSingleObject(event, 15000);
            OK(device->GetDeviceRemovedReason());
            require(status == WAIT_OBJECT_0 && fence->GetCompletedValue() == ticket, "GPU completion (15s limit)");
            verify(mode, replay, poison);
            if (targetHeap && mode == JOINED && replay == 1) {
                // Even a transient buffer can overlap a target. The same
                // closed lists must observe the new placement on replay.
                ComPtr<Resource> placed;
#ifdef TEST_OVERLAP
                const auto d = desc(UINT(images * heapSlot));
                const UINT64 bufferOffset = 0;
#else
                const auto d = desc(D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT);
                const UINT64 bufferOffset = images * heapSlot;
#endif
                OK(device->CreatePlacedResource(targetHeap.Get(), bufferOffset, &d, common, nullptr,
                                                IID_PPV_ARGS(&placed)));
                std::puts("placed buffer after joined replay 1");
            }
        }
    }
};

int main(int argc, char **argv) {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    int first = 0, end = MODES;
    if (argc > 1) {
        while (first < end && std::strcmp(argv[1], modeName[first])) ++first;
        require(argc == 2 && first < end, "usage: lead.exe [joined|split|barrier|alias]");
        end = first + 1;
    }
    Probe probe;
    probe.setup(end > ALIAS);
    for (int i = first; i < end; ++i) probe.run(Mode(i));
    CloseHandle(probe.event);
    std::printf("%s dependency modes=%d batches=%u submissions=%u frames=%u images=%u checked=%u failed_batches=%u\n",
                probe.failures ? "FAIL" : "PASS", end-first, probe.ticket, probe.submits, probe.ticket*frames,
                probe.ticket*frames*images, probe.checked, probe.failures);
    return probe.failures ? 2 : 0;
}
