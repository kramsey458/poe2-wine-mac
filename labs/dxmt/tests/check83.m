// SPDX-License-Identifier: LGPL-2.1-or-later
// Pixels whose fate is known exactly, drawn by pipelines with a second version that counts.
#define main check58_main
#include "check58.m"
#undef main

enum { F_FRAMES = 2 * P_FATE_EVERY + 4, F_FULL = P_FATE_EVERY + 1, F_AREA = 640 * 400 };
enum { F_OWN, F_EARLY, F_OPEN, F_KINDS };
static struct target f_color, f_depth;
static obj_handle_t f_pso[F_KINDS], f_result, f_commands, f_other;
static uint64_t *f_seen;

// Metal's column of a pixel decides its fate: 0 the scene test (and then alpha too), 1 alpha, 2 the depth test, 3 it lands.
// Slopes make Metal shade whole groups of four, also where only one of them is covered.
static const char *f_source = "#include <metal_stdlib>\nusing namespace metal;\n"
    "vertex float4 vs_all(uint v [[vertex_id]]) { return float4(float2(v == 1, v == 2) * 4 - 1, .4, 1); }\n"
    "struct Own { float4 color [[color(0)]]; float z [[depth(any)]]; };\n"
    "struct Off { void add(int, int) {} };\n"
    "struct On { device atomic_uint *n; void add(int i, int k) { atomic_fetch_add_explicit(n + i, k, memory_order_relaxed); } };\n"
    "template <class T> float4 shade(float4 p, T n) {\n"
    " uint x = uint(p.x) & 3; int alive = 1; n.add(0, 1);\n"
    " if (x == 0) { n.add(1, alive); alive = 0; discard_fragment(); }\n"
    " if (x < 2) { n.add(2, alive); alive = 0; discard_fragment(); }\n"
    " if (p.y < 4) { n.add(3, alive); alive = 0; discard_fragment(); }\n"
    " return p.y / 400 + abs(dfdx(p.x * p.x)) / 4096; }\n"
    "template <class T> Own own(float4 p, T n) { float4 c = shade(p, n); return {c, (uint(p.x) & 3) == 2 ? .9f : .4f}; }\n"
    "fragment Own ps_maine0000000(float4 p [[position]]) { return own(p, Off()); }\n"
    "fragment Own counted0(float4 p [[position]], device atomic_uint *n [[buffer(30)]]) { return own(p, On{n}); }\n"
    "fragment float4 ps_maine0000001(float4 p [[position]]) { return shade(p, Off()); }\n"
    "[[early_fragment_tests]] fragment float4 counted1(float4 p [[position]], device atomic_uint *n [[buffer(30)]]) { return shade(p, On{n}); }\n"
    "fragment float4 ps_maine0000002() { return .5; }\n";

static obj_handle_t f_pipeline(const char *ps, obj_handle_t counts_for, bool early) {
  struct WMTRenderPipelineInfo info = {.rasterization_enabled = true, .depth_pixel_format = WMTPixelFormatDepth32Float,
      .raster_sample_count = 1, .vertex_function = function("vs_all"), .fragment_function = function(ps),
      .input_primitive_topology = WMTPrimitiveTopologyClassTriangle, .max_tessellation_factor = 16,
      .support_indirect_command_buffers = true, .counts_for = counts_for, .counts_early = early};
  info.colors[0] = (struct WMTColorAttachmentBlendInfo){.pixel_format = WMTPixelFormatRGBA8Unorm, .write_mask = 15,
      .src_rgb_blend_factor = WMTBlendFactorOne, .dst_rgb_blend_factor = WMTBlendFactorOne, .src_alpha_blend_factor = WMTBlendFactorOne,
      .dst_alpha_blend_factor = WMTBlendFactorOne, .blending_enabled = true};
  struct unixcall_mtldevice_newrenderpso v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
  _MTLDevice_newRenderPipelineState(&v);
  if (!v.ret_pso) NSLog(@"%@", (id)v.ret_error);
  assert(v.ret_pso);
  return v.ret_pso;
}
static void f_box(unsigned x, unsigned y, unsigned w, unsigned h) {
  struct WMTScissorRect *r = calloc(1, sizeof(*r));
  *r = (struct WMTScissorRect){.x = x, .y = y, .width = w, .height = h};
  PUSH(wmtcmd_render_setscissorrects, WMTRenderCommandSetScissorRects, .rect_count = 1, .scissor_rects = {.ptr = r});
}
struct f_sum { unsigned v[6]; };
// Adds one draw over a box to what is expected of its pipeline. The depth test lets everything of the plain shader pass, or nothing.
static void f_draw(struct pass *p, struct f_sum *s, unsigned kind, unsigned x, unsigned y, unsigned w, unsigned h, bool hidden) {
  f_box(x, y, w, h);
  draw(p, 1, 1, false, true, false);
  if (kind == F_OPEN || (kind == F_EARLY && hidden)) return;
  for (unsigned j = y; j < y + h; ++j)
    for (unsigned i = x; i < x + w; ++i) {
      const unsigned at = (i & 3) == 0 ? 1 : (i & 3) == 1 ? 2 : j < 4 ? 3 : kind == F_OWN && (hidden || (i & 3) == 2) ? 5 : 4;
      ++s->v[0];
      if (at < 5) ++s->v[at];
    }
}
static void f_expect(unsigned frame, unsigned pass, unsigned entry, const struct f_sum *s, unsigned flags) {
  printf("FATE %u %u %u %u %u %u %u %u %u\n", frame, pass, entry, s->v[0], s->v[1], s->v[2], s->v[3], s->v[4], flags);
}
static void f_level(obj_handle_t state) { PUSH(wmtcmd_render_setdsso, WMTRenderCommandSetDSSO, .dsso = state); }

