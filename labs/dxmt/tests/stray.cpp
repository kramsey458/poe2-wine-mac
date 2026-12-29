// Offscreen D3D12 check for accesses past the end of a buffer view. Through a
// descriptor table D3D12 drops such writes and atomics and returns zero for
// such reads. The driver does not check the raw loads of shader model 6.2, so
// there a load past the end of a live view is not judged. Both shader formats
// run the same program in every stage that this driver can compile. It has no
// tessellation. The last part drops stores on one queue while a pixel shader
// on another reads null, empty and live views, and counts through null views.
// run.py generates stray.dxil.h from the program below.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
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
#include <vector>
#include "stray.dxil.h"

static const char program[] = R"SHADER(
cbuffer C:register(b0) { uint op, total, live, step; };
struct Row { uint4 a[128]; };
StructuredBuffer<uint4> seen:register(t0);
ByteAddressBuffer bytes:register(t1);
StructuredBuffer<Row> rows:register(t2);
RWStructuredBuffer<uint> words:register(u1); // Shader model 5 keeps u0 for the render target.
RWByteAddressBuffer raw:register(u2);
uint value(uint i) { return (i*0x9e3779b1u)|1u; } // Never zero.
// The first `total` numbers name a word of the view and those behind it. The
// next 64 are byte offsets just below 4 GiB, which must not count as negative.
void act(uint id) {
    uint i=id*step, v=value(i), at=i*4, old;
    if (id>=total) at=~(id-total)*4;
    if (op==0) { if (id<total) InterlockedExchange(words[i],v,old); }
    else if (op==1) { if (id<total) InterlockedCompareExchange(words[i],0,v,old); }
#ifdef LEGACY // Wine's compiler knows no atomics on raw buffers. The driver translates both kinds in one place.
    else if (op==2) { if (id<total) InterlockedMax(words[i],v,old); }
    else if (op==3) { if (id<total) InterlockedAdd(words[i],v,old); }
#else
    else if (op==2) raw.InterlockedMax(at,v,old);
    else if (op==3) raw.InterlockedCompareExchange(at,0,v,old);
#endif
    else if (op==4) { if (id<total) words[i]=v; }
    else if (op==5) raw.Store(at,v);
    else if (op==6) { if (!(id&3)&&id<total) raw.Store4(at,uint4(v,value(i+1),value(i+2),value(i+3))); }
#ifdef HALF
    else if (op==7) raw.Store<uint16_t2>(at,uint16_t2(uint16_t(v&0xffff),uint16_t(v>>16)));
#endif
    else if (op>=8) { // Judge every load, or only those inside the view.
        bool inside=id<total&&i<live, whole=id<total&&i<(live&~3u);
        uint want=inside?v:0, record=whole?v:0, bad=0;
        if (id<total&&(op==8||whole)&&seen[i>>2][i&3]!=record) bad|=1;
        if ((op==8||inside)&&bytes.Load(at)!=want) bad|=2;
        if ((op==8||inside)&&id<total&&bytes.Load4(at&~15u)[i&3]!=want) bad|=4;
#ifdef HALF
        uint16_t2 h=bytes.Load<uint16_t2>(at);
        if ((op==8||inside)&&(uint(h.x)|uint(h.y)<<16)!=want) bad|=8;
#endif
        InterlockedAdd(words[0],1,old);
        if (bad) { InterlockedAdd(words[1],1,old); InterlockedOr(words[2],bad,old); InterlockedMax(words[3],i,old); }
    }
}
struct V { float4 p:SV_Position; };
struct N { uint id:NUMBER; };
static const float4 outside=float4(5,5,.5,1);
V vs(uint id:SV_VertexID) { V v; v.p=float4((id&1)*4.0-1.0,1.0-(id&2)*2.0,.5,1); return v; }
V vs_act(uint id:SV_VertexID) { act(id); V v; v.p=outside; return v; }
N vs_pass(uint id:SV_VertexID) { N n; n.id=id; return n; }
N vs_pass_act(uint id:SV_VertexID) { act(id); N n; n.id=id; return n; }
uint4 ps(V v):SV_Target0 { return 1; }
uint4 ps_act(V v):SV_Target0 { act(uint(v.p.y)*256+uint(v.p.x)); return 1; }
[maxvertexcount(1)] void gs(point N n[1],inout PointStream<V> s) { V v; v.p=outside; s.Append(v); }
[maxvertexcount(1)] void gs_act(point N n[1],inout PointStream<V> s) { act(n[0].id); V v; v.p=outside; s.Append(v); }
[numthreads(64,1,1)] void cs_act(uint id:SV_DispatchThreadID) { act(id); }
#ifndef LEGACY // Wine's compiler knows no counters either. The driver finds both kinds in one place.
[numthreads(64,1,1)] void cs_count() { if (words.IncrementCounter()==~0u) words[0]=1; }
#endif
// What a pixel shader finds behind the view: a record of every word of the
// zeros at fixed offsets, one word at a changing offset, and a short record.
uint4 ps_look(V v):SV_Target0 {
    uint x=uint(v.p.x), y=uint(v.p.y);
    uint4 any=0;
    Row r=rows[total+x];
    [unroll] for (uint k=0;k<128;++k) any|=r.a[k];
    uint word=rows[total+x].a[y&127][x&3], record=seen[(live>>2)+x*(y+1)][x&3];
    return uint4(any.x|any.y|any.z|any.w,word,record,seen[x%(live>>2)].x==value(x%(live>>2)*4)?0x600d:0xbad);
}
// Zero wherever the driver is right, and then nothing is drawn. Here `total`
// and `live` count the records of both views, and 0 stands for no view. First
// come constant and computed fields behind the end, then those inside.
uint4 ps_beside(V v):SV_Target0 {
    uint x=uint(v.p.x), y=uint(v.p.y), i=(x*31+y*77+step*13)&1023, k=(x+y*5+step)&127;
    uint4 r;
    r.x=rows[total+i].a[0].x|rows[total+i].a[0].w|rows[total+i].a[127].w|seen[live+i].x|seen[live+i].z;
    r.y=rows[total+i].a[k][x&3]|seen[live+i][k&3];
    uint a=i%max(live,1), b=i%max(total,1);
    r.z=live?seen[a].y^value(a*4+1):0;
    r.w=total?rows[b].a[k].z^value(448+b*512+k*4+2):0;
    if ((r.x|r.y|r.z|r.w)==0) discard;
    return r;
}
)SHADER";

