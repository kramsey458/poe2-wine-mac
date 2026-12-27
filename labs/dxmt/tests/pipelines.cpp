// Offscreen graphics pipeline creation and root binding checks.
// The runner generates pipelines.dxil.h from the single SHADER block below.
// Define USE_DXBC for the optional D3DCompiler_47 control with the same source.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#ifdef USE_DXBC
#include <d3dcompiler.h>
#endif
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;
using Bytes = std::vector<BYTE>;
using Bank = std::array<Bytes, 8>;

using Pipelines = std::vector<ComPtr<ID3D12PipelineState>>;
using Roots = std::vector<ComPtr<ID3D12RootSignature>>;
constexpr UINT width = 128, cell = 8, columns = width/cell, pitch = width*4;
constexpr DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UINT;
static_assert(pitch % 256 == 0 && columns == 16);

static void require(bool ok, const char *msg) {
    if (!ok) {
        std::fprintf(stderr, "FAIL pipelines %s\n", msg);
        std::exit(1);
    }
}
static void check(HRESULT hr, const char *call) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "FAIL pipelines hr=%08x %s\n", UINT(hr), call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call)

#ifdef USE_DXBC
constexpr const char *model = "dxbc";
static const char shader[] = R"SHADER(
cbuffer Frame : register(b0) { uint4 seed; };
struct V { float4 position : SV_Position; float2 data : TEXCOORD0; };
V vs(uint id : SV_VertexID) {
    V v;
    v.position = float4((id & 1) * 4.0 - 1.0, 1.0 - (id & 2) * 2.0, 0.5, 1.0);
    v.data = float2(TAG, (seed.x + TAG*13) & 255);
    return v;
}
uint4 ps(V input) : SV_Target0 {
    uint2 v = (uint2)(input.data + 0.5);
    uint2 xy = (uint2)input.position.xy;
    uint k = v.y + TAG*7 + xy.x*3 + xy.y*5;
    return uint4(v.x*16 + TAG, 1 + ((k + seed.y) & 127),
                 1 + ((k*3 + seed.z) & 127), 1 + ((k*5 + seed.w) & 127));
}
)SHADER";
static Bank shaders() {
    Bank bank;
    for (UINT i = 0; i < bank.size(); ++i) {
        const char *tags[] = {"1", "2", "3", "4"};
        D3D_SHADER_MACRO defs[] = {{"TAG", tags[i%4]}, {nullptr, nullptr}};
        ComPtr<ID3DBlob> blob, errors;
        HRESULT hr = D3DCompile(shader, sizeof(shader)-1, nullptr, defs, nullptr,
                                i<4 ? "vs" : "ps", i<4 ? "vs_5_0" : "ps_5_0", 0, 0, &blob, &errors);
        if (errors) std::fprintf(stderr, "%.*s\n", int(errors->GetBufferSize()),
                                 static_cast<const char *>(errors->GetBufferPointer()));
        OK(hr);
        auto bytes = static_cast<const BYTE *>(blob->GetBufferPointer());
        bank[i].assign(bytes, bytes + blob->GetBufferSize());
    }
    return bank;
}
#else
constexpr const char *model = "dxil";
#include "pipelines.dxil.h"
template<size_t N> static Bytes copyCode(const BYTE (&data)[N]) { return {data, data + N}; }
static Bank shaders() {
    return {copyCode(vs1), copyCode(vs2), copyCode(vs3), copyCode(vs4),
            copyCode(ps1), copyCode(ps2), copyCode(ps3), copyCode(ps4)};
}
#endif

enum class Order { Create, Evict, Resident };
enum Group { First, Fresh, Cross, State, Repeat, Older, Recent, Groups };
constexpr const char *groupNames[] = {"first", "fresh", "cross", "state", "repeat", "older", "recent"};
constexpr Order orders[] = {Order::Create, Order::Evict, Order::Resident};

static const char *name(Order order) {
    return order == Order::Create ? "create" : order == Order::Evict ? "evict" : "resident";
}
constexpr UINT count = 256, locations = 16, layoutsPerShader = 2*locations;
static constexpr UINT binding(UINT layout) { return (layout + (layout >= locations ? 7 : 0))%locations; }

