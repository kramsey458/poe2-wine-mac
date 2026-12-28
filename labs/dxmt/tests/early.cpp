// Offscreen D3D12 scenes for the option that tests depth and stencil before a
// pixel shader that discards. Overlapping layers, some at exactly equal depth,
// are drawn after a depth pass with many mixes of blending, depth, stencil and
// shader. One draw of each scene is counted by an occlusion query. Prints a
// digest of every target and every count. run.py compares them with the option
// off and on, and knows which pipelines may change.
// run.py generates early.dxil.h from the program below.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <utility>
#include <vector>
#include "early.dxil.h"

static const char program[] = R"SHADER(
cbuffer C:register(b0) { float2 shift; float cut, level; uint seed, rows, side, extra; };
struct Row { float4 place, color; };
StructuredBuffer<Row> lights:register(t0);
Texture2D<float4> image:register(t1);
SamplerState near:register(s0);
RWStructuredBuffer<uint> tally:register(u0);
struct V { float4 p:SV_Position; float4 a:A; float3 n:N; nointerpolation uint id:I; };
struct O { float4 a:SV_Target0; float4 b:SV_Target1; float4 c:SV_Target2; };

// Layers of small quads. Three layers in a row share one constant depth.
V vs(uint v:SV_VertexID, uint i:SV_InstanceID) {
    uint cell = v/6, k = v%6;
    float2 g = float2(cell%side,cell/side) + float2(k == 1 || k == 4 || k == 5,k == 2 || k == 3 || k == 5);
    float2 u = g/side;
    V o;
    o.p = float4(u*1.5 - .8 + float2(.13,-.07)*(i%3) + shift*(i&1),.3 + .1*(i/3) + level,1);
    o.a = float4(u*7 + i,u.yx*3 - i);
    o.n = float3(sin(u.x*9 + i),cos(u.y*7),1);
    o.id = i + seed;
    return o;
}
float opacity(V i) {
    float2 f = frac(i.a.xy*1.7 + i.id*.37) - .5;
    return saturate(1.15 - dot(f,f)*2.3);
}
O shade(V i) {
    float3 n = normalize(i.n), sum = 0;
    [loop] for (uint k = 0; k < rows; ++k) {
        Row r = lights[(k*7 + i.id)%61];
        float3 l = r.place.xyz - i.a.xyz;
        float d = dot(l,l) + .1;
        sum += r.color.rgb*saturate(dot(n,l)*rsqrt(d))/d;
    }
    float4 t = image.Sample(near,i.a.xy) + image.Sample(near,i.a.yx*1.3) + image.Sample(near,i.a.zy*.7) + image.Sample(near,i.a.xz*2.1);
    O o;
    o.a = float4(mad(sum,t.rgb,.05),opacity(i)*.8);
    o.b = float4(n.xy*t.a,sum.x,.25 + .5*opacity(i));
    o.c = float4(saturate(t.rgb*.3 + sum),1 - opacity(i)*.5);
    return o;
}
O ps_none(V i) { return shade(i); }
O ps_first(V i) { clip(opacity(i) - cut); return shade(i); }
O ps_last(V i) { O o = shade(i); clip(opacity(i) - cut); return o; }
O ps_slope(V i) {
    clip(opacity(i) - cut);
    O o = shade(i);
    o.c.xy += abs(ddx(o.a.xy)) + abs(ddy(o.b.xy));
    return o;
}
// From here on early tests would show.
[earlydepthstencil] O ps_forced(V i) { clip(opacity(i) - cut); return shade(i); }
struct D { O o; float z:SV_Depth; };
D ps_depth(V i) { D d; clip(opacity(i) - cut); d.o = shade(i); d.z = i.p.z - (i.id&1)*.05; return d; }
struct M { O o; uint m:SV_Coverage; };
M ps_mask(V i) { M m; clip(opacity(i) - cut); m.o = shade(i); m.m = i.id&1; return m; }
O ps_tally(V i) { clip(opacity(i) - cut); InterlockedAdd(tally[i.id&15],1); return shade(i); }
O ps_quad(V i) { clip(opacity(i) - cut); O o = shade(i); o.c.x += QuadReadAcrossX(o.a.y)*.1; return o; }
)SHADER";