using Microsoft::WRL::ComPtr;
constexpr UINT W = 256, H = 144, lead = 64, behind = 8192, extra = 64, rowsAt = 16;
constexpr DXGI_FORMAT format = DXGI_FORMAT_R32G32B32A32_UINT;
constexpr BYTE poison = 0xa5;
static ComPtr<ID3D12Device> d;
static ComPtr<ID3D12CommandQueue> queue, side;
static ComPtr<ID3D12Fence> fence, gate;
static ComPtr<ID3D12RootSignature> root;
static ComPtr<ID3D12Resource> target, image, upload, zero, readback;
static ComPtr<ID3D12DescriptorHeap> targets;
static HANDLE event;
static UINT64 submitted;
static UINT increment;

static void require(bool ok, const char *why) {
    if (!ok) { std::fprintf(stderr,"FAIL stray %s\n",why); std::exit(1); }
}
static void check(HRESULT hr, const char *call) {
    if (FAILED(hr)) { std::fprintf(stderr,"FAIL stray hr=%08x %s\n",UINT(hr),call); std::exit(1); }
}
#define OK(call) check((call), #call)
static UINT value(UINT i) { return (i*0x9e3779b1u)|1u; }

static D3D12_RESOURCE_DESC described(UINT64 bytes, bool writes) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = bytes;
    r.Height = r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    r.Flags = writes ? D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS : D3D12_RESOURCE_FLAG_NONE;
    return r;
}
static ComPtr<ID3D12Resource> buffer(D3D12_HEAP_TYPE type, UINT64 bytes, bool writes = false) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = type;
    const auto desc = described(bytes,writes);
    ComPtr<ID3D12Resource> r;
    OK(d->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&desc,
        type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ :
        type == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COMMON,
        nullptr,IID_PPV_ARGS(&r)));
    return r;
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
// The same for two lists at once. The first one runs on the compute queue.
template <class A, class B> static void together(A stores, B reads) {
    constexpr D3D12_COMMAND_LIST_TYPE types[]{D3D12_COMMAND_LIST_TYPE_COMPUTE,D3D12_COMMAND_LIST_TYPE_DIRECT};
    ComPtr<ID3D12CommandAllocator> alloc[2];
    ComPtr<ID3D12GraphicsCommandList> cmd[2];
    for (UINT i = 0; i < 2; ++i) {
        OK(d->CreateCommandAllocator(types[i],IID_PPV_ARGS(&alloc[i])));
        OK(d->CreateCommandList(0,types[i],alloc[i].Get(),nullptr,IID_PPV_ARGS(&cmd[i])));
    }
    stores(cmd[0].Get());
    reads(cmd[1].Get());
    ID3D12CommandList *batch[]{cmd[0].Get(),cmd[1].Get()};
    for (auto &c : cmd) OK(c->Close());
    side->ExecuteCommandLists(1,&batch[0]);
    queue->ExecuteCommandLists(1,&batch[1]);
    OK(side->Signal(gate.Get(),++submitted));
    OK(queue->Wait(gate.Get(),submitted)); // Neither queue waited for the other until here.
    OK(queue->Signal(fence.Get(),submitted));
    OK(fence->SetEventOnCompletion(submitted,event));
    require(WaitForSingleObject(event,15000) == WAIT_OBJECT_0,"completion (15s limit)");
    OK(d->GetDeviceRemovedReason());
}
static ComPtr<ID3D12DescriptorHeap> table(UINT count, D3D12_DESCRIPTOR_HEAP_TYPE type, bool visible) {
    D3D12_DESCRIPTOR_HEAP_DESC h{type,count,visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE,0};
    ComPtr<ID3D12DescriptorHeap> r;
    OK(d->CreateDescriptorHeap(&h,IID_PPV_ARGS(&r)));
    return r;
}
// Slots 0 to 2 are the read views and 3 and 4 the written views of act().
static D3D12_CPU_DESCRIPTOR_HANDLE slot(ID3D12DescriptorHeap *h, UINT i) {
    auto handle = h->GetCPUDescriptorHandleForHeapStart();
    handle.ptr += i*increment;
    return handle;
}
static void view(ID3D12DescriptorHeap *h, UINT i, ID3D12Resource *r, UINT first, UINT count, UINT stride) {
    D3D12_SHADER_RESOURCE_VIEW_DESC s{};
    s.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
    s.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    s.Format = stride ? DXGI_FORMAT_UNKNOWN : DXGI_FORMAT_R32_TYPELESS;
    s.Buffer = {first,count,stride,stride ? D3D12_BUFFER_SRV_FLAG_NONE : D3D12_BUFFER_SRV_FLAG_RAW};
    d->CreateShaderResourceView(r,&s,slot(h,i));
}
static void written(ID3D12DescriptorHeap *h, ID3D12Resource *r, UINT first, UINT count) {
    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
    u.Buffer.FirstElement = first;
    u.Buffer.NumElements = count;
    u.Buffer.StructureByteStride = 4;
    d->CreateUnorderedAccessView(r,nullptr,&u,slot(h,3));
    u.Format = DXGI_FORMAT_R32_TYPELESS;
    u.Buffer.StructureByteStride = 0;
    u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
    d->CreateUnorderedAccessView(r,nullptr,&u,slot(h,4));
}

