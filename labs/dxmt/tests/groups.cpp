// Offscreen D3D12 structured SRV checks. Generate the single pixel shader with
// dxc -T ps_6_0 -E ps -O3 -Qstrip_rootsignature -Fh bounds.dxil.h -Vn codeBounds bounds.hlsl
// The application supplies a matching version 1.0 root signature. Define
// LONG_RECORDS for rows.hlsl, whose records are 36 to 2048 bytes long. Define
// NEAR_ROUND as well to read them from one of the buffer layouts in near.h.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <tuple>
#ifndef LONG_RECORDS
#define LONG_RECORDS 0
#endif
#ifdef NEAR_ROUND
#define NEAR_ZERO 1
#else
#define NEAR_ZERO 0
#endif
#if LONG_RECORDS
#include "rows.dxil.h"
#include "rows.h"
#define PROBE (NEAR_ZERO ? "near" : "records")
#else
#include "bounds.dxil.h"
#define PROBE "groups"
#endif

using Microsoft::WRL::ComPtr;
using V4 = std::array<UINT,4>;
#if LONG_RECORDS
using Input = std::array<UINT,40*512>;
constexpr const auto &words = rowWords;
#else
using Input = std::array<UINT,512>;
constexpr UINT words[]{2,4,3,8}; // Pair, Quad, Triple, Wide
#endif
constexpr UINT W = 521, H = 77, guard = 512;
constexpr UINT pitch = (W*16 + 255) & ~255u;
constexpr UINT stride = (guard + pitch*H + guard + 511) & ~511u;
constexpr UINT lengths[]{1,2,7,29}, offsets[]{0,1,5};
constexpr UINT tag = 0xd0c0a0b0, base = 8, step = 1;
constexpr BYTE poison = 0xa5;
constexpr DXGI_FORMAT format = DXGI_FORMAT_R32G32B32A32_UINT;
enum Shape { Full, AllNull, Short, OneNull, Shapes };
constexpr const char *names[]{"full","null","short","one-null"};
constexpr UINT draws = 4*3*Shapes, readBytes = stride*draws;
constexpr D3D12_RANGE none{0,0}, whole{0,readBytes};
static_assert(sizeof(V4) == 16 && draws == 48);
static_assert((5+29+3)*words[3] <= std::tuple_size<Input>::value);
static_assert((stride | guard) % 512 == 0 && pitch % 256 == 0);

static void require(bool ok, const char *why) {
    if (!ok) { std::fprintf(stderr,"FAIL groups %s\n",why); std::exit(1); }
}
static void check(HRESULT hr, const char *call) {
    if (FAILED(hr)) {
        std::fprintf(stderr,"FAIL groups hr=%08x %s\n",UINT(hr),call);
        std::exit(1);
    }
}
#define OK(call) check((call), #call)

struct ViewSet {
    Shape shape;
    UINT first, count;
    V4 length; // A zero here requests a null resource, never a zero-sized SRV.
};

static ViewSet viewSet(UINT draw) {
    const UINT index = draw / (3*Shapes);
    const UINT n = lengths[index];
    const Shape shape = Shape(draw % Shapes);
    ViewSet v{shape, offsets[(draw / Shapes) % 3], n, {n,n,n,n}};
    if (shape == AllNull) v.length.fill(0);
    if (shape == OneNull) v.length[index] = 0;
    if (shape == Short) {
        // All four live views are shorter than the shader's logical count.
        // Keep their legal strides and vary only the descriptor lengths.
        v.count = n + 4;
        for (UINT slot = 0; slot < 4; ++slot) v.length[slot] = n + slot;
    }
    return v;
}

static V4 expected(const Input &data, const ViewSet &v, UINT x, UINT y) {
    auto lane = [&](UINT slot, UINT index, UINT component) {
        if (index >= v.length[slot]) return 0u;
        return data[(v.first+index)*words[slot]+component];
    };
#if LONG_RECORDS
    return rowValue(x,y,v.count,lane);
#else
    const UINT i = (x*step + 17*y + base) % (v.count+4);
    auto b = [&](UINT component) { return lane(1,i,component); };
    switch (y%11) {
        case 0: return {b(0),b(1),b(2),b(3)};
        case 1: return {lane(0,i,1),lane(0,i,0),lane(0,i,0),lane(0,i,1)};
        case 2: return {lane(2,i,0),lane(2,i,1),lane(2,i,2),tag};
        case 3: return {lane(3,i,2),lane(3,i,3),lane(3,i,7),lane(3,i,4)};
        case 4: return {lane(3,i,4),lane(3,i,5),lane(3,i,6),lane(3,i,7)};
        case 5: return {b(2),b(3),b(3),b(2)};
        case 6: return {b(0),b(1),b(1),b(0)};
        case 7: return {b(1),b(2),11,22};
        case 8: {
            V4 result{};
            for (UINT k=0; k<4; ++k) result[k] = b((k+3)%4) ^ lane(1,v.count-1,k);
            return result;
        }
        case 9: return {}; // All three indices exceed every live view.
        default: return {lane(0,0,0),lane(0,0,1),lane(0,v.count-1,0),lane(0,v.count-1,1)};
    }
#endif
}