using Microsoft::WRL::ComPtr;
static ComPtr<ID3D12Device> d;
static ComPtr<ID3D12CommandQueue> queue;
static ComPtr<ID3D12Fence> fence;
static HANDLE event;
static UINT64 submitted;

static void require(bool ok, const char *why) {
    if (!ok) { std::fprintf(stderr,"FAIL early %s\n",why); std::exit(1); }
}
static void check(HRESULT hr, const char *call) {
    if (FAILED(hr)) { std::fprintf(stderr,"FAIL early hr=%08x %s\n",UINT(hr),call); std::exit(1); }
}
#define OK(call) check((call), #call)

enum { Side = 384, Pitch = Side*8, Targets = 3, Grid = 40, Layers = 6, Lights = 61, Texels = 64 };
static const DXGI_FORMAT formats[Targets] = {DXGI_FORMAT_R11G11B10_FLOAT,DXGI_FORMAT_R16G16B16A16_FLOAT,DXGI_FORMAT_R8G8B8A8_UNORM};
static const UINT texel[Targets] = {4,8,4};

static ComPtr<ID3D12Resource> buffer(D3D12_HEAP_TYPE type, UINT64 bytes, bool writes = false) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = type;
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = bytes;
    r.Height = r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    r.Flags = writes ? D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS : D3D12_RESOURCE_FLAG_NONE;
    ComPtr<ID3D12Resource> b;
    OK(d->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&r,
        type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ :
        type == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COMMON,nullptr,IID_PPV_ARGS(&b)));
    return b;
}
static ComPtr<ID3D12Resource> texture(DXGI_FORMAT format, UINT side, D3D12_RESOURCE_FLAGS flags, D3D12_RESOURCE_STATES state) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Width = r.Height = side;
    r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Format = format;
    r.Flags = flags;
    D3D12_CLEAR_VALUE clear{};
    clear.Format = format;
    clear.DepthStencil.Depth = flags & D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL ? 1.f : 0.f;
    ComPtr<ID3D12Resource> t;
    OK(d->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&r,state,flags ? &clear : nullptr,IID_PPV_ARGS(&t)));
    return t;
}
static ComPtr<ID3D12DescriptorHeap> table(D3D12_DESCRIPTOR_HEAP_TYPE type, UINT count, bool visible) {
    D3D12_DESCRIPTOR_HEAP_DESC h{type,count,visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE,0};
    ComPtr<ID3D12DescriptorHeap> r;
    OK(d->CreateDescriptorHeap(&h,IID_PPV_ARGS(&r)));
    return r;
}
static D3D12_CPU_DESCRIPTOR_HANDLE slot(ID3D12DescriptorHeap *h, D3D12_DESCRIPTOR_HEAP_TYPE type, UINT i) {
    auto at = h->GetCPUDescriptorHandleForHeapStart();
    at.ptr += i*d->GetDescriptorHandleIncrementSize(type);
    return at;
}
static D3D12_RESOURCE_BARRIER change(ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r,D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,from,to};
    return b;
}
template <class F> static void run(F record) {
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    OK(d->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT,IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList(0,D3D12_COMMAND_LIST_TYPE_DIRECT,alloc.Get(),nullptr,IID_PPV_ARGS(&cmd)));
    record(cmd.Get());
    OK(cmd->Close());
    ID3D12CommandList *batch[]{cmd.Get()};
    queue->ExecuteCommandLists(1,batch);
    OK(queue->Signal(fence.Get(),++submitted));
    OK(fence->SetEventOnCompletion(submitted,event));
    require(WaitForSingleObject(event,15000) == WAIT_OBJECT_0,"completion (15s limit)");
    OK(d->GetDeviceRemovedReason());
}
static const void *map(ID3D12Resource *r) {
    void *p;
    OK(r->Map(0,nullptr,&p));
    return p;
}

