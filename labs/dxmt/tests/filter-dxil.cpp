// Real offscreen DX12 post-processing test. Input and CPU oracle are integer
// multiples of 1/2048 so that all results are exactly representable in RGBA16F.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <dxgi1_4.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

using Microsoft::WRL::ComPtr;
using Res = ComPtr<ID3D12Resource>;
using List = ID3D12GraphicsCommandList;
constexpr UINT W = 3016, H = 1702, guard = 4096;
constexpr auto format = DXGI_FORMAT_R16G16B16A16_FLOAT;

[[noreturn]] static void fail(const char *what, HRESULT hr) {
    std::fprintf(stderr, "FAIL %s %08lx\n", what, (unsigned long)hr);
    std::exit(1);
}
#define OK(x) do { HRESULT hr_ = (x); if (hr_ != S_OK) fail(#x,hr_); } while(0)
static void require(bool ok, const char *where) { if (!ok) fail(where, E_FAIL); }

static void barrier(List *list, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER op = {};
    op.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    op.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    list->ResourceBarrier(1, &op);
}

static UINT value(UINT x, UINT y, UINT chan) {
    switch(chan) {
    case 0: return (x * 37 + y * 11) & 255;
    case 1: return (x ^ (y * 15)) & 255;
    case 2: return ((x / 103) + (y / 24)) & 255;
    default: return (x + y) % 3 == 0 ? 255u : 16u;
    }
}
static uint16_t half_bits(UINT n) {
    if (!n) return 0;
    const auto b = 31u - __builtin_clz(n);
    return uint16_t(((b + 4u) << 10) | (((n << 10) >> b) & 1023u));
}

