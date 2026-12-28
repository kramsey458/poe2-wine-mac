// SPDX-License-Identifier: LGPL-2.1-or-later
// Counts samples of an invented scene whose covered areas are known exactly.
#define main check58_main
#include "check58.m"
#undef main

enum { C_FRAMES = 24, C_MANY = 12, C_AREA = 640 * 400 };
static struct target c_color, c_depth, c_many;
static obj_handle_t c_pso[4], c_wide, c_result, c_arguments;
static uint64_t *c_seen;

static void area(unsigned w, unsigned h) {
  struct WMTScissorRect *r = calloc(1, sizeof(*r));
  *r = (struct WMTScissorRect){.x = 7, .y = 3, .width = w, .height = h};
  PUSH(wmtcmd_render_setscissorrects, WMTRenderCommandSetScissorRects, .rect_count = 1, .scissor_rects = {.ptr = r});
}
static void expect(unsigned frame, unsigned pass, unsigned entry, uint64_t samples) {
  printf("COVER %u %u %u %llu\n", frame, pass, entry, (unsigned long long)samples);
}
// A pass per frame changes size, so that a counter left over from an earlier
// user of the same storage would show.
static void c_frame(unsigned n, obj_handle_t cmd) {
  static struct pass p[4 + 3];
  unsigned row = 0;
  const unsigned grow = n % 5;
  for (unsigned k = 0; k < grow % 3; ++k) { // moves all later counters
    open_pass(&p[row], 0, &c_color, 1, &c_depth, true, false);
    use(&p[row], c_pso[0], true); area(50 + n, 10); draw(&p[row], 1, 1, false, false, false);
    run_pass(cmd, &p[row]);
    expect(n, row++, 0, (50 + n) * 10);
  }
  struct pass *q = &p[row];
  open_pass(q, 0, &c_color, 1, &c_depth, true, false);
  depth_mode(true);
  use(q, c_pso[0], true); area(100, 50); draw(q, 1, 1, false, false, true);
  use(q, c_pso[0], false); area(10, 10); draw(q, 1, 1, false, false, true); // the depth test rejects all of it
  depth_mode(false);
  use(q, c_pso[1], true); area(200, 100); draw(q, 1, 2, false, true, false); // two layers
  if (n & 1) use(q, c_pso[2], true);                                         // set, but nothing drawn
  use(q, c_pso[0], false); area(30, 10 + n); draw(q, 1, 1, false, false, false);
  use(q, c_pso[3], true); area(100, 100); draw(q, 1, 1, false, false, false); // discards every other column
  PUSH(wmtcmd_render_draw_indirect, WMTRenderCommandDrawIndirect, .primitive_type = WMTPrimitiveTypeTriangle,
       .indirect_args_buffer = c_arguments);
  run_pass(cmd, q);
  expect(n, row, 0, 5000 + 30 * (10 + n));
  expect(n, row, 1, 40000);
  if (n & 1) expect(n, row, 2, 0);
  expect(n, row++, 2 + (n & 1), 10000);

  q = &p[row];
  open_pass(q, 0, &c_many, 1, NULL, true, false);
  use(q, c_wide, true); area(40, 30); draw(q, 1, 1, false, false, false);
  run_pass(cmd, q);
  expect(n, row++, 0, 4 * 1200); // four samples a pixel

  q = &p[row];
  open_pass(q, 0, &c_color, 1, &c_depth, true, false); // the game counts samples itself
  q->info.visibility_buffer = c_result;
  PUSH(wmtcmd_render_setvisibilitymode, WMTRenderCommandSetVisibilityMode, .mode = WMTVisibilityResultModeCounting, .offset = 8 * n);
  use(q, c_pso[0], true); area(60, 20); draw(q, 1, 1, false, false, false);
  use(q, c_pso[1], true); area(5, 5); draw(q, 1, 1, false, true, false);
  run_pass(cmd, q);
  expect(n, row, 0, 0);
  expect(n, row, 1, 0);
}