// Only the first four shaders may be tested early, and only in a pipeline that
// writes no depth or stencil and does nothing else with the samples.
enum Shader { First, Last, Slope, None, Forced, Depth, Mask, Tally, Quad, Shaders };
enum Blend { Plain, Alpha, Replace, Mixed, Partial, Blends };
enum Extra { Nothing, DepthWrites, StencilReads, StencilWrites, Coverage, Samples };
struct Case { Shader shader; Blend blend; int func; Extra extra; }; // func 0: no depth test
static const D3D12_SHADER_BYTECODE code[Shaders] = {
    {m_first,sizeof(m_first)},{m_last,sizeof(m_last)},{m_slope,sizeof(m_slope)},{m_none,sizeof(m_none)},{m_forced,sizeof(m_forced)},
    {m_depth,sizeof(m_depth)},{m_mask,sizeof(m_mask)},{m_tally,sizeof(m_tally)},{m_quad,sizeof(m_quad)}};

static ComPtr<ID3D12RootSignature> root;
static ComPtr<ID3D12PipelineState> pipeline(const Case &c, bool before) {
    // The application may free all of this once the call returns.
    std::vector<BYTE> vs(m_vs,m_vs + sizeof(m_vs)), ps((const BYTE *)code[c.shader].pShaderBytecode,
        (const BYTE *)code[c.shader].pShaderBytecode + code[c.shader].BytecodeLength);
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.VS = {vs.data(),vs.size()};
    p.PS = {ps.data(),ps.size()};
    p.SampleMask = c.extra == Samples ? 0xfffffffdu : ~0u;
    p.SampleDesc.Count = 1;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.RasterizerState.DepthClipEnable = TRUE;
    p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    p.NumRenderTargets = Targets;
    for (UINT i = 0; i < Targets; ++i) p.RTVFormats[i] = formats[i];
    p.DSVFormat = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
    p.BlendState.IndependentBlendEnable = TRUE;
    p.BlendState.AlphaToCoverageEnable = c.extra == Coverage;
    for (UINT i = 0; i < Targets; ++i) {
        auto &b = p.BlendState.RenderTarget[i];
        b.SrcBlend = b.SrcBlendAlpha = D3D12_BLEND_ONE;
        b.DestBlend = b.DestBlendAlpha = D3D12_BLEND_ZERO;
        b.BlendOp = b.BlendOpAlpha = D3D12_BLEND_OP_ADD;
        b.LogicOp = D3D12_LOGIC_OP_NOOP;
        b.RenderTargetWriteMask = before ? 0 : c.blend == Partial ? 5 + 5*(i&1) : 15;
        b.BlendEnable = c.blend == Alpha || c.blend == Replace || (c.blend == Mixed && i == 1);
        if (c.blend == Alpha || c.blend == Mixed) {
            b.SrcBlend = b.SrcBlendAlpha = D3D12_BLEND_SRC_ALPHA;
            b.DestBlend = b.DestBlendAlpha = D3D12_BLEND_INV_SRC_ALPHA;
        }
    }
    auto &z = p.DepthStencilState;
    const D3D12_DEPTH_STENCILOP_DESC keep{D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_COMPARISON_FUNC_EQUAL};
    z.FrontFace = z.BackFace = keep;
    z.StencilReadMask = z.StencilWriteMask = 255;
    z.DepthFunc = D3D12_COMPARISON_FUNC_LESS;
    if (before) {
        z.DepthEnable = z.StencilEnable = TRUE;
        z.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
        z.FrontFace.StencilFunc = z.BackFace.StencilFunc = D3D12_COMPARISON_FUNC_ALWAYS;
        z.FrontFace.StencilPassOp = z.BackFace.StencilPassOp = D3D12_STENCIL_OP_INCR;
    } else {
        z.DepthEnable = c.func != 0;
        if (c.func) z.DepthFunc = D3D12_COMPARISON_FUNC(c.func);
        z.DepthWriteMask = c.extra == DepthWrites ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
        z.StencilEnable = c.extra == StencilReads || c.extra == StencilWrites;
        if (c.extra == StencilWrites) z.FrontFace.StencilPassOp = z.BackFace.StencilPassOp = D3D12_STENCIL_OP_INCR;
    }
    ComPtr<ID3D12PipelineState> pso;
    OK(d->CreateGraphicsPipelineState(&p,IID_PPV_ARGS(&pso)));
    std::memset(vs.data(),0xdd,vs.size());
    std::memset(ps.data(),0xdd,ps.size());
    return pso;
}

