// SPDX-License-Identifier: LGPL-2.1-or-later
// CPU descriptor lifetime timings, followed by two small offscreen SM5 checks.
// At most one large CBV/SRV/UAV heap is live. Timed heaps never reach a queue.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using Microsoft::WRL::ComPtr;
using Heap = ComPtr<ID3D12DescriptorHeap>;
using Resource = ComPtr<ID3D12Resource>;
using Tick = long long;
constexpr auto Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;

static void check(bool ok, const char *what, unsigned code = 0) {
    if (!ok) {
        std::fprintf(stderr, "FAIL heaps %s %08x\n", what, code);
        std::exit(1);
    }
}
#define OK(expr) do { HRESULT hr_ = (expr); check(SUCCEEDED(hr_), #expr, unsigned(hr_)); } while (0)
static Tick tick() {
    LARGE_INTEGER t{};
    check(QueryPerformanceCounter(&t) != 0, "counter");
    return t.QuadPart;
}

constexpr unsigned Small = 65536, Large = 1000000, Rounds = 6, Modes = 8;
constexpr unsigned Chunk = 256, Words = 128, Bytes = Words * 4, Guard = 8;
constexpr unsigned Clear = 0x312afb48;
using Data = std::array<unsigned, Words>;
static Data tags() {
    Data result;
    for (unsigned j = 0; j < Words; ++j) result[j] = 0x162c005bu + j * 593u;
    return result;
}
static Data expected(unsigned cb) {
    Data source = tags(), out = source;
    std::fill(out.begin() + Guard, out.end() - Guard, Clear);
    std::copy_n(source.begin() + 64 * cb, 4, out.begin() + Guard);
    return out;
}
static unsigned treatment(unsigned round, unsigned position) {
    const unsigned slot = round & 1 ? Modes - 1 - position : position;
    return slot ^ (round / 2);
}
// Each sparse run touches four separated 64-entry regions including both ends.
// Dense runs copy up to 256 descriptors per API call, including a short tail.
template<class F> static void visit(unsigned n, bool dense, F apply) {
    if (dense) {
        for (unsigned i = 0; i < n; i += Chunk) apply(i, std::min(Chunk, n - i));
    } else {
        for (unsigned i = 0; i < 4; ++i) apply(i * ((n - 64) / 64) / 3 * 64, 64);
    }
}

struct Sample {
    Tick create, first, rewrite, opposite, release;
};

