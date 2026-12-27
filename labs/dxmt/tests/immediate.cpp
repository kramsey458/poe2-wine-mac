// COPY queue control. "basic" tests valid D3D12 work on either driver.
// "capacity" is ONLY for a driver with checked 4 MiB, 16-byte-aligned
// staging and sticky E_OUTOFMEMORY. Never use that case on an unchecked build.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using Microsoft::WRL::ComPtr;
using List=ComPtr<ID3D12GraphicsCommandList2>;
constexpr auto copy=D3D12_COMMAND_LIST_TYPE_COPY;
constexpr UINT lists=72, row=64, words=lists*row, cap=4*1024*1024;
static void require(bool ok,const char* where) {
    if(!ok) { std::fprintf(stderr,"FAIL immediate %s\n",where); std::exit(1); }
}
#define EXPECT(call,want) do { HRESULT hr_=(call); if(hr_!=(want)) { \
    std::fprintf(stderr,"FAIL immediate %s got=%08x want=%08x\n",#call,UINT(hr_),UINT(want)); std::exit(1); } } while(0)
#define OK(call) EXPECT(call,S_OK)

int main(int argc,char** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    require(argc==2 && (!std::strcmp(argv[1],"basic") || !std::strcmp(argv[1],"capacity")),
            "expected basic or capacity (checked builds only)");
    const bool capacity=!std::strcmp(argv[1],"capacity");
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> d;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 adapterInfo{};
    OK(adapter->GetDesc1(&adapterInfo));
    require(!(adapterInfo.Flags&DXGI_ADAPTER_FLAG_SOFTWARE) &&
            !(adapterInfo.VendorId==0x1414 && adapterInfo.DeviceId==0x8c),"hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    D3D12_FEATURE_DATA_D3D12_OPTIONS3 options{};
    OK(d->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS3,&options,sizeof(options)));
    require((options.WriteBufferImmediateSupportFlags&D3D12_COMMAND_LIST_SUPPORT_FLAG_COPY)!=0,"COPY immediate unsupported");

    ComPtr<ID3D12CommandQueue> q;
    ComPtr<ID3D12CommandAllocator> a;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC desc{};
    desc.Type=copy;
    OK(d->CreateCommandQueue(&desc,IID_PPV_ARGS(&q)));
    OK(d->CreateCommandAllocator(copy,IID_PPV_ARGS(&a)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE event=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(event!=nullptr,"event");
    auto buffer=[&](bool upload,UINT bytes) {
        D3D12_HEAP_PROPERTIES hp{};
        hp.Type=upload?D3D12_HEAP_TYPE_UPLOAD:D3D12_HEAP_TYPE_READBACK;
        hp.CreationNodeMask=hp.VisibleNodeMask=1;
        D3D12_RESOURCE_DESC r{};
        r.Dimension=D3D12_RESOURCE_DIMENSION_BUFFER;
        r.Width=bytes; r.Height=r.DepthOrArraySize=r.MipLevels=r.SampleDesc.Count=1;
        r.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        auto state=upload?D3D12_RESOURCE_STATE_GENERIC_READ:D3D12_RESOURCE_STATE_COPY_DEST;
        ComPtr<ID3D12Resource> obj;
        OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&r,state,nullptr,IID_PPV_ARGS(&obj)));
        return obj;
    };
    auto src=buffer(true,words*4), dst=buffer(false,capacity?cap:words*4);
    const UINT64 base=dst->GetGPUVirtualAddress();
    require(base && !(base&3),"readback VA");
    std::array<UINT,words> expected{};
    UINT submitted=0,checked=0;
    const D3D12_RANGE none{};
    auto prepare=[&](UINT tag) {
        void* data=nullptr;
        D3D12_RANGE all{0,4*words};
        OK(src->Map(0,&none,&data));
        for(UINT i=0;i<words;++i) expected[i]=0x51000000u+tag*65536+i;
        std::memcpy(data,expected.data(),words*4);
        src->Unmap(0,&all);
    };
    auto begin=[&](List& l) {
        if(l) OK(l->Reset(a.Get(),nullptr));
        else OK(d->CreateCommandList(0,copy,a.Get(),nullptr,IID_PPV_ARGS(&l)));
        require(l->GetType()==copy,"list type");
    };
    auto region=[&](List& l,UINT start,UINT n) {
        l->CopyBufferRegion(dst.Get(),4*start,src.Get(),4*start,4*n);
    };
    auto write=[&](List& l,UINT start,UINT n,bool modes) {
        D3D12_WRITEBUFFERIMMEDIATE_PARAMETER p[17]{};
        D3D12_WRITEBUFFERIMMEDIATE_MODE flags[17]{};
        require(n<=17 && start+n<=words,"immediate span");
        for(UINT j=0;j<n;++j) {
            const UINT i=start+j;
            expected[i]^=0xc0000000u;
            p[j]={base+4*i,expected[i]};
            flags[j]=D3D12_WRITEBUFFERIMMEDIATE_MODE_DEFAULT;
        }
        l->WriteBufferImmediate(n,p,modes?flags:nullptr);
        for(UINT j=0;j<n;++j) p[j].Value=0; // command must own a snapshot
    };
    auto submit=[&](ID3D12CommandList** raw,UINT n,UINT length) {
        q->ExecuteCommandLists(n,raw);
        OK(q->Signal(fence.Get(),++submitted));
        OK(fence->SetEventOnCompletion(submitted,event));
        require(WaitForSingleObject(event,15000)==WAIT_OBJECT_0 && fence->GetCompletedValue()==submitted,"fence");
        OK(d->GetDeviceRemovedReason());
        D3D12_RANGE range{0,length*4};
        void* memory=nullptr;
        OK(dst->Map(0,&range,&memory));
        for(UINT i=0;i<length;++i) {
            UINT got=static_cast<const UINT*>(memory)[i];
            if(got!=expected[i]) {
                std::fprintf(stderr,"FAIL immediate batch=%u word=%u got=%08x want=%08x\n",submitted,i,got,expected[i]);
                return false;
            }
        }
        dst->Unmap(0,&none);
        checked+=length;
        return true;
    };
    if(!capacity) {
        std::array<List,lists> active;
        std::array<ID3D12CommandList*,lists> raw{};
        for(UINT pass=0;pass<4;++pass) {
            if(pass) OK(a->Reset());
            prepare(pass+1);
            for(UINT j=0;j<lists;++j) {
                auto& l=active[j];
                begin(l);
                const UINT first=j*row;
                if(pass==0 || pass==3) region(l,first,row);
                else {
                    region(l,first,8);
                    UINT at=first+8;
                    for(UINT n:{1u,2u,3u,4u,5u,9u,17u}) {
                        write(l,at,n,(n+j+pass)%2!=0);
                        at+=n;
                        if(n==3) { region(l,at,4); at+=4; }
                    }
                    region(l,at,first+row-at);
                }
                OK(l->Close());
                raw[j]=l.Get();
            }
            require(submit(raw.data(),lists,words),"mixed copies");
        }
        require(checked==18432,"basic coverage");
    } else {
        // After a five-word prefix the next aligned start is 32. One-word
        // calls consume 16 bytes apiece except that the final padding is
        // charged to the next call. Leave 16 bytes for an exact fit.
        constexpr UINT fill=(cap-32-16)/16;
        static_assert(fill==262141 && 4*(64+fill)<=cap);
        List first,padding,oversize,tail,full;
        prepare(1);
        begin(first);
        write(first,0,5,false);
        region(first,5,3);
        OK(first->Close());
        begin(padding);
        for(UINT i=0;i<fill;++i) {
            D3D12_WRITEBUFFERIMMEDIATE_PARAMETER p{base+4*(64+i),0x30000000u+i};
            padding->WriteBufferImmediate(1,&p,nullptr);
        }
        OK(padding->Close()); // only record this list, never submit it
        auto rejected=[&](List& l,UINT n) {
            begin(l);
            write(l,24,n,false);
            EXPECT(l->Close(),E_OUTOFMEMORY);
            for(int attempt=0;attempt<2;++attempt) EXPECT(l->Reset(a.Get(),nullptr),E_OUTOFMEMORY);
        };
        rejected(oversize,5);
        begin(tail);
        write(tail,8,4,true);
        region(tail,12,4);
        OK(tail->Close());
        rejected(full,1);
        ID3D12CommandList* raw[]={first.Get(),tail.Get()};
        require(submit(raw,2,16),"retained earlier and exact-fit lists");
        OK(a->Reset());
        EXPECT(oversize->Reset(a.Get(),nullptr),E_OUTOFMEMORY);
        EXPECT(full->Reset(a.Get(),nullptr),E_OUTOFMEMORY);
        prepare(2);
        begin(first);
        region(first,0,5);
        write(first,5,11,true);
        OK(first->Close());
        require(submit(raw,1,16),"allocator recovery");
        require(checked==32,"capacity coverage");
    }
    CloseHandle(event);
    std::printf("RESULT: PASS: immediate mode=%s batches=%u words=%u\n",argv[1],submitted,checked);
}