struct Case { UINT v, p, mask, slot; Group group; };
static constexpr Case trial(Order order, UINT i) {
    if (order == Order::Create) {
        // Introduce four stage pairs, cross the tags, then rotate the mask.
        // Repeat all 128 descriptors with cloned shader storage.
        UINT n = i%128, v = n%4, p = (v + n/4)%4;
        Group g = i>=128 ? Repeat : i>=16 ? State : i>=4 ? Cross : i ? Fresh : First;
        return {v+1, p+1, 15 - 2*(n/16), 0, g};
    }
    // Replay crosses the pixel tags so each full descriptor is still new.
    // Resident revisits the most recent 64 pairs first.
    UINT n = (i%128) ^ (i>=128 && order==Order::Resident ? 64 : 0);
    UINT v = n/layoutsPerShader, p = v ^ UINT(i>=128);
    Group g = i<128 ? (i ? Fresh : First) : n<64 ? Older : Recent;
    return {v+1, p+1, 15, n%layoutsPerShader, g};
}

static constexpr bool validPlan(Order order) {
    bool pairs[4][4][layoutsPerShader]{};
    bool keys[2][2][4][layoutsPerShader]{};
    for (UINT i=0; i<(order==Order::Create ? count/2 : count); ++i) {
        auto c = trial(order,i);
        auto &pair = pairs[c.v-1][c.p-1][order==Order::Create ? c.mask : c.slot];
        if (pair) return false;
        pair = true;
        if (order == Order::Create) {
            auto b = trial(order,i+128);
            if (c.v!=b.v || c.p!=b.p || c.mask!=b.mask || !(c.mask&1)) return false;
        } else {
            auto &vs = keys[i/128][0][c.v-1][c.slot];
            auto &ps = keys[i/128][1][c.p-1][c.slot];
            if (vs || ps) return false;
            vs = ps = true;
        }
    }
    return true;
}
static_assert(validPlan(Order::Create) && validPlan(Order::Evict) && validPlan(Order::Resident));