struct Probe {
    ComPtr<ID3D12Device> device;
    Resource upload;
    Heap seed;
    UINT stride;
    D3D12_CONSTANT_BUFFER_VIEW_DESC cb[2]{};
    D3D12_SHADER_RESOURCE_VIEW_DESC nullView{};
    D3D12_CPU_DESCRIPTOR_HANDLE seedBase{};
    Probe() {
        ComPtr<IDXGIFactory1> factory;
        ComPtr<IDXGIAdapter1> adapter;
        OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
        OK(factory->EnumAdapters1(0, &adapter));
        DXGI_ADAPTER_DESC1 info{};
        OK(adapter->GetDesc1(&info));
        check(!(info.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) && !(info.VendorId == 0x1414 && info.DeviceId == 0x8c),
              "hardware adapter");
        OK(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
        stride = device->GetDescriptorHandleIncrementSize(Type);
        check(stride > 0, "stride");
        upload = buffer(D3D12_HEAP_TYPE_UPLOAD);
        D3D12_RANGE none{};
        void *memory = nullptr;
        OK(upload->Map(0, &none, &memory));
        check(memory != nullptr, "upload map");
        auto values = tags();
        std::memcpy(memory, values.data(), Bytes);
        upload->Unmap(0, nullptr);
        auto address = upload->GetGPUVirtualAddress();
        check(address && address % 256 == 0, "upload alignment");
        cb[0] = {address, 256};
        cb[1] = {address + 256, 256};
        nullView.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
        nullView.Format = DXGI_FORMAT_R32_UINT;
        nullView.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        nullView.Buffer.NumElements = 4;
        // Two complementary templates. The final three slots are reserved for the proof.
        seed = heap(2 * Chunk + 3, false);
        seedBase = seed->GetCPUDescriptorHandleForHeapStart();
        fill(seedBase, Chunk, false, 0);
        fill(offset(seedBase, Chunk), Chunk, false, 1);
    }
    Resource buffer(D3D12_HEAP_TYPE type) {
        D3D12_RESOURCE_DESC r{};
        r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        r.Width = Bytes;
        r.Height = r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
        if (type == D3D12_HEAP_TYPE_DEFAULT) r.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        D3D12_HEAP_PROPERTIES props{};
        props.Type = type;
        props.CreationNodeMask = props.VisibleNodeMask = 1;
        Resource result;
        auto state = type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ : D3D12_RESOURCE_STATE_COPY_DEST;
        OK(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &r, state, nullptr, IID_PPV_ARGS(&result)));
        return result;
    }
    template<class Handle> Handle offset(Handle h, UINT i) const {
        h.ptr += UINT64(i) * stride;
        return h;
    }
    Heap heap(UINT count, bool visible) {
        D3D12_DESCRIPTOR_HEAP_DESC h{Type, count, visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE :
                                                           D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
        Heap result;
        OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&result)));
        return result;
    }
    void fill(D3D12_CPU_DESCRIPTOR_HANDLE base, UINT count, bool copy, unsigned pattern) {
        if (copy) {
            device->CopyDescriptorsSimple(count, base, offset(seedBase, Chunk * pattern), Type);
            return;
        }
        for (UINT j = 0; j < count; ++j) {
            if ((j ^ pattern) & 1) device->CreateShaderResourceView(nullptr, &nullView, base);
            else device->CreateConstantBufferView(&cb[pattern], base);
            base.ptr += stride;
        }
    }
    Sample measure(unsigned n, unsigned mode) {
        const bool visible = mode & 1, dense = mode & 2, copy = mode & 4;
        auto start = tick();
        Heap h = heap(n, visible);
        auto created = tick();
        auto base = h->GetCPUDescriptorHandleForHeapStart();
        check(base.ptr != 0 && h->GetDesc().NumDescriptors == n, "heap");
        auto pass = [&](bool fromSeed, unsigned pattern) {
            visit(n, dense, [&](unsigned i, unsigned len) { fill(offset(base, i), len, fromSeed, pattern); });
        };
        auto a = tick();
        pass(copy, 0);
        auto b = tick();
        pass(copy, 1);
        auto c = tick();
        pass(!copy, 0);
        auto d = tick();
        auto refs = h.Detach()->Release();
        auto end = tick();
        check(refs == 0, "timed heap retained");
        check(end >= d && d >= c && c >= b && b >= a && a >= created && created >= start, "clock order");
        return {created - start, b - a, c - b, d - c, end - d};
    }
    void verify(unsigned n, bool largeVisible) {
        auto result = buffer(D3D12_HEAP_TYPE_DEFAULT);
        auto readback = buffer(D3D12_HEAP_TYPE_READBACK);
        auto cpu = heap(largeVisible ? 3 : n, false);
        auto gpu = heap(largeVisible ? n : 3, true);
        auto staging = offset(cpu->GetCPUDescriptorHandleForHeapStart(), largeVisible ? 0 : n - 3);
        auto live = offset(gpu->GetCPUDescriptorHandleForHeapStart(), largeVisible ? n - 3 : 0);
        auto table = offset(gpu->GetGPUDescriptorHandleForHeapStart(), largeVisible ? n - 3 : 0);
        auto source = offset(seedBase, 2 * Chunk);
        // Replace opposite types on both heaps, including the very last slot.
        fill(staging, 3, false, 1);
        fill(live, 3, false, 1);
        device->CreateConstantBufferView(&cb[largeVisible], source);
        device->CreateShaderResourceView(nullptr, &nullView, offset(source, 1));
        D3D12_UNORDERED_ACCESS_VIEW_DESC uav{};
        uav.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
        uav.Format = DXGI_FORMAT_R32_UINT;
        uav.Buffer.FirstElement = Guard;
        uav.Buffer.NumElements = Words - 2 * Guard;
        device->CreateUnorderedAccessView(result.Get(), nullptr, &uav, offset(source, 2));
        device->CopyDescriptorsSimple(3, staging, source, Type);
        device->CopyDescriptorsSimple(3, live, staging, Type);

        // A clear checks the CPU shadow and range. A dispatch checks the
        // GPU-visible CBV and UAV. Never sample an unbound or null resource.
        const char cs[] = R"(
          cbuffer Test : register(b0) { uint4 marker; };
          RWBuffer<uint> sink : register(u0);
          [numthreads(1,1,1)]
          void main() {
            sink[0] = marker.x;
            sink[1] = marker.y;
            sink[2] = marker.z;
            sink[3] = marker.w;
          })";
        ComPtr<ID3DBlob> shader, blob;
        OK(D3DCompile(cs, sizeof(cs) - 1, nullptr, nullptr, nullptr, "main", "cs_5_0",
                      D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &shader, nullptr));
        D3D12_DESCRIPTOR_RANGE ranges[]{{D3D12_DESCRIPTOR_RANGE_TYPE_CBV, 1, 0, 0, 0},
                                        {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 0}};
        D3D12_ROOT_PARAMETER params[2]{};
        for (unsigned i = 0; i < 2; ++i) {
            params[i].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
            params[i].DescriptorTable = {1, &ranges[i]};
        }
        D3D12_ROOT_SIGNATURE_DESC signature{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
        OK(D3D12SerializeRootSignature(&signature, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
        ComPtr<ID3D12RootSignature> root;
        OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
        D3D12_COMPUTE_PIPELINE_STATE_DESC ps{};
        ps.pRootSignature = root.Get();
        ps.CS = {shader->GetBufferPointer(), shader->GetBufferSize()};
        ComPtr<ID3D12PipelineState> pso;
        OK(device->CreateComputePipelineState(&ps, IID_PPV_ARGS(&pso)));
        ComPtr<ID3D12CommandQueue> queue;
        ComPtr<ID3D12CommandAllocator> alloc;
        ComPtr<ID3D12GraphicsCommandList> cmd;
        ComPtr<ID3D12Fence> fence;
        D3D12_COMMAND_QUEUE_DESC q{};
        q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
        OK(device->CreateCommandAllocator(q.Type, IID_PPV_ARGS(&alloc)));
        OK(device->CreateCommandList(0, q.Type, alloc.Get(), nullptr, IID_PPV_ARGS(&cmd)));
        OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
        auto transition = [&](D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
            D3D12_RESOURCE_BARRIER bar{};
            bar.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
            bar.Transition = {result.Get(), 0, a, b};
            cmd->ResourceBarrier(1, &bar);
        };
        cmd->CopyBufferRegion(result.Get(), 0, upload.Get(), 0, Bytes);
        transition(D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        ID3D12DescriptorHeap *heaps[]{gpu.Get()};
        cmd->SetDescriptorHeaps(1, heaps);
        const UINT clear[]{Clear, Clear, Clear, Clear};
        cmd->ClearUnorderedAccessViewUint(offset(table, 2), offset(staging, 2), result.Get(), clear, 0, nullptr);
        D3D12_RESOURCE_BARRIER order{};
        order.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
        order.UAV.pResource = result.Get();
        cmd->ResourceBarrier(1, &order);
        cmd->SetPipelineState(pso.Get());
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetComputeRootDescriptorTable(0, table);
        cmd->SetComputeRootDescriptorTable(1, offset(table, 2));
        cmd->Dispatch(1, 1, 1);
        transition(D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
        cmd->CopyBufferRegion(readback.Get(), 0, result.Get(), 0, Bytes);
        OK(cmd->Close());
        HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        check(event != nullptr, "event");
        ID3D12CommandList *lists[]{cmd.Get()};
        queue->ExecuteCommandLists(1, lists);
        OK(queue->Signal(fence.Get(), 1));
        OK(fence->SetEventOnCompletion(1, event));
        check(WaitForSingleObject(event, 15000) == WAIT_OBJECT_0 && fence->GetCompletedValue() == 1, "fence");
        CloseHandle(event);
        OK(device->GetDeviceRemovedReason());
        D3D12_RANGE all{0, Bytes}, none{};
        void *data = nullptr;
        OK(readback->Map(0, &all, &data));
        check(data != nullptr, "readback");
        auto want = expected(largeVisible);
        auto got = static_cast<const unsigned *>(data);
        for (unsigned i = 0; i < Words; ++i) {
            if (got[i] != want[i]) {
                std::fprintf(stderr, "FAIL heaps n=%u visible=%u word=%u want=%08x got=%08x\n",
                             n, unsigned(largeVisible), i, want[i], got[i]);
                std::exit(1);
            }
        }
        readback->Unmap(0, &none);
        // Retire the non-owning reference in the seed before releasing the resource.
        device->CreateShaderResourceView(nullptr, &nullView, offset(source, 2));
    }
};

int main(int argc, char **argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    check(argc == 2 && (!std::strcmp(argv[1], "65536") || !std::strcmp(argv[1], "1000000")), "size");
    const unsigned n = argv[1][0] == '6' ? Small : Large;
    LARGE_INTEGER hz{};
    check(QueryPerformanceFrequency(&hz) && hz.QuadPart > 0, "frequency");
    Probe p;
    Sample rows[Rounds][Modes]{};
    for (unsigned r = 0; r < Rounds; ++r)
        for (unsigned pos = 0; pos < Modes; ++pos) {
            unsigned mode = treatment(r, pos);
            rows[r][mode] = p.measure(n, mode);
        }
    p.verify(n, false);
    p.verify(n, true);
    for (unsigned r = 0; r < Rounds; ++r)
        for (unsigned mode = 0; mode < Modes; ++mode) {
            auto s = rows[r][mode];
            std::printf("HEAPROW %u %u %u %u %u %u %lld %lld %lld %lld %lld\n",
                        n, r, mode & 1, mode >> 1 & 1, mode >> 2, (mode & 2) ? n : Chunk,
                        s.create, s.first, s.rewrite, s.opposite, s.release);
        }
    std::printf("HEAPOK %u %lld %u %u %u\n", n, hz.QuadPart, Rounds * Modes, 2, 2 * Words);
    return 0;
}