static void f_frame(unsigned n, obj_handle_t cmd) {
  static struct pass p[3];
  struct f_sum own = {0}, early = {0}, none = {0};
  struct pass *q = &p[0];
  const unsigned grow = n % 7;
  open_pass(q, 0, &f_color, 1, &f_depth, true, false);
  q->info.depth.clear_depth = .5;
  f_level(f_other); // less, without writing
  use(q, f_pso[F_OWN], true); f_draw(q, &own, F_OWN, 7, 1, 101 + grow, 53, false);
  use(q, f_pso[F_EARLY], true); f_draw(q, &early, F_EARLY, 33, 3, 65, 17 + grow, false);
  f_level(depth_off);
  use(q, f_pso[F_OPEN], true); f_draw(q, &none, F_OPEN, 0, 0, 5, 5, false);
  f_level(f_other);
  for (unsigned i = 0; i < 40; ++i) { // specks of one to three pixels, each with its own change of pipeline
    use(q, f_pso[i & 1], false);
    f_draw(q, i & 1 ? &early : &own, i & 1, 201 + 3 * i, 101 + 5 * i, 1 + i % 3, 1 + i % 2, false);
  }
  // Prepared commands bring their own buffers. They run in between and stay uncounted.
  use(q, f_pso[F_OWN], false); f_draw(q, &own, F_OWN, 301, 11, 40, 40, false);
  f_box(401, 11, 40, 40);
  PUSH(wmtcmd_render_executecommands, WMTRenderCommandExecuteCommandsInBuffer, .indirect_command_buffer = f_commands, .length = 1);
  f_draw(q, &own, F_OWN, 351, 11, 40, 40, false);
  if (n == F_FULL) // more changes than there are counters
    for (unsigned i = 0; i < P_MARKS + 10; ++i) { use(q, f_pso[i & 1], false); f_draw(q, &none, F_OPEN, 1, 1, 1, 1, false); }
  run_pass(cmd, q);
  f_expect(n, 0, 0, &own, P_FATE_COUNTED);
  f_expect(n, 0, 1, &early, P_FATE_COUNTED | P_FATE_EARLY);
  f_expect(n, 0, 2, &none, 0);

  // Everything lies behind what is there. The plain shader is not entered at all, the other one is and then fails.
  own = early = none;
  q = &p[1];
  open_pass(q, 0, &f_color, 1, &f_depth, false, false);
  q->info.depth.load_action = WMTLoadActionClear;
  q->info.depth.clear_depth = 0;
  f_level(f_other);
  use(q, f_pso[F_EARLY], true); f_draw(q, &early, F_EARLY, 9, 5, 63, 21, true);
  use(q, f_pso[F_OWN], true); f_draw(q, &own, F_OWN, 5, 7, 77 + grow, 31, true);
  run_pass(cmd, q);
  f_expect(n, 1, 0, &early, P_FATE_COUNTED | P_FATE_EARLY);
  f_expect(n, 1, 1, &own, P_FATE_COUNTED);

  // The game counts samples itself, so this pass keeps the usual pipeline.
  q = &p[2];
  open_pass(q, 0, &f_color, 1, &f_depth, false, false);
  q->info.visibility_buffer = f_result;
  q->info.depth.load_action = WMTLoadActionClear;
  q->info.depth.clear_depth = .5;
  f_level(f_other);
  PUSH(wmtcmd_render_setvisibilitymode, WMTRenderCommandSetVisibilityMode, .mode = WMTVisibilityResultModeCounting, .offset = 8 * n);
  use(q, f_pso[F_OWN], true); f_draw(q, &own, F_OWN, 7, 9, 64, 16, false);
  run_pass(cmd, q);
  f_expect(n, 2, 0, &none, 0);
}

