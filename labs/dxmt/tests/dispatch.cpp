// Offscreen D3D12 compute workload. All commands inside a group write
// independent ranges. Every group reads the results of the previous one.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include "dispatch.dxil.h"

using Microsoft::WRL::ComPtr;
static void require(bool ok, const char *why) {
    if (!ok) { std::fprintf(stderr,"FAIL %s\n",why); std::exit(1); }
}
#define OK(x) require(SUCCEEDED(x), #x)
constexpr UINT threads = 109*64, bank = 31*threads, bytes = 8*bank, guard = 512;
constexpr UINT widths[]{31,8,5,5,4,4,3,2,2,2,1,1,31};
constexpr auto uav = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
int main() {
    std::setvbuf(stdout,nullptr,_IONBF,0);
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device4> d;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 properties{};
    OK(adapter->GetDesc1(&properties));
    require(!(properties.Flags & DXGI_ADAPTER_FLAG_SOFTWARE),"hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(q.Type,IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList1(0,q.Type,D3D12_COMMAND_LIST_FLAG_NONE,IID_PPV_ARGS(&cmd)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE event = CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(event,"event");
    auto buffer = [&](bool output) {
        D3D12_HEAP_PROPERTIES h{};
        h.Type = output ? D3D12_HEAP_TYPE_DEFAULT : D3D12_HEAP_TYPE_READBACK;
        h.CreationNodeMask = h.VisibleNodeMask = 1;
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        desc.Height = desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
        desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        desc.Width = output ? bytes : bytes+guard;
        if (output) desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        ComPtr<ID3D12Resource> r;
        OK(d->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&desc,output?uav:D3D12_RESOURCE_STATE_COPY_DEST,
                                      nullptr,IID_PPV_ARGS(&r)));
        return r;
    };
    auto gpu = buffer(true), readback = buffer(false);
    auto transition = [&](D3D12_RESOURCE_STATES old, D3D12_RESOURCE_STATES next) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {gpu.Get(),D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,old,next};
        cmd->ResourceBarrier(1,&b);
    };
    D3D12_ROOT_PARAMETER params[2]{};
    params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    params[1].Constants = {0,0,4};
    D3D12_ROOT_SIGNATURE_DESC sig{};
    sig.NumParameters = 2;
    sig.pParameters = params;
    ComPtr<ID3DBlob> blob;
    ComPtr<ID3D12RootSignature> root;
    OK(D3D12SerializeRootSignature(&sig,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
    OK(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));
    D3D12_COMPUTE_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.CS = {code8,sizeof(code8)};
    ComPtr<ID3D12PipelineState> pso;
    OK(d->CreateComputePipelineState(&p,IID_PPV_ARGS(&pso)));
    UINT checked = 0, dispatches = 0;
    for (UINT run=1;run<=16;run++) {
        void *ptr = nullptr;
        D3D12_RANGE none{};
        OK(readback->Map(0,&none,&ptr));
        std::memset(ptr,0xa5,bytes+guard);
        readback->Unmap(0,nullptr);
        std::vector<UINT> reference(2*bank);
        OK(alloc->Reset());
        OK(cmd->Reset(alloc.Get(),pso.Get()));
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetComputeRootUnorderedAccessView(0,gpu->GetGPUVirtualAddress());
        UINT start=0, prior=bank, n=0, round=0;
        for (UINT count : widths) {
            if (n) {
                if ((round+run)%3==0) {
                    transition(uav,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
                    transition(D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE,uav);
                } else {
                    D3D12_RESOURCE_BARRIER b{};
                    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
                    b.UAV.pResource = ((round+run)%3==1) ? gpu.Get() : nullptr;
                    cmd->ResourceBarrier(1,&b);
                }
            }
            for (UINT job=0;job<count;++job) {
                UINT base=start+job*threads, code=run*1000000+round*100+job;
                UINT args[]{base,prior,n,code};
                cmd->SetComputeRoot32BitConstants(1,4,args,0);
                if (!job) {
                    cmd->Dispatch(0,1,1);
                    cmd->Dispatch(1,0,1);
                    cmd->Dispatch(1,1,0);
                }
                cmd->Dispatch(threads/64,1,1);
                ++dispatches;
                for (UINT lane=0;lane<threads;lane++) {
                    UINT v=code+lane*37;
                    if(n) v^=reference[prior+(v*13+code)%n];
                    for (UINT j=0;j<24;j++) {
                        v=v*1664525u+1013904223u;
                        v^=(v>>16)+code;
                    }
                    reference[base+lane]=v;
                }
            }
            n=count*threads;
            std::swap(start,prior);
            ++round;
        }
        transition(uav,D3D12_RESOURCE_STATE_COPY_SOURCE);
        cmd->CopyBufferRegion(readback.Get(),0,gpu.Get(),0,bytes);
        transition(D3D12_RESOURCE_STATE_COPY_SOURCE,uav);
        OK(cmd->Close());
        ID3D12CommandList *lists[]{cmd.Get()};
        queue->ExecuteCommandLists(1,lists);
        OK(queue->Signal(fence.Get(),run));
        OK(fence->SetEventOnCompletion(run,event));
        require(WaitForSingleObject(event,15000)==WAIT_OBJECT_0 && fence->GetCompletedValue()==run,"GPU completion");
        OK(d->GetDeviceRemovedReason());
        D3D12_RANGE all{0,bytes+guard};
        OK(readback->Map(0,&all,&ptr));
        auto *out = static_cast<const UINT *>(ptr);
        // Group zero initializes all of bank zero. The first write to
        // bank one covers 8 slices. Later groups there are smaller.
        UINT end=bank+8*threads;
        for (UINT i=0;i<end;i++) {
            if (reference[i]!=out[i]) {
                std::fprintf(stderr,"FAIL run=%u index=%u expected=%u observed=%u\n",run,i,reference[i],out[i]);
                return 2;
            }
            ++checked;
        }
        for (UINT i=0;i<guard/4;i++) require(out[2*bank+i]==0xa5a5a5a5,"guard bytes");
        readback->Unmap(0,&none);
    }
    CloseHandle(event);
    std::printf("PASS groups runs=16 dispatches=%u checked=%u\n",dispatches,checked);
}