int main() {
    std::setvbuf(stdout,nullptr,_IOFBF,1 << 16);
    require(sizeof(program) > 1,"program");
    OK(D3D12CreateDevice(nullptr,D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    require((event = CreateEventW(nullptr,FALSE,FALSE,nullptr)) != nullptr,"event");
    {
        const D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV,2,0,0,0};
        D3D12_ROOT_PARAMETER args[3]{};
        args[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        args[0].Constants = {0,0,8};
        args[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        args[1].DescriptorTable = {1,&range};
        args[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        D3D12_STATIC_SAMPLER_DESC s{};
        s.Filter = D3D12_FILTER_MIN_MAG_MIP_POINT;
        s.AddressU = s.AddressV = s.AddressW = D3D12_TEXTURE_ADDRESS_MODE_WRAP;
        s.ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER;
        const D3D12_ROOT_SIGNATURE_DESC r{3,args,1,&s,D3D12_ROOT_SIGNATURE_FLAG_NONE};
        ComPtr<ID3DBlob> bytes;
        OK(D3D12SerializeRootSignature(&r,D3D_ROOT_SIGNATURE_VERSION_1,&bytes,nullptr));
        OK(d->CreateRootSignature(0,bytes->GetBufferPointer(),bytes->GetBufferSize(),IID_PPV_ARGS(&root)));
    }

    auto lights = buffer(D3D12_HEAP_TYPE_UPLOAD,Lights*32), pixels = buffer(D3D12_HEAP_TYPE_UPLOAD,Texels*256),
         zeros = buffer(D3D12_HEAP_TYPE_UPLOAD,64), tally = buffer(D3D12_HEAP_TYPE_DEFAULT,64,true),
         back = buffer(D3D12_HEAP_TYPE_READBACK,Targets*UINT64(Pitch)*Side + 256);
    auto *light = static_cast<float *>(const_cast<void *>(map(lights.Get())));
    for (UINT i = 0; i < Lights*8; ++i) light[i] = float((i*0x9e3779b1u) >> 20)/4096*(i%8 < 4 ? 9.f : 1.5f);
    auto *texels = static_cast<BYTE *>(const_cast<void *>(map(pixels.Get())));
    for (UINT i = 0; i < Texels*256; ++i) texels[i] = BYTE((i*0x9e3779b1u) >> 24);
    std::memset(const_cast<void *>(map(zeros.Get())),0,64);

    auto image = texture(DXGI_FORMAT_R8G8B8A8_UNORM,Texels,D3D12_RESOURCE_FLAG_NONE,D3D12_RESOURCE_STATE_COPY_DEST);
    auto depth = texture(DXGI_FORMAT_D32_FLOAT_S8X24_UINT,Side,D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL,D3D12_RESOURCE_STATE_DEPTH_WRITE);
    ComPtr<ID3D12Resource> color[Targets];
    auto views = table(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,2,true), colors = table(D3D12_DESCRIPTOR_HEAP_TYPE_RTV,Targets,false),
         depths = table(D3D12_DESCRIPTOR_HEAP_TYPE_DSV,1,false);
    D3D12_CPU_DESCRIPTOR_HANDLE rtv[Targets], dsv = depths->GetCPUDescriptorHandleForHeapStart();
    for (UINT i = 0; i < Targets; ++i) {
        color[i] = texture(formats[i],Side,D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET,D3D12_RESOURCE_STATE_RENDER_TARGET);
        rtv[i] = slot(colors.Get(),D3D12_DESCRIPTOR_HEAP_TYPE_RTV,i);
        d->CreateRenderTargetView(color[i].Get(),nullptr,rtv[i]);
    }
    d->CreateDepthStencilView(depth.Get(),nullptr,dsv);
    D3D12_SHADER_RESOURCE_VIEW_DESC s{};
    s.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
    s.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    s.Buffer = {0,Lights,32,D3D12_BUFFER_SRV_FLAG_NONE};
    d->CreateShaderResourceView(lights.Get(),&s,slot(views.Get(),D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,0));
    d->CreateShaderResourceView(image.Get(),nullptr,slot(views.Get(),D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,1));
    ComPtr<ID3D12QueryHeap> queries;
    const D3D12_QUERY_HEAP_DESC h{D3D12_QUERY_HEAP_TYPE_OCCLUSION,2,0};
    OK(d->CreateQueryHeap(&h,IID_PPV_ARGS(&queries)));
    run([&](auto *cmd) {
        D3D12_TEXTURE_COPY_LOCATION to{}, from{};
        to.pResource = image.Get();
        from.pResource = pixels.Get();
        from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        from.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM,Texels,Texels,1,256};
        cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
        const auto b = change(image.Get(),D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        cmd->ResourceBarrier(1,&b);
    });

    constexpr int Equal = D3D12_COMPARISON_FUNC_EQUAL, Lequal = D3D12_COMPARISON_FUNC_LESS_EQUAL, Greater = D3D12_COMPARISON_FUNC_GREATER;
    std::vector<Case> cases;
    for (int shader = First; shader <= Slope; ++shader)
        for (int blend = 0; blend < Blends; ++blend)
            for (int func : {Equal,Lequal,Greater,0})
                cases.push_back({Shader(shader),Blend(blend),func,(shader + blend + func)&1 ? StencilReads : Nothing});
    for (int shader = None; shader < Shaders; ++shader)
        for (Blend blend : {Plain,Alpha})
            for (int func : {Equal,Lequal}) cases.push_back({Shader(shader),blend,func,Nothing});
    for (Extra extra : {DepthWrites,StencilWrites,Coverage,Samples})
        for (Blend blend : {Plain,Alpha})
            for (int func : {Equal,Lequal}) cases.push_back({First,blend,func,extra});

    std::set<std::pair<int,int>> early;
    UINT late = 0, counted = 0, blended = 0;
    const auto before = pipeline({First,Plain,0,Nothing},true);
    for (UINT n = 0; n < cases.size(); ++n) {
        const Case &c = cases[n];
        const auto pso = pipeline(c,false);
        const bool query = n%3 != 2, discards = c.shader <= Slope, blends = c.blend == Alpha || c.blend == Mixed;
        const bool state = !blends && (c.extra == Nothing || c.extra == StencilReads), may = state && discards;
        if (may) early.insert({c.shader,c.blend});
        // Only the converter sees that the other shaders must not be tested early, so their pipelines are made twice as well.
        late += query && state && c.shader != Mask && c.shader != Tally;
        run([&](auto *cmd) {
            const float black[4]{}, half[4] = {.5f,.25f,.125f,.75f};
            for (UINT i = 0; i < Targets; ++i) cmd->ClearRenderTargetView(rtv[i],i ? half : black,0,nullptr);
            cmd->ClearDepthStencilView(dsv,D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL,1,0,0,nullptr);
            D3D12_RESOURCE_BARRIER b = change(tally.Get(),D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_COPY_DEST);
            cmd->ResourceBarrier(1,&b);
            cmd->CopyBufferRegion(tally.Get(),0,zeros.Get(),0,64);
            b = change(tally.Get(),D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            cmd->ResourceBarrier(1,&b);
            cmd->OMSetRenderTargets(Targets,rtv,FALSE,&dsv);
            const D3D12_VIEWPORT port{0,0,Side,Side,0,1};
            const D3D12_RECT all{0,0,Side,Side};
            cmd->RSSetViewports(1,&port);
            cmd->RSSetScissorRects(1,&all);
            ID3D12DescriptorHeap *heaps[]{views.Get()};
            cmd->SetDescriptorHeaps(1,heaps);
            cmd->SetGraphicsRootSignature(root.Get());
            cmd->SetGraphicsRootDescriptorTable(1,views->GetGPUDescriptorHandleForHeapStart());
            cmd->SetGraphicsRootUnorderedAccessView(2,tally->GetGPUVirtualAddress());
            cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
            cmd->OMSetStencilRef(1);
            struct { float x, y, cut, level; UINT seed, rows, side, extra; } k{.05f,.03f,.45f,0,n%7,9,Grid,0};
            auto draw = [&] {
                cmd->SetGraphicsRoot32BitConstants(0,8,&k,0);
                cmd->DrawInstanced(6*Grid*Grid,Layers,0,0);
            };
            cmd->SetPipelineState(before.Get());
            draw();
            // The same geometry again. The counted draw lies between two that nobody counts, with one pipeline for all.
            cmd->SetPipelineState(pso.Get());
            draw();
            if (query) cmd->BeginQuery(queries.Get(),D3D12_QUERY_TYPE_OCCLUSION,0);
            k.cut = .6f; draw();
            if (query) cmd->EndQuery(queries.Get(),D3D12_QUERY_TYPE_OCCLUSION,0);
            k.cut = .7f; k.level = -.02f; draw();
            // A second query spans a change of pipeline and back.
            if (query) cmd->BeginQuery(queries.Get(),D3D12_QUERY_TYPE_OCCLUSION,1);
            k.cut = .8f; k.level = 0; draw();
            cmd->SetPipelineState(before.Get());
            k.level = -.01f; draw();
            cmd->SetPipelineState(pso.Get());
            k.cut = .85f; draw();
            if (query) cmd->EndQuery(queries.Get(),D3D12_QUERY_TYPE_OCCLUSION,1);
            k.cut = .9f; k.x = -.1f; draw();
            const UINT64 tail = Targets*UINT64(Pitch)*Side;
            if (query) cmd->ResolveQueryData(queries.Get(),D3D12_QUERY_TYPE_OCCLUSION,0,2,back.Get(),tail);
            for (UINT i = 0; i < Targets; ++i) {
                b = change(color[i].Get(),D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_COPY_SOURCE);
                cmd->ResourceBarrier(1,&b);
                D3D12_TEXTURE_COPY_LOCATION from{}, to{};
                from.pResource = color[i].Get();
                to.pResource = back.Get();
                to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
                to.PlacedFootprint = {i*UINT64(Pitch)*Side,{formats[i],Side,Side,1,Pitch}};
                cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
                std::swap(b.Transition.StateBefore,b.Transition.StateAfter);
                cmd->ResourceBarrier(1,&b);
            }
            b = change(tally.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_SOURCE);
            cmd->ResourceBarrier(1,&b);
            cmd->CopyBufferRegion(back.Get(),tail + 64,tally.Get(),0,64);
            b = change(tally.Get(),D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_COMMON);
            cmd->ResourceBarrier(1,&b);
        });
        const auto *bytes = static_cast<const BYTE *>(map(back.Get()));
        std::printf("SCENE %u shader=%u blend=%u func=%d extra=%u",n,c.shader,c.blend,c.func,c.extra);
        UINT64 first = 0, touched = 0;
        for (UINT i = 0; i < Targets; ++i) {
            UINT64 hash = 0xcbf29ce484222325ull;
            for (UINT y = 0; y < Side; ++y)
                for (UINT x = 0; x < Side*texel[i]/4; ++x) {
                    UINT word;
                    std::memcpy(&word,bytes + (i*UINT64(Side) + y)*Pitch + x*4,4);
                    hash = (hash ^ word)*0x100000001b3ull;
                    if (!i) { if (!x && !y) first = word; touched += word != first; }
                }
            std::printf(" %016llx",(unsigned long long)hash);
        }
        const auto *seen = reinterpret_cast<const UINT64 *>(bytes + Targets*UINT64(Pitch)*Side);
        const auto *sums = reinterpret_cast<const UINT *>(seen + 8);
        UINT total = 0;
        for (UINT i = 0; i < 16; ++i) total += sums[i];
        std::printf(" touched=%llu tally=%u",(unsigned long long)touched,total);
        if (query) std::printf(" samples=%llu,%llu",(unsigned long long)seen[0],(unsigned long long)seen[1]);
        std::printf("\n");
        // Behind the depth pass the discards leave holes. Without them a mask of samples or an empty area hides everything.
        require(touched > 1000 && touched < Side*Side,"a picture with holes");
        require((total != 0) == (c.shader == Tally),"tally");
        if (query) { require(!discards || c.extra > StencilReads || seen[0] > 1000,"samples"); ++counted; }
        blended += c.blend != Plain;
        back->Unmap(0,nullptr);
    }
    std::printf("PASS early scenes=%u blended=%u counted=%u pipelines=%u late=%u\n",UINT(cases.size()),blended,counted,UINT(early.size()),late);
    return 0;
}