int main(int argc, char **argv) {
  assert(argc > 1);
  setvbuf(stdout, NULL, _IOFBF, 1 << 20);
  if (strcmp(argv[1], "fate")) return check58_main(argc, argv);
  @autoreleasepool {
    layers[0] = [[NSObject alloc] init];
    scene();
    struct unixcall_mtldevice_newlibrarywithsource lib = {.device = (obj_handle_t)device};
    lib.source.ptr = f_source; lib.length = strlen(f_source);
    _MTLDevice_newLibraryWithSource(&lib);
    if (!lib.ret_library) NSLog(@"%@", (id)lib.ret_error);
    assert((library = lib.ret_library));
    f_color = target(WMTPixelFormatRGBA8Unorm, 640, 400, 1); f_depth = target(WMTPixelFormatDepth32Float, 640, 400, 1);
    result = target(WMTPixelFormatRGBA16Float, 640, 400, 1); // unused, but pixels() below reads a real target
    struct WMTDepthStencilInfo less = {.depth_compare_function = WMTCompareFunctionLess};
    struct unixcall_mtldevice_newdepthstencilstate state = {.device = (obj_handle_t)device, .info = {.ptr = &less}};
    _MTLDevice_newDepthStencilState(&state);
    f_other = state.ret;
    const bool twins = getenv("DXMT_LAB_DEPTH_COUNT") != NULL;
    for (unsigned i = 0; i < F_KINDS; ++i) {
      char name[32];
      snprintf(name, sizeof(name), "ps_maine000000%x", i);
      f_pso[i] = f_pipeline(name, 0, false);
    }
    if (twins) { f_pipeline("counted0", f_pso[F_OWN], false); f_pipeline("counted1", f_pso[F_EARLY], true); }
    f_result = buffer(8 * (F_FRAMES + 1), (void **)&f_seen);
    MTLIndirectCommandBufferDescriptor *d = [[MTLIndirectCommandBufferDescriptor alloc] init];
    d.commandTypes = MTLIndirectCommandTypeDraw; d.inheritPipelineState = YES; d.inheritBuffers = NO; d.maxFragmentBufferBindCount = 31;
    id<MTLIndirectCommandBuffer> icb = [device newIndirectCommandBufferWithDescriptor:d maxCommandCount:1 options:0];
    [[icb indirectRenderCommandAtIndex:0] drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3 instanceCount:1 baseInstance:0];
    f_commands = (obj_handle_t)icb;
    double shown = CACurrentMediaTime() + AHEAD;
    begin();
    for (unsigned n = 1; n <= F_FRAMES; ++n) @autoreleasepool {
      dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
      obj_handle_t cmd = make(_MTLCommandQueue_commandBuffer, queue);
      f_frame(n, cmd);
      Quiet *q = quiet(0);
      if (h_on()) h_submit((id)cmd, (id)q);
      commit(cmd, true);
      drain();
      answer(q, shown += .010);
      if (p_worker) dispatch_sync(p_worker, ^{}); // Or storage runs out on a busy Mac, and a frame keeps no details.
      id<MTLBuffer> b = [device newBufferWithLength:F_AREA * 4 options:MTLResourceStorageModeShared];
      id<MTLCommandBuffer> copy = [(id<MTLCommandQueue>)queue commandBuffer];
      id<MTLBlitCommandEncoder> e = [copy blitCommandEncoder];
      [e copyFromTexture:(id)f_color.texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
              sourceSize:MTLSizeMake(640, 400, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:2560 destinationBytesPerImage:0];
      [e endEncoding]; [copy commit]; [copy waitUntilCompleted];
      printf("IMAGE %u %016llx\n", n, (unsigned long long)p_hash(1, b.contents, F_AREA * 4));
      [b release];
    }
    finish();
    written();
    for (unsigned n = 1; n <= F_FRAMES; ++n) printf("QUERY %u %llu\n", n, (unsigned long long)f_seen[n]);
    printf("PIXELS %016llx\n", 0ull);
  }
  return 0;
}
