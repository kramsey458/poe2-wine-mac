/* GPU pass cost on one real 3016 x 1702 target.  Four command lists,
 * one fence per round. Execute each once before reusing it. Keep readback
 * out of the GPU intervals. We check each list separately before timing. */
enum { CASES = 4, ROUNDS = 64, SLICES = 8 };
static const char *const names[CASES] = {"single", "clear8", "rebind8", "strips8"};

static void verify_sample(ID3D12Resource *readback, UINT pitch, UINT64 size, UINT64 used, UINT which)
{
    void *view = NULL;
    check(ID3D12Resource_Map(readback, 0, &(D3D12_RANGE){0, (SIZE_T)size}, &view), "Map verified output");
    if (!view) finish(EXIT_API_FAILURE, "FAIL", "null buffer");
    unsigned touched = 0;
    const BYTE *buf = view;
    for (UINT y = 0; y < TEST_HEIGHT; ++y) {
        const uint32_t *row = (const uint32_t *)(buf + y * pitch);
        for (UINT x = 0; x < TEST_WIDTH; ++x) {
            uint32_t expected = x < 11 + which * 7 ? CLEAR_PIXEL : expected_pixel(x, y);
            if (expected != row[x]) {
                if (touched++ < 2) printf("%s mismatch (%u,%u) got %08x expected %08x\n",
                                           names[which], x, y, row[x], expected);
            }
        }
    }
    UINT64 guard = count_changed_bytes(buf + used, size - used);
    ID3D12Resource_Unmap(readback, 0, &(D3D12_RANGE){0, 0});
    if (touched || guard)
        finish(EXIT_WRONG_PIXELS, "FAIL", "%s %u pixels wrong, %llu guard bytes", names[which], touched, guard);
    printf("PASS %s image %u guard=%llu\n", names[which], TEST_WIDTH*TEST_HEIGHT, size-used);
}

static void await_gpu(ID3D12Device *device, ID3D12CommandQueue *queue,
                      ID3D12Fence *fence, HANDLE event, UINT64 tag)
{
    check(ID3D12CommandQueue_Signal(queue, fence, tag), "Signal");
    check(ID3D12Fence_SetEventOnCompletion(fence, tag, event), "SetEventOnCompletion");
    if (WaitForSingleObject(event, GPU_TIMEOUT_MS) != WAIT_OBJECT_0 ||
        ID3D12Fence_GetCompletedValue(fence) != tag)
        finish(EXIT_GPU_TIMEOUT, "FAIL", "GPU event %llu", tag);
    check(ID3D12Device_GetDeviceRemovedReason(device), "GetDeviceRemovedReason");
}

static void execute(ID3D12CommandQueue *queue, ID3D12GraphicsCommandList *list)
{
    ID3D12CommandList *base = (ID3D12CommandList *)list;
    ID3D12CommandQueue_ExecuteCommandLists(queue, 1, &base);
}

static void run_passes(ID3D12Device *device, ID3D12CommandQueue *queue, ID3D12PipelineState *pso,
                       ID3D12RootSignature *root, ID3D12Resource *target, D3D12_CPU_DESCRIPTOR_HANDLE rtv,
                       const D3D12_VIEWPORT *viewport, ID3D12Resource *readback,
                       D3D12_PLACED_SUBRESOURCE_FOOTPRINT layout, UINT64 size, UINT64 used)
{
    ID3D12GraphicsCommandList *lists[CASES+1];
    ID3D12CommandAllocator *allocator;
    ID3D12Fence *fence;
    HANDLE event = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (!event) finish(EXIT_API_FAILURE, "FAIL", "CreateEventW");
    check(ID3D12Device_CreateFence(device, 0, D3D12_FENCE_FLAG_NONE, &IID_ID3D12Fence, (void **)&fence), "Fence");
    check(ID3D12Device_CreateCommandAllocator(device, D3D12_COMMAND_LIST_TYPE_DIRECT,
          &IID_ID3D12CommandAllocator, (void **)&allocator), "CreateCommandAllocator");
    ID3DBlob *blob = NULL;
    HRESULT cached = ID3D12PipelineState_GetCachedBlob(pso, &blob);
    if (blob) ID3D10Blob_Release(blob);
    printf("GetCachedBlob: 0x%08lx\n", cached);
    for (UINT i = 0; i <= CASES; i++) {
        check(ID3D12Device_CreateCommandList(device, 0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator,
              i == CASES ? NULL : pso, &IID_ID3D12GraphicsCommandList, (void **)&lists[i]), "CreateCommandList");
        ID3D12GraphicsCommandList *list = lists[i];
        if (i == CASES) {
            transition(list, target, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_COPY_SOURCE);
            ID3D12GraphicsCommandList_CopyTextureRegion(list, &(D3D12_TEXTURE_COPY_LOCATION){
                .pResource = readback, .Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT,
                .PlacedFootprint = layout}, 0, 0, 0, &(D3D12_TEXTURE_COPY_LOCATION){
                .pResource = target, .Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX}, NULL);
            transition(list, target, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_COMMON);
        } else {
            ID3D12GraphicsCommandList_SetMarker(list, 0, names[i], (UINT)strlen(names[i]));
            transition(list, target, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_RENDER_TARGET);
            ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, root);
            ID3D12GraphicsCommandList_RSSetViewports(list, 1, viewport);
            ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
            const UINT off = 11 + i * 7;
            const UINT width = TEST_WIDTH - off;
            for (UINT j = 0; j < (i ? SLICES : 1); ++j) {
                if (!j || i == 2)
                    ID3D12GraphicsCommandList_OMSetRenderTargets(list, 1, &rtv, FALSE, NULL);
                if (!j || i == 1) {
                    const FLOAT rgba[4] = { i == 1 && j + 1 < SLICES ? 1.f : 0.f, 0.f, 1.f, 1.f };
                    ID3D12GraphicsCommandList_ClearRenderTargetView(list, rtv, rgba, 0, NULL);
                }
                D3D12_RECT r = {off, 0, TEST_WIDTH, TEST_HEIGHT};
                if (i >= 2) {
                    r.left = off + j * width / SLICES;
                    r.right = off + (j+1) * width / SLICES;
                }
                ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &r);
                ID3D12GraphicsCommandList_DrawInstanced(list, 3, 1, 0, 0);
            }
            transition(list, target, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COMMON);
        }
        check(ID3D12GraphicsCommandList_Close(list), "Close");
    }
    UINT64 ticket = 0;
    for (UINT i = 0; i < CASES; ++i) {
        execute(queue, lists[i]);
        execute(queue, lists[CASES]);
        await_gpu(device, queue, fence, event, ++ticket);
        verify_sample(readback, layout.Footprint.RowPitch, size, used, i);
    }
    for (UINT r = 0; r < ROUNDS; ++r) {
        for (UINT i = 0; i < CASES; ++i) execute(queue, lists[(i + r) % CASES]);
        await_gpu(device, queue, fence, event, ++ticket);
    }
    /* Replaying must give the same image. Copy the final target, don't redraw. */
    execute(queue, lists[CASES]);
    await_gpu(device, queue, fence, event, ++ticket);
    verify_sample(readback, layout.Footprint.RowPitch, size, used, (ROUNDS + CASES - 2) % CASES);
    ID3D12CommandQueue_Release(queue);
    for (UINT i = 0; i <= CASES; ++i) ID3D12GraphicsCommandList_Release(lists[i]);
    ID3D12CommandAllocator_Release(allocator);
    ID3D12Fence_Release(fence);
    CloseHandle(event);
    finish(EXIT_PASS, "PASS", "%u rounds x %u variants", ROUNDS, CASES);
}