struct Code { std::vector<BYTE> data; D3D12_SHADER_BYTECODE get() const { return {data.data(),data.size()}; } };
struct Set { Code vs, pass, pass_act, vs_act, ps, ps_act, gs, gs_act, cs_act; };
static Code legacy(const char *name, const char *profile) {
    ComPtr<ID3DBlob> code, errors;
    const D3D_SHADER_MACRO defines[]{{"LEGACY","1"},{}};
    const HRESULT hr = D3DCompile(program,sizeof(program)-1,nullptr,defines,nullptr,name,profile,
                                  D3DCOMPILE_OPTIMIZATION_LEVEL3,0,&code,&errors);
    if (FAILED(hr)) std::fprintf(stderr,"%s\n",errors ? (const char *)errors->GetBufferPointer() : name);
    OK(hr);
    const auto *p = static_cast<const BYTE *>(code->GetBufferPointer());
    return {{p,p + code->GetBufferSize()}};
}
struct Stage {
    const char *name;
    ComPtr<ID3D12PipelineState> pso;
    bool compute, half;
    D3D_PRIMITIVE_TOPOLOGY topology;
};
static ComPtr<ID3D12PipelineState> graphics(const Code &vs, const Code *gs, const Code &ps,
                                            D3D12_PRIMITIVE_TOPOLOGY_TYPE topology) {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.VS = vs.get();
    if (gs) p.GS = gs->get();
    p.PS = ps.get();
    p.BlendState.RenderTarget[0].RenderTargetWriteMask = 15;
    p.SampleMask = ~0u;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.PrimitiveTopologyType = topology;
    p.NumRenderTargets = 1;
    p.RTVFormats[0] = format;
    p.SampleDesc.Count = 1;
    ComPtr<ID3D12PipelineState> pso;
    OK(d->CreateGraphicsPipelineState(&p,IID_PPV_ARGS(&pso)));
    return pso;
}
static ComPtr<ID3D12PipelineState> kernel(D3D12_SHADER_BYTECODE code) {
    D3D12_COMPUTE_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.CS = code;
    ComPtr<ID3D12PipelineState> pso;
    OK(d->CreateComputePipelineState(&p,IID_PPV_ARGS(&pso)));
    return pso;
}
static void add(std::vector<Stage> &stages, const Set &s, bool modern) {
    constexpr auto points = D3D12_PRIMITIVE_TOPOLOGY_TYPE_POINT, triangles = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    constexpr auto list = D3D_PRIMITIVE_TOPOLOGY_POINTLIST;
    auto name = [&](const char *a, const char *b) { return modern ? a : b; };
    stages.push_back({name("cs6","cs5"),kernel(s.cs_act.get()),true,false,list});
    stages.push_back({name("ps6","ps5"),graphics(s.vs,nullptr,s.ps_act,triangles),false,false,D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST});
    stages.push_back({name("vs6","vs5"),graphics(s.vs_act,nullptr,s.ps,points),false,false,list});
    stages.push_back({name("gs6","gs5"),graphics(s.pass,&s.gs_act,s.ps,points),false,false,list});
    stages.push_back({name("vs-gs6","vs-gs5"),graphics(s.pass_act,&s.gs,s.ps,points),false,false,list});
}

