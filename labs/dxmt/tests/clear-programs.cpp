// Exercise COPY, COMPUTE and DIRECT allocators with 1, 4 or 8 workers.
// Timings cover allocator construction, destruction and reset only. Readback follows.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
using Microsoft::WRL::ComPtr;
using Alloc = ComPtr<ID3D12CommandAllocator>;
using Type = D3D12_COMMAND_LIST_TYPE;
using Tick = LONGLONG;
constexpr UINT maxWorkers=8, rounds=11, resets=256; // cold, prime, nine warm
#ifdef COPY_BURST
constexpr UINT batch=64;
#else
constexpr UINT batch=2;
#endif
constexpr auto copyType=D3D12_COMMAND_LIST_TYPE_COPY, direct=D3D12_COMMAND_LIST_TYPE_DIRECT;
static void require(bool ok, const char* where) {
    if(!ok) { std::fprintf(stderr,"FAIL allocator %s\n",where); std::exit(1); }
}
#define OK(call) do { HRESULT hr_=(call); if(hr_!=S_OK) { \
    std::fprintf(stderr,"FAIL allocator %s %08x\n",#call,UINT(hr_)); std::exit(1); } } while(0)
static Tick stamp() {
    LARGE_INTEGER t{};
    if(!QueryPerformanceCounter(&t)) std::_Exit(3);
    return t.QuadPart;
}

// Keep thread startup, waits and destruction outside the create measurements.
struct Gate {
    UINT count, ready=0, epoch=0;
    std::mutex mutex;
    std::condition_variable cv;
    explicit Gate(UINT n):count(n) {}
    void meet() {
        std::unique_lock<std::mutex> hold(mutex);
        UINT current=epoch;
        if(++ready==count) { ready=0; ++epoch; cv.notify_all(); }
        else if(!cv.wait_for(hold,std::chrono::seconds(30),[&]{return epoch!=current;})) std::_Exit(4);
    }
};
struct Span { Tick start=0,end=0; };
struct Job {
    Span create[rounds], reset[rounds], release[rounds];
    Alloc survivor;
    HRESULT status=S_OK;
    void run(Gate& gate,ID3D12Device* d,Type type) {
        for(UINT i=0;i<rounds;++i) {
            Alloc a[batch];
            gate.meet();
            create[i].start=stamp();
            for(UINT j=0;j<(i?batch:1u) && status==S_OK;++j)
                status=d->CreateCommandAllocator(type,IID_PPV_ARGS(&a[j]));
            create[i].end=stamp();
            gate.meet();
            if(i) {
                reset[i].start=stamp();
                for(UINT j=0;j<resets && status==S_OK;++j)
                    status=a[j%batch] ? a[j%batch]->Reset() : E_FAIL;
                reset[i].end=stamp();
            } else if(!a[0]) status=E_FAIL;
            gate.meet();
            if(i+1==rounds) survivor=std::move(a[batch-1]);
            release[i].start=stamp();
            for(auto& p:a) p.Reset();
            release[i].end=stamp();
        }
    }
};

// Union wall envelope for one simultaneous batch. The intersection shows
// how much of the window actually had all creators inside the measured loop.
static void report(Job* jobs,UINT workers,double us) {
    struct Times { double wall,intersection,skew; };
    auto times=[&](Span (Job::*field)[rounds],UINT i) {
        Span value=(jobs[0].*field)[i];
        Tick first=value.start,last=value.end,latest=first,earliest=last;
        for(UINT w=0;w<workers;++w) {
            auto s=(jobs[w].*field)[i];
            require(s.end>=s.start && s.start>0,"invalid clock");
            first=std::min(first,s.start); last=std::max(last,s.end);
            latest=std::max(latest,s.start); earliest=std::min(earliest,s.end);
        }
        return Times{(last-first)*us,std::max(Tick(0),earliest-latest)*us,(latest-first)*us};
    };
    auto cold=times(&Job::create,0);
    std::array<double,rounds-2> created{}, reset{};
    std::array<double,rounds-3> freed{};
    UINT overlapping=0;
    for(UINT i=2;i<rounds;++i) {
        auto s=times(&Job::create,i);
        created[i-2]=s.wall;
        reset[i-2]=times(&Job::reset,i).wall;
        if(i+1<rounds) freed[i-2]=times(&Job::release,i).wall; // last round retains one per worker
        overlapping+=s.intersection>0;
    }
    std::sort(created.begin(),created.end());
    std::sort(reset.begin(),reset.end());
    std::sort(freed.begin(),freed.end());
    std::printf("ALLOC cold_n=%u first_us=%.2f first_skew_us=%.2f first_overlap_us=%.2f "
                "warm_n=%u batches=%zu overlapping=%u create_median_us=%.2f create_max_us=%.2f "
                "free_median_us=%.2f reset_n=%u reset_median_us=%.2f\n",
                workers,cold.wall,cold.skew,cold.intersection,workers*batch,created.size(),overlapping,
                created[4],created.back(),(freed[3]+freed[4])*.5,workers*resets,reset[4]);
}

// A small per-queue readback. The first allocator and all warmup owners have
// been destroyed by this point. Each survivor is used, reset and used again.
enum Slot : UINT { Upload, Raw, BufferU, BufferF, ImageU, ImageF, ArrayU, ArrayF, VolumeU, VolumeF, Rtv, Count };
constexpr UINT W=64,H=4, pitch=W*sizeof(UINT), slice=pitch*H, stride=slice*2;
static UINT bits(float value) { UINT x; std::memcpy(&x,&value,sizeof(x)); return x; }

static UINT verify(ID3D12Device* d,Type type,Job* jobs,UINT workers) {
    const UINT count=type==copyType?1u:(type==direct?UINT(Count):UINT(Rtv));
    const UINT bytes=count*stride;
    ComPtr<ID3D12CommandQueue> queue;
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type=type;
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    ComPtr<ID3D12Fence> fence;
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE done=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(done!=nullptr,"event");

    ComPtr<ID3D12DescriptorHeap> cpu, gpu, target;
    auto heap=[&](auto kind,bool visible,UINT n,auto& out) {
        D3D12_DESCRIPTOR_HEAP_DESC desc{};
        desc.Type=kind; desc.NumDescriptors=n;
        if(visible) desc.Flags=D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        OK(d->CreateDescriptorHeap(&desc,IID_PPV_ARGS(&out)));
    };
    if(type!=copyType) {
        heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,false,Rtv-1,cpu);
        heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,true,Rtv-1,gpu);
    }
    if(type==direct) heap(D3D12_DESCRIPTOR_HEAP_TYPE_RTV,false,1,target);
    const UINT step=d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    D3D12_CPU_DESCRIPTOR_HANDLE host[Count]{};
    D3D12_GPU_DESCRIPTOR_HANDLE shader[Count]{};
    ComPtr<ID3D12Resource> resource[Count],out;
    auto allocate=[&](UINT i,auto kind,UINT length,auto state,auto& obj) {
        D3D12_HEAP_PROPERTIES hp{};
        hp.Type=kind; hp.CreationNodeMask=hp.VisibleNodeMask=1;
        const bool texture=i>=ImageU, volume=i==VolumeU||i==VolumeF;
        D3D12_RESOURCE_DESC r{};
        r.Dimension=volume?D3D12_RESOURCE_DIMENSION_TEXTURE3D:
                    (texture?D3D12_RESOURCE_DIMENSION_TEXTURE2D:D3D12_RESOURCE_DIMENSION_BUFFER);
        r.Width=texture?W:length; r.Height=texture?H:1;
        r.DepthOrArraySize=i>=ArrayU && i<Rtv?2:1;
        r.MipLevels=r.SampleDesc.Count=1;
        DXGI_FORMAT fmt=(i%2 || i==Rtv)?DXGI_FORMAT_R32_FLOAT:DXGI_FORMAT_R32_UINT;
        if(texture) r.Format=fmt;
        else r.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        if(i) r.Flags=i==Rtv?D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET:D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&r,state,nullptr,IID_PPV_ARGS(&obj)));
        if(!i) return;
        if(i==Rtv) {
            host[i]=target->GetCPUDescriptorHandleForHeapStart();
            d->CreateRenderTargetView(obj.Get(),nullptr,host[i]);
            return;
        }
        D3D12_UNORDERED_ACCESS_VIEW_DESC view{};
        view.Format=fmt;
        if(!texture) {
            view.ViewDimension=D3D12_UAV_DIMENSION_BUFFER;
            view.Buffer.NumElements=W;
            if(i==Raw) { view.Format=DXGI_FORMAT_R32_TYPELESS; view.Buffer.Flags=D3D12_BUFFER_UAV_FLAG_RAW; }
        } else if(volume) {
            view.ViewDimension=D3D12_UAV_DIMENSION_TEXTURE3D;
            view.Texture3D.WSize=2;
        } else if(i>=ArrayU) {
            view.ViewDimension=D3D12_UAV_DIMENSION_TEXTURE2DARRAY;
            view.Texture2DArray.ArraySize=2;
        } else view.ViewDimension=D3D12_UAV_DIMENSION_TEXTURE2D;
        host[i]=cpu->GetCPUDescriptorHandleForHeapStart();
        shader[i]=gpu->GetGPUDescriptorHandleForHeapStart();
        auto dest=gpu->GetCPUDescriptorHandleForHeapStart();
        const UINT offset=(i-1)*step;
        host[i].ptr+=offset; shader[i].ptr+=offset; dest.ptr+=offset;
        d->CreateUnorderedAccessView(obj.Get(),nullptr,&view,host[i]);
        d->CopyDescriptorsSimple(1,dest,host[i],D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    };
    allocate(0,D3D12_HEAP_TYPE_READBACK,bytes,D3D12_RESOURCE_STATE_COPY_DEST,out);
    allocate(0,D3D12_HEAP_TYPE_UPLOAD,pitch,D3D12_RESOURCE_STATE_GENERIC_READ,resource[0]);
    for(UINT i=1;i<count;++i)
        allocate(i,D3D12_HEAP_TYPE_DEFAULT,pitch,D3D12_RESOURCE_STATE_COMMON,resource[i]);

    UINT checked=0;
    for(UINT w=0;w<workers;++w) {
        ComPtr<ID3D12GraphicsCommandList> cmd;
        auto a=jobs[w].survivor.Get();
        for(UINT pass=0;pass<2;++pass) {
            const UINT serial=w*2+pass+1;
            D3D12_RANGE none{0,0},first{0,pitch},all{0,bytes};
            void* memory=nullptr;
            OK(resource[0]->Map(0,&none,&memory));
            UINT source[W];
            for(UINT x=0;x<W;++x) source[x]=0xbad10000u+serial*257+x;
            std::memcpy(memory,source,pitch);
            resource[0]->Unmap(0,&first);
            if(!pass) OK(d->CreateCommandList(0,type,a,nullptr,IID_PPV_ARGS(&cmd)));
            else { OK(a->Reset()); OK(cmd->Reset(a,nullptr)); }
            cmd->CopyBufferRegion(out.Get(),0,resource[0].Get(),0,pitch);
            if(gpu) {
                ID3D12DescriptorHeap* heaps[]={gpu.Get()};
                cmd->SetDescriptorHeaps(1,heaps);
            }
            UINT expected[Count]{};
            for(UINT i=1;i<count;++i) {
                auto r=resource[i].Get();
                auto transition=[&](auto before,auto after) {
                    D3D12_RESOURCE_BARRIER b{};
                    b.Type=D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
                    b.Transition={r,D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,before,after};
                    cmd->ResourceBarrier(1,&b);
                };
                auto state=i==Rtv?D3D12_RESOURCE_STATE_RENDER_TARGET:D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
                transition(D3D12_RESOURCE_STATE_COMMON,state);
                const UINT val=serial*32+i;
                const float f[]={float(val)+.25f,0,0,0};
                const UINT u[]={0x81000000u+val,0,0,0};
                if(i==Rtv) {
                    const float black[4]{};
                    const D3D12_RECT rect{4,1,W-4,H-1};
                    cmd->ClearRenderTargetView(host[i],black,0,nullptr);
                    cmd->ClearRenderTargetView(host[i],f,1,&rect);
                    expected[i]=bits(f[0]);
                } else if(i!=Raw && i%2) {
                    cmd->ClearUnorderedAccessViewFloat(shader[i],host[i],r,f,0,nullptr);
                    expected[i]=bits(f[0]);
                } else {
                    cmd->ClearUnorderedAccessViewUint(shader[i],host[i],r,u,0,nullptr);
                    expected[i]=u[0];
                }
                transition(state,D3D12_RESOURCE_STATE_COPY_SOURCE);
                if(i<ImageU) cmd->CopyBufferRegion(out.Get(),i*stride,r,0,pitch);
                else {
                    const UINT layers=i==ArrayU||i==ArrayF?2:1;
                    const UINT depth=i==VolumeU||i==VolumeF?2:1;
                    for(UINT layer=0;layer<layers;++layer) {
                        D3D12_TEXTURE_COPY_LOCATION from{},to{};
                        from.pResource=r; from.Type=D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
                        from.SubresourceIndex=layer;
                        to.pResource=out.Get(); to.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
                        to.PlacedFootprint.Offset=i*stride+layer*slice;
                        to.PlacedFootprint.Footprint={r->GetDesc().Format,W,H,depth,pitch};
                        cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
                    }
                }
                transition(D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_COMMON);
            }
            OK(cmd->Close());
            ID3D12CommandList* lists[]={cmd.Get()};
            queue->ExecuteCommandLists(1,lists);
            OK(queue->Signal(fence.Get(),serial));
            OK(fence->SetEventOnCompletion(serial,done));
            require(WaitForSingleObject(done,15000)==WAIT_OBJECT_0 && fence->GetCompletedValue()==serial,"fence");
            OK(d->GetDeviceRemovedReason());
            OK(out->Map(0,&all,&memory));
            for(UINT i=0;i<count;++i) {
                const UINT rows=i<ImageU?1:H*(i>=ArrayU && i<Rtv?2:1);
                for(UINT y=0;y<rows;++y) for(UINT x=0;x<W;++x) {
                    UINT want=i?expected[i]:source[x];
                    if(i==Rtv && (x<4 || x>=W-4 || y<1 || y>=H-1)) want=0;
                    UINT got=static_cast<const UINT*>(memory)[i*stride/4+y*W+x];
                    if(got!=want) {
                        std::fprintf(stderr,"FAIL allocator serial=%u slot=%u x=%u row=%u got=%08x want=%08x\n",
                                     serial,i,x,y,got,want);
                        std::exit(1);
                    }
                    ++checked;
                }
            }
            out->Unmap(0,&none);
        }
    }
    CloseHandle(done);
    return checked;
}

