/* Offline clear/load-action and OM binding tests. Build with -I <dxmt/tests>.
 * Share the hardware gate, C ABI wrappers, shaders and bounded fence wait. */
#define DO_PASSES
#define main dxmt_draw_reference_main
#include "dxmt_draw_test.c"
#undef main

enum test { SCISSOR, REPLACE_SLOT, SIBLINGS, SPLIT, ACQUIRE, ARRAY_SLICE, BARRIER_COPY, MRT, DEPTH, PREPASS, TEST_COUNT };
static const char *const test_name[] = {"scissor", "slot", "siblings", "split", "acquire", "array", "barrier", "mrt", "depth", "prepass"};
#if FILTER_TARGET == 3
enum { W = 385, H = 226, PITCH = 1792 };
#elif FILTER_TARGET == 2
enum { W = 377, H = 212, PITCH = 1536 };
#elif FILTER_TARGET == 1
enum { W = 188, H = 106, PITCH = 768 };
#else
enum { W = 79, H = 43, PITCH = 512 };
#endif
enum { STRIDE = H * PITCH + GUARD_BYTES, CAPACITY = 2 };
enum { A, B, ALIAS_A, ALIAS_B, MUTABLE, SLICE0, SLICE1, VIEW_COUNT };
enum shade { BLACK, BLUE, YELLOW, CYAN, RED, GREEN, COORDINATES };
static const uint32_t packed[] = {0xff000000, 0xffff0000, 0xff00ffff, 0xffffff00, 0xff0000ff, 0xff00ff00};
static const FLOAT colors[][4] = {{0,0,0,1}, {0,0,1,1}, {1,1,0,1}, {0,1,1,1}, {1,0,0,1}, {0,1,0,1}};
static const D3D12_RECT left = {3,5,32,38}, right = {32,5,74,38}, middle = {3,5,74,38}, full = {0,0,W,H};
static const D3D12_VIEWPORT viewport = {0,0,W,H,0,1};
static const D3D12_RANGE empty = {0,0}, whole = {0,CAPACITY * STRIDE};

static ID3D12Device *dev;
static ID3D12CommandAllocator *allocator;
static ID3D12GraphicsCommandList *cmd, *prefix;
static ID3D12Resource *a, *b, *array, *depth, *readback;
static D3D12_CPU_DESCRIPTOR_HANDLE rtv[VIEW_COUNT], dsv;
static ID3D12RootSignature *root;
static ID3D12PipelineState *basic, *dual, *ztest, *zonly;
static struct image { const char *name; enum shade background, l, r; } images[CAPACITY];
static UINT image_count;

static ID3D12Resource *resource(UINT layers, BOOL z)
{
    BOOL buffer = !layers;
    D3D12_HEAP_PROPERTIES heap = {.Type = buffer ? D3D12_HEAP_TYPE_READBACK : D3D12_HEAP_TYPE_DEFAULT,
                                  .CreationNodeMask = 1, .VisibleNodeMask = 1};
    D3D12_RESOURCE_DESC desc = {
        .Dimension = buffer ? D3D12_RESOURCE_DIMENSION_BUFFER : D3D12_RESOURCE_DIMENSION_TEXTURE2D,
        .Width = buffer ? whole.End : W, .Height = buffer ? 1 : H, .DepthOrArraySize = buffer ? 1 : layers,
        .MipLevels = 1, .Format = buffer ? DXGI_FORMAT_UNKNOWN : z ? DXGI_FORMAT_D32_FLOAT : FORMAT,
        .SampleDesc = {1,0}, .Layout = buffer ? D3D12_TEXTURE_LAYOUT_ROW_MAJOR : D3D12_TEXTURE_LAYOUT_UNKNOWN,
        .Flags = buffer ? D3D12_RESOURCE_FLAG_NONE : z ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL
                                                      : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET};
    ID3D12Resource *res;
    check(ID3D12Device_CreateCommittedResource(dev, &heap, D3D12_HEAP_FLAG_NONE, &desc,
          buffer ? D3D12_RESOURCE_STATE_COPY_DEST : z ? D3D12_RESOURCE_STATE_DEPTH_WRITE
                                                       : D3D12_RESOURCE_STATE_RENDER_TARGET,
          NULL, &IID_ID3D12Resource, (void **)&res), "CreateCommittedResource");
    return res;
}

