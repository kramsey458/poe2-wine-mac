// SPDX-License-Identifier: LGPL-2.1-or-later
// Counts samples of an invented scene whose covered areas are known exactly.
#define main check58_main
#include "check58.m"
#undef main

enum { C_FRAMES = 24, C_MANY = 12, C_AREA = 640 * 400 };
static struct target c_color, c_depth, c_many, c_both;
static obj_handle_t c_pso[4], c_stencil, c_wide, c_result, c_arguments;
static uint64_t *c_seen;

static void area(unsigned w, unsigned h) {
  struct WMTScissorRect *r = calloc(1, sizeof(*r));
  *r = (struct WMTScissorRect){.x = 7, .y = 3, .width = w, .height = h};
  PUSH(wmtcmd_render_setscissorrects, WMTRenderCommandSetScissorRects, .rect_count = 1, .scissor_rects = {.ptr = r});
}
// How: depth function, 8 writes depth, 16 can write stencil, 32 the game counts.
enum { C_ALWAYS = 7, C_LESS = 1 | 8, C_IDLE = 0 };
static void expect(unsigned frame, unsigned pass, unsigned entry, uint64_t samples, unsigned how) {
  printf("COVER %u %u %u %llu %u\n", frame, pass, entry, (unsigned long long)samples, how);
}
// One pipeline under every kind of depth and stencil state, in an order that
// returns to each of them. Samples follow from a depth of 1 before the pass.
static void c_states(struct pass *q, unsigned frame, unsigned row) {
  enum { KINDS = 8 * 2 * 5 };
  static obj_handle_t made[KINDS];
  uint64_t seen[64] = {0};
  unsigned order[64], entries = 0;
  float z[3 + KINDS];
  for (unsigned x = 0; x < 3 + KINDS; ++x) z[x] = 1;
  open_pass(q, 0, &c_color, 1, &c_both, true, false);
  q->info.stencil = (struct WMTStencilAttachmentInfo){.texture = c_both.texture, .load_action = WMTLoadActionClear, .store_action = WMTStoreActionDontCare};
  use(q, c_stencil, true);
  for (unsigned round = 0; round < 2; ++round)
    for (unsigned i = 0; i < KINDS; ++i) {
      const unsigned func = i % 8, write = i / 8 % 2, stencil = i / 16;
      if (!made[i]) {
        // Off, tested only, written in front, written behind, and a mask that lets nothing through.
        const struct WMTStencilInfo keep = {.enabled = stencil > 0, .stencil_compare_function = WMTCompareFunctionAlways,
                                            .write_mask = stencil == 4 ? 0 : 255, .read_mask = 255}, change = {
            .enabled = true, .stencil_compare_function = WMTCompareFunctionAlways, .write_mask = keep.write_mask, .read_mask = 255,
            .depth_stencil_pass_op = stencil == 2 ? WMTStencilOperationInvert : 0, .depth_fail_op = stencil == 3 ? WMTStencilOperationZero : 0,
            .stencil_fail_op = stencil == 4 ? WMTStencilOperationReplace : 0};
        struct WMTDepthStencilInfo info = {.depth_compare_function = func, .depth_write_enabled = write,
                                           .front_stencil = stencil == 2 || stencil == 4 ? change : keep, .back_stencil = stencil == 3 ? change : keep};
        struct unixcall_mtldevice_newdepthstencilstate v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
        _MTLDevice_newDepthStencilState(&v);
        assert((made[i] = v.ret));
      }
      if (i & 1) PUSH(wmtcmd_render_setdsso, WMTRenderCommandSetDSSO, .dsso = made[i]);
      else PUSH(wmtcmd_render_setdepthstencilstate, WMTRenderCommandSetDepthStencilState, .depth_stencil_state = made[i]);
      const unsigned how = func | write << 3 | (stencil == 2 || stencil == 3) << 4;
      unsigned columns = 0;
      for (unsigned x = 0; x < 3 + i; ++x)
        if ((func & 1 && .5f < z[x]) || (func & 2 && .5f == z[x]) || (func & 4 && .5f > z[x])) {
          ++columns;
          if (write) z[x] = .5f;
        }
      unsigned n = 0;
      while (n < entries && order[n] != how) ++n;
      if (n == entries) order[entries++] = how;
      area(3 + i, 2); draw(q, 1, 1, false, false, write);
      seen[n] += columns * 2;
    }
  for (unsigned n = 0; n < entries; ++n) expect(frame, row, n, seen[n], order[n]);
}
// A pass per frame changes size, so that a counter left over from an earlier
// user of the same storage would show.
static void c_frame(unsigned n, obj_handle_t cmd) {
  static struct pass p[4 + 4];
  unsigned row = 0;
  const unsigned grow = n % 5;
  for (unsigned k = 0; k < grow % 3; ++k) { // moves all later counters
    open_pass(&p[row], 0, &c_color, 1, &c_depth, true, false);
    use(&p[row], c_pso[0], true); area(50 + n, 10); draw(&p[row], 1, 1, false, false, false);
    run_pass(cmd, &p[row]);
    expect(n, row++, 0, (50 + n) * 10, C_ALWAYS);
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
  unsigned e = 0;
  expect(n, row, e++, 5000, C_LESS);
  expect(n, row, e++, 40000, C_ALWAYS);
  if (n & 1) expect(n, row, e++, 0, C_IDLE);
  expect(n, row, e++, 30 * (10 + n), C_ALWAYS); // the first pipeline again, but now it writes no depth
  expect(n, row++, e, 10000, C_ALWAYS);

  q = &p[row];
  open_pass(q, 0, &c_many, 1, NULL, true, false);
  use(q, c_wide, true); area(40, 30); draw(q, 1, 1, false, false, false);
  run_pass(cmd, q);
  expect(n, row++, 0, 4 * 1200, C_ALWAYS); // four samples a pixel

  c_states(&p[row], n, row);
  run_pass(cmd, &p[row++]);

  q = &p[row];
  open_pass(q, 0, &c_color, 1, &c_depth, true, false); // the game counts samples itself
  q->info.visibility_buffer = c_result;
  PUSH(wmtcmd_render_setvisibilitymode, WMTRenderCommandSetVisibilityMode, .mode = WMTVisibilityResultModeCounting, .offset = 8 * n);
  use(q, c_pso[0], true); area(60, 20); draw(q, 1, 1, false, false, false);
  use(q, c_pso[1], true); area(5, 5); draw(q, 1, 1, false, true, false);
  PUSH(wmtcmd_render_setvisibilitymode, WMTRenderCommandSetVisibilityMode, .mode = WMTVisibilityResultModeDisabled);
  draw(q, 1, 1, false, true, false);
  run_pass(cmd, q);
  expect(n, row, 0, 0, C_ALWAYS | 32);
  expect(n, row, 1, 0, C_ALWAYS | 32);
  expect(n, row, 2, 0, C_ALWAYS);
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
    c_many = target(WMTPixelFormatRGBA8Unorm, 640, 400, 4); c_both = target(WMTPixelFormatDepth32Float_Stencil8, 640, 400, 1);
    result = target(WMTPixelFormatRGBA16Float, 640, 400, 1); // unused, but pixels() below reads a real target
    for (unsigned i = 0; i < 4; ++i) {
      char name[32];
      snprintf(name, sizeof(name), "ps_maind000000%x", i);
      c_pso[i] = pipeline("vs_all", name, &c_color, 1, WMTPixelFormatDepth32Float, i == 1);
    }
    c_stencil = pipeline("vs_all", "ps_maind0000000", &c_color, 1, WMTPixelFormatDepth32Float_Stencil8, false);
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