template <class List> static void bind(List *cmd, ID3D12DescriptorHeap *h, const UINT (&k)[4], bool compute) {
    ID3D12DescriptorHeap *heaps[]{h};
    cmd->SetDescriptorHeaps(1,heaps);
    const auto gpu = h->GetGPUDescriptorHandleForHeapStart();
    if (compute) {
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetComputeRoot32BitConstants(0,4,k,0);
        cmd->SetComputeRootDescriptorTable(1,gpu);
    } else {
        cmd->SetGraphicsRootSignature(root.Get());
        cmd->SetGraphicsRoot32BitConstants(0,4,k,0);
        cmd->SetGraphicsRootDescriptorTable(1,gpu);
        const D3D12_VIEWPORT port{0,0,W,H,0,1};
        const D3D12_RECT all{0,0,W,H};
        cmd->RSSetViewports(1,&port);
        cmd->RSSetScissorRects(1,&all);
        const auto rtv = targets->GetCPUDescriptorHandleForHeapStart();
        cmd->OMSetRenderTargets(1,&rtv,FALSE,nullptr);
    }
}
static void act(const Stage &s, ID3D12DescriptorHeap *h, UINT op, UINT total, UINT live, UINT step) {
    run([&](auto *cmd) {
        const UINT k[]{op,total,live,step}, ids = total + extra;
        require(ids <= W*H,"pixels for every number");
        bind(cmd,h,k,s.compute);
        cmd->SetPipelineState(s.pso.Get());
        if (s.compute) { cmd->Dispatch((ids + 63)/64,1,1); return; }
        cmd->IASetPrimitiveTopology(s.topology);
        cmd->DrawInstanced(s.topology == D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST ? 3 : ids,1,0,0);
    });
}
static const UINT *map(ID3D12Resource *r) {
    void *p;
    OK(r->Map(0,nullptr,&p));
    return static_cast<const UINT *>(p);
}
static void transition(ID3D12GraphicsCommandList *cmd, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {target.Get(),0,from,to};
    cmd->ResourceBarrier(1,&b);
}
static void copyTarget(ID3D12GraphicsCommandList *cmd) {
    transition(cmd,D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_COPY_SOURCE);
    D3D12_TEXTURE_COPY_LOCATION from{}, to{};
    from.pResource = target.Get();
    to.pResource = image.Get();
    to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    to.PlacedFootprint.Footprint = {format,W,H,1,W*16};
    cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
    transition(cmd,D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_RENDER_TARGET);
}
// How many words behind the view a pixel shader does not read as zero, and
// how many live records it does not read back.
static UINT look(ID3D12PipelineState *pso, ID3D12DescriptorHeap *h, UINT past, UINT live) {
    run([&](auto *cmd) {
        const UINT k[]{0,past,live,1};
        bind(cmd,h,k,false);
        cmd->SetPipelineState(pso);
        cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        const FLOAT sevens[]{7,7,7,7};
        cmd->ClearRenderTargetView(targets->GetCPUDescriptorHandleForHeapStart(),sevens,0,nullptr);
        cmd->DrawInstanced(3,1,0,0);
        copyTarget(cmd);
    });
    UINT bad = 0;
    const UINT *p = map(image.Get());
    for (UINT i = 0; i < W*H*4; ++i) bad += p[i] != (i % 4 == 3 ? 0x600du : 0u);
    image->Unmap(0,nullptr);
    return bad;
}