static void view(UINT slot, ID3D12Resource *res)
{
    D3D12_RENDER_TARGET_VIEW_DESC desc = {.Format = FORMAT, .ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D};
    if (res == array) {
        desc.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2DARRAY;
        desc.Texture2DArray.FirstArraySlice = slot - SLICE0;
        desc.Texture2DArray.ArraySize = 1;
    }
    ID3D12Device_CreateRenderTargetView(dev, res, &desc, rtv[slot]);
}

static ID3D12PipelineState *pipeline(UINT outputs)
{
    static const char mrt[] =
        "struct Pair {float4 a:SV_Target0;float4 b:SV_Target1;};"
        "Pair ps_main(){Pair p;p.a=float4(1,0,0,1);p.b=float4(0,1,0,1);return p;}";
    const char *source = outputs == 2 ? mrt : PIXEL_SHADER;
    ID3DBlob *vs = compile_shader(VERTEX_SHADER, sizeof(VERTEX_SHADER)-1, "vs_main", "vs_5_0");
    ID3DBlob *ps = outputs ? compile_shader(source, strlen(source), "ps_main", "ps_5_0") : NULL;
    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc = {
        .pRootSignature = root, .VS = {ID3D10Blob_GetBufferPointer(vs), ID3D10Blob_GetBufferSize(vs)},
        .BlendState.RenderTarget[0] = {.SrcBlend = D3D12_BLEND_ONE, .DestBlend = D3D12_BLEND_ZERO,
            .BlendOp = D3D12_BLEND_OP_ADD, .SrcBlendAlpha = D3D12_BLEND_ONE, .DestBlendAlpha = D3D12_BLEND_ZERO,
            .BlendOpAlpha = D3D12_BLEND_OP_ADD, .LogicOp = D3D12_LOGIC_OP_NOOP,
            .RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL},
        .SampleMask = UINT_MAX, .RasterizerState = {.FillMode = D3D12_FILL_MODE_SOLID,
            .CullMode = D3D12_CULL_MODE_NONE, .DepthClipEnable = TRUE},
        .DepthStencilState = {.DepthEnable = outputs < 2, .DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL,
                              .DepthFunc = D3D12_COMPARISON_FUNC_GREATER},
        .PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE, .NumRenderTargets = outputs,
        .DSVFormat = outputs < 2 ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_UNKNOWN, .SampleDesc = {1,0}};
    for (UINT i = 0; i < outputs; ++i) desc.RTVFormats[i] = FORMAT;
    if (ps) desc.PS = (D3D12_SHADER_BYTECODE){ID3D10Blob_GetBufferPointer(ps), ID3D10Blob_GetBufferSize(ps)};
    ID3D12PipelineState *pso;
    check(ID3D12Device_CreateGraphicsPipelineState(dev, &desc, &IID_ID3D12PipelineState, (void **)&pso), "PSO");
    if (ps) ID3D10Blob_Release(ps);
    ID3D10Blob_Release(vs);
    return pso;
}