int main(int argc,char** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    require(argc==3,"expected copy|compute|direct 1|4|8");
    Type type=copyType;
    if(!std::strcmp(argv[1],"compute")) type=D3D12_COMMAND_LIST_TYPE_COMPUTE;
    else if(!std::strcmp(argv[1],"direct")) type=direct;
    else require(!std::strcmp(argv[1],"copy"),"queue type");
    require(!std::strcmp(argv[2],"1") || !std::strcmp(argv[2],"4") || !std::strcmp(argv[2],"8"),"workers");
    const UINT workers=UINT(argv[2][0]-'0');
#ifdef COPY_BURST
    require(workers==1 && type==copyType,"large batches require a single copy worker");
#endif
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> d;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 info{};
    OK(adapter->GetDesc1(&info));
    require(!(info.Flags&DXGI_ADAPTER_FLAG_SOFTWARE) && !(info.VendorId==0x1414 && info.DeviceId==0x8c),
            "hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    LARGE_INTEGER freq{};
    require(QueryPerformanceFrequency(&freq) && freq.QuadPart>0,"frequency");
    Gate gate(workers);
    Job jobs[maxWorkers]{};
    std::thread threads[maxWorkers];
    for(UINT w=0;w<workers;++w) threads[w]=std::thread([&,w]{ jobs[w].run(gate,d.Get(),type); });
    for(UINT w=0;w<workers;++w) threads[w].join();
    for(UINT w=0;w<workers;++w) {
        OK(jobs[w].status);
        require(jobs[w].survivor.Get()!=nullptr,"missing allocator");
    }
    const UINT words=verify(d.Get(),type,jobs,workers);
    require(words==2*workers*(type==copyType?64u:type==direct?3072u:2816u),"coverage");
    report(jobs,workers,1.e6/freq.QuadPart);
    std::printf("RESULT: PASS: allocator type=%s workers=%u creates=%u timed_resets=%u passes=%u words=%u\n",
                argv[1],workers,workers*(1+(rounds-1)*batch),workers*(rounds-2)*resets,2*workers,words);
}
