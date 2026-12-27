// Synthetic D3D12 COPY end-to-end control. Run transfer.exe 16 or 32.
// Newly created command lists in both arms isolate allocator create/free vs reset.
// Data generation, resource setup and byte verification are outside burst timing.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
using Microsoft::WRL::ComPtr;
using Tick=LONGLONG;
using Pool=std::array<ComPtr<ID3D12CommandAllocator>,32>;
constexpr auto type=D3D12_COMMAND_LIST_TYPE_COPY;
constexpr UINT width=256,height=128,pitch=width*4,block=pitch*height;
constexpr UINT rounds=12, primes=2;
constexpr DXGI_FORMAT fmt=DXGI_FORMAT_R8G8B8A8_UNORM;
static_assert(block==128*1024 && block%512==0 && pitch%256==0);
static void require(bool ok,const char* why) {
    if(!ok) { std::fprintf(stderr,"FAIL transfer %s\n",why); std::exit(1); }
}
#define OK(call) do { HRESULT hr_=(call); if(hr_!=S_OK) { \
    std::fprintf(stderr,"FAIL transfer %s %08x\n",#call,UINT(hr_)); std::exit(1); } } while(0)
static Tick stamp() {
    LARGE_INTEGER now{};
    require(QueryPerformanceCounter(&now)!=0,"clock");
    return now.QuadPart;
}

enum Stage : UINT { Alloc, Record, Submit, Wait, Cleanup, Total, Stages };
using Sample=std::array<Tick,Stages>;
using Samples=std::array<Sample,rounds>;
static double median(std::array<Tick,rounds> values,double us) {
    std::sort(values.begin(),values.end());
    return (values[rounds/2-1]+values[rounds/2])*(.5*us);
}
static void summarize(const char* arm,const Samples& data,double us) {
    const char* stages[]={"alloc","record","submit","wait","cleanup","total"};
    std::printf("TRANSFER arm=%s",arm);
    for(UINT k=0;k<Stages;++k) {
        std::array<Tick,rounds> durations{};
        for(UINT i=0;i<rounds;++i) durations[i]=data[i][k];
        std::printf(" %s_median_us=%.2f",stages[k],median(durations,us));
        if(k==Total) {
            Tick sum=0;
            for(auto n:durations) sum+=n;
            std::printf(" total_mean_us=%.2f total_max_us=%.2f",sum*us/rounds,
                        *std::max_element(durations.begin(),durations.end())*us);
        }
    }
    std::puts("");
}
static bool texture(UINT i) { return i%4==3; }

int main(int argc,char** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    require(argc>=2 && argc<=3 && (!std::strcmp(argv[1],"16") || !std::strcmp(argv[1],"32")) &&
            (argc==2 || !std::strcmp(argv[2],"--rows")),"expected 16|32 [--rows]");
    const UINT n=!std::strcmp(argv[1],"16")?16:32, bytes=n*block;
    LARGE_INTEGER hz{};
    require(QueryPerformanceFrequency(&hz) && hz.QuadPart>0,"frequency");
    const double us=1.e6/hz.QuadPart;
    const Tick init=stamp();
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> d;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12Fence> fence;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 info{};
    OK(adapter->GetDesc1(&info));
    require(!(info.Flags&DXGI_ADAPTER_FLAG_SOFTWARE) && !(info.VendorId==0x1414 && info.DeviceId==0x8c),
            "hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    D3D12_COMMAND_QUEUE_DESC queueDesc{};
    queueDesc.Type=type;
    OK(d->CreateCommandQueue(&queueDesc,IID_PPV_ARGS(&queue)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE done=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(done!=nullptr,"event");
    auto make=[&](D3D12_HEAP_TYPE heap,UINT length,bool image=false) {
        D3D12_HEAP_PROPERTIES p{};
        p.Type=heap; p.CreationNodeMask=p.VisibleNodeMask=1;
        D3D12_RESOURCE_DESC r{};
        r.Dimension=image?D3D12_RESOURCE_DIMENSION_TEXTURE2D:D3D12_RESOURCE_DIMENSION_BUFFER;
        r.Width=image?width:length; r.Height=image?height:1;
        r.DepthOrArraySize=r.SampleDesc.Count=r.MipLevels=1;
        if(image) r.Format=fmt;
        else r.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        auto state=heap==D3D12_HEAP_TYPE_UPLOAD?D3D12_RESOURCE_STATE_GENERIC_READ:
                   heap==D3D12_HEAP_TYPE_READBACK?D3D12_RESOURCE_STATE_COPY_DEST:D3D12_RESOURCE_STATE_COMMON;
        ComPtr<ID3D12Resource> resource;
        OK(d->CreateCommittedResource(&p,D3D12_HEAP_FLAG_NONE,&r,state,nullptr,IID_PPV_ARGS(&resource)));
        return resource;
    };
    auto src=make(D3D12_HEAP_TYPE_UPLOAD,bytes),dst=make(D3D12_HEAP_TYPE_READBACK,bytes);
    std::array<ComPtr<ID3D12Resource>,32> staging;
    for(UINT i=0;i<n;++i) staging[i]=make(D3D12_HEAP_TYPE_DEFAULT,block,texture(i));
    std::vector<UINT> expected(bytes/4);
    Pool pool{};
    const Tick poolStart=stamp();
    for(UINT i=0;i<n;++i) OK(d->CreateCommandAllocator(type,IID_PPV_ARGS(&pool[i])));
    const Tick poolEnd=stamp();
    UINT serial=0;
    UINT64 verified=0;
    auto burst=[&](bool churn) {
        ++serial;
        // Rotate source regions while keeping all destination intervals disjoint.
        const UINT rotate=(serial*5+2)%n;
        auto offset=[&](UINT index) { return ((index+rotate)%n)*block; };
        D3D12_RANGE none{},all{0,bytes};
        void* memory=nullptr;
        OK(src->Map(0,&none,&memory));
        require(memory!=nullptr,"upload");
        for(UINT i=0;i<n;++i) {
            auto row=expected.data()+i*(block/4);
            for(UINT j=0;j<block/4;++j)
                row[j]=(serial*0x7f4a7c15u+i*0xd35a2d97u+j*0x9e3779b1u)^0x96e04d1bu;
            std::memcpy(static_cast<BYTE*>(memory)+offset(i),row,block);
        }
        src->Unmap(0,&all);

        Pool fresh{};
        auto& alloc=churn?fresh:pool;
        std::array<ComPtr<ID3D12GraphicsCommandList>,32> lists;
        std::array<ID3D12CommandList*,32> raw{};
        const Tick start=stamp();
        for(UINT i=0;i<n;++i) {
            if(churn) OK(d->CreateCommandAllocator(type,IID_PPV_ARGS(&alloc[i])));
            else OK(alloc[i]->Reset());
        }
        const Tick recorded=stamp();
        for(UINT i=0;i<n;++i) {
            auto& l=lists[i];
            OK(d->CreateCommandList(0,type,alloc[i].Get(),nullptr,IID_PPV_ARGS(&l)));
            auto tmp=staging[i].Get();
            auto transition=[&](auto before,auto after) {
                D3D12_RESOURCE_BARRIER b{};
                b.Type=D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
                b.Transition={tmp,D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,before,after};
                l->ResourceBarrier(1,&b);
            };
            transition(D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_COPY_DEST);
            if(texture(i)) {
                D3D12_TEXTURE_COPY_LOCATION image{},linear{};
                image.pResource=tmp; image.Type=D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
                linear.pResource=src.Get(); linear.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
                linear.PlacedFootprint={offset(i),{fmt,width,height,1,pitch}};
                l->CopyTextureRegion(&image,0,0,0,&linear,nullptr);
                transition(D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_COPY_SOURCE);
                linear.pResource=dst.Get(); linear.PlacedFootprint.Offset=i*block;
                l->CopyTextureRegion(&linear,0,0,0,&image,nullptr);
            } else {
                // One 512-copy list forces a spill past 16 KiB. Other buffer
                // lists have 1, 2 or 4 independent contiguous transfers.
                const UINT chunk=i?block>>(i%4):256;
                for(UINT at=0;at<block;at+=chunk)
                    l->CopyBufferRegion(tmp,at,src.Get(),offset(i)+at,chunk);
                transition(D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_COPY_SOURCE);
                l->CopyBufferRegion(dst.Get(),i*block,tmp,0,block);
            }
            transition(D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_COMMON);
            OK(l->Close());
            raw[i]=l.Get();
        }
        const Tick closed=stamp();
        queue->ExecuteCommandLists(n,raw.data());
        OK(queue->Signal(fence.Get(),serial));
        const Tick signaled=stamp();
        OK(fence->SetEventOnCompletion(serial,done));
        require(WaitForSingleObject(done,15000)==WAIT_OBJECT_0 && fence->GetCompletedValue()==serial,"completion");
        OK(d->GetDeviceRemovedReason());
        const Tick completed=stamp();
        for(UINT i=0;i<n;++i) lists[i].Reset();
        if(churn) for(UINT i=0;i<n;++i) fresh[i].Reset();
        const Tick end=stamp();

        OK(dst->Map(0,&all,&memory));
        require(memory!=nullptr,"readback");
        if(std::memcmp(memory,expected.data(),bytes)) {
            const auto got=static_cast<const BYTE*>(memory);
            const auto want=reinterpret_cast<const BYTE*>(expected.data());
            UINT i=0;
            while(i<bytes && got[i]==want[i]) ++i;
            if(i<bytes) std::fprintf(stderr,"FAIL transfer batch=%u list=%u offset=%u got=%u want=%u\n",
                                     serial,i/block,i%block,unsigned(got[i]),unsigned(want[i]));
            std::exit(1);
        }
        dst->Unmap(0,&none);
        verified+=bytes;
        Sample times={recorded-start,closed-recorded,signaled-closed,completed-signaled,end-completed,end-start};
        for(Tick t:times) require(t>=0,"clock reversed");
        require(end>start,"clock resolution");
        return times;
    };

    Samples data[2]{};
    for(UINT pass=0;pass<rounds+primes;++pass) {
        for(UINT j=0;j<2;++j) {
            const UINT mode=(pass+j)%2; // churn/reuse then reuse/churn
            auto times=burst(mode==0);
            if(pass>=primes) data[mode][pass-primes]=times;
        }
    }
    const Tick freeStart=stamp();
    for(UINT i=0;i<n;++i) pool[i].Reset();
    const Tick freeEnd=stamp();
    CloseHandle(done);
    require(verified==UINT64(bytes)*2*(rounds+primes),"readback coverage");
    std::printf("SETUP qpc_hz=%lld resources_us=%.2f pool_create_us=%.2f pool_release_us=%.2f "
                "lists=%u textures=%u spill_records=513 bytes=%u primes=%u pairs=%u\n",
                hz.QuadPart,(poolStart-init)*us,(poolEnd-poolStart)*us,(freeEnd-freeStart)*us,
                n,n/4,bytes,primes,rounds);
    const char* names[]={"churn","reuse"};
    for(UINT mode=0;mode<2;++mode) summarize(names[mode],data[mode],us);
    std::array<Tick,rounds> paired{};
    UINT faster=0;
    for(UINT i=0;i<rounds;++i) {
        paired[i]=data[0][i][Total]-data[1][i][Total];
        faster+=paired[i]>0;
        if(argc==3) for(UINT j=0;j<2;++j) {
            const UINT mode=(i+j)%2;
            const auto& t=data[mode][i];
            std::printf("TICKS pair=%u order=%u arm=%s alloc=%lld record=%lld submit=%lld wait=%lld cleanup=%lld total=%lld\n",
                        i,j,names[mode],t[Alloc],t[Record],t[Submit],t[Wait],t[Cleanup],t[Total]);
        }
    }
    std::printf("PAIRED churn_minus_reuse_median_us=%.2f reuse_faster=%u pairs=%u\n",median(paired,us),faster,rounds);
    std::printf("RESULT: PASS: transfer lists=%u bursts=%u checked_bytes=%llu\n",n,serial,verified);
}
