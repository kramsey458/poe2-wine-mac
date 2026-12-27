// Inputs for the near-zero read probe. Except in the first round every buffer
// ends with its last record, so the bytes behind it are the first that a wrong
// read returns or a wrong write changes. Included by groups.cpp only.
#pragma once
static_assert(sizeof(Input) >= 65536 && (5+29+3)*2048 <= 131072);
enum Round { Loose, Committed, Placed, Written, Rounds };
constexpr const char *roundNames[]{"loose","committed","placed","written"};
struct NearInputs {
    static constexpr UINT count = draws*4, side = 128;
    static constexpr UINT64 slot = 131072, block = 65536;
    ID3D12Device *d;
    ID3D12Resource *upload;
    ComPtr<ID3D12CommandQueue> queues[3]; // Direct, compute and copy.
    ComPtr<ID3D12Fence> fence;
    UINT64 value = 0;
    HANDLE event = CreateEventW(nullptr,FALSE,FALSE,nullptr);
    ComPtr<ID3D12Resource> buffers[count];

    static UINT words(UINT i) {
        const auto v = viewSet(i/4);
        return v.length[i%4] ? (v.first + v.length[i%4])*rowWords[i%4] : 0;
    }
    template <class F> void run(UINT queue, F record) {
        constexpr D3D12_COMMAND_LIST_TYPE types[]{D3D12_COMMAND_LIST_TYPE_DIRECT,D3D12_COMMAND_LIST_TYPE_COMPUTE,
                                                  D3D12_COMMAND_LIST_TYPE_COPY};
        ComPtr<ID3D12CommandAllocator> alloc;
        ComPtr<ID3D12GraphicsCommandList> cmd;
        if (!queues[queue]) {
            D3D12_COMMAND_QUEUE_DESC q{};
            q.Type = types[queue];
            OK(d->CreateCommandQueue(&q,IID_PPV_ARGS(&queues[queue])));
        }
        OK(d->CreateCommandAllocator(types[queue],IID_PPV_ARGS(&alloc)));
        OK(d->CreateCommandList(0,types[queue],alloc.Get(),nullptr,IID_PPV_ARGS(&cmd)));
        record(cmd.Get());
        OK(cmd->Close());
        ID3D12CommandList *batch[]{cmd.Get()};
        queues[queue]->ExecuteCommandLists(1,batch);
        OK(queues[queue]->Signal(fence.Get(),++value));
        OK(fence->SetEventOnCompletion(value,event));
        require(WaitForSingleObject(event,15000) == WAIT_OBJECT_0,"input completion (15s limit)");
    }
    static D3D12_RESOURCE_DESC buffer(UINT64 bytes, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
        D3D12_RESOURCE_DESC r{};
        r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        r.Width = bytes;
        r.Height = r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
        r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        r.Flags = flags;
        return r;
    }
    // Overlapping resources fill the whole heap with nonzero bytes first.
    void place() {
        const UINT64 bytes = count*slot;
        D3D12_HEAP_DESC hd{};
        hd.SizeInBytes = bytes;
        hd.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
        ComPtr<ID3D12Heap> heap;
        OK(d->CreateHeap(&hd,IID_PPV_ARGS(&heap)));
        require(heap->GetDesc().SizeInBytes == bytes,"heap size changed");
        auto put = [&](UINT64 offset, const D3D12_RESOURCE_DESC &desc, D3D12_RESOURCE_STATES state) {
            ComPtr<ID3D12Resource> r;
            OK(d->CreatePlacedResource(heap.Get(),offset,&desc,state,nullptr,IID_PPV_ARGS(&r)));
            return r;
        };
        // The driver's own bytes must stay out of reach for every resource.
        const auto small = buffer(256), large = buffer(bytes + 1);
        ComPtr<ID3D12Resource> none;
        require(FAILED(d->CreatePlacedResource(heap.Get(),bytes,&small,D3D12_RESOURCE_STATE_COMMON,nullptr,
                                               IID_PPV_ARGS(&none))) &&
                FAILED(d->CreatePlacedResource(heap.Get(),0,&large,D3D12_RESOURCE_STATE_COMMON,nullptr,
                                               IID_PPV_ARGS(&none))),"resource placed past the heap");
        D3D12_RESOURCE_DESC image{};
        image.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        image.Width = image.Height = side;
        image.DepthOrArraySize = image.MipLevels = image.SampleDesc.Count = 1;
        image.Format = format;
        image.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        const auto need = d->GetResourceAllocationInfo(0,1,&image);
        require(need.SizeInBytes <= bytes,"texture size");
        auto all = put(0,buffer(bytes),D3D12_RESOURCE_STATE_COMMON);
        auto last = put((bytes - need.SizeInBytes) & ~(need.Alignment - 1),image,D3D12_RESOURCE_STATE_RENDER_TARGET);
        run(2,[&](auto *cmd) {
            for (UINT64 at = 0; at < bytes; at += block) cmd->CopyBufferRegion(all.Get(),at,upload,0,block);
        });
        ComPtr<ID3D12DescriptorHeap> targets;
        D3D12_DESCRIPTOR_HEAP_DESC td{};
        td.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
        td.NumDescriptors = 1;
        OK(d->CreateDescriptorHeap(&td,IID_PPV_ARGS(&targets)));
        const auto rtv = targets->GetCPUDescriptorHandleForHeapStart();
        d->CreateRenderTargetView(last.Get(),nullptr,rtv);
        run(0,[&](auto *cmd) {
            D3D12_RESOURCE_BARRIER b{};
            b.Type = D3D12_RESOURCE_BARRIER_TYPE_ALIASING;
            b.Aliasing = {all.Get(),last.Get()};
            cmd->ResourceBarrier(1,&b);
            const FLOAT ones[]{85,85,85,85};
            cmd->ClearRenderTargetView(rtv,ones,0,nullptr);
        });
        for (UINT i = 0; i < count; ++i)
            if (words(i)) buffers[i] = put(i*slot,buffer(words(i)*4),D3D12_RESOURCE_STATE_COMMON);
    }
    // Store far past the end of every buffer through a view with correct
    // bounds, and clear each buffer up to its last word.
    void scribble() {
        constexpr char code[] =
            "RWStructuredBuffer<uint> u:register(u0); cbuffer C:register(b0) { uint n; };"
            "[numthreads(64,1,1)] void main(uint id:SV_DispatchThreadID) { u[n+id]=0xdeadbeef; u[id]=~0u; }";
        ComPtr<ID3DBlob> cs, errors, blob;
        OK(D3DCompile(code,sizeof(code)-1,nullptr,nullptr,nullptr,"main","cs_5_0",0,0,&cs,&errors));
        D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_UAV,1,0,0,0};
        D3D12_ROOT_PARAMETER params[2]{};
        params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        params[0].Constants = {0,0,1};
        params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        params[1].DescriptorTable = {1,&range};
        const D3D12_ROOT_SIGNATURE_DESC signature{2,params,0,nullptr,D3D12_ROOT_SIGNATURE_FLAG_NONE};
        ComPtr<ID3D12RootSignature> root;
        ComPtr<ID3D12PipelineState> pso;
        OK(D3D12SerializeRootSignature(&signature,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
        OK(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));
        D3D12_COMPUTE_PIPELINE_STATE_DESC p{};
        p.pRootSignature = root.Get();
        p.CS = {cs->GetBufferPointer(),cs->GetBufferSize()};
        OK(d->CreateComputePipelineState(&p,IID_PPV_ARGS(&pso)));
        D3D12_DESCRIPTOR_HEAP_DESC hd{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV,count,
                                      D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE,0};
        ComPtr<ID3D12DescriptorHeap> heap, staging;
        OK(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&heap)));
        hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
        OK(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&staging)));
        const UINT inc = d->GetDescriptorHandleIncrementSize(hd.Type);
        auto at = [&](ID3D12DescriptorHeap *h, UINT i) {
            auto handle = h->GetCPUDescriptorHandleForHeapStart();
            handle.ptr += i*inc;
            return handle;
        };
        run(1,[&](auto *cmd) {
            ID3D12DescriptorHeap *heaps[]{heap.Get()};
            cmd->SetDescriptorHeaps(1,heaps);
            cmd->SetComputeRootSignature(root.Get());
            cmd->SetPipelineState(pso.Get());
            for (UINT i = 0; i < count; ++i) {
                if (!words(i)) continue;
                D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
                u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
                u.Buffer.NumElements = words(i);
                u.Buffer.StructureByteStride = 4;
                d->CreateUnorderedAccessView(buffers[i].Get(),nullptr,&u,at(heap.Get(),i));
                d->CreateUnorderedAccessView(buffers[i].Get(),nullptr,&u,at(staging.Get(),i));
                auto gpu = heap->GetGPUDescriptorHandleForHeapStart();
                gpu.ptr += i*inc;
                const UINT ones[]{~0u,~0u,~0u,~0u};
                cmd->ClearUnorderedAccessViewUint(gpu,at(staging.Get(),i),buffers[i].Get(),ones,0,nullptr);
                cmd->SetComputeRoot32BitConstant(0,words(i),0);
                cmd->SetComputeRootDescriptorTable(1,gpu);
                cmd->Dispatch((words(i) + 2048/4 + 256)/64 + 1,1,1);
            }
        });
    }
    // Copy the current records on a separate queue. The upload buffer already
    // holds them for the first round.
    void fill(Round round) {
        if (round == Loose) return;
        run(2,[&](auto *cmd) {
            for (UINT i = 0; i < count; ++i)
                if (words(i)) cmd->CopyBufferRegion(buffers[i].Get(),0,upload,0,words(i)*4);
        });
    }
    void make(Round round) {
        for (auto &b : buffers) b.Reset();
        if (round == Loose) return;
        if (round == Placed) return place();
        D3D12_HEAP_PROPERTIES hp{};
        hp.Type = D3D12_HEAP_TYPE_DEFAULT;
        const auto flags = round == Written ? D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS : D3D12_RESOURCE_FLAG_NONE;
        for (UINT i = 0; i < count; ++i) {
            if (!words(i)) continue;
            const auto desc = buffer(words(i)*4,flags);
            OK(d->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&desc,D3D12_RESOURCE_STATE_COMMON,nullptr,
                                          IID_PPV_ARGS(&buffers[i])));
            require(buffers[i]->GetDesc().Width == desc.Width,"buffer size changed");
        }
        if (round == Written) scribble();
    }
    ID3D12Resource *source(Round round, UINT draw, UINT index) const {
        return round == Loose ? upload : buffers[draw*4 + index].Get();
    }
    NearInputs(ID3D12Device *device, ID3D12Resource *input) : d(device), upload(input) {
        OK(d->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
        require(event != nullptr,"CreateEventW");
    }
    ~NearInputs() { CloseHandle(event); }
};
