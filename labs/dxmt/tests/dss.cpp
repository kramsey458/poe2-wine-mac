// Headless D3D12 depth/stencil checks. Reuses tag 1 from pipelines.cpp.
// Four pixels across each case. The left half tests a comparison, the
// right half observes the value stored by that draw with another test.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include "pipelines.dxil.h"
using Microsoft::WRL::ComPtr;
constexpr UINT W=64,H=40,pitch=W*4,cols=W/4;
constexpr DXGI_FORMAT color=DXGI_FORMAT_R8G8B8A8_UINT;
constexpr DXGI_FORMAT depth[]={DXGI_FORMAT_UNKNOWN,DXGI_FORMAT_D32_FLOAT,DXGI_FORMAT_D32_FLOAT_S8X24_UINT};
enum Stencil { Off, Equal, Replace };
static void require(bool b,const char *m) {
    if (!b) { std::fprintf(stderr,"FAIL dss %s\n",m); std::exit(1); }
}
#define OK(call) do { HRESULT result=(call); if(FAILED(result)) { \
    std::fprintf(stderr,"FAIL dss %08x %s\n",UINT(result),#call); std::exit(1); } } while(0)

// Incoming z = 1/2. The initial depth is q/4. Function zero means no test.
static bool passes(UINT f,UINT q) {
    const bool answer[]={true,false,2<q,2==q,2<=q,2>q,2!=q,2>=q,true};
    return answer[f];
}

int main() {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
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
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC queueDesc{};
    queueDesc.Type=D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(d->CreateCommandQueue(&queueDesc,IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(queueDesc.Type,IID_PPV_ARGS(&allocator)));
    OK(d->CreateCommandList(0,queueDesc.Type,allocator.Get(),nullptr,IID_PPV_ARGS(&cmd)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));

    D3D12_ROOT_PARAMETER arg{};
    arg.ParameterType=D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    arg.Constants={0,0,4};
    arg.ShaderVisibility=D3D12_SHADER_VISIBILITY_ALL;
    D3D12_ROOT_SIGNATURE_DESC rs{1,&arg,0,nullptr,D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob;
    ComPtr<ID3D12RootSignature> root;
    OK(D3D12SerializeRootSignature(&rs,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
    OK(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));

    auto resource=[&](DXGI_FORMAT format,D3D12_RESOURCE_FLAGS flags,D3D12_RESOURCE_STATES state) {
        const bool buffer=format==DXGI_FORMAT_UNKNOWN;
        D3D12_HEAP_PROPERTIES hp{};
        hp.Type=buffer?D3D12_HEAP_TYPE_READBACK:D3D12_HEAP_TYPE_DEFAULT;
        hp.CreationNodeMask=hp.VisibleNodeMask=1;
        D3D12_RESOURCE_DESC r{};
        r.Dimension=buffer?D3D12_RESOURCE_DIMENSION_BUFFER:D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        r.Width=buffer?pitch*H:W; r.Height=buffer?1:H;
        r.DepthOrArraySize=r.MipLevels=r.SampleDesc.Count=1;
        r.Format=format; r.Flags=flags;
        if(buffer) r.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        ComPtr<ID3D12Resource> out;
        OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&r,state,nullptr,IID_PPV_ARGS(&out)));
        return out;
    };
    auto target=resource(color,D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET,D3D12_RESOURCE_STATE_RENDER_TARGET);
    auto output=resource(DXGI_FORMAT_UNKNOWN,D3D12_RESOURCE_FLAG_NONE,D3D12_RESOURCE_STATE_COPY_DEST);
    ComPtr<ID3D12Resource> z[3];
    ComPtr<ID3D12DescriptorHeap> rtvs,dsvs;
    D3D12_DESCRIPTOR_HEAP_DESC heap{};
    heap.NumDescriptors=1; heap.Type=D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    OK(d->CreateDescriptorHeap(&heap,IID_PPV_ARGS(&rtvs)));
    auto rtv=rtvs->GetCPUDescriptorHandleForHeapStart();
    D3D12_RENDER_TARGET_VIEW_DESC tv{};
    tv.Format=color; tv.ViewDimension=D3D12_RTV_DIMENSION_TEXTURE2D;
    d->CreateRenderTargetView(target.Get(),&tv,rtv);
    heap.NumDescriptors=6; heap.Type=D3D12_DESCRIPTOR_HEAP_TYPE_DSV;
    OK(d->CreateDescriptorHeap(&heap,IID_PPV_ARGS(&dsvs)));
    D3D12_CPU_DESCRIPTOR_HANDLE views[3][4]{};
    auto handle=dsvs->GetCPUDescriptorHandleForHeapStart();
    for (UINT k:{1u,2u}) {
        z[k]=resource(depth[k],D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL,D3D12_RESOURCE_STATE_DEPTH_WRITE);
        for(UINT flags=0;flags<(1u<<k);++flags) {
            D3D12_DEPTH_STENCIL_VIEW_DESC v{};
            v.Format=depth[k]; v.Flags=D3D12_DSV_FLAGS(flags); v.ViewDimension=D3D12_DSV_DIMENSION_TEXTURE2D;
            d->CreateDepthStencilView(z[k].Get(),&v,handle);
            views[k][flags]=handle;
            handle.ptr+=d->GetDescriptorHandleIncrementSize(heap.Type);
        }
    }
    auto transition=[&](ID3D12Resource *r,UINT sub,D3D12_RESOURCE_STATES before,D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type=D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition={r,sub,before,after};
        cmd->ResourceBarrier(1,&b);
    };

    ComPtr<ID3D12PipelineState> psos[3][9][2][3];
    UINT created=0,draws=0,cell=0;
    BYTE expected[W*H/8][2]{};
    const D3D12_VIEWPORT vp{0,0,float(W),float(H),0,1};
    const float zero[4]{};
    cmd->ClearRenderTargetView(rtv,zero,0,nullptr);
    cmd->RSSetViewports(1,&vp);
    cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    cmd->SetGraphicsRootSignature(root.Get());
    auto draw=[&](UINT k,UINT f,bool write,Stencil stencil,UINT ref,UINT stage,UINT halves) {
        require(cell<W*H/8,"atlas overflow");
        auto &state=psos[k][f][write][stencil];
        if (!state) {
            D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
            p.pRootSignature=root.Get();
            p.VS={vs1,sizeof(vs1)}; p.PS={ps1,sizeof(ps1)};
            p.SampleMask=~0u; p.SampleDesc.Count=1;
            p.PrimitiveTopologyType=D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
            p.RasterizerState.FillMode=D3D12_FILL_MODE_SOLID;
            p.RasterizerState.CullMode=D3D12_CULL_MODE_NONE;
            p.RasterizerState.DepthClipEnable=TRUE;
            auto &b=p.BlendState.RenderTarget[0];
            b.SrcBlend=b.SrcBlendAlpha=D3D12_BLEND_ONE;
            b.DestBlend=b.DestBlendAlpha=D3D12_BLEND_ZERO;
            b.BlendOp=b.BlendOpAlpha=D3D12_BLEND_OP_ADD;
            b.LogicOp=D3D12_LOGIC_OP_NOOP; b.RenderTargetWriteMask=D3D12_COLOR_WRITE_ENABLE_ALL;
            p.NumRenderTargets=1; p.RTVFormats[0]=color; p.DSVFormat=depth[k];
            auto &s=p.DepthStencilState;
            s.DepthEnable=f!=0; s.DepthFunc=f?D3D12_COMPARISON_FUNC(f):D3D12_COMPARISON_FUNC_NEVER;
            s.DepthWriteMask=write?D3D12_DEPTH_WRITE_MASK_ALL:D3D12_DEPTH_WRITE_MASK_ZERO;
            s.StencilEnable=stencil!=Off;
            s.StencilReadMask=255; s.StencilWriteMask=stencil==Replace?255:0;
            s.FrontFace=s.BackFace={D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,
                stencil==Replace?D3D12_STENCIL_OP_REPLACE:D3D12_STENCIL_OP_KEEP,
                stencil==Equal?D3D12_COMPARISON_FUNC_EQUAL:D3D12_COMPARISON_FUNC_ALWAYS};
            OK(d->CreateGraphicsPipelineState(&p,IID_PPV_ARGS(&state)));
            ++created;
        }
        LONG x=LONG(cell%cols)*4,y=LONG(cell/cols)*2;
        D3D12_RECT rect{x+(halves==2?2:0),y,x+(halves==1?2:4),y+2};
        UINT seed[]={cell,stage,3*cell,stage*11};
        cmd->SetPipelineState(state.Get());
        cmd->OMSetStencilRef(ref);
        cmd->RSSetScissorRects(1,&rect);
        cmd->SetGraphicsRoot32BitConstants(0,4,seed,0);
        cmd->DrawInstanced(3,1,0,0);
        ++draws;
    };
    auto plain=[&] {
        cmd->OMSetRenderTargets(1,&rtv,FALSE,nullptr);
        draw(0,0,false,Off,0,7,3);
        expected[cell][0]=expected[cell][1]=7;
        ++cell;
    };
    plain();
    for (UINT k:{1u,2u}) {
        UINT active=0;
        auto change=[&](UINT next) {
            cmd->OMSetRenderTargets(0,nullptr,FALSE,nullptr);
            for(UINT plane=0;plane<k;++plane) {
                UINT bit=1u<<plane;
                if((active^next)&bit)
                    transition(z[k].Get(),plane,active&bit?D3D12_RESOURCE_STATE_DEPTH_READ:D3D12_RESOURCE_STATE_DEPTH_WRITE,
                               next&bit?D3D12_RESOURCE_STATE_DEPTH_READ:D3D12_RESOURCE_STATE_DEPTH_WRITE);
            }
            active=next;
        };
        for (UINT q:{1u,2u,3u}) {
            change(0);
            cmd->ClearDepthStencilView(views[k][0],D3D12_CLEAR_FLAGS(k==1?1:3),q*.25f,0x35,0,nullptr);
            for(UINT flags:{0u,1u,3u,2u}) {
                if(flags>=(1u<<k)) continue;
                change(flags);
                cmd->OMSetRenderTargets(1,&rtv,FALSE,&views[k][flags]);
                for(UINT f=0;f<=8;++f) for(UINT w=0;w<=1;++w) {
                    if(w && (!f || (flags&1))) continue;
                    draw(k,f,w!=0,Off,0,11,3);
                    draw(k,D3D12_COMPARISON_FUNC_EQUAL,false,Off,0,23,2);
                    bool pass=passes(f,q);
                    expected[cell][0]=pass?11:0;
                    expected[cell][1]=(q==2 || (pass&&w))?23:expected[cell][0];
                    ++cell;
                }
                if(k==2) for(UINT hit:{0u,1u}) {
                    // Stencil read-only views use KEEP with zero write mask.
                    UINT ref=(flags&2)?0x35:0xa7;
                    draw(k,0,false,(flags&2)?Equal:Replace,ref,31,3);
                    draw(k,0,false,Off,0,43,1);
                    draw(k,0,false,Equal,hit?ref:0x19,53,2);
                    expected[cell][0]=43;
                    expected[cell][1]=hit?53:31;
                    ++cell;
                }
            }
        }
        plain();
    }
    require(created==37 && cell==261 && draws==543,"unexpected test coverage");
    transition(target.Get(),0,D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_COPY_SOURCE);
    D3D12_TEXTURE_COPY_LOCATION from{},to{};
    from.pResource=target.Get(); from.Type=D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    to.pResource=output.Get(); to.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    to.PlacedFootprint.Footprint={color,W,H,1,pitch};
    cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
    OK(cmd->Close());
    HANDLE event=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(event!=nullptr,"event");
    ID3D12CommandList *lists[]={cmd.Get()};
    queue->ExecuteCommandLists(1,lists);
    OK(queue->Signal(fence.Get(),1));
    OK(fence->SetEventOnCompletion(1,event));
    require(WaitForSingleObject(event,15000)==WAIT_OBJECT_0,"GPU timeout");
    CloseHandle(event);
    OK(d->GetDeviceRemovedReason());
    require(fence->GetCompletedValue()==1,"fence");
    D3D12_RANGE whole{0,pitch*H},none{};
    void *address=nullptr;
    OK(output->Map(0,&whole,&address));
    require(address!=nullptr,"map");
    const BYTE *pixels=static_cast<const BYTE *>(address);
    UINT failures=0;
    for (UINT y=0;y<H;++y) for (UINT x=0;x<W;++x) {
        UINT i=y/2*cols+x/4, stage=expected[i][(x/2)&1];
        UINT a=((i+13)&255)+7+3*x+5*y;
        UINT want[]={17,1+((a+stage)&127),1+((3*a+3*i)&127),1+((5*a+11*stage)&127)};
        for(UINT c=0;c<4;++c) {
            UINT v=stage?want[c]:0, got=pixels[y*pitch+4*x+c];
            if(got!=v && ++failures==1)
                std::fprintf(stderr,"FAIL dss cell=%u x=%u y=%u channel=%u got=%u expected=%u\n",i,x,y,c,got,v);
        }
    }
    output->Unmap(0,&none);
    require(!failures,"readback mismatch");
    std::puts("RESULT: PASS: dss psos=37 draws=543 cells=261 pixels=2560");
}
