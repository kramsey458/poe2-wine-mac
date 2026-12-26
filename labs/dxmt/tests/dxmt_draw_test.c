/*
 * Offscreen D3D12 draw test for DXMT.
 *
 * Clears a 3016x1702 render target, draws one full-screen triangle whose pixel shader writes a
 * coordinate-derived pattern, copies the target to a readback buffer and compares every pixel.
 * Creates no window or swap chain, writes no files, and never falls back to a software adapter.
 *
 * Plain C on purpose: the C vtables in the mingw headers spell out the hidden return pointer of
 * struct-returning methods, which C++ calls built with mingw otherwise get wrong.
 */
#define COBJMACROS
#define INITGUID
#define WIDL_C_INLINE_WRAPPERS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <stdio.h>

#include "pattern.h"
#include "shaders.h"

#define FORMAT DXGI_FORMAT_R8G8B8A8_UNORM
#define GPU_TIMEOUT_MS 15000
#define GUARD_BYTES 4096

enum exit_code {
    EXIT_PASS = 0,
    EXIT_WRONG_PIXELS = 1,
    EXIT_API_FAILURE = 2,
    EXIT_NO_SHADER_COMPILER = 3,
    EXIT_GPU_TIMEOUT = 4,
    EXIT_NOT_DXMT = 5,
};

typedef HRESULT(WINAPI *create_factory_fn)(REFIID, void **);

static struct {
    create_factory_fn create_factory;
    PFN_D3D12_CREATE_DEVICE create_device;
    PFN_D3D12_SERIALIZE_ROOT_SIGNATURE serialize_root_signature;
    pD3DCompile compile;
} api;

/* Ends the process without releasing D3D objects: the GPU may still be using them after a failure, and
 * a problem in driver teardown must not replace the draw verdict. */
__attribute__((noreturn, format(printf, 3, 4)))
static void finish(enum exit_code code, const char *verdict, const char *format, ...)
{
    va_list args;
    printf("RESULT: %s: ", verdict);
    va_start(args, format);
    vprintf(format, args);
    va_end(args);
    printf("\nexit code: %d\n", code);
    fflush(stdout);
    ExitProcess(code);
}

/* Names each call before making it, so that a crash or hang inside the driver is attributable. */
static void step(const char *name)
{
    printf("step: %s\n", name);
    fflush(stdout);
}

static void check(HRESULT hr, const char *name)
{
    if (FAILED(hr))
        finish(EXIT_API_FAILURE, "FAIL", "%s returned 0x%08lx", name, (unsigned long)hr);
}

#define TRY(call_name, expression) (step(call_name), check((expression), call_name))

static HMODULE load(const char *dll, enum exit_code code, const char *verdict)
{
    HMODULE module;
    step(dll);
    module = LoadLibraryA(dll);
    if (!module)
        finish(code, verdict, "cannot load %s (error %lu)", dll, GetLastError());
    return module;
}

static void *symbol(HMODULE module, const char *name, enum exit_code code, const char *verdict)
{
    void *address = (void *)GetProcAddress(module, name);
    if (!address)
        finish(code, verdict, "missing export %s", name);
    return address;
}

/* Returns whether D3D12 is provided by DXMT. */
static BOOL load_api(BOOL allow_other_d3d12)
{
    HMODULE dxgi = load("dxgi.dll", EXIT_API_FAILURE, "FAIL");
    HMODULE d3d12 = load("d3d12.dll", EXIT_API_FAILURE, "FAIL");
    HMODULE compiler;
    BOOL is_dxmt;

    /* The host checks DXGI, D3D12 and Winemetal against this build and requires
     * a matching set of completed command timings before accepting a result. */
    is_dxmt = GetModuleHandleA("winemetal.dll") != NULL;
    printf("winemetal loaded: %s\n", is_dxmt ? "yes" : "no");
    if (!is_dxmt && !allow_other_d3d12)
        finish(EXIT_NOT_DXMT, "INCONCLUSIVE", "the loaded d3d12.dll is not DXMT, nothing was drawn");

    compiler = load("d3dcompiler_47.dll", EXIT_NO_SHADER_COMPILER, "INCONCLUSIVE");
    api.create_factory = (create_factory_fn)symbol(dxgi, "CreateDXGIFactory1", EXIT_API_FAILURE, "FAIL");
    api.create_device = (PFN_D3D12_CREATE_DEVICE)symbol(d3d12, "D3D12CreateDevice", EXIT_API_FAILURE, "FAIL");
    api.serialize_root_signature = (PFN_D3D12_SERIALIZE_ROOT_SIGNATURE)symbol(
        d3d12, "D3D12SerializeRootSignature", EXIT_API_FAILURE, "FAIL");
    api.compile = (pD3DCompile)symbol(compiler, "D3DCompile", EXIT_NO_SHADER_COMPILER, "INCONCLUSIVE");
    return is_dxmt;
}