static void begin(ID3D12PipelineState *pso)
{
    check(ID3D12Device_CreateCommandList(dev, 0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator, pso,
          &IID_ID3D12GraphicsCommandList, (void **)&cmd), "CreateCommandList");
    if (!pso) return;
    ID3D12GraphicsCommandList_SetGraphicsRootSignature(cmd, root);
    ID3D12GraphicsCommandList_RSSetViewports(cmd, 1, &viewport);
    ID3D12GraphicsCommandList_IASetPrimitiveTopology(cmd, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
}

static void bind_one(UINT slot, BOOL z)
{
    ID3D12GraphicsCommandList_OMSetRenderTargets(cmd, 1, &rtv[slot], FALSE, z ? &dsv : NULL);
}

static void clear(UINT slot, enum shade c)
{
    ID3D12GraphicsCommandList_ClearRenderTargetView(cmd, rtv[slot], colors[c], 0, NULL);
}

static void clear_z(FLOAT value)
{
    ID3D12GraphicsCommandList_ClearDepthStencilView(cmd, dsv, D3D12_CLEAR_FLAG_DEPTH, value, 0, 0, NULL);
}

static void draw(D3D12_RECT rect)
{
    ID3D12GraphicsCommandList_RSSetScissorRects(cmd, 1, &rect);
    ID3D12GraphicsCommandList_DrawInstanced(cmd, 3, 1, 0, 0);
}

static void capture(ID3D12Resource *target, UINT layer, struct image expected)
{
    if (image_count >= CAPACITY) finish(EXIT_API_FAILURE, "FAIL", "too many images");
    D3D12_TEXTURE_COPY_LOCATION dst = {.pResource = readback, .Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT,
        .PlacedFootprint = {.Offset = image_count * STRIDE, .Footprint = {FORMAT, W, H, 1, PITCH}}};
    D3D12_TEXTURE_COPY_LOCATION src = {.pResource = target, .Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX,
                                       .SubresourceIndex = layer};
    transition(cmd, target, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
    ID3D12GraphicsCommandList_CopyTextureRegion(cmd, &dst, 0,0,0, &src, NULL);
    transition(cmd, target, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
    images[image_count++] = expected;
}

static void record(enum test which)
{
    image_count = 0;
    begin(which == MRT ? dual : which == DEPTH ? ztest : which == PREPASS ? zonly : basic);
    switch (which) {
    case SCISSOR:
        bind_one(A, FALSE);
        clear(A, RED);
        draw(full);
        clear(A, GREEN);
        clear(ALIAS_A, BLUE);
        draw(left);
        bind_one(A, FALSE);
        draw(right);
        capture(a, 0, (struct image){"last-clear", BLUE, COORDINATES, COORDINATES});
        break;
    case REPLACE_SLOT:
        clear(B, BLUE);
        bind_one(MUTABLE, FALSE);
        clear(MUTABLE, YELLOW);
        view(MUTABLE, b); /* Prior OM and clear each consumed the original descriptor. */
        draw(left);
        bind_one(MUTABLE, FALSE); /* Same handle now denotes B. */
        draw(right);
        capture(a, 0, (struct image){"old-view", YELLOW, COORDINATES, YELLOW});
        capture(b, 0, (struct image){"new-view", BLUE, BLUE, COORDINATES});
        break;
    case SIBLINGS:
    case SPLIT:
    case ACQUIRE:
        clear(A, BLUE);
        bind_one(A, FALSE);
        draw(left);
        if (which == ACQUIRE)
            transition(cmd, a, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_GENERIC_READ);
        check(ID3D12GraphicsCommandList_Close(cmd), "Close first sibling");
        prefix = cmd;
        begin(basic);
        if (which == ACQUIRE)
            transition(cmd, a, D3D12_RESOURCE_STATE_GENERIC_READ, D3D12_RESOURCE_STATE_RENDER_TARGET);
        if (which == SPLIT) {
            transition(cmd, a, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
            transition(cmd, a, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
        }
        bind_one(A, FALSE);
        draw(right);
        capture(a, 0, (struct image){"sibling-scissors", BLUE, COORDINATES, COORDINATES});
        break;
    case ARRAY_SLICE:
        bind_one(SLICE1, FALSE);
        clear(SLICE0, RED);
        clear(SLICE1, BLUE);
        draw(right);
        clear(SLICE0, GREEN); /* Same resource, different layer. Preserve the blue background on slice 1. */
        draw(left);
        bind_one(SLICE0, FALSE);
        draw(left);
        capture(array, 0, (struct image){"slice0", GREEN, COORDINATES, GREEN});
        capture(array, 1, (struct image){"slice1", BLUE, COORDINATES, COORDINATES});
        break;
    case BARRIER_COPY:
        bind_one(A, FALSE);
        clear(A, CYAN);
        capture(a, 0, (struct image){"before-draw", CYAN, CYAN, CYAN});
        draw(right);
        capture(a, 0, (struct image){"after-draw", CYAN, CYAN, COORDINATES});
        break;
    case MRT: {
        /* Alias descriptors across calls, never two simultaneous writes to one subresource. */
        const D3D12_CPU_DESCRIPTOR_HANDLE reverse[] = {rtv[B], rtv[A]};
        ID3D12GraphicsCommandList_OMSetRenderTargets(cmd, 2, &rtv[ALIAS_A], TRUE, NULL);
        clear(B, GREEN);
        clear(A, YELLOW);
        clear(B, BLUE);
        draw(left);
        ID3D12GraphicsCommandList_OMSetRenderTargets(cmd, 2, reverse, FALSE, NULL);
        draw(right);
        capture(a, 0, (struct image){"targetA", YELLOW, RED, GREEN});
        capture(b, 0, (struct image){"targetB", BLUE, GREEN, RED});
        break;
    }
    case DEPTH:
        bind_one(A, TRUE);
        clear(A, YELLOW);
        clear_z(.75f);
        clear_z(.25f);
        draw(left); /* VS z=.5 passes GREATER. Depth-only clear must preserve this color. */
        clear_z(.75f);
        draw(right); /* Fails. */
        capture(a, 0, (struct image){"reject", YELLOW, COORDINATES, YELLOW});
        clear_z(.25f);
        draw(right); /* Passes. */
        capture(a, 0, (struct image){"accept", YELLOW, COORDINATES, COORDINATES});
        break;
    case PREPASS:
        clear(A, CYAN);
        ID3D12GraphicsCommandList_OMSetRenderTargets(cmd, 0, NULL, FALSE, &dsv);
        clear_z(.75f);
        clear_z(.25f);
        draw(left); /* No pixel shader or RTV. Write .5 on the left only. */
        ID3D12GraphicsCommandList_SetPipelineState(cmd, ztest);
        bind_one(A, TRUE);
        draw(middle); /* Equal on the left, greater on the right. */
        capture(a, 0, (struct image){"prepass", CYAN, CYAN, COORDINATES});
        break;
    default: finish(EXIT_API_FAILURE, "FAIL", "unknown case");
    }
    check(ID3D12GraphicsCommandList_Close(cmd), "Close");
}

static void *map_buffer(const D3D12_RANGE *range)
{
    void *mapped = NULL;
    check(ID3D12Resource_Map(readback, 0, range, &mapped), "Map");
    if (!mapped) finish(EXIT_API_FAILURE, "FAIL", "null readback");
    return mapped;
}

static UINT verify(const char *name, UINT run)
{
    const BYTE *data = map_buffer(&whole);
    UINT total = 0;
    for (UINT i = 0; i < image_count; ++i) {
        struct image expected = images[i];
        const BYTE *base = data + i * STRIDE;
        UINT errors = 0;
        for (UINT y = 0; y < H; ++y) {
            for (UINT x = 0; x < W; ++x) {
                enum shade s = expected.background;
                if (x >= 3 && x < 74 && y >= 5 && y < 38) s = x < 32 ? expected.l : expected.r;
                uint32_t got, want = s == COORDINATES ? expected_pixel(x,y) : packed[s];
                memcpy(&got, base + y * PITCH + x * 4, 4);
                if (got != want && errors++ < 3)
                    printf("%s %s (%u,%u) expected=%08x got=%08x\n", name, expected.name, x, y, want, got);
            }
        }
        UINT guard = (UINT)count_changed_bytes(base + H * PITCH, GUARD_BYTES);
        total += errors + guard;
        printf("%s run=%u image=%s pixels=%u mismatched=%u guard_changed=%u\n",
               name, run, expected.name, W*H, errors, guard);
    }
    ID3D12Resource_Unmap(readback, 0, &empty);
    return total;
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    int first = 0, end = TEST_COUNT;
    if (argc > 1) {
        while (first < end && strcmp(argv[1], test_name[first])) ++first;
        if (argc != 2 || first == end)
            finish(EXIT_API_FAILURE, "FAIL", "usage: clear_cases.exe [scissor|slot|siblings|split|acquire|array|barrier|mrt|depth|prepass]");
        end = first + 1;
    }
    load_api(FALSE);
    IDXGIFactory1 *factory;
    check(api.create_factory(&IID_IDXGIFactory1, (void **)&factory), "CreateDXGIFactory1");
    IDXGIAdapter1 *adapter = find_hardware_adapter(factory);
    check(api.create_device((IUnknown *)adapter, D3D_FEATURE_LEVEL_11_0, &IID_ID3D12Device, (void **)&dev), "Device");
    ID3D12CommandQueue *queue;
    ID3D12Fence *fence;
    HANDLE event = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (!event) finish(EXIT_API_FAILURE, "FAIL", "CreateEventW");
    check(ID3D12Device_CreateCommandQueue(dev, &(D3D12_COMMAND_QUEUE_DESC){.Type = D3D12_COMMAND_LIST_TYPE_DIRECT},
          &IID_ID3D12CommandQueue, (void **)&queue), "CreateCommandQueue");
    check(ID3D12Device_CreateCommandAllocator(dev, D3D12_COMMAND_LIST_TYPE_DIRECT,
          &IID_ID3D12CommandAllocator, (void **)&allocator), "CreateCommandAllocator");
    check(ID3D12Device_CreateFence(dev, 0, D3D12_FENCE_FLAG_NONE, &IID_ID3D12Fence, (void **)&fence), "CreateFence");
    ID3D12DescriptorHeap *rtvs, *dsvs = NULL;
    D3D12_DESCRIPTOR_HEAP_DESC hd = {.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV, .NumDescriptors = VIEW_COUNT};
    check(ID3D12Device_CreateDescriptorHeap(dev, &hd, &IID_ID3D12DescriptorHeap, (void **)&rtvs), "RTV heap");
    for (UINT i = 0; i < VIEW_COUNT; ++i) {
        rtv[i] = ID3D12DescriptorHeap_GetCPUDescriptorHandleForHeapStart(rtvs);
        rtv[i].ptr += i * ID3D12Device_GetDescriptorHandleIncrementSize(dev, hd.Type);
    }
    a = resource(1, FALSE);
    b = resource(1, FALSE);
    readback = resource(0, FALSE);
    view(A, a);
    view(B, b);
    view(ALIAS_A, a);
    view(ALIAS_B, b);
    view(MUTABLE, a);
    if (first <= ARRAY_SLICE && end > ARRAY_SLICE) {
        array = resource(2, FALSE);
        view(SLICE0, array);
        view(SLICE1, array);
    }
    if (end > DEPTH) {
        hd = (D3D12_DESCRIPTOR_HEAP_DESC){.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV, .NumDescriptors = 1};
        check(ID3D12Device_CreateDescriptorHeap(dev, &hd, &IID_ID3D12DescriptorHeap, (void **)&dsvs), "DSV heap");
        dsv = ID3D12DescriptorHeap_GetCPUDescriptorHandleForHeapStart(dsvs);
        depth = resource(1, TRUE);
        D3D12_DEPTH_STENCIL_VIEW_DESC desc = {.Format = DXGI_FORMAT_D32_FLOAT, .ViewDimension = D3D12_DSV_DIMENSION_TEXTURE2D};
        ID3D12Device_CreateDepthStencilView(dev, depth, &desc, dsv);
    }
    root = create_empty_root_signature(dev);
    if (first < MRT) basic = create_pipeline(dev, root);
    if (first <= MRT && end > MRT) dual = pipeline(2);
    if (depth) ztest = pipeline(1);
    if (end > PREPASS) zonly = pipeline(0);

    /* Execute a separate list before each run so stale texture contents cannot pass a replay. */
    begin(NULL);
    clear(A, BLACK);
    clear(B, BLACK);
    if (array) { clear(SLICE0, BLACK); clear(SLICE1, BLACK); }
    if (depth) clear_z(1);
    check(ID3D12GraphicsCommandList_Close(cmd), "Close reset");
    ID3D12GraphicsCommandList *reset = cmd;
    UINT failed = 0, checked = 0, ticket = 0;
    for (int i = first; i < end; ++i) {
        step(test_name[i]);
        record(i);
        for (UINT run = 1; run <= 2; ++run) {
            memset(map_buffer(&empty), SENTINEL_BYTE, whole.End);
            ID3D12Resource_Unmap(readback, 0, &whole);
            execute(queue, reset);
            if (prefix) {
                ID3D12CommandList *lists[] = {(ID3D12CommandList *)prefix, (ID3D12CommandList *)cmd};
                ID3D12CommandQueue_ExecuteCommandLists(queue, 2, lists);
            } else execute(queue, cmd);
            await_gpu(dev, queue, fence, event, ++ticket);
            failed += verify(test_name[i], run);
            checked += image_count * W * H;
        }
        ID3D12GraphicsCommandList_Release(cmd);
        if (prefix) {
            ID3D12GraphicsCommandList_Release(prefix);
            prefix = NULL;
        }
    }
    CloseHandle(event);
    if (failed) finish(EXIT_WRONG_PIXELS, "FAIL", "%u wrong pixels or guard bytes", failed);
    ID3D12CommandQueue_Release(queue);
    ID3D12GraphicsCommandList_Release(reset);
    ID3D12CommandAllocator_Release(allocator);
    ID3D12Fence_Release(fence);
    if (basic) ID3D12PipelineState_Release(basic);
    if (dual) ID3D12PipelineState_Release(dual);
    if (ztest) ID3D12PipelineState_Release(ztest);
    if (zonly) ID3D12PipelineState_Release(zonly);
    ID3D12RootSignature_Release(root);
    if (dsvs) ID3D12DescriptorHeap_Release(dsvs);
    ID3D12DescriptorHeap_Release(rtvs);
    ID3D12Resource_Release(readback);
    ID3D12Resource_Release(a);
    ID3D12Resource_Release(b);
    if (array) ID3D12Resource_Release(array);
    if (depth) ID3D12Resource_Release(depth);
    ID3D12Device_Release(dev);
    IDXGIAdapter1_Release(adapter);
    IDXGIFactory1_Release(factory);
    finish(EXIT_PASS, "PASS", "clear_cases cases=%d executions=%u pixels=%u", end-first, ticket, checked);
}