#if NEAR_ZERO
#include "near.h"
#endif

static void pipeline(ID3D12Device *d, ComPtr<ID3D12RootSignature> &root, ComPtr<ID3D12PipelineState> &pso) {
    // Descriptor tables in v1.0 retain bounds checks. Do not opt in to the
    // default static descriptor contract of a v1.1 root signature here.
    D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV,4,0,0,0};
    D3D12_ROOT_PARAMETER params[2]{};
    params[0].ShaderVisibility = params[1].ShaderVisibility =
        NEAR_ZERO ? D3D12_SHADER_VISIBILITY_ALL : D3D12_SHADER_VISIBILITY_PIXEL;
    params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    params[0].Constants = {0,0,4};
    params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    params[1].DescriptorTable = {1,&range};
    D3D12_ROOT_SIGNATURE_DESC signature{};
    signature.NumParameters = 2;
    signature.pParameters = params;
    ComPtr<ID3DBlob> blob;
    OK(D3D12SerializeRootSignature(&signature,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
    OK(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));

    // Same full-screen DXBC vertex shader as tests/shaders.h, with no inputs.
    constexpr char vertex[] =
        "float4 vs_main(uint id : SV_VertexID) : SV_Position {"
        "return float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, 0.5, 1.0);}";
    ComPtr<ID3DBlob> vs, errors;
    HRESULT hr = D3DCompile(vertex,sizeof(vertex)-1,nullptr,nullptr,nullptr,"vs_main","vs_5_0",0,0,&vs,&errors);
    if (errors) std::fprintf(stderr,"%.*s\n",int(errors->GetBufferSize()),
                             static_cast<const char *>(errors->GetBufferPointer()));
    OK(hr);
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.VS = {vs->GetBufferPointer(),vs->GetBufferSize()};
#if NEAR_ZERO
    // The same triangle, plus records past the end. Any word but zero moves it.
    p.VS = {codeVertex,sizeof(codeVertex)};
#endif
    p.PS = {codeBounds,sizeof(codeBounds)};
    auto &blend = p.BlendState.RenderTarget[0];
    blend.SrcBlend = blend.SrcBlendAlpha = D3D12_BLEND_ONE;
    blend.DestBlend = blend.DestBlendAlpha = D3D12_BLEND_ZERO;
    blend.BlendOp = blend.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    blend.LogicOp = D3D12_LOGIC_OP_NOOP;
    blend.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
    p.SampleMask = ~0u;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.RasterizerState.DepthClipEnable = TRUE;
    p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    p.NumRenderTargets = 1;
    p.RTVFormats[0] = format;
    p.SampleDesc.Count = 1;
    OK(d->CreateGraphicsPipelineState(&p,IID_PPV_ARGS(&pso)));
}

static void *map(ID3D12Resource *r, const D3D12_RANGE &range) {
    void *ptr = nullptr;
    OK(r->Map(0,&range,&ptr));
    require(ptr != nullptr,"null mapping");
    return ptr;
}

int main() {
    std::setvbuf(stdout,nullptr,_IONBF,0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    ComPtr<ID3D12Device> d;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0,&adapter));
    DXGI_ADAPTER_DESC1 properties{};
    OK(adapter->GetDesc1(&properties));
    require(!(properties.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) &&
            !(properties.VendorId == 0x1414 && properties.DeviceId == 0x8c),"hardware adapter required");
    OK(D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pso;
    pipeline(d.Get(),root,pso);
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    ComPtr<ID3D12Fence> fence;
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queue)));
    OK(d->CreateCommandAllocator(q.Type,IID_PPV_ARGS(&alloc)));
    OK(d->CreateCommandList(0,q.Type,alloc.Get(),pso.Get(),IID_PPV_ARGS(&cmd)));
    OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE event = CreateEventW(nullptr,FALSE,FALSE,nullptr);
    require(event != nullptr,"CreateEventW");

    auto resource = [&](D3D12_HEAP_TYPE heapType, UINT bytes, D3D12_RESOURCE_STATES state) {
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type = heapType;
        heap.CreationNodeMask = heap.VisibleNodeMask = 1;
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = bytes ? D3D12_RESOURCE_DIMENSION_BUFFER : D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        desc.Width = bytes ? bytes : W;
        desc.Height = bytes ? 1 : H;
        desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
        desc.Layout = bytes ? D3D12_TEXTURE_LAYOUT_ROW_MAJOR : D3D12_TEXTURE_LAYOUT_UNKNOWN;
        if (!bytes) {
            desc.Format = format;
            desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        }
        ComPtr<ID3D12Resource> result;
        OK(d->CreateCommittedResource(&heap,D3D12_HEAP_FLAG_NONE,&desc,state,nullptr,IID_PPV_ARGS(&result)));
        return result;
    };
    constexpr auto rt = D3D12_RESOURCE_STATE_RENDER_TARGET;
    constexpr auto src = D3D12_RESOURCE_STATE_COPY_SOURCE;
    auto target = resource(D3D12_HEAP_TYPE_DEFAULT,0,rt);
    auto input = resource(D3D12_HEAP_TYPE_UPLOAD,sizeof(Input),D3D12_RESOURCE_STATE_GENERIC_READ);
    auto readback = resource(D3D12_HEAP_TYPE_READBACK,readBytes,D3D12_RESOURCE_STATE_COPY_DEST);
    // Match the native probe. Leave nonzero data beyond every live view so
    // accidentally reading the resource instead of the view cannot pass.
    static Input data{};
    UINT seed = 48313;
    for (UINT &word : data) {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        word = seed | 1u;
    }
    std::memcpy(map(input.Get(),none),data.data(),sizeof(data));
    input->Unmap(0,nullptr);
    std::memset(map(readback.Get(),none),poison,readBytes);
    readback->Unmap(0,&whole);