static IDXGIAdapter1 *find_hardware_adapter(IDXGIFactory1 *factory)
{
    IDXGIAdapter1 *adapter;
    for (UINT i = 0; IDXGIFactory1_EnumAdapters1(factory, i, &adapter) == S_OK; i++) {
        DXGI_ADAPTER_DESC1 desc = {0};
        BOOL software;
        check(IDXGIAdapter1_GetDesc1(adapter, &desc), "IDXGIAdapter1::GetDesc1");
        /* 1414:008c is the Microsoft Basic Render Driver (WARP), which does not always set the flag. */
        software = (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) || (desc.VendorId == 0x1414 && desc.DeviceId == 0x8c);
        printf("adapter %u: %ls [%04x:%04x]%s\n", i, desc.Description, desc.VendorId, desc.DeviceId,
               software ? " software, skipped" : "");
        if (!software)
            return adapter;
        IDXGIAdapter1_Release(adapter);
    }
    finish(EXIT_API_FAILURE, "FAIL", "no hardware adapter");
}

static ID3DBlob *compile_shader(const char *source, size_t size, const char *entry, const char *target)
{
    ID3DBlob *code = NULL, *errors = NULL;
    HRESULT hr;
    step(target);
    hr = api.compile(source, size, NULL, NULL, NULL, entry, target, 0, 0, &code, &errors);
    if (errors) {
        printf("%s messages: %.*s\n", target, (int)ID3D10Blob_GetBufferSize(errors),
               (const char *)ID3D10Blob_GetBufferPointer(errors));
        ID3D10Blob_Release(errors);
    }
    if (FAILED(hr) || !code)
        finish(EXIT_NO_SHADER_COMPILER, "INCONCLUSIVE", "D3DCompile(%s) returned 0x%08lx, DXMT was not reached",
               target, (unsigned long)hr);
    printf("%s bytecode: %lu bytes\n", target, (unsigned long)ID3D10Blob_GetBufferSize(code));
    return code;
}

static ID3D12RootSignature *create_empty_root_signature(ID3D12Device *device)
{
    D3D12_ROOT_SIGNATURE_DESC desc = {0};
    ID3D12RootSignature *root_signature;
    ID3DBlob *blob = NULL, *errors = NULL;
    TRY("D3D12SerializeRootSignature",
        api.serialize_root_signature(&desc, D3D_ROOT_SIGNATURE_VERSION_1_0, &blob, &errors));
    TRY("CreateRootSignature",
        ID3D12Device_CreateRootSignature(device, 0, ID3D10Blob_GetBufferPointer(blob), ID3D10Blob_GetBufferSize(blob),
                                         &IID_ID3D12RootSignature, (void **)&root_signature));
    ID3D10Blob_Release(blob);
    return root_signature;
}

