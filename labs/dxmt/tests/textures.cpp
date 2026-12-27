// SPDX-License-Identifier: LGPL-2.1-or-later
// Offscreen D3D12 texture sizing and mip-copy control. No shaders required.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
using Microsoft::WRL::ComPtr;
using Resource=ComPtr<ID3D12Resource>;
static void require(bool v,const char *msg) {
    if(!v) { std::fprintf(stderr,"FAIL textures %s\n",msg); std::exit(1); }
}
#define OK(x) do { HRESULT hr=(x); if(FAILED(hr)){std::fprintf(stderr,"FAIL textures %08x %s\n",\
  unsigned(hr),#x);std::exit(1);} } while(0)
static D3D12_HEAP_PROPERTIES heap(D3D12_HEAP_TYPE type) {
    D3D12_HEAP_PROPERTIES p{};
    p.Type=type; p.CreationNodeMask=p.VisibleNodeMask=1;
    return p;
}
static D3D12_RESOURCE_DESC shape(UINT w,UINT h,UINT mips,UINT slices=1) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension=D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Width=w; r.Height=h; r.MipLevels=UINT16(mips); r.DepthOrArraySize=UINT16(slices);
    r.Format=DXGI_FORMAT_R8G8B8A8_UNORM; r.SampleDesc.Count=1;
    return r;
}
struct Test {
    D3D12_RESOURCE_DESC desc;
    D3D12_RESOURCE_ALLOCATION_INFO info{};
    ComPtr<ID3D12Heap> storage;
    Resource texture,upload,read;
    std::vector<D3D12_PLACED_SUBRESOURCE_FOOTPRINT> layout;
    UINT64 bytes=0;
    explicit Test(D3D12_RESOURCE_DESC d):desc(d){}
    UINT64 check(unsigned k,bool initialize) {
        const D3D12_RANGE none{0,0},all{0,SIZE_T(bytes)};
        void *ptr=nullptr;
        auto *b=initialize ? upload.Get() : read.Get();
        OK(b->Map(0,initialize?&none:&all,&ptr));
        require(ptr!=nullptr,"staging map");
        UINT64 count=0;
        for(unsigned i=0;i<layout.size();++i) {
            auto &loc=layout[i];
            auto &f=loc.Footprint;
            UINT level=i%desc.MipLevels;
            require(f.Width==std::max(1u,UINT(desc.Width)>>level) &&
                    f.Height==std::max(1u,desc.Height>>level) && f.Depth==1 &&
                    f.RowPitch>=4*f.Width && loc.Offset<bytes &&
                    UINT64(f.RowPitch)*(f.Height-1)+4*f.Width<=bytes-loc.Offset,"footprint");
            for(UINT y=0;y<f.Height;++y) {
                auto *row=static_cast<BYTE*>(ptr)+loc.Offset+UINT64(y)*f.RowPitch;
                for(UINT x=0;x<4*f.Width;++x) {
                    BYTE v=BYTE(k*73+i*29+y*67+x*17+(x>>7));
                    if(initialize) row[x]=v;
                    else if(row[x]!=v) require(false,"readback mismatch");
                }
                count+=4*f.Width;
            }
        }
        b->Unmap(0,initialize?&all:&none);
        return count;
    }
};
int main() {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> d;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 id{}; OK(adapter->GetDesc1(&id));
    require(!(id.Flags&DXGI_ADAPTER_FLAG_SOFTWARE) && !(id.VendorId==0x1414 && id.DeviceId==0x8c),"hardware adapter");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    Test tests[]={Test(shape(1024,512,11)),Test(shape(64,32,7)),Test(shape(64,32,7,6)),Test(shape(256,128,3))};
    tests[1].desc.Alignment=D3D12_SMALL_RESOURCE_PLACEMENT_ALIGNMENT;
    tests[3].desc.Flags=D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    for(auto &t:tests) {
        t.info=d->GetResourceAllocationInfo(0,1,&t.desc);
        require(t.info.SizeInBytes && t.info.SizeInBytes<16*1024*1024 && t.info.Alignment &&
                t.info.Alignment<=65536 && t.info.SizeInBytes%t.info.Alignment==0,"allocation shape");
    }
    LARGE_INTEGER hz{},start{},end{};
    require(QueryPerformanceFrequency(&hz)&&hz.QuadPart>0 && QueryPerformanceCounter(&start),"clock");
    for(UINT i=0;i<4096;++i) {
        auto &t=tests[i%4];
        auto a=d->GetResourceAllocationInfo(0,1,&t.desc);
        require(a.SizeInBytes==t.info.SizeInBytes && a.Alignment==t.info.Alignment,"repeated allocation");
    }
    require(QueryPerformanceCounter(&end)&&end.QuadPart>start.QuadPart,"timer");
    std::printf("SIZE requests=4096 ticks=%lld hz=%lld\n",end.QuadPart-start.QuadPart,hz.QuadPart);
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type=D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(q.Type,IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList(0,q.Type,alloc.Get(),nullptr,IID_PPV_ARGS(&cmd)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    constexpr auto dst=D3D12_RESOURCE_STATE_COPY_DEST,src=D3D12_RESOURCE_STATE_COPY_SOURCE;
    auto buffer=[&](UINT64 bytes,bool upload,Resource &out){
        auto hp=heap(upload?D3D12_HEAP_TYPE_UPLOAD:D3D12_HEAP_TYPE_READBACK);
        D3D12_RESOURCE_DESC b{};
        b.Dimension=D3D12_RESOURCE_DIMENSION_BUFFER; b.Width=bytes;
        b.Height=b.DepthOrArraySize=b.MipLevels=b.SampleDesc.Count=1;
        b.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&b,upload?D3D12_RESOURCE_STATE_GENERIC_READ:dst,
                                      nullptr,IID_PPV_ARGS(&out)));
    };
    UINT subresources=0;
    UINT64 bytes=0;
    for(unsigned k=0;k<4;++k) {
        auto &t=tests[k]; auto &r=t.desc;
        auto hp=heap(D3D12_HEAP_TYPE_DEFAULT);
        if(k<2){
            D3D12_HEAP_DESC h{};
            h.SizeInBytes=65536+((t.info.SizeInBytes+65535)&~UINT64(65535));
            h.Properties=hp; h.Flags=D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES;
            OK(d->CreateHeap(&h,IID_PPV_ARGS(&t.storage)));
            auto validate=[&](UINT64 offset){
                return d->CreatePlacedResource(t.storage.Get(),offset,&r,dst,nullptr,__uuidof(ID3D12Resource),nullptr);
            };
            require(validate(65536)==S_FALSE && validate(h.SizeInBytes)==E_INVALIDARG &&
                    validate(UINT64_MAX-65535)==E_INVALIDARG,"placed validation");
            OK(d->CreatePlacedResource(t.storage.Get(),65536,&r,dst,nullptr,IID_PPV_ARGS(&t.texture)));
        } else {
            OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&r,dst,nullptr,IID_PPV_ARGS(&t.texture)));
        }
        UINT count=r.DepthOrArraySize*r.MipLevels;
        t.layout.resize(count);
        d->GetCopyableFootprints(&r,0,count,0,t.layout.data(),nullptr,nullptr,&t.bytes);
        require(t.bytes>0 && t.bytes<16*1024*1024,"staging size");
        t.bytes=(t.bytes+511)&~UINT64(511);
        buffer(t.bytes,true,t.upload);buffer(t.bytes,false,t.read);
        bytes+=t.check(k,true);
        for(unsigned pass=0;pass<2;++pass){
            if(pass) {
                D3D12_RESOURCE_BARRIER b{};
                b.Type=D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
                b.Transition={t.texture.Get(),D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,dst,src};
                cmd->ResourceBarrier(1,&b);
            }
            for(UINT i=0;i<count;++i){
                D3D12_TEXTURE_COPY_LOCATION image{},linear{};
                image.Type=D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
                image.pResource=t.texture.Get();image.SubresourceIndex=i;
                linear.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
                linear.pResource=pass?t.read.Get():t.upload.Get();
                linear.PlacedFootprint=t.layout[i];
                cmd->CopyTextureRegion(pass?&linear:&image,0,0,0,pass?&image:&linear,nullptr);
            }
        }
        subresources+=count;
    }
    OK(cmd->Close());
    ID3D12CommandList *lists[]={cmd.Get()};
    queue->ExecuteCommandLists(1,lists);
    HANDLE event=CreateEventW(nullptr,FALSE,FALSE,nullptr);require(event!=nullptr,"event");
    OK(fence->SetEventOnCompletion(1,event));OK(queue->Signal(fence.Get(),1));
    require(WaitForSingleObject(event,20000)==WAIT_OBJECT_0,"timeout");
    CloseHandle(event);
    OK(d->GetDeviceRemovedReason());require(fence->GetCompletedValue()==1,"fence");
    UINT64 checked=0;
    for(UINT k=0;k<4;++k) checked+=tests[k].check(k,false);
    require(checked==bytes && subresources==63,"coverage");
    std::printf("RESULT: PASS: textures shapes=4 subresources=%u bytes=%llu\n",subresources,checked);
}