static Roots layouts(ID3D12Device *device, Order order) {
    // Move b0 space0 within the 64-DWORD layout. The second bank also
    // changes the register spaces of the decoys, giving 32 distinct keys.
    const UINT slots = order == Order::Create ? 1 : locations;
    const UINT variants = order == Order::Create ? 1 : layoutsPerShader;
    Roots roots(variants);
    std::vector<Bytes> encoded(variants);
    for (UINT s=0; s<variants; ++s) {
        D3D12_ROOT_PARAMETER params[locations]{};
        for (UINT j=0; j<slots; ++j) {
            params[j].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
            UINT space = (j+slots-binding(s))%slots;
            if (space && s>=locations) space+=locations;
            params[j].Constants = {0,space,4};
            params[j].ShaderVisibility = D3D12_SHADER_VISIBILITY_ALL;
        }
        D3D12_ROOT_SIGNATURE_DESC sig{};
        sig.NumParameters = slots;
        sig.pParameters = params;
        ComPtr<ID3DBlob> blob;
        OK(D3D12SerializeRootSignature(&sig,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
        auto data = static_cast<const BYTE *>(blob->GetBufferPointer());
        encoded[s].assign(data,data+blob->GetBufferSize());
        for (UINT j=0; j<s; ++j) require(encoded[j]!=encoded[s],"duplicate root bytes");
        OK(device->CreateRootSignature(0,data,blob->GetBufferSize(),IID_PPV_ARGS(&roots[s])));
    }
    return roots;
}

static LONGLONG ticks() {
    LARGE_INTEGER now{};
    require(QueryPerformanceCounter(&now), "QPC");
    return now.QuadPart;
}

static void report(Order order, LONGLONG hz, const std::vector<LONGLONG> &times) {
    std::vector<LONGLONG> samples[Groups];
    for (UINT i=0; i<times.size(); ++i)
        samples[trial(order,i).group].push_back(times[i]);
    const double us = 1e6/hz;
    for (UINT k=0; k<Groups; ++k) {
        auto &t = samples[k];
        if (t.empty()) continue;
        std::sort(t.begin(),t.end());
        double sum=0;
        for (auto dt:t) sum+=dt;
        const size_t n=t.size();
        // Median averages the two center samples. P95 uses nearest rank.
        double median = (double(t[n/2])+t[(n-1)/2])*.5;
        auto p95 = t[(95*n+99)/100-1];
        std::printf("PIPELINES GROUP order=%s group=%s n=%u total_us=%.2f p50_us=%.2f p95_us=%.2f max_us=%.2f\n",
                    name(order),groupNames[k],UINT(n),sum*us,median*us,p95*us,t.back()*us);
    }
    std::fflush(stdout);
}

static D3D12_GRAPHICS_PIPELINE_STATE_DESC baseDescriptor() {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc{};
    desc.SampleMask = ~0u;
    desc.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    desc.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    desc.RasterizerState.DepthClipEnable = TRUE;
    desc.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_ALWAYS;
    desc.DepthStencilState.FrontFace = desc.DepthStencilState.BackFace =
        {D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_COMPARISON_FUNC_ALWAYS};
    auto &blend = desc.BlendState.RenderTarget[0];
    blend.SrcBlend = blend.SrcBlendAlpha = D3D12_BLEND_ONE;
    blend.DestBlend = blend.DestBlendAlpha = D3D12_BLEND_ZERO;
    blend.BlendOp = blend.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    blend.LogicOp = D3D12_LOGIC_OP_NOOP;
    desc.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    desc.NumRenderTargets = 1;
    desc.RTVFormats[0] = format;
    desc.SampleDesc.Count = 1;

    return desc;
}

static Pipelines measure(ID3D12Device *device, const Roots &roots, Order order,
                         const Bank &original, const Bank &copy) {
    auto desc=baseDescriptor();
    auto &blend=desc.BlendState.RenderTarget[0];
    Pipelines pso(count);
    std::vector<LONGLONG> times(pso.size());
    LARGE_INTEGER freq{};
    require(QueryPerformanceFrequency(&freq) && freq.QuadPart>0, "QPC frequency");
    std::printf("PIPELINES BEGIN model=%s order=%s hz=%lld calls=%u\n",
                model,name(order),freq.QuadPart,count);
    for (UINT i=0; i<pso.size(); ++i) {
        const auto c = trial(order,i);
        const auto &bank = i<pso.size()/2 ? original : copy;
        const auto &v = bank[c.v-1], &p = bank[c.p+3];
        desc.VS = {v.data(), v.size()};
        desc.PS = {p.data(), p.size()};
        desc.pRootSignature = roots[c.slot].Get();
        blend.RenderTargetWriteMask = BYTE(c.mask);
        const auto start = ticks();
        HRESULT hr = device->CreateGraphicsPipelineState(&desc,IID_PPV_ARGS(&pso[i]));
        times[i] = ticks() - start;
        OK(hr);
        require(pso[i] && times[i]>=0,"missing PSO or reversed clock");
    }
    report(order,freq.QuadPart,times);
    return pso;
}

using Words = std::array<UINT,4>;
static Words seed(UINT i) { return {i+7, i*3, i*5, i*11}; }

static Words expected(Case c, UINT i, UINT x, UINT y) {
    const auto s = seed(i);
    const UINT k = ((s[0]+c.v*13)&255) + c.p*7 + x*3 + y*5;
    Words out{16*c.v+c.p, 1+((k+s[1])&127), 1+((3*k+s[2])&127), 1+((5*k+s[3])&127)};
    for (UINT j=0; j<4; ++j) if (!(c.mask&(1u<<j))) out[j]=0;
    return out;
}

static void verify(ID3D12Device *d, const Roots &roots, const Pipelines &pso, Order order) {
    const UINT height = count/columns*cell;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(q.Type,IID_PPV_ARGS(&allocator)));
    OK(d->CreateCommandList(0,q.Type,allocator.Get(),nullptr,IID_PPV_ARGS(&list)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));

    D3D12_HEAP_PROPERTIES props{};
    props.CreationNodeMask = props.VisibleNodeMask = 1;
    props.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Width = width;
    r.Height = height;
    r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    r.Format = format;
    r.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    ComPtr<ID3D12Resource> target, output;
    OK(d->CreateCommittedResource(&props,D3D12_HEAP_FLAG_NONE,&r,D3D12_RESOURCE_STATE_RENDER_TARGET,
                                  nullptr,IID_PPV_ARGS(&target)));
    props.Type = D3D12_HEAP_TYPE_READBACK;
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = pitch*height;
    r.Height = 1;
    r.Format = DXGI_FORMAT_UNKNOWN;
    r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    r.Flags = D3D12_RESOURCE_FLAG_NONE;
    OK(d->CreateCommittedResource(&props,D3D12_HEAP_FLAG_NONE,&r,D3D12_RESOURCE_STATE_COPY_DEST,
                                  nullptr,IID_PPV_ARGS(&output)));
    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.NumDescriptors = 1;
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    ComPtr<ID3D12DescriptorHeap> rtvs;
    OK(d->CreateDescriptorHeap(&h,IID_PPV_ARGS(&rtvs)));
    auto rtv = rtvs->GetCPUDescriptorHandleForHeapStart();
    D3D12_RENDER_TARGET_VIEW_DESC view{};
    view.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
    view.Format = format;
    d->CreateRenderTargetView(target.Get(),&view,rtv);
    const D3D12_VIEWPORT viewport{0,0,width,FLOAT(height),0,1};
    constexpr FLOAT blank[4]{};
    list->ClearRenderTargetView(rtv,blank,0,nullptr);
    list->OMSetRenderTargets(1,&rtv,FALSE,nullptr);
    list->RSSetViewports(1,&viewport);
    list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    if (order == Order::Create) list->SetGraphicsRootSignature(roots[0].Get());
    for (UINT i=0; i<pso.size(); ++i) {
        LONG x = (i%columns)*cell, y=(i/columns)*cell;
        const D3D12_RECT rect{x,y,x+LONG(cell),y+LONG(cell)};
        auto constants = seed(i);
        list->SetPipelineState(pso[i].Get());
        list->RSSetScissorRects(1,&rect);
        auto c = trial(order,i);
        if (order != Order::Create) list->SetGraphicsRootSignature(roots[c.slot].Get());
        // Green changes by +1 for a stale VS offset, +2 for a stale PS
        // offset or +3 for both (modulo 128). Every possible read is in bounds.
        Words decoy{constants[0]+1,constants[1]+2,constants[2]+4,constants[3]+8};
        for (UINT j=0; j<(order==Order::Create ? 1 : locations); ++j)
            list->SetGraphicsRoot32BitConstants(j,4,(j==binding(c.slot) ? constants : decoy).data(),0);
        list->DrawInstanced(3,1,0,0);
    }
    D3D12_RESOURCE_BARRIER barrier{};
    barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier.Transition = {target.Get(),0,D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_COPY_SOURCE};
    list->ResourceBarrier(1,&barrier);
    D3D12_TEXTURE_COPY_LOCATION from{},to{};
    from.pResource = target.Get();
    from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    to.pResource = output.Get();
    to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    to.PlacedFootprint.Footprint = {format,width,height,1,pitch};
    list->CopyTextureRegion(&to,0,0,0,&from,nullptr);
    OK(list->Close());
    HANDLE done = CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(done!=nullptr,"event");
    ID3D12CommandList *commands[]{list.Get()};
    queue->ExecuteCommandLists(1,commands);
    OK(queue->Signal(fence.Get(),1));
    OK(fence->SetEventOnCompletion(1,done));
    DWORD status = WaitForSingleObject(done,15000);
    require(status==WAIT_OBJECT_0,"GPU wait failed or timed out");
    CloseHandle(done);
    OK(d->GetDeviceRemovedReason());
    require(fence->GetCompletedValue()==1,"GPU completion");

    void *data=nullptr;
    D3D12_RANGE whole{0,pitch*height}, none{};
    OK(output->Map(0,&whole,&data));
    require(data!=nullptr,"readback");
    const auto *pixels=static_cast<const BYTE *>(data);
    UINT bad=0;
    for (UINT y=0; y<height; ++y) for (UINT x=0; x<width; ++x) {
        UINT i = y/cell*columns + x/cell;
        const auto expect = expected(trial(order,i),i,x,y);
        for (UINT j=0; j<4; ++j) {
            UINT got=pixels[pitch*y+4*x+j], want=expect[j];
            if (got!=want && ++bad==1)
                std::fprintf(stderr,"FAIL pipelines order=%s i=%u x=%u y=%u c=%u got=%u want=%u\n",
                             name(order),i,x,y,j,got,want);
        }
    }
    output->Unmap(0,&none);
    require(!bad,"atlas mismatch");
}

// Lab-only four-way warm graphics stage probe. All timers exclude submission.
namespace simultaneous {
constexpr UINT workers=4, waves=count/workers;
constexpr UINT index(UINT w, UINT lane) { return (w/16)*64 + w%16 + lane*16; }
static constexpr bool plan() {
    bool seen[count]{};
    for (UINT w=0; w<waves; ++w) {
        const auto ref=trial(Order::Create,index(w,0));
        for (UINT lane=0; lane<workers; ++lane) {
            UINT i=index(w,lane);
            if (i>=count || seen[i]) return false;
            seen[i]=true;
            const auto c=trial(Order::Create,i);
            if (c.v!=ref.v || c.p!=ref.p || c.slot!=ref.slot || (lane && c.mask==ref.mask)) return false;
        }
    }
    return true;
}
static_assert(plan() && workers==4 && count==256);
struct Batch {
    ID3D12Device *device;
    std::vector<D3D12_GRAPHICS_PIPELINE_STATE_DESC> desc{count};
    Pipelines states=Pipelines(count);
    LONGLONG start[count]{}, end[count]{};
    HRESULT status[count]{};
    alignas(64) std::atomic<UINT> arrivals{0};
};
struct Lane { Batch *batch; UINT lane; };
static DWORD WINAPI create(void *arg) {
    const auto lane=*static_cast<Lane *>(arg);
    auto &b=*lane.batch;
    for (UINT w=0; w<waves; ++w) {
        UINT i=index(w,lane.lane);
        b.arrivals.fetch_add(1,std::memory_order_acq_rel);
        while (b.arrivals.load(std::memory_order_acquire)<(w+1)*workers) YieldProcessor();
        b.start[i]=ticks();
        b.status[i]=b.device->CreateGraphicsPipelineState(&b.desc[i],IID_PPV_ARGS(&b.states[i]));
        b.end[i]=ticks();
    }
    return 0;
}
static void run(ID3D12Device *device, const Bank &original) {
    const auto roots=layouts(device,Order::Create);
    const std::array<Bank,workers> banks={original,original,original,original};
    Batch b{device};
    for (UINT w=0; w<waves; ++w) for (UINT lane=0; lane<workers; ++lane) {
        UINT i=index(w,lane);
        const Case c=trial(Order::Create,i);
        const auto &v=banks[lane][c.v-1], &p=banks[lane][c.p+3];
        require(v.data()!=original[c.v-1].data() && p.data()!=original[c.p+3].data(),"reader storage");
        auto &desc=b.desc[i];
        desc=baseDescriptor();
        desc.VS={v.data(),v.size()}; desc.PS={p.data(),p.size()};
        desc.pRootSignature=roots[c.slot].Get();
        desc.BlendState.RenderTarget[0].RenderTargetWriteMask=BYTE(c.mask);
    }
    // Preheat all 128 pipeline descriptions and eight stage keys on one creator.
    for (UINT i=0; i<count; ++i) {
        ComPtr<ID3D12PipelineState> warm;
        OK(device->CreateGraphicsPipelineState(&b.desc[i],IID_PPV_ARGS(&warm)));
        require(warm!=nullptr,"null warm PSO");
    }
    LARGE_INTEGER hz{}; require(QueryPerformanceFrequency(&hz) && hz.QuadPart>0,"frequency");
    std::printf("READERS BEGIN workers=4 waves=64 hz=%lld\n",hz.QuadPart);
    HANDLE threads[workers]{}; Lane jobs[workers]{};
    for (UINT j=0; j<workers; ++j) {
        jobs[j]={&b,j};
        threads[j]=CreateThread(nullptr,0,create,&jobs[j],0,nullptr);
        require(threads[j]!=nullptr,"reader thread");
    }
    require(WaitForMultipleObjects(workers,threads,TRUE,45000)==WAIT_OBJECT_0,"reader timeout");
    for (auto thread:threads) {
        DWORD code=1; require(GetExitCodeThread(thread,&code) && code==0,"reader exit");
        CloseHandle(thread);
    }
    const double us=1e6/double(hz.QuadPart);
    UINT overlap=0;
    double span=0,skew=0;
    std::vector<LONGLONG> perCall,perWave;
    for (UINT w=0; w<waves; ++w) {
        LONGLONG first=b.start[index(w,0)], latest=first, last=b.end[index(w,0)], earliest=last;
        for (UINT j=0; j<workers; ++j) {
            UINT i=index(w,j);
            require(b.status[i]==S_OK && b.states[i] && b.end[i]>=b.start[i],"reader PSO");
            first=std::min(first,b.start[i]); latest=std::max(latest,b.start[i]);
            earliest=std::min(earliest,b.end[i]); last=std::max(last,b.end[i]);
            perCall.push_back(b.end[i]-b.start[i]);
        }
        overlap+=latest<earliest;
        span+=us*(last-first); skew+=us*(latest-first);
        perWave.push_back(last-first);
    }
    require(overlap!=0,"no simultaneous PSOs");
    auto stats=[&](std::vector<LONGLONG> &v,UINT pct) {
        std::sort(v.begin(),v.end()); return us*v[(pct*v.size()+99)/100-1];
    };
    const double p50=stats(perCall,50),p95=stats(perCall,95);
    const double w50=stats(perWave,50),w95=stats(perWave,95);
    std::printf("READERS SAMPLE overlap=%u span_us=%.2f mean_skew_us=%.2f call50_us=%.2f call95_us=%.2f wave50_us=%.2f wave95_us=%.2f\n",
                overlap,span,skew/waves,p50,p95,w50,w95);
    verify(device,roots,b.states,Order::Create);
    std::puts("READERS PASS warm=256 parallel=256 pixels=16384");
}
}

int main(int argc, char **argv) {
    const char *selected = argc==3 && std::strcmp(argv[1],"--order")==0 ? argv[2] : nullptr;
    bool readers = argc==2 && !std::strcmp(argv[1],"--readers");
    bool valid = argc==1 || readers;
    for (Order order:orders) if (selected && !std::strcmp(selected,name(order))) valid=true;
    require(valid,"usage: pipelines [--readers | --order create|evict|resident]");
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> device;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 info{};
    OK(adapter->GetDesc1(&info));
    require(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) &&
            !(info.VendorId==0x1414 && info.DeviceId==0x8c),"hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&device)));

    const auto original = shaders();
    if (readers) { simultaneous::run(device.Get(),original); return 0; }
    const auto copy = original;
    for (UINT i=0; i<original.size(); ++i) {
        require(!original[i].empty() && original[i].data()!=copy[i].data(), "shader storage");
        for (UINT j=0; j<i; ++j) require(original[i]!=original[j], "duplicate shader");
    }

    // Keep one device. Use --order in a fresh process for independent cold runs.
    UINT total=0;
    for (Order order:orders) {
        if (selected && std::strcmp(selected,name(order))) continue;
        auto roots = layouts(device.Get(),order);
        auto states = measure(device.Get(),roots,order,original,copy);
        verify(device.Get(),roots,states,order);
        total+=count;
    }
    std::printf("RESULT: PASS: pipelines model=%s order=%s psos=%u pixels=%u\n",
                model,selected ? selected : "all",total,total*cell*cell);
}