static ID3D12PipelineState *create_pipeline(ID3D12Device *device, ID3D12RootSignature *root_signature)
{
    ID3DBlob *vs = compile_shader(VERTEX_SHADER, sizeof(VERTEX_SHADER) - 1, "vs_main", "vs_5_0");
    ID3DBlob *ps = compile_shader(PIXEL_SHADER, sizeof(PIXEL_SHADER) - 1, "ps_main", "ps_5_0");
    ID3D12PipelineState *pipeline;
    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc = {
        .pRootSignature = root_signature,
        .VS = {ID3D10Blob_GetBufferPointer(vs), ID3D10Blob_GetBufferSize(vs)},
        .PS = {ID3D10Blob_GetBufferPointer(ps), ID3D10Blob_GetBufferSize(ps)},
        .BlendState.RenderTarget[0] =
            {
                .SrcBlend = D3D12_BLEND_ONE,
                .DestBlend = D3D12_BLEND_ZERO,
                .BlendOp = D3D12_BLEND_OP_ADD,
                .SrcBlendAlpha = D3D12_BLEND_ONE,
                .DestBlendAlpha = D3D12_BLEND_ZERO,
                .BlendOpAlpha = D3D12_BLEND_OP_ADD,
                .LogicOp = D3D12_LOGIC_OP_NOOP,
                .RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL,
            },
        .SampleMask = UINT_MAX,
        .RasterizerState =
            {.FillMode = D3D12_FILL_MODE_SOLID, .CullMode = D3D12_CULL_MODE_NONE, .DepthClipEnable = TRUE},
        .PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE,
        .NumRenderTargets = 1,
        .RTVFormats = {FORMAT},
        .SampleDesc = {1, 0},
    };
    TRY("CreateGraphicsPipelineState",
        ID3D12Device_CreateGraphicsPipelineState(device, &desc, &IID_ID3D12PipelineState, (void **)&pipeline));
    ID3D10Blob_Release(vs);
    ID3D10Blob_Release(ps);
    return pipeline;
}

static void transition(ID3D12GraphicsCommandList *list, ID3D12Resource *resource, D3D12_RESOURCE_STATES before,
                       D3D12_RESOURCE_STATES after)
{
    D3D12_RESOURCE_BARRIER barrier = {
        .Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION,
        .Transition = {resource, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after},
    };
    ID3D12GraphicsCommandList_ResourceBarrier(list, 1, &barrier);
}

static void print_edge_pixel(const BYTE *data, UINT row_pitch, UINT x, UINT y)
{
    UINT32 got;
    memcpy(&got, data + (size_t)y * row_pitch + (size_t)x * BYTES_PER_PIXEL, sizeof(got));
    printf("pixel (%4u,%4u): expected %08x got %08x\n", x, y, expected_pixel(x, y), got);
}

static void print_mismatches(const pixel_report *report)
{
    printf("mismatches: not written by copy %llu, clear color (draw missing) %llu, displaced %llu, "
           "off by one %llu, other %llu\n",
           (unsigned long long)report->unwritten, (unsigned long long)report->clear_color,
           (unsigned long long)report->displaced, (unsigned long long)report->off_by_one,
           (unsigned long long)report->other);
    printf("mismatch bounds: x %u..%u, y %u..%u\n", report->min_x, report->max_x, report->min_y, report->max_y);
    for (unsigned i = 0; i < report->sample_count; i++) {
        const pixel_sample *sample = &report->samples[i];
        UINT32 from_x, from_y;
        printf("  (%u,%u): expected %08x got %08x", sample->x, sample->y, sample->expected, sample->got);
        if (decode_pixel(sample->got, &from_x, &from_y))
            printf(" = pattern of (%u,%u)", from_x, from_y);
        printf("\n");
    }
}

#ifdef DO_PASSES
#include "passes.h"
#endif