#ifdef DXIL_SWITCH
#include "switchA.dxil.h"
#elif defined(USE_DXIL)
#include "filter.dxil.h"
#else
static const char program[] = R"SHADER(
Texture2D<float4> inputImage : register(t0);
RWTexture2D<float4> outputImage : register(u0);
[numthreads(TX,TY,1)]
void main(uint3 id : SV_DispatchThreadID) {
    if (id.x >= 3016 || id.y >= 1702) return;
    int x = (int)id.x, y = (int)id.y;
    float4 c = inputImage.Load(int3(x,y,0)) * 4.0;
    c += inputImage.Load(int3(max(x-1,0),y,0));
    c += inputImage.Load(int3(min(x+1,3015),y,0));
    c += inputImage.Load(int3(x,max(y-1,0),0));
    c += inputImage.Load(int3(x,min(y+1,1701),0));
    outputImage[id.xy] = c * 0.125;
}
)SHADER";
#endif
struct Test {
    ComPtr<ID3D12Device4> dev;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<List> cmd;
    ComPtr<ID3D12Fence> fence;
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12DescriptorHeap> heap;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT layout = {};
    UINT64 bytes = 0;
    Res upload, input, output, readback;
    HANDLE done = nullptr;
    UINT64 ticket = 0;
    ~Test() { if (done) CloseHandle(done); }
    void setup();
    void initialize();
    void run(UINT tx, UINT ty);
    void submit();
    void verify();
    Res create(D3D12_HEAP_TYPE kind, const D3D12_RESOURCE_DESC &desc, D3D12_RESOURCE_STATES initial) {
        D3D12_HEAP_PROPERTIES props = {};
        props.Type = kind;
        props.CreationNodeMask = props.VisibleNodeMask = 1;
        Res res;
        OK(dev->CreateCommittedResource1(&props, D3D12_HEAP_FLAG_NONE, &desc, initial,
                                         nullptr, nullptr, IID_PPV_ARGS(&res)));
        return res;
    }
};
void Test::setup() {
    ComPtr<IDXGIFactory1> factory;
    ComPtr<IDXGIAdapter1> adapter;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    OK(factory->EnumAdapters1(0, &adapter));
    DXGI_ADAPTER_DESC1 info{};
    OK(adapter->GetDesc1(&info));
    std::printf("GPU %ls\n", info.Description);
    require(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE), "hardware adapter");
    OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&dev)));
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    OK(dev->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(dev->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&alloc)));
    OK(dev->CreateCommandList1(0, q.Type, D3D12_COMMAND_LIST_FLAG_NONE, IID_PPV_ARGS(&cmd)));
    OK(dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    require(done, "event");
    D3D12_RESOURCE_DESC tex{};
    tex.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    tex.Width = W; tex.Height = H; tex.DepthOrArraySize = tex.MipLevels = 1;
    tex.SampleDesc.Count = 1; tex.Format = format;
    input = create(D3D12_HEAP_TYPE_DEFAULT, tex, D3D12_RESOURCE_STATE_COPY_DEST);
    tex.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS | D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    output = create(D3D12_HEAP_TYPE_DEFAULT, tex, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    UINT rows = 0;
    UINT64 rowBytes = 0;
    dev->GetCopyableFootprints(&tex, 0, 1, 0, &layout, &rows, &rowBytes, &bytes);
    UINT pitch = layout.Footprint.RowPitch;
    require(rows == H && rowBytes == W*8 && pitch >= rowBytes && pitch <= W*8 + 255 &&
        pitch % 256 == 0 && !layout.Offset && layout.Footprint.Format == format &&
        layout.Footprint.Width == W && layout.Footprint.Height == H && layout.Footprint.Depth == 1 &&
        bytes == UINT64(H-1)*pitch + rowBytes, "copy footprint");
    D3D12_RESOURCE_DESC buf{};
    buf.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    buf.Width = bytes + guard; buf.Height = buf.DepthOrArraySize = buf.MipLevels = 1;
    buf.SampleDesc.Count = 1; buf.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    upload = create(D3D12_HEAP_TYPE_UPLOAD, buf, D3D12_RESOURCE_STATE_GENERIC_READ);
    readback = create(D3D12_HEAP_TYPE_READBACK, buf, D3D12_RESOURCE_STATE_COPY_DEST);
    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    h.NumDescriptors = 2;
    h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(dev->CreateDescriptorHeap(&h, IID_PPV_ARGS(&heap)));
    D3D12_CPU_DESCRIPTOR_HANDLE desc = heap->GetCPUDescriptorHandleForHeapStart();
    D3D12_SHADER_RESOURCE_VIEW_DESC srv{};
    srv.Format = format;
    srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
    srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    srv.Texture2D.MipLevels = 1;
    dev->CreateShaderResourceView(input.Get(), &srv, desc);
    desc.ptr += dev->GetDescriptorHandleIncrementSize(h.Type);
    D3D12_UNORDERED_ACCESS_VIEW_DESC uav{};
    uav.Format = format; uav.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
    dev->CreateUnorderedAccessView(output.Get(), nullptr, &uav, desc);
    D3D12_DESCRIPTOR_RANGE ranges[] = {{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0},
                                       {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 1}};
    D3D12_ROOT_PARAMETER p = {};
    p.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    p.DescriptorTable = {2, ranges}; p.ShaderVisibility = D3D12_SHADER_VISIBILITY_ALL;
    D3D12_ROOT_SIGNATURE_DESC rs = {};
    rs.NumParameters = 1; rs.pParameters = &p;
    ComPtr<ID3DBlob> blob, errors;
    OK(D3D12SerializeRootSignature(&rs, D3D_ROOT_SIGNATURE_VERSION_1_0, &blob, &errors));
    OK(dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
}

void Test::submit() {
    OK(cmd->Close());
    ID3D12CommandList *list = cmd.Get();
    queue->ExecuteCommandLists(1, &list);
    OK(queue->Signal(fence.Get(), ++ticket));
    OK(fence->SetEventOnCompletion(ticket, done));
    require(WaitForSingleObject(done, 15000)==WAIT_OBJECT_0 && fence->GetCompletedValue() == ticket, "GPU timeout");
    OK(dev->GetDeviceRemovedReason());
}

static D3D12_TEXTURE_COPY_LOCATION gpu_location(ID3D12Resource *r) {
    D3D12_TEXTURE_COPY_LOCATION loc{};
    loc.pResource = r; loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    return loc;
}

static D3D12_TEXTURE_COPY_LOCATION host_location(ID3D12Resource *r, D3D12_PLACED_SUBRESOURCE_FOOTPRINT l) {
    D3D12_TEXTURE_COPY_LOCATION loc{};
    loc.pResource = r; loc.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    loc.PlacedFootprint = l;
    return loc;
}
void Test::initialize() {
    void *data = nullptr;
    D3D12_RANGE none = {};
    OK(upload->Map(0,&none,&data));
    require(data, "upload map");
    std::memset(data, 0x62, bytes+guard);
    auto pitch = layout.Footprint.RowPitch;
    for (UINT y=0; y<H; y++) {
        auto row = reinterpret_cast<uint16_t *>(static_cast<unsigned char *>(data) + y*pitch);
        for (UINT x=0; x<W; x++)
            for (UINT c=0; c<4; c++)
                row[4*x+c] = half_bits(8*value(x,y,c));
    }
    upload->Unmap(0,nullptr);
    OK(cmd->Reset(alloc.Get(), nullptr));
    auto src = host_location(upload.Get(),layout);
    auto dst = gpu_location(input.Get());
    cmd->CopyTextureRegion(&dst,0,0,0,&src,nullptr);
    barrier(cmd.Get(),input.Get(),D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
    submit();
}

void Test::verify() {
    void *data=nullptr;
    D3D12_RANGE all = {0, SIZE_T(bytes+guard)};
    OK(readback->Map(0,&all,&data));
    require(data,"readback map");
    auto raw = static_cast<unsigned char *>(data);
    unsigned wrong = 0,changed = 0;
    for (UINT y=0; y<H; y++) {
        auto row = reinterpret_cast<const uint16_t *>(raw + y*layout.Footprint.RowPitch);
        for (UINT x=0; x<W; x++) {
            for (UINT c=0; c<4; c++) {
#ifdef DXIL_SWITCH
                unsigned n = value(x,y,c);
                switch (x & 31) {
                    case 0: case 6: case 13: case 19: break;
                    case 1: case 5: n += value(x ? x-1 : x,y,c); break;
                    case 2: n += value(x,std::min(y+1,H-1),c); break;
                    default: n += value(std::min(x+1,W-1),y,c); break;
                }
                n *= 4;
#else
                const auto n = 4 * value(x,y,c) + value(x ? x-1 : x,y,c) + value(std::min(x+1,W-1),y,c)
                               + value(x,y ? y-1 : y,c) + value(x,std::min(y+1,H-1),c);
#endif
                if (row[4*x+c] != half_bits(n)) {
                    if (wrong++ < 3)
                        std::printf("pixel (%u,%u) lane %u expected %04x got %04x\n",
                                    x,y,c,half_bits(n),row[4*x+c]);
                }
            }
        }
    }
    for (unsigned i=0; i<guard; ++i) if (raw[bytes+i] != 0xcd) ++changed;
    D3D12_RANGE none = {};
    readback->Unmap(0,&none);
    std::printf("RGBA16F channels=%u wrong=%u guard_changes=%u\n", W*H*4,wrong,changed);
    require(!wrong && !changed, "pixel comparison");
}

void Test::run(UINT tx, UINT ty) {
    std::printf("compute %u x %u\n", tx, ty);
    D3D12_COMPUTE_PIPELINE_STATE_DESC desc{};
    desc.pRootSignature = root.Get();
#if defined(USE_DXIL) || defined(DXIL_SWITCH)
    require((tx==8 && ty==8) || (tx==16 && ty==8) || (tx==32 && ty==4), "group size");
    if (tx==8) desc.CS = {code8, sizeof(code8)};
    if (tx==16) desc.CS = {code16, sizeof(code16)};
    if (tx==32) desc.CS = {code32, sizeof(code32)};
#else
    ComPtr<ID3DBlob> code, messages;
    char sx[12], sy[12];
    std::snprintf(sx,sizeof(sx),"%u",tx);
    std::snprintf(sy,sizeof(sy),"%u",ty);
    const D3D_SHADER_MACRO macros[] = {{"TX",sx},{"TY",sy},{nullptr,nullptr}};
    HRESULT hr = D3DCompile(program,sizeof(program)-1,"filter.hlsl",macros,nullptr,
                             "main","cs_5_0",D3DCOMPILE_OPTIMIZATION_LEVEL3,0,&code,&messages);
    if (messages) std::printf("%.*s\n",int(messages->GetBufferSize()),(char *)messages->GetBufferPointer());
    OK(hr);
    desc.CS = {code->GetBufferPointer(),code->GetBufferSize()};
#endif
    ComPtr<ID3D12PipelineState> pso;
    OK(dev->CreateComputePipelineState(&desc,IID_PPV_ARGS(&pso)));
    void *data = nullptr;
    D3D12_RANGE none{};
    OK(readback->Map(0,&none,&data));
    require(data,"guard map");
    std::memset(data,0xcd,bytes+guard);
    readback->Unmap(0,nullptr);

    // Poison the actual output texture with the unfiltered pattern between variants.
    OK(alloc->Reset());
    OK(cmd->Reset(alloc.Get(),nullptr));
    barrier(cmd.Get(),output.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_DEST);
    auto src = host_location(upload.Get(),layout);
    auto dst = gpu_location(output.Get());
    cmd->CopyTextureRegion(&dst,0,0,0,&src,nullptr);
    barrier(cmd.Get(),output.Get(),D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    submit();

    for (UINT i=0; i<24; ++i) {
        OK(alloc->Reset());
        OK(cmd->Reset(alloc.Get(),pso.Get()));
        ID3D12DescriptorHeap *heaps[] = {heap.Get()};
        cmd->SetDescriptorHeaps(1,heaps);
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetComputeRootDescriptorTable(0,heap->GetGPUDescriptorHandleForHeapStart());
        cmd->Dispatch((W+tx-1)/tx,(H+ty-1)/ty,1);
        D3D12_RESOURCE_BARRIER order{};
        order.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
        order.UAV.pResource = output.Get();
        cmd->ResourceBarrier(1,&order);
        submit();
    }
    OK(alloc->Reset());
    OK(cmd->Reset(alloc.Get(),nullptr));
    barrier(cmd.Get(),output.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_SOURCE);
    src = gpu_location(output.Get());
    dst = host_location(readback.Get(),layout);
    cmd->CopyTextureRegion(&dst,0,0,0,&src,nullptr);
    barrier(cmd.Get(),output.Get(),D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    submit();
    verify();
}
int main() {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    setvbuf(stdout,nullptr,_IONBF,0);
    Test test;
    test.setup();
    test.initialize();
    test.run(8,8);
    test.run(16,8);
    test.run(32,4);
    std::puts("PASS compute");
}
