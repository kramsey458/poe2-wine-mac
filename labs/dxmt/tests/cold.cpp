// Offscreen cold DXIL stage-pair probe. A fresh process measures one worker count.
// Build once with COLD_DXC for disposable bank generation, then once for measurement.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using Microsoft::WRL::ComPtr;
using Words = std::array<UINT,4>;
constexpr UINT count=64, maxWorkers=8, stages=count+maxWorkers;

static void require(bool ok,const char *msg) {
    if (!ok) { std::fprintf(stderr,"FAIL cold %s\n",msg); std::exit(1); }
}
static void check(HRESULT hr,const char *call) {
    if (FAILED(hr)) {
        std::fprintf(stderr,"FAIL cold hr=%08x %s\n",UINT(hr),call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call)

#ifdef COLD_DXC
#include <dxcapi.h>
#include <cwchar>

static const char shader[] = R"SHADER(
cbuffer Frame : register(b0) { uint4 seed; };
struct V { float4 position : SV_Position; float2 data : TEXCOORD0; };
V vs(uint id : SV_VertexID) {
    V v;
    v.position = float4((id & 1)*4.0-1.0, 1.0-(id & 2)*2.0, 0.5, 1.0);
    v.data = float2(TAG, (seed.x + TAG*13) & 255);
    return v;
}
uint4 ps(V input) : SV_Target0 {
    uint2 v = (uint2)(input.data + 0.5);
    uint2 xy = (uint2)input.position.xy;
    uint k = v.y + TAG*7 + xy.x*3 + xy.y*5;
    return uint4(v.x, TAG, 1+((k+seed.y+3*seed.z)&127), 1+((5*k+seed.w)&127));
}
)SHADER";

// This separate executable lives beside the pinned DXC DLLs in the disposable
// prefix. Only binary data crosses into the host's header generator.
int main() {
    HMODULE dll = LoadLibraryExW(L"dxcompiler.dll", nullptr,
                               LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    require(dll != nullptr, "load dxcompiler.dll");
    auto create = reinterpret_cast<DxcCreateInstanceProc>(GetProcAddress(dll, "DxcCreateInstance"));
    require(create != nullptr, "DxcCreateInstance");
    ComPtr<IDxcCompiler3> compiler;
    OK(create(CLSID_DxcCompiler, IID_PPV_ARGS(&compiler)));
    HANDLE file = CreateFileW(L"cold.bin", GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    require(file != INVALID_HANDLE_VALUE, "create cold.bin");
    auto write = [&](const void *data, DWORD size) {
        DWORD n = 0;
        require(WriteFile(file, data, size, &n, nullptr) && n == size, "write cold.bin");
    };
    DxcBuffer input{shader, sizeof(shader)-1, DXC_CP_UTF8};
    for (UINT stage = 0; stage < 2; ++stage) for (UINT tag = 1; tag <= stages; ++tag) {
        wchar_t define[16];
        require(std::swprintf(define, 16, L"TAG=%u", tag) > 0, "tag");
        LPCWSTR args[]{L"-T", stage ? L"ps_6_0" : L"vs_6_0", L"-E", stage ? L"ps" : L"vs",
                       L"-O3", L"-D", define, L"-Qstrip_rootsignature"};
        ComPtr<IDxcResult> result;
        OK(compiler->Compile(&input, args, ARRAYSIZE(args), nullptr, IID_PPV_ARGS(&result)));
        HRESULT status = E_FAIL;
        OK(result->GetStatus(&status));
        if (FAILED(status)) {
            ComPtr<IDxcBlobEncoding> errors;
            if (SUCCEEDED(result->GetErrorBuffer(&errors)) && errors)
                std::fwrite(errors->GetBufferPointer(), 1, errors->GetBufferSize(), stderr);
            OK(status);
        }
        ComPtr<IDxcBlob> blob;
        OK(result->GetResult(&blob));
        require(blob && blob->GetBufferSize() > 32 && blob->GetBufferSize() <= 65536, "DXIL size");
        DWORD size = DWORD(blob->GetBufferSize());
        write(&size, sizeof(size));
        write(blob->GetBufferPointer(), size);
    }
    require(CloseHandle(file), "close cold.bin");
    return 0;
}
#else
constexpr UINT warm=8;
constexpr UINT width=128, cell=8, columns=width/cell, pitch=width*4;
constexpr DXGI_FORMAT format=DXGI_FORMAT_R8G8B8A8_UINT;
static_assert(count%columns==0 && pitch%256==0 && warm%maxWorkers==0);

#include "cold.dxil.h"
static_assert(sizeof(vertex)/sizeof(*vertex)==stages && sizeof(pixel)/sizeof(*pixel)==stages);

static ComPtr<ID3D12RootSignature> layout(ID3D12Device *device) {
    D3D12_ROOT_PARAMETER param{};
    param.ParameterType=D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    param.Constants={0,0,4};
    param.ShaderVisibility=D3D12_SHADER_VISIBILITY_ALL;
    D3D12_ROOT_SIGNATURE_DESC desc{};
    desc.NumParameters=1;
    desc.pParameters=&param;
    ComPtr<ID3DBlob> blob;
    ComPtr<ID3D12RootSignature> root;
    OK(D3D12SerializeRootSignature(&desc,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
    OK(device->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));
    return root;
}

// Odd multiplier permutes all 64 PS tags. Invalid preflight uses disjoint inputs.
constexpr UINT psIndex(UINT i) { return i<count ? (i*29+13)%count : i; }
static Words seed(UINT i) { return {i+7,i*3,i*5,i*11}; }
static Words expected(UINT i,UINT x,UINT y) {
    const auto s=seed(i);
    const UINT v=i+1,p=psIndex(i)+1;
    const UINT k=((s[0]+v*13)&255)+p*7+x*3+y*5;
    return {v,p,1+((k+s[1]+3*s[2])&127),1+((5*k+s[3])&127)};
}
static D3D12_GRAPHICS_PIPELINE_STATE_DESC descriptor(ID3D12RootSignature *root,UINT i) {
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
    desc.pRootSignature=root;
    desc.VS=vertex[i];
    desc.PS=pixel[psIndex(i)];
    blend.RenderTargetWriteMask=D3D12_COLOR_WRITE_ENABLE_ALL;
    if (i>=count) blend.BlendEnable=blend.LogicOpEnable=TRUE;
    return desc;
}

struct alignas(64) Result {
    ComPtr<ID3D12PipelineState> pso;
    LARGE_INTEGER start{},stop{};
    HRESULT hr=E_FAIL;
    BOOL clockOK=FALSE;
};
struct Batch {
    UINT workers,invalid;
    ID3D12Device *device;
    std::array<D3D12_GRAPHICS_PIPELINE_STATE_DESC,stages> desc{};
    std::array<Result,stages> result{};
    HANDLE ready[maxWorkers]{},gate[count+1]{};
    LARGE_INTEGER release[count+1]{};
    UINT waves() const { return invalid+count/workers; }
    UINT index(UINT wave,UINT lane) const {
        return wave<invalid ? count+lane : (wave-invalid)*workers+lane;
    }
};
struct Lane { Batch *batch; UINT lane; };
static DWORD WINAPI create(void *ptr) {
    const auto &worker=*static_cast<Lane *>(ptr);
    auto &b=*worker.batch;
    for (UINT w=0; w<b.waves(); ++w) {
        UINT i=b.index(w,worker.lane);
        auto &r=b.result[i];
        auto &desc=b.desc[i];
        if (!SetEvent(b.ready[worker.lane]) ||
            WaitForSingleObject(b.gate[w],45000)!=WAIT_OBJECT_0) return 1;
        const BOOL clockOK=QueryPerformanceCounter(&r.start);
        r.hr=b.device->CreateGraphicsPipelineState(&desc,IID_PPV_ARGS(&r.pso));
        r.clockOK=QueryPerformanceCounter(&r.stop) && clockOK;
    }
    return 0;
}

static void dispatch(Batch &b) {
    HANDLE threads[maxWorkers]{};
    Lane lanes[maxWorkers]{};
    for (UINT w=0;w<b.waves();++w) {
        b.gate[w]=CreateEventW(nullptr,TRUE,FALSE,nullptr);
        require(b.gate[w]!=nullptr,"wave gate");
    }
    for (UINT j=0;j<b.workers;++j) {
        b.ready[j]=CreateEventW(nullptr,FALSE,FALSE,nullptr);
        require(b.ready[j]!=nullptr,"worker event");
        lanes[j]={&b,j};
        threads[j]=CreateThread(nullptr,0,create,&lanes[j],0,nullptr);
        require(threads[j]!=nullptr,"worker");
    }
    // Each manual-reset gate is signalled exactly once. A worker cannot report
    // ready for wave n+1 until every worker has reached n and n was released.
    const ULONGLONG deadline=GetTickCount64()+45000;
    auto wait=[&](HANDLE *handles) {
        const auto now=GetTickCount64();
        require(now<deadline && WaitForMultipleObjects(b.workers,handles,TRUE,DWORD(deadline-now))==WAIT_OBJECT_0,
                "worker barrier failed or timed out");
    };
    for (UINT w=0;w<b.waves();++w) {
        wait(b.ready);
        require(QueryPerformanceCounter(&b.release[w]) && SetEvent(b.gate[w]),"wave release");
    }
    wait(threads);
    for (UINT j=0;j<b.workers;++j) {
        DWORD status=1;
        require(GetExitCodeThread(threads[j],&status) && status==0,"worker status");
        CloseHandle(threads[j]);
        CloseHandle(b.ready[j]);
    }
    for (UINT w=0;w<b.waves();++w) CloseHandle(b.gate[w]);
}

static bool report(const Batch &b,LONGLONG hz) {
    const double us=1e6/hz;
    LONGLONG times[count]{}, init=0,span=0,outer=0,skew=0;
    UINT common=0,measured=0;
    for (UINT w=0;w<b.waves();++w) {
        const auto base=b.release[w].QuadPart;
        LONGLONG first=LLONG_MAX,last=0,latest=0,earliest=LLONG_MAX;
        for (UINT j=0;j<b.workers;++j) {
            UINT i=b.index(w,j);
            const auto &r=b.result[i];
            const bool invalid=i>=count;
            require(r.clockOK && r.start.QuadPart>=base && r.stop.QuadPart>=r.start.QuadPart,"QPC order");
            if ((invalid && (r.hr!=E_INVALIDARG || r.pso)) || (!invalid && (r.hr!=S_OK || !r.pso))) {
                std::fprintf(stderr,"FAIL cold wave=%u lane=%u i=%u hr=%08x pso=%u\n",
                             w,j,i,UINT(r.hr),unsigned(bool(r.pso)));
                std::exit(1);
            }
            const auto s=r.start.QuadPart-base,e=r.stop.QuadPart-base;
            std::printf("COLD CALL wave=%u lane=%u i=%u begin=%lld end=%lld hr=%08x\n",w,j,i,s,e,UINT(r.hr));
            first=std::min(first,s); latest=std::max(latest,s);
            earliest=std::min(earliest,e); last=std::max(last,e);
            if (!invalid) times[i]=e-s;
        }
        if (w<b.invalid) continue;
        if (b.index(w,0)<warm) { init+=last-first; continue; }
        span+=last-first; outer+=last; skew+=latest-first;
        common+=latest<earliest;
        ++measured;
    }
    constexpr UINT n=count-warm;
    std::sort(times+warm,times+count);
    double med=(double(times[warm+n/2-1])+times[warm+n/2])*.5;
    std::printf("COLD SAMPLE workers=%u n=%u waves=%u overlap=%u first8_us=%.2f span_us=%.2f "
                "outer_us=%.2f mean_skew_us=%.2f p50_us=%.2f p95_us=%.2f max_us=%.2f\n",
                b.workers,n,measured,common,init*us,span*us,outer*us,skew*us/measured,
                med*us,times[warm+(n*95+99)/100-1]*us,times[count-1]*us);
    return b.workers==1 || common>0;
}

static void verify(ID3D12Device *d, ID3D12RootSignature *root, const Batch &b) {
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
    list->SetGraphicsRootSignature(root);
    for (UINT i=0; i<count; ++i) {
        LONG x = (i%columns)*cell, y=(i/columns)*cell;
        const D3D12_RECT rect{x,y,x+LONG(cell),y+LONG(cell)};
        auto constants = seed(i);
        list->SetPipelineState(b.result[i].pso.Get());
        list->RSSetScissorRects(1,&rect);
        list->SetGraphicsRoot32BitConstants(0,4,constants.data(),0);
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
        const auto expect = expected(i,x,y);
        for (UINT j=0; j<4; ++j) {
            UINT got=pixels[pitch*y+4*x+j], want=expect[j];
            if (got!=want && ++bad==1)
                std::fprintf(stderr,"FAIL cold i=%u x=%u y=%u c=%u got=%u want=%u\n",
                             i,x,y,j,got,want);
        }
    }
    output->Unmap(0,&none);
    require(!bad,"atlas mismatch");
}

int main(int argc,char **argv) {
    const bool invalid=argc==4 && !std::strcmp(argv[3],"--invalid");
    require((argc==3 || invalid) && !std::strcmp(argv[1],"--workers") &&
            (!std::strcmp(argv[2],"1") || !std::strcmp(argv[2],"4") || !std::strcmp(argv[2],"8")),
            "usage: cold --workers 1|4|8 [--invalid]");
    UINT workers=UINT(argv[2][0]-'0');
    const auto *cache=std::getenv("DXMT_LAB_STAGE_CACHE");
    if (!cache || !cache[0]) cache="off";
    require(!std::strcmp(cache,"off") || !std::strcmp(cache,"reuse") || !std::strcmp(cache,"verify"),
            "unknown cache mode");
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

    auto root=layout(device.Get());
    Batch batch{workers,UINT(invalid),device.Get()};
    for (UINT i=0;i<count+(invalid?workers:0);++i) {
        batch.desc[i]=descriptor(root.Get(),i);
        for (const auto *bank : {vertex,pixel}) {
            auto &s=bank[i];
            require(s.BytecodeLength>32 && !std::memcmp(s.pShaderBytecode,"DXBC",4),"invalid container");
            for (UINT j=0;j<i;++j)
                require(s.BytecodeLength!=bank[j].BytecodeLength ||
                        std::memcmp(s.pShaderBytecode,bank[j].pShaderBytecode,s.BytecodeLength),"duplicate stage");
        }
    }
    LARGE_INTEGER frequency{};
    require(QueryPerformanceFrequency(&frequency) && frequency.QuadPart>0,"QPC frequency");
    std::printf("COLD BEGIN workers=%u invalid=%u cache=%s calls=%u hz=%lld\n",
                workers,UINT(invalid),cache,count,frequency.QuadPart);
    std::fflush(stdout);
    dispatch(batch);
    bool valid=report(batch,frequency.QuadPart);
    // Wine and the native driver share a log. Finish the timing line before
    // any asynchronous GPU completion diagnostic can interrupt its digits.
    require(std::fflush(stdout) == 0, "flush cold timings");
    verify(device.Get(),root.Get(),batch);
    if (!valid) {
        std::fprintf(stderr,"INCONCLUSIVE cold no fully overlapping measured calls\n");
        return 2;
    }
    std::printf("RESULT: PASS: cold workers=%u invalid=%u psos=%u pixels=%u\n",
                workers,UINT(invalid),count,count*cell*cell);
    return 0;
}
#endif