int main(int argc, char **argv)
{
    static const FLOAT clear_color[4] = {0.0f, 0.0f, 1.0f, 1.0f}; /* CLEAR_PIXEL */
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    const D3D12_RECT scissor = {0, 0, TEST_WIDTH, TEST_HEIGHT};
    const D3D12_VIEWPORT viewport = {0.0f, 0.0f, TEST_WIDTH, TEST_HEIGHT, 0.0f, 1.0f};
    const D3D12_HEAP_PROPERTIES default_heap = {.Type = D3D12_HEAP_TYPE_DEFAULT};
    const D3D12_HEAP_PROPERTIES readback_heap = {.Type = D3D12_HEAP_TYPE_READBACK};
    const D3D12_COMMAND_QUEUE_DESC queue_desc = {.Type = D3D12_COMMAND_LIST_TYPE_DIRECT};
    const D3D12_DESCRIPTOR_HEAP_DESC rtv_heap_desc = {.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV, .NumDescriptors = 1};
    const D3D12_CLEAR_VALUE clear_value = {.Format = FORMAT, .Color = {0.0f, 0.0f, 1.0f, 1.0f}};
    const D3D12_RENDER_TARGET_VIEW_DESC rtv_desc = {.Format = FORMAT, .ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D};
    const D3D12_RESOURCE_DESC target_desc = {
        .Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D,
        .Width = TEST_WIDTH,
        .Height = TEST_HEIGHT,
        .DepthOrArraySize = 1,
        .MipLevels = 1,
        .Format = FORMAT,
        .SampleDesc = {1, 0},
        .Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET,
    };
    D3D12_RESOURCE_DESC buffer_desc = {
        .Dimension = D3D12_RESOURCE_DIMENSION_BUFFER,
        .Height = 1,
        .DepthOrArraySize = 1,
        .MipLevels = 1,
        .SampleDesc = {1, 0},
        .Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR,
    };
    BOOL allow_other_d3d12 = argc == 2 && !strcmp(argv[1], "--allow-non-dxmt");
    BOOL is_dxmt;
    IDXGIFactory1 *factory;
    IDXGIAdapter1 *adapter;
    ID3D12Device *device;
    ID3D12CommandQueue *queue;
    ID3D12DescriptorHeap *rtv_heap;
    ID3D12Resource *target, *readback;
    ID3D12RootSignature *root_signature;
    ID3D12PipelineState *pipeline;
    ID3D12CommandAllocator *allocator;
    ID3D12GraphicsCommandList *list;
    ID3D12Fence *fence;
    D3D12_CPU_DESCRIPTOR_HANDLE rtv;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT layout;
    UINT row_count, row_pitch;
    UINT64 row_bytes, total_bytes, image_bytes, padding_changed = 0, guard_changed;
    HANDLE event;
    void *mapped;
    const BYTE *pixels;
    pixel_report report;

    if (argc > 1 && !allow_other_d3d12) {
        printf("usage: dxmt_draw_test.exe [--allow-non-dxmt]\n");
        return EXIT_API_FAILURE;
    }
    printf("D3D12 draw test: %ux%u R8G8B8A8_UNORM, offscreen\n", TEST_WIDTH, TEST_HEIGHT);
    is_dxmt = load_api(allow_other_d3d12);

    /* Device and target */
    TRY("CreateDXGIFactory1", api.create_factory(&IID_IDXGIFactory1, (void **)&factory));
    adapter = find_hardware_adapter(factory);
    TRY("D3D12CreateDevice", api.create_device((IUnknown *)adapter, D3D_FEATURE_LEVEL_11_0, &IID_ID3D12Device,
                                               (void **)&device));
    TRY("CreateCommandQueue",
        ID3D12Device_CreateCommandQueue(device, &queue_desc, &IID_ID3D12CommandQueue, (void **)&queue));
    TRY("CreateDescriptorHeap(RTV)", ID3D12Device_CreateDescriptorHeap(device, &rtv_heap_desc,
                                                                       &IID_ID3D12DescriptorHeap, (void **)&rtv_heap));
    TRY("CreateCommittedResource(render target)",
        ID3D12Device_CreateCommittedResource(device, &default_heap, D3D12_HEAP_FLAG_NONE, &target_desc,
                                             D3D12_RESOURCE_STATE_COMMON, &clear_value, &IID_ID3D12Resource,
                                             (void **)&target));
    rtv = ID3D12DescriptorHeap_GetCPUDescriptorHandleForHeapStart(rtv_heap);
    ID3D12Device_CreateRenderTargetView(device, target, &rtv_desc, rtv);

    /* Readback buffer: the padded image, then a guard area nothing may write to */
    step("GetCopyableFootprints");
    ID3D12Device_GetCopyableFootprints(device, &target_desc, 0, 1, 0, &layout, &row_count, &row_bytes, &total_bytes);
    row_pitch = layout.Footprint.RowPitch;
    printf("readback layout: %llu bytes per row, row pitch %u (%lld padding), %u rows, %llu bytes\n",
           (unsigned long long)row_bytes, row_pitch, (long long)row_pitch - (long long)row_bytes, row_count,
           (unsigned long long)total_bytes);
    if (layout.Offset != 0 || layout.Footprint.Format != FORMAT || layout.Footprint.Width != TEST_WIDTH ||
        layout.Footprint.Height != TEST_HEIGHT || layout.Footprint.Depth != 1 || row_count != TEST_HEIGHT ||
        row_bytes != TEST_WIDTH * BYTES_PER_PIXEL || row_pitch < row_bytes ||
        row_pitch % D3D12_TEXTURE_DATA_PITCH_ALIGNMENT ||
        total_bytes != (UINT64)row_pitch * (TEST_HEIGHT - 1) + row_bytes)
        finish(EXIT_API_FAILURE, "FAIL", "GetCopyableFootprints returned an invalid layout");
    image_bytes = (UINT64)row_pitch * TEST_HEIGHT;
    buffer_desc.Width = image_bytes + GUARD_BYTES;
    TRY("CreateCommittedResource(readback)",
        ID3D12Device_CreateCommittedResource(device, &readback_heap, D3D12_HEAP_FLAG_NONE, &buffer_desc,
                                             D3D12_RESOURCE_STATE_COPY_DEST, NULL, &IID_ID3D12Resource,
                                             (void **)&readback));
    TRY("Map(fill sentinel)", ID3D12Resource_Map(readback, 0, &(D3D12_RANGE){0, 0}, &mapped));
    if (!mapped) finish(EXIT_API_FAILURE, "FAIL", "null buffer fill");
    memset(mapped, SENTINEL_BYTE, buffer_desc.Width);
    ID3D12Resource_Unmap(readback, 0, NULL);

    /* Pipeline */
    root_signature = create_empty_root_signature(device);
    pipeline = create_pipeline(device, root_signature);

#ifdef DO_PASSES
    run_passes(device, queue, pipeline, root_signature, target, rtv, &viewport, readback, layout, buffer_desc.Width, total_bytes);
#endif
    /* Record: clear, draw, copy */
    TRY("CreateCommandAllocator",
        ID3D12Device_CreateCommandAllocator(device, D3D12_COMMAND_LIST_TYPE_DIRECT, &IID_ID3D12CommandAllocator,
                                            (void **)&allocator));
    TRY("CreateCommandList",
        ID3D12Device_CreateCommandList(device, 0, D3D12_COMMAND_LIST_TYPE_DIRECT, allocator, pipeline,
                                       &IID_ID3D12GraphicsCommandList, (void **)&list));
    step("record commands");
    transition(list, target, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_RENDER_TARGET);
    ID3D12GraphicsCommandList_OMSetRenderTargets(list, 1, &rtv, FALSE, NULL);
    ID3D12GraphicsCommandList_ClearRenderTargetView(list, rtv, clear_color, 0, NULL);
    ID3D12GraphicsCommandList_SetGraphicsRootSignature(list, root_signature);
    ID3D12GraphicsCommandList_RSSetViewports(list, 1, &viewport);
    ID3D12GraphicsCommandList_RSSetScissorRects(list, 1, &scissor);
    ID3D12GraphicsCommandList_IASetPrimitiveTopology(list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ID3D12GraphicsCommandList_DrawInstanced(list, 3, 1, 0, 0);
    transition(list, target, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
    ID3D12GraphicsCommandList_CopyTextureRegion(
        list,
        &(D3D12_TEXTURE_COPY_LOCATION){
            .pResource = readback, .Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT, .PlacedFootprint = layout},
        0, 0, 0,
        &(D3D12_TEXTURE_COPY_LOCATION){
            .pResource = target, .Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX, .SubresourceIndex = 0},
        NULL);
    TRY("Close", ID3D12GraphicsCommandList_Close(list));

    /* Submit and wait */
    TRY("CreateFence",
        ID3D12Device_CreateFence(device, 0, D3D12_FENCE_FLAG_NONE, &IID_ID3D12Fence, (void **)&fence));
    event = CreateEventW(NULL, FALSE, FALSE, NULL);
    if (!event)
        finish(EXIT_API_FAILURE, "FAIL", "CreateEventW error %lu", GetLastError());
    step("ExecuteCommandLists");
    ID3D12CommandQueue_ExecuteCommandLists(queue, 1, (ID3D12CommandList **)&list);
    TRY("Signal", ID3D12CommandQueue_Signal(queue, fence, 1));
    TRY("SetEventOnCompletion", ID3D12Fence_SetEventOnCompletion(fence, 1, event));
    step("wait for GPU");
    DWORD waited = WaitForSingleObject(event, GPU_TIMEOUT_MS);
    if (waited != WAIT_OBJECT_0)
        finish(EXIT_GPU_TIMEOUT, "FAIL", "GPU event wait returned 0x%08lx", waited);
    check(ID3D12Device_GetDeviceRemovedReason(device), "GetDeviceRemovedReason");
    /* Decide on the fence value, not the event: a removed device reports UINT64_MAX. */
    if (ID3D12Fence_GetCompletedValue(fence) != 1)
        finish(EXIT_GPU_TIMEOUT, "FAIL", "GPU work did not finish within %u ms (fence value %llu)", GPU_TIMEOUT_MS,
               (unsigned long long)ID3D12Fence_GetCompletedValue(fence));

    /* Verify */
    TRY("Map(read back)", ID3D12Resource_Map(readback, 0, &(D3D12_RANGE){0, buffer_desc.Width}, &mapped));
    step("compare pixels");
    if (!mapped) finish(EXIT_API_FAILURE, "FAIL", "null buffer read");
    pixels = mapped;
    check_pixels(pixels, row_pitch, &report);
    for (UINT y = 0; y + 1 < TEST_HEIGHT; y++)
        padding_changed += count_changed_bytes(pixels + (size_t)y * row_pitch + row_bytes, row_pitch - row_bytes);
    guard_changed = count_changed_bytes(pixels + total_bytes, buffer_desc.Width - total_bytes);

    print_edge_pixel(pixels, row_pitch, 0, 0);
    print_edge_pixel(pixels, row_pitch, TEST_WIDTH - 1, 0);
    print_edge_pixel(pixels, row_pitch, 0, TEST_HEIGHT - 1);
    print_edge_pixel(pixels, row_pitch, TEST_WIDTH - 1, TEST_HEIGHT - 1);
    printf("pixels checked %llu, mismatched %llu (last column %llu, last row %llu)\n",
           (unsigned long long)report.checked, (unsigned long long)report.mismatched,
           (unsigned long long)report.last_column, (unsigned long long)report.last_row);
    printf("row padding bytes changed %llu (informational), guard bytes changed %llu\n",
           (unsigned long long)padding_changed, (unsigned long long)guard_changed);
    if (report.mismatched) {
        print_mismatches(&report);
        finish(EXIT_WRONG_PIXELS, "FAIL", "%llu of %llu pixels are wrong", (unsigned long long)report.mismatched,
               (unsigned long long)report.checked);
    }
    if (guard_changed)
        finish(EXIT_WRONG_PIXELS, "FAIL", "the copy wrote past the end of the image");

    ID3D12Resource_Unmap(readback, 0, &(D3D12_RANGE){0, 0});
    CloseHandle(event);
    ID3D12CommandQueue_Release(queue);
    ID3D12GraphicsCommandList_Release(list);
    ID3D12CommandAllocator_Release(allocator);
    ID3D12PipelineState_Release(pipeline);
    ID3D12RootSignature_Release(root_signature);
    ID3D12DescriptorHeap_Release(rtv_heap);
    ID3D12Resource_Release(target);
    ID3D12Resource_Release(readback);
    ID3D12Fence_Release(fence);
    ID3D12Device_Release(device);
    IDXGIAdapter1_Release(adapter);
    IDXGIFactory1_Release(factory);
    finish(EXIT_PASS, "PASS", "all %llu pixels match exactly%s", (unsigned long long)report.checked,
           is_dxmt ? " on DXMT" : ", but NOT on DXMT");
}