static void readRecords(ID3D12GraphicsCommandList *cmd, ID3D12PipelineState *pso, ID3D12DescriptorHeap *h, UINT total, UINT live) {
    const FLOAT zeros[4]{};
    for (UINT i = 0; i < 40; ++i) {
        const UINT k[]{0,total,live,i};
        bind(cmd,h,k,false);
        if (!i) cmd->ClearRenderTargetView(targets->GetCPUDescriptorHandleForHeapStart(),zeros,0,nullptr);
        cmd->SetPipelineState(pso);
        cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        cmd->DrawInstanced(3,1,0,0);
    }
    copyTarget(cmd);
}
static UINT nonzero(UINT (&lit)[4]) {
    UINT bad = 0;
    const UINT *p = map(image.Get());
    for (UINT i = 0; i < W*H*4; ++i) if (p[i]) { ++bad; ++lit[i % 4]; }
    image->Unmap(0,nullptr);
    return bad;
}
// Read three views while stores and atomics miss theirs. Returns how many
// pixels found something else than zeros behind the end and their own records.
static UINT beside(ID3D12PipelineState *pso, ID3D12DescriptorHeap *h, const Stage &writer, ID3D12DescriptorHeap *out,
                   UINT total, UINT live, UINT (&lit)[4]) {
    together([&](auto *cmd) {
        constexpr UINT ids = 131072;
        for (UINT i = 0; i < 24; ++i) {
            const UINT k[]{i % 8,ids,0,1};
            bind(cmd,out,k,true);
            cmd->SetPipelineState(writer.pso.Get());
            cmd->Dispatch(ids/64,1,1);
        }
    },[&](auto *cmd) { readRecords(cmd,pso,h,total,live); });
    return nonzero(lit);
}