int main(int argc, char **argv) {
  assert(argc > 1);
  setvbuf(stdout, NULL, _IOFBF, 1 << 20);
  if (strcmp(argv[1], "cover")) return check58_main(argc, argv);
  @autoreleasepool {
    layers[0] = [[NSObject alloc] init];
    scene();
    struct unixcall_mtldevice_newlibrarywithsource lib = {.device = (obj_handle_t)device};
    const char *source = "#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex float4 vs_all(uint v [[vertex_id]]) { return float4(float2(v == 1, v == 2) * 4 - 1, .5, 1); }\n"
        "fragment float4 ps_maind0000000() { return .25; }\nfragment float4 ps_maind0000001() { return .5; }\n"
        "fragment float4 ps_maind0000002() { return .75; }\n"
        "fragment float4 ps_maind0000003(float4 p [[position]]) { if (uint(p.x) & 1) discard_fragment(); return p.y / 400; }\n";
    lib.source.ptr = source; lib.length = strlen(source);
    _MTLDevice_newLibraryWithSource(&lib);
    assert((library = lib.ret_library));
    c_color = target(WMTPixelFormatRGBA8Unorm, 640, 400, 1); c_depth = target(WMTPixelFormatDepth32Float, 640, 400, 1);
    c_many = target(WMTPixelFormatRGBA8Unorm, 640, 400, 4);
    result = target(WMTPixelFormatRGBA16Float, 640, 400, 1); // unused, but pixels() below reads a real target
    for (unsigned i = 0; i < 4; ++i) {
      char name[32];
      snprintf(name, sizeof(name), "ps_maind000000%x", i);
      c_pso[i] = pipeline("vs_all", name, &c_color, 1, WMTPixelFormatDepth32Float, i == 1);
    }
    c_wide = pipeline("vs_all", "ps_maind0000000", &c_many, 1, 0, false);
    c_result = buffer(8 * (C_FRAMES + 1), (void **)&c_seen);
    uint32_t *a;
    c_arguments = buffer(256, (void **)&a);
    a[0] = 3; a[1] = 1; a[2] = a[3] = 0;
    double shown = CACurrentMediaTime() + AHEAD;
    begin();
    for (unsigned n = 1; n <= C_FRAMES; ++n) @autoreleasepool {
      dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
      obj_handle_t cmd = make(_MTLCommandQueue_commandBuffer, queue);
      c_frame(n, cmd);
      if (n == C_MANY) { // more changes of pipeline than there are counters
        static struct pass p;
        open_pass(&p, 0, &c_color, 1, NULL, true, false);
        static obj_handle_t pair[2];
        for (unsigned i = 0; i < 2; ++i) pair[i] = pipeline("vs_all", i ? "ps_maind0000001" : "ps_maind0000000", &c_color, 1, 0, false);
        area(1, 1);
        for (unsigned i = 0; i < P_MARKS + 10; ++i) { use(&p, pair[i & 1], i < 2); draw(&p, 1, 1, false, false, false); }
        run_pass(cmd, &p);
      }
      Quiet *q = quiet(0);
      if (h_on()) h_submit((id)cmd, (id)q);
      commit(cmd, true);
      drain();
      answer(q, shown += .010);
      if (p_worker) dispatch_sync(p_worker, ^{}); // Or storage runs out on a busy Mac, and a frame keeps no details.
    }
    finish();
    written();
    for (unsigned n = 1; n <= C_FRAMES; ++n) printf("QUERY %u %llu\n", n, (unsigned long long)c_seen[n]);
    id<MTLBuffer> b = [device newBufferWithLength:C_AREA * 4 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cmd = [(id<MTLCommandQueue>)queue commandBuffer];
    id<MTLBlitCommandEncoder> e = [cmd blitCommandEncoder];
    [e copyFromTexture:(id)c_color.texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
            sourceSize:MTLSizeMake(640, 400, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:2560 destinationBytesPerImage:0];
    [e endEncoding]; [cmd commit]; [cmd waitUntilCompleted];
    printf("PIXELS %016llx\n", (unsigned long long)p_hash(1, b.contents, C_AREA * 4));
  }
  return 0;
}