#if NEAR_ZERO
    NearInputs inputs(d.Get(),input.Get());
    inputs.make(NEAR_ROUND);
    inputs.fill(NEAR_ROUND);
    auto source_of = [&](UINT draw, UINT slot) { return inputs.source(NEAR_ROUND,draw,slot); };
#else
    auto source_of = [&](UINT, UINT) { return input.Get(); };
#endif

    ComPtr<ID3D12DescriptorHeap> targets, views;
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
    hd.NumDescriptors = 1;
    OK(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&targets)));
    const auto rtv = targets->GetCPUDescriptorHandleForHeapStart();
    D3D12_RENDER_TARGET_VIEW_DESC rd{};
    rd.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
    rd.Format = format;
    d->CreateRenderTargetView(target.Get(),&rd,rtv);
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    // Put the last record at a 16 KiB boundary. The separately allocated
    // zero row must still be mapped after the last legal descriptor.
    constexpr UINT slots = 512;
    static_assert(slots >= draws*4);
    hd.NumDescriptors = slots;
    hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&views)));
    // For two thirds of the draws create descriptors in a CPU heap.
    // Copy into the live table and release the source before submission.
    hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
    hd.NumDescriptors = 4;
    ComPtr<ID3D12DescriptorHeap> staging;
    OK(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&staging)));
    const auto source = staging->GetCPUDescriptorHandleForHeapStart();
    const UINT inc = d->GetDescriptorHandleIncrementSize(hd.Type);
    auto cpu = views->GetCPUDescriptorHandleForHeapStart();
    cpu.ptr += (slots - draws*4)*inc;
    for (UINT draw = 0; draw < draws; ++draw) {
        const auto v = viewSet(draw);
        auto dest = draw % 3 ? source : cpu;
        for (UINT slot = 0; slot < 4; ++slot) {
            const bool live = v.length[slot] != 0;
            D3D12_SHADER_RESOURCE_VIEW_DESC srv{};
            srv.Format = DXGI_FORMAT_UNKNOWN;
            srv.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
            srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
            srv.Buffer.FirstElement = live ? v.first : 0;
            srv.Buffer.NumElements = live ? v.length[slot] : 1;
            srv.Buffer.StructureByteStride = words[slot]*4;
            require((srv.Buffer.FirstElement + srv.Buffer.NumElements)*words[slot] <= data.size(),
                    "view outside allocation");
            auto prior = srv;
            prior.Buffer.FirstElement = 0;
            prior.Buffer.NumElements = UINT(data.size()/words[slot]);
            // Start with a longer live view at every destination. Verify
            // truncation and null replacement for direct and staged writes.
            d->CreateShaderResourceView(input.Get(),&prior,{cpu.ptr+slot*inc});
            d->CreateShaderResourceView(live ? source_of(draw,slot) : nullptr,&srv,dest);
            dest.ptr += inc;
        }
        if (draw % 3 == 1) {
            d->CopyDescriptorsSimple(4,cpu,source,hd.Type);
        } else if (draw % 3 == 2) {
            const UINT count = 4;
            const UINT ranges[]{1,3};
            const D3D12_CPU_DESCRIPTOR_HANDLE srcs[]{source,{source.ptr+inc}};
            d->CopyDescriptors(1,&cpu,&count,2,srcs,ranges,hd.Type);
        }
        cpu.ptr += inc*4;
    }
    staging.Reset();

    auto transition = [&](D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition = {target.Get(),D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES,before,after};
        cmd->ResourceBarrier(1,&b);
    };
    const D3D12_RECT full{0,0,W,H};
    const D3D12_VIEWPORT viewport{0,0,W,H,0,1};
    ID3D12DescriptorHeap *heaps[]{views.Get()};
    cmd->SetGraphicsRootSignature(root.Get());
    cmd->SetDescriptorHeaps(1,heaps);
    cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    cmd->RSSetViewports(1,&viewport);
    cmd->RSSetScissorRects(1,&full);
    auto gpu = views->GetGPUDescriptorHandleForHeapStart();
    gpu.ptr += (slots - draws*4)*inc;
    for (UINT draw = 0; draw < draws; ++draw) {
        const auto v = viewSet(draw);
        const V4 constants{base,v.count,step,tag};
        const FLOAT clear[]{102,234,178,42};
        cmd->ClearRenderTargetView(rtv,clear,0,nullptr);
        cmd->OMSetRenderTargets(1,&rtv,FALSE,nullptr);
        cmd->SetGraphicsRoot32BitConstants(0,4,constants.data(),0);
        cmd->SetGraphicsRootDescriptorTable(1,gpu);
        cmd->DrawInstanced(3,1,0,0);
        gpu.ptr += inc*4;
        transition(rt,src);
        D3D12_TEXTURE_COPY_LOCATION from{}, to{};
        from.pResource = target.Get();
        from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        to.pResource = readback.Get();
        to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        to.PlacedFootprint.Offset = draw*stride+guard;
        to.PlacedFootprint.Footprint = {format,W,H,1,pitch};
        cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
        transition(src,rt);
    }
    OK(cmd->Close());
    // Run the same list again after a different queue has replaced the records.
    constexpr UINT passes = NEAR_ZERO ? 2 : 1;
    UINT pixels = 0, guards = 0, bad = 0, touched = 0;
    for (UINT pass = 1; pass <= passes; ++pass) {
#if NEAR_ZERO
    if (pass > 1) {
        for (UINT &word : data) word = ~word | 1u;
        std::memcpy(map(input.Get(),none),data.data(),sizeof(data));
        input->Unmap(0,nullptr);
        inputs.fill(NEAR_ROUND);
        std::memset(map(readback.Get(),none),poison,readBytes);
        readback->Unmap(0,&whole);
    }
#endif
    ID3D12CommandList *batch[]{cmd.Get()};
    queue->ExecuteCommandLists(1,batch);
    OK(queue->Signal(fence.Get(),pass));
    OK(fence->SetEventOnCompletion(pass,event));
    const DWORD status = WaitForSingleObject(event,15000);
    OK(d->GetDeviceRemovedReason());
    require(status == WAIT_OBJECT_0 && fence->GetCompletedValue() == pass,"GPU completion (15s limit)");

    const auto *bytes = static_cast<const BYTE *>(map(readback.Get(),whole));
    for (UINT draw = 0; draw < draws; ++draw) {
        const auto v = viewSet(draw);
        const BYTE *image = bytes + draw*stride;
        auto padding = [&](UINT begin, UINT end) {
            for (UINT pos = begin; pos < end; ++pos) {
                ++guards;
                if (image[pos] != poison && touched++ == 0)
                    std::fprintf(stderr,"guard draw=%u offset=%u got=%02x\n",draw,pos,UINT(image[pos]));
            }
        };
        padding(0,guard);
        UINT wrong = 0;
        for (UINT y=0; y<H; ++y) {
            UINT row = guard + y*pitch;
            for (UINT x=0; x<W; ++x) {
                V4 got;
                std::memcpy(got.data(),image+row+x*16,sizeof(got));
                const V4 want = expected(data,v,x,y);
                if (got != want && wrong++ < 2)
                    std::fprintf(stderr,"draw=%u shape=%s skip=%u count=%u row_mode=%u xy=%u,%u "
                        "want=%08x/%08x/%08x/%08x got=%08x/%08x/%08x/%08x\n",
                        draw,names[v.shape],v.first,v.count,y%(LONG_RECORDS ? 12 : 11),x,y,want[0],want[1],want[2],want[3],
                        got[0],got[1],got[2],got[3]);
                ++pixels;
            }
            padding(row+W*16,row+pitch);
        }
        padding(guard+H*pitch,stride);
        bad += wrong;
    }
    readback->Unmap(0,&none);
    }
    CloseHandle(event);
    require(pixels == passes*draws*W*H && guards == passes*readBytes - pixels*16,"incomplete reference check");
    if (bad || touched) {
        std::fprintf(stderr,"FAIL %s wrong_pixels=%u changed_guards=%u\n",PROBE,bad,touched);
        return 2;
    }
    std::printf("PASS %s draws=%u pixels=%u lanes=%u guards=%u\n",PROBE,passes*draws,pixels,4*pixels,guards);
    return 0;
}