int main() {
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    const D3D12_COMMAND_QUEUE_DESC qd{};
    OK(d->CreateCommandQueue(&qd,IID_PPV_ARGS(&queue)));
    const D3D12_COMMAND_QUEUE_DESC sd{D3D12_COMMAND_LIST_TYPE_COMPUTE,0,D3D12_COMMAND_QUEUE_FLAG_NONE,0};
    OK(d->CreateCommandQueue(&sd,IID_PPV_ARGS(&side)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&gate)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    event = CreateEventW(nullptr,FALSE,FALSE,nullptr);
    increment = d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    {
        const D3D12_DESCRIPTOR_RANGE ranges[]{{D3D12_DESCRIPTOR_RANGE_TYPE_SRV,3,0,0,0},{D3D12_DESCRIPTOR_RANGE_TYPE_UAV,2,1,0,3}};
        D3D12_ROOT_PARAMETER params[2]{};
        params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        params[0].Constants = {0,0,4};
        params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        params[1].DescriptorTable = {2,ranges};
        const D3D12_ROOT_SIGNATURE_DESC desc{2,params,0,nullptr,D3D12_ROOT_SIGNATURE_FLAG_NONE};
        ComPtr<ID3DBlob> blob;
        OK(D3D12SerializeRootSignature(&desc,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
        OK(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));
    }
    {
        D3D12_HEAP_PROPERTIES h{};
        h.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC r{};
        r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        r.Width = W;
        r.Height = H;
        r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
        r.Format = format;
        r.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        OK(d->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&r,D3D12_RESOURCE_STATE_RENDER_TARGET,nullptr,IID_PPV_ARGS(&target)));
        targets = table(1,D3D12_DESCRIPTOR_HEAP_TYPE_RTV,false);
        d->CreateRenderTargetView(target.Get(),nullptr,targets->GetCPUDescriptorHandleForHeapStart());
    }
    constexpr UINT most = 32769*4;
    image = buffer(D3D12_HEAP_TYPE_READBACK,W*H*16);
    readback = buffer(D3D12_HEAP_TYPE_READBACK,most);
    zero = buffer(D3D12_HEAP_TYPE_UPLOAD,most);
    upload = buffer(D3D12_HEAP_TYPE_UPLOAD,most);
    std::memset(const_cast<UINT *>(map(zero.Get())),0,most);
    auto *live = const_cast<UINT *>(map(upload.Get()));
    for (UINT i = 0; i < most/4; ++i) live[i] = value(i - lead); // Nothing around a view is zero.

    std::vector<Stage> stages;
#define DXIL(name) Code{{std::begin(name),std::end(name)}}
    add(stages,{DXIL(m_vs),DXIL(m_vs_pass),DXIL(m_vs_pass_act),DXIL(m_vs_act),DXIL(m_ps),DXIL(m_ps_act),DXIL(m_gs),DXIL(m_gs_act),
                DXIL(m_cs_act)},true);
    stages.push_back({"cs6-half",kernel({m_half,sizeof(m_half)}),true,true,D3D_PRIMITIVE_TOPOLOGY_POINTLIST});
#ifndef STRAY_MODERN
    add(stages,{legacy("vs","vs_5_0"),legacy("vs_pass","vs_5_0"),legacy("vs_pass_act","vs_5_0"),legacy("vs_act","vs_5_0"),
                legacy("ps","ps_5_0"),legacy("ps_act","ps_5_0"),legacy("gs","gs_5_0"),legacy("gs_act","gs_5_0"),
                legacy("cs_act","cs_5_0")},false);
#endif
    const Code lookCode = DXIL(m_ps_look), lookVS = DXIL(m_vs);
    const auto looks = graphics(lookVS,nullptr,lookCode,D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE);

    UINT writers = 0, readers = 0, failed = 0;
    // A small and a large buffer of its own, and one at the end of a heap. All
    // views stop one word into a record.
    constexpr UINT sizes[]{4100,65540,65524};
    for (UINT layout = 0; layout < 3; ++layout)
        for (auto &s : stages)
            for (UINT op = 0; op < 8; ++op) {
                if (op == 7 && !s.half) continue;
                const UINT bytes = sizes[layout], count = bytes/4 - lead;
                ComPtr<ID3D12Heap> heap;
                ComPtr<ID3D12Resource> r;
                if (layout < 2) {
                    r = buffer(D3D12_HEAP_TYPE_DEFAULT,bytes,true);
                } else {
                    D3D12_HEAP_DESC hd{};
                    hd.SizeInBytes = 131072;
                    hd.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
                    OK(d->CreateHeap(&hd,IID_PPV_ARGS(&heap)));
                    const auto desc = described(bytes,true);
                    OK(d->CreatePlacedResource(heap.Get(),65536,&desc,D3D12_RESOURCE_STATE_COMMON,nullptr,IID_PPV_ARGS(&r)));
                }
                auto h = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true);
                view(h.Get(),0,r.Get(),lead/4,count/4,16);
                view(h.Get(),1,r.Get(),lead,count,0);
                view(h.Get(),2,r.Get(),0,bytes/2048,2048);
                written(h.Get(),r.Get(),lead,count);
                run([&](auto *cmd) { cmd->CopyBufferRegion(r.Get(),0,zero.Get(),0,bytes); });
                act(s,h.Get(),op,count + behind,0,1);
                const UINT behindView = look(looks.Get(),h.Get(),bytes/2048,count);
                run([&](auto *cmd) { cmd->CopyBufferRegion(readback.Get(),0,r.Get(),0,bytes); });
                UINT inside = 0;
                const UINT *p = map(readback.Get());
                for (UINT i = 0; i < bytes/4; ++i) inside += p[i] != (i < lead ? 0 : value(i - lead));
                readback->Unmap(0,nullptr);
                ++writers;
                if (inside || behindView) {
                    ++failed;
                    std::fprintf(stderr,"stray write stage=%s op=%u layout=%u inside=%u behind=%u\n",s.name,op,layout,inside,behindView);
                }
            }
    // Raw and structured loads from a view in the middle of nonzero words, then
    // from null views in a descriptor heap with nonzero memory all around it.
    std::vector<ComPtr<ID3D12Resource>> noise;
    auto surround = [&](UINT n) {
        while (n--) {
            noise.push_back(buffer(D3D12_HEAP_TYPE_UPLOAD,65536));
            std::memset(const_cast<UINT *>(map(noise.back().Get())),poison,65536);
        }
    };
    surround(16);
    auto h = table(448,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true); // Fills one page with 2 KiB behind it.
    surround(64);
    auto tally = buffer(D3D12_HEAP_TYPE_DEFAULT,4096,true);
    written(h.Get(),tally.Get(),0,1024);
    for (UINT null = 0; null < 2; ++null)
        for (auto &s : stages) {
            const UINT count = null ? 0 : 4001;
            auto *source = null ? nullptr : upload.Get();
            view(h.Get(),0,source,lead/4,null ? 1 : count/4,16);
            view(h.Get(),1,source,lead,null ? 4 : count,0);
            view(h.Get(),2,source,0,1,2048);
            run([&](auto *cmd) { cmd->CopyBufferRegion(tally.Get(),0,zero.Get(),0,16); });
            constexpr UINT total = 24000;
            const bool legacy = s.name[std::strlen(s.name) - 1] == '5';
            act(s,h.Get(),null || legacy ? 8 : 9,total,count,null ? 65 : 1);
            run([&](auto *cmd) { cmd->CopyBufferRegion(readback.Get(),0,tally.Get(),0,16); });
            const UINT *p = map(readback.Get());
            const UINT ran = p[0], bad = p[1];
            ++readers;
            if (ran < total + extra || bad) {
                ++failed;
                std::fprintf(stderr,"stray read stage=%s null=%u ran=%u bad=%u kinds=%x last=%u\n",s.name,null,ran,bad,p[2],p[3]);
            }
            readback->Unmap(0,nullptr);
        }
    // Windows rounds every buffer up to 64 KiB, so there a program that writes a
    // little too much into mapped memory does no harm. The zeros must survive it.
    UINT overruns = 0;
    for (UINT bytes : {2100u,20000u}) {
        auto r = buffer(D3D12_HEAP_TYPE_UPLOAD,bytes);
        auto *p = const_cast<UINT *>(map(r.Get()));
        const UINT rounded = (bytes + 255) & ~255u;
        for (UINT i = 0; i < rounded/4; ++i) p[i] = value(i);
        auto views = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true);
        view(views.Get(),0,r.Get(),0,bytes/16,16);
        view(views.Get(),1,r.Get(),0,bytes/4,0);
        view(views.Get(),2,r.Get(),0,bytes/2048,2048);
        written(views.Get(),tally.Get(),0,1024);
        const UINT behindView = look(looks.Get(),views.Get(),bytes/2048,bytes/16*4);
        ++overruns;
        if (behindView) {
            ++failed;
            std::fprintf(stderr,"stray overrun bytes=%u behind=%u\n",bytes,behindView);
        }
    }
    // Stores that miss their view all end at one address. Null and empty views
    // must not read there. Bring the views into the heap in four ways: written
    // in place over a live view, copied from a CPU heap, copied from a visible
    // heap, and through both. Each source is gone, and so may be its zeros.
    UINT besides = 0;
    {
        const auto reads = graphics(lookVS,nullptr,DXIL(m_ps_beside),D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE);
        const auto writer = std::find_if(stages.begin(),stages.end(),[](auto &s) { return s.half; });
        constexpr UINT slots = 1984; // With 2 KiB behind them as long as one buffer of surround().
        constexpr UINT records = 1000, longRecords = 4;
        const char *const kinds[]{"null","live","empty"};
        auto copy = [](ID3D12DescriptorHeap *to, ID3D12DescriptorHeap *from) {
            d->CopyDescriptorsSimple(3,slot(to,0),slot(from,0),D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        };
        for (UINT route = 0; route < 4; ++route)
            for (UINT kind = 0; kind < 3; ++kind) {
                auto fill = [&](ID3D12DescriptorHeap *to, UINT what) {
                    auto *source = what ? upload.Get() : nullptr;
                    const bool none = what == 2;
                    view(to,0,source,lead/4,none ? 0 : records,16);
                    view(to,1,source,lead,none ? 0 : records*4,0);
                    view(to,2,source,1,none ? 0 : longRecords,2048);
                };
                auto views = table(slots,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true);
                fill(views.Get(),1);
                if (!route) {
                    fill(views.Get(),kind);
                } else {
                    auto first = table(slots,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,route > 1);
                    fill(first.Get(),kind);
                    if (route == 3) {
                        auto second = table(slots,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,false);
                        copy(second.Get(),first.Get());
                        first.Reset();
                        copy(views.Get(),second.Get());
                    } else {
                        copy(views.Get(),first.Get());
                        first.Reset();
                    }
                    surround(4);
                }
                for (UINT null = 0; null < 2; ++null) {
                    auto out = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true);
                    written(out.Get(),null ? nullptr : tally.Get(),0,1);
                    UINT lit[4]{}, bad = 0;
                    for (UINT turn = 0; turn < 3; ++turn, ++besides)
                        bad += beside(reads.Get(),views.Get(),*writer,out.Get(),kind == 1 ? longRecords : 0,
                                      kind == 1 ? records : 0,lit);
                    if (bad) {
                        ++failed;
                        std::fprintf(stderr,"stray beside route=%u views=%s stores=%s constant=%u computed=%u inside=%u,%u\n",route,
                                     kinds[kind],null ? "null" : "behind",lit[0],lit[1],lit[2],lit[3]);
                    }
                }
            }
    }
    // A shader changes the counter of a writable view, null or not. A null view
    // has none, so nothing may change that the null views for reading return.
    // Bring the writable view into their heap in the same four ways.
    UINT counts = 0;
    {
        const auto reads = graphics(lookVS,nullptr,DXIL(m_ps_beside),D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE);
        const auto counter = kernel({m_count,sizeof(m_count)});
        constexpr UINT groups = 256;
        const auto own = buffer(D3D12_HEAP_TYPE_DEFAULT,4096,true);
        for (UINT route = 0; route < 4; ++route)
            for (UINT null = 0; null < 2; ++null) {
                auto fill = [&](ID3D12DescriptorHeap *to) {
                    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
                    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
                    u.Buffer = {0,1,4,0,D3D12_BUFFER_UAV_FLAG_NONE};
                    d->CreateUnorderedAccessView(null ? nullptr : own.Get(),null ? nullptr : tally.Get(),&u,slot(to,3));
                };
                auto views = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true);
                for (UINT i = 0; i < 4; ++i) view(views.Get(),i,nullptr,0,1,i == 1 ? 0 : i == 2 ? 2048 : 16);
                ComPtr<ID3D12DescriptorHeap> from[2];
                if (!route) {
                    fill(views.Get());
                } else {
                    from[0] = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,route > 1);
                    fill(from[0].Get());
                    auto *last = from[0].Get();
                    if (route == 3) {
                        from[1] = table(rowsAt,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,false);
                        d->CopyDescriptorsSimple(1,slot(from[1].Get(),3),slot(last,3),D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
                        last = from[1].Get();
                    }
                    d->CopyDescriptorsSimple(1,slot(views.Get(),3),slot(last,3),D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
                }
                run([&](auto *cmd) { cmd->CopyBufferRegion(tally.Get(),0,zero.Get(),0,16); });
                run([&](auto *cmd) {
                    const UINT k[4]{};
                    bind(cmd,views.Get(),k,true);
                    cmd->SetPipelineState(counter.Get());
                    cmd->Dispatch(groups,1,1);
                });
                UINT lit[4]{};
                run([&](auto *cmd) { readRecords(cmd,reads.Get(),views.Get(),0,0); });
                const UINT bad = nonzero(lit);
                run([&](auto *cmd) { cmd->CopyBufferRegion(readback.Get(),0,tally.Get(),0,16); });
                const UINT counted = *map(readback.Get());
                readback->Unmap(0,nullptr);
                ++counts;
                if (bad || counted != (null ? 0 : groups*64)) {
                    ++failed;
                    std::fprintf(stderr,"stray count route=%u null=%u counted=%u constant=%u computed=%u\n",route,null,
                                 counted,lit[0],lit[1]);
                }
            }
    }
    // The zeros behind this one are out of a 32-bit index's reach. run.py looks
    // for the message that says why it was refused.
    {
        D3D12_HEAP_PROPERTIES hp{};
        hp.Type = D3D12_HEAP_TYPE_DEFAULT;
        const auto desc = described(16ull << 30,false);
        ComPtr<ID3D12Resource> r;
        require(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&desc,D3D12_RESOURCE_STATE_COMMON,nullptr,
                                           IID_PPV_ARGS(&r)) == E_OUTOFMEMORY,"refusal of 16 GiB");
    }
    CloseHandle(event);
    if (failed) {
        std::fprintf(stderr,"FAIL stray failed=%u of %u\n",failed,
                     writers + readers + overruns + besides + counts);
        return 2;
    }
    std::printf("PASS stray stages=%u writers=%u readers=%u overruns=%u besides=%u counts=%u\n",UINT(stages.size()),writers,readers,
                overruns,besides,counts);
    return 0;
}
