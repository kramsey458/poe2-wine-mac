// SPDX-License-Identifier: LGPL-2.1-or-later
// Drives the unixcalls of the patched bridge itself, not a copy of the
// recorder. All scenes, sizes and counts below are invented round numbers.
#include "winemetal_unix.c"
#include <mach/mach.h>
#include <sys/resource.h>

enum { W_SHADOW = 64, W_SPRITE = 24, W_LIGHT = 16, W_SCENE = 8, W_POST = 9, W_MSAA = 1, W_COMPUTE = 3,
       W_PASSES = W_SHADOW + W_SPRITE + W_LIGHT + W_SCENE + W_POST + W_MSAA + W_COMPUTE,
       W_BUFFERS = 9, W_VARIANTS = 12, W_FLIGHT = 3, W_PLACE = 32 << 20 };
struct target { obj_handle_t texture; unsigned format, width, height, samples; bool placed; };
struct pass {
  unsigned kind, width, height, samples, colors, depth, draws, indirect, switches, pipelines, blended, writes, instances;
  unsigned formats[3], load, store, placed;
  uint64_t vertices;
  struct WMTRenderPassInfo info;
  const struct wmtcmd_base *head;
};
static id<MTLDevice> device;
static obj_handle_t queue, uploads, library, fences[W_PASSES + 1], indexes, arguments, scratch, copy_a, copy_b;
static obj_handle_t depth_on, depth_off;
static struct pass passes[W_PASSES], present;
static struct target result;
static struct wmtcmd_base *upload_head;
static unsigned extra; // additional full size draws. Makes one frame slow
static struct { double busy, first, last; } *spans; // GPU seconds per frame on the main queue
static dispatch_semaphore_t flight, retired, stopped;
static obj_handle_t pending[256];
static _Atomic(unsigned) sent, received;

static obj_handle_t make(NTSTATUS (*f)(void *), obj_handle_t a) {
  struct unixcall_generic_obj_obj_ret v = {.handle = a};
  f(&v);
  return v.ret;
}
static void plain(NTSTATUS (*f)(void *), obj_handle_t a) {
  struct unixcall_generic_obj_noret v = {.handle = a};
  f(&v);
}
static obj_handle_t number(NTSTATUS (*f)(void *), obj_handle_t a, uint64_t n) {
  struct unixcall_generic_obj_uint64_obj_ret v = {.handle = a, .arg = n};
  f(&v);
  return v.ret;
}
static void encode(NTSTATUS (*f)(void *), obj_handle_t encoder, const void *head) {
  struct unixcall_generic_obj_cmd_noret v = {.encoder = encoder, .cmd_head = {.ptr = head}};
  f(&v);
}
static obj_handle_t function(const char *name) {
  obj_handle_t f = number(_MTLLibrary_newFunction, library, (uint64_t)name);
  assert(f);
  return f;
}
static obj_handle_t heap;
static uint64_t heap_used;
static struct target target_in(bool placed, unsigned format, unsigned w, unsigned h, unsigned samples) {
  struct WMTTextureInfo info = {.pixel_format = format, .width = w, .height = h, .depth = 1, .array_length = 1,
      .type = samples > 1 ? WMTTextureType2DMultisample : WMTTextureType2D, .mipmap_level_count = 1,
      .sample_count = samples, .usage = WMTTextureUsageRenderTarget | WMTTextureUsageShaderRead,
      .options = WMTResourceStorageModePrivate | WMTResourceHazardTrackingModeUntracked};
  if (placed) {
    if (!heap) {
      struct WMTHeapInfo wanted = {.size = 4ull * W_PLACE,
          .options = WMTResourceStorageModePrivate | WMTResourceHazardTrackingModeUntracked, .type = WMTHeapTypePlacement};
      struct unixcall_mtldevice_newheap v = {.device = (obj_handle_t)device, .info = {.ptr = &wanted}};
      _MTLDevice_newHeap(&v);
      assert((heap = v.ret));
    }
    struct unixcall_mtlheap_newtexture v = {.heap = heap, .offset = heap_used, .info = {.ptr = &info}};
    _MTLHeap_newTexture(&v);
    assert(v.ret);
    heap_used += W_PLACE;
    return (struct target){v.ret, format, w, h, samples, true};
  }
  struct unixcall_mtldevice_newtexture v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
  _MTLDevice_newTexture(&v);
  assert(v.ret);
  return (struct target){v.ret, format, w, h, samples, false};
}
// The renderer often attaches a view instead of the texture itself.
static struct target view(struct target t) {
  struct unixcall_mtltexture_newtextureview v = {.texture = t.texture, .format = t.format, .texture_type = WMTTextureType2D,
      .level_count = 1, .slice_count = 1,
      .swizzle = {WMTTextureSwizzleRed, WMTTextureSwizzleGreen, WMTTextureSwizzleBlue, WMTTextureSwizzleAlpha}};
  _MTLTexture_newTextureView(&v);
  assert(v.ret && v.ret != t.texture);
  t.texture = v.ret;
  return t;
}
static struct target target(unsigned format, unsigned w, unsigned h, unsigned samples) {
  return target_in(false, format, w, h, samples);
}
static obj_handle_t buffer(uint64_t size, void **memory) {
  struct WMTBufferInfo info = {.length = size, .options = WMTResourceHazardTrackingModeUntracked};
  struct unixcall_mtldevice_newbuffer v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
  _MTLDevice_newBuffer(&v);
  assert(v.ret);
  if (memory) *memory = info.memory.ptr;
  return v.ret;
}
static obj_handle_t pipeline(const char *vs, const char *ps, const struct target *colors, unsigned count,
                             unsigned depth, bool blend) {
  struct WMTRenderPipelineInfo info = {.rasterization_enabled = true, .depth_pixel_format = depth,
      .stencil_pixel_format = depth == WMTPixelFormatDepth32Float_Stencil8 ? depth : 0,
      .raster_sample_count = count ? colors[0].samples : 1, .vertex_function = function(vs),
      .fragment_function = ps ? function(ps) : 0, .input_primitive_topology = WMTPrimitiveTopologyClassTriangle,
      .max_tessellation_factor = 16};
  for (unsigned i = 0; i < count; ++i)
    info.colors[i] = (struct WMTColorAttachmentBlendInfo){.pixel_format = colors[i].format,
        .src_rgb_blend_factor = WMTBlendFactorSourceAlpha, .dst_rgb_blend_factor = WMTBlendFactorOne,
        .src_alpha_blend_factor = WMTBlendFactorOne, .dst_alpha_blend_factor = WMTBlendFactorOne,
        .write_mask = 15, .blending_enabled = blend};
  struct unixcall_mtldevice_newrenderpso v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
  _MTLDevice_newRenderPipelineState(&v);
  if (!v.ret_pso) NSLog(@"%@", (id)v.ret_error);
  assert(v.ret_pso);
  return v.ret_pso;
}
static obj_handle_t depth_state(bool write) {
  struct WMTDepthStencilInfo info = {.depth_compare_function = write ? WMTCompareFunctionLess : WMTCompareFunctionAlways,
                                     .depth_write_enabled = write};
  struct unixcall_mtldevice_newdepthstencilstate v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
  _MTLDevice_newDepthStencilState(&v);
  return v.ret;
}

static struct wmtcmd_base **tail;
#define PUSH(kind, type_, ...) do { struct kind *c = calloc(1, sizeof(*c)); \
    *c = (struct kind){.type = type_, __VA_ARGS__}; *tail = (struct wmtcmd_base *)c; \
    tail = (struct wmtcmd_base **)&c->next.ptr; } while (0)

static void open_pass(struct pass *p, unsigned index, const struct target *colors, unsigned count,
                      const struct target *z, bool clear, bool chain) {
  *p = (struct pass){.kind = P_RENDER, .colors = count};
  const struct target *any = count ? colors : z;
  p->width = any->width; p->height = any->height; p->samples = any->samples;
  for (unsigned i = 0; i < 8; ++i) p->info.colors[i] = wmt_empty_color;
  for (unsigned i = 0; i < count; ++i) {
    p->info.colors[i].texture = colors[i].texture;
    p->info.colors[i].load_action = clear ? WMTLoadActionClear : WMTLoadActionLoad;
    p->info.colors[i].store_action = WMTStoreActionStore;
    p->load |= p->info.colors[i].load_action << 2 * i;
    p->store |= p->info.colors[i].store_action << 3 * i;
    p->formats[i] = colors[i].format;
    p->placed |= colors[i].placed << i;
  }
  if (z) {
    p->info.depth.texture = z->texture;
    p->info.depth.clear_depth = 1;
    p->info.depth.load_action = clear ? WMTLoadActionClear : WMTLoadActionLoad;
    p->info.depth.store_action = WMTStoreActionStore;
    p->load |= p->info.depth.load_action << 16;
    p->store |= p->info.depth.store_action << 24;
    p->depth = z->format;
    p->placed |= z->placed << 8;
  }
  tail = (struct wmtcmd_base **)&p->head;
  if (chain && index)
    PUSH(wmtcmd_render_fence_op, WMTRenderCommandWaitForFence, .fence = fences[index - 1], .stages = WMTRenderStageFragment);
}
static void close_pass(unsigned index) {
  PUSH(wmtcmd_render_fence_op, WMTRenderCommandUpdateFence, .fence = fences[index], .stages = WMTRenderStageFragment);
}
static void use(struct pass *p, obj_handle_t pso, bool fresh) {
  PUSH(wmtcmd_render_setpso, WMTRenderCommandSetPSO, .pso = pso);
  ++p->switches;
  p->pipelines += fresh;
}
static void depth_mode(bool write) {
  PUSH(wmtcmd_render_setdsso, WMTRenderCommandSetDSSO, .dsso = write ? depth_on : depth_off);
}
static void draw(struct pass *p, unsigned triangles, unsigned instances, bool indexed, bool blend, bool write) {
  if (indexed)
    PUSH(wmtcmd_render_draw_indexed, WMTRenderCommandDrawIndexed, .primitive_type = WMTPrimitiveTypeTriangle,
         .index_type = WMTIndexTypeUInt16, .index_count = 3 * triangles, .index_buffer = indexes,
         .instance_count = instances, .base_instance = p->draws);
  else
    PUSH(wmtcmd_render_draw, WMTRenderCommandDraw, .primitive_type = WMTPrimitiveTypeTriangle,
         .vertex_count = 3 * triangles, .instance_count = instances, .base_instance = p->draws);
  ++p->draws;
  p->instances += instances;
  p->vertices += 3ull * triangles * instances;
  p->blended += blend;
  p->writes += write;
}

static void scene(void) {
  device = MTLCreateSystemDefaultDevice();
  assert(device);
  queue = number(_MTLDevice_newCommandQueue, (obj_handle_t)device, 64);
  uploads = number(_MTLDevice_newCommandQueue, (obj_handle_t)device, 32);
  NSMutableString *text = [NSMutableString stringWithString:@"#include <metal_stdlib>\nusing namespace metal;\n"
      "struct V { float4 p [[position]]; float2 u; };\n"
      "vertex V vs_main(uint v [[vertex_id]], uint i [[instance_id]], uint b [[base_instance]]) {\n"
      " float2 c = float2(v % 3 == 1, v % 3 == 2); uint t = v / 3 * 7 + i * 13;\n"
      " float2 o = float2(t % 31, t % 29) / 16 - 1; V r; r.p = float4(o + c / 8, float(t % 97) / 97, 1); r.u = c; return r; }\n"
      "vertex V vs_full(uint v [[vertex_id]]) { float2 c = float2(v == 1, v == 2) * 4 - 1;\n"
      " V r; r.p = float4(c, .5, 1); r.u = c; return r; }\n"
      "static float4 work(float2 u, uint n) { float4 a = u.xyxy; for (uint i = 0; i < n; ++i) a = fract(a * 1.7 + a.wzxy * .3); return a; }\n"
      "struct Two { float4 a [[color(0)]]; float4 b [[color(1)]]; };\n"
      "kernel void cs_main(device uint *b [[buffer(0)]], uint i [[thread_position_in_grid]]) { b[i] = i * 2654435761u; }\n"];
  for (unsigned i = 0; i < W_VARIANTS; ++i)
    [text appendFormat:@"fragment float4 ps_main%08x(V v [[stage_in]]) { return work(v.u, %u) / 8; }\n"
                        "fragment Two ps_main%08x(V v [[stage_in]]) { float4 a = work(v.u, %u); return {a, a.wzyx}; }\n",
                       0xa0000000u + i, 2 + i, 0xb0000000u + i, 2 + i];
  [text appendString:@"fragment float4 ps_mainc0000000(V v [[stage_in]]) { return work(v.u, 24); }\n"
                      "fragment float4 ps_mainc0000001(V v [[stage_in]]) { return work(v.u, 400); }\n"];
  const char *source = text.UTF8String;
  struct unixcall_mtldevice_newlibrarywithsource lib = {.device = (obj_handle_t)device, .source = {.ptr = source}, .length = strlen(source)};
  _MTLDevice_newLibraryWithSource(&lib);
  if (!lib.ret_library) NSLog(@"%@", (id)lib.ret_error);
  assert(lib.ret_library);
  library = lib.ret_library;
  for (unsigned i = 0; i <= W_PASSES; ++i) fences[i] = (obj_handle_t)[device newFence];
  uint16_t *index; uint32_t *argument;
  indexes = buffer(65536, (void **)&index);
  for (unsigned i = 0; i < 32768; ++i) index[i] = i;
  arguments = buffer(256, (void **)&argument);
  argument[0] = 30; argument[1] = 2; argument[2] = argument[3] = 0;
  scratch = buffer(1 << 20, NULL); copy_a = buffer(1 << 20, NULL); copy_b = buffer(1 << 20, NULL);
  depth_on = depth_state(true); depth_off = depth_state(false);

  struct target shadow[4], sprite[4], light, z, scene[2], scene_z, post[3], many, flat;
  for (unsigned i = 0; i < 4; ++i) shadow[i] = target_in(i == 1, WMTPixelFormatDepth32Float, 1024, 1024, 1);
  for (unsigned i = 0; i < 4; ++i) sprite[i] = view(target_in(i == 3, WMTPixelFormatRGBA8Unorm, 512, 512, 1));
  light = target(WMTPixelFormatRGBA16Float, 1280, 720, 1); z = target(WMTPixelFormatDepth32Float, 1280, 720, 1);
  scene[0] = target(WMTPixelFormatRGBA16Float, 2400, 1600, 1); scene[1] = target_in(true, WMTPixelFormatRG11B10Float, 2400, 1600, 1);
  scene_z = target(WMTPixelFormatDepth32Float, 2400, 1600, 1);
  for (unsigned i = 0; i < 3; ++i) post[i] = target(WMTPixelFormatR8Unorm, 600, 400, 1);
  many = target(WMTPixelFormatRGBA8Unorm, 1200, 800, 4); flat = target(WMTPixelFormatRGBA8Unorm, 1200, 800, 1);
  result = scene[0];

  obj_handle_t shade[2], quad[2][W_VARIANTS], lit[W_VARIANTS], big[W_VARIANTS], full, wide;
  char name[32];
  shade[0] = pipeline("vs_main", NULL, NULL, 0, WMTPixelFormatDepth32Float, false);
  shade[1] = pipeline("vs_full", NULL, NULL, 0, WMTPixelFormatDepth32Float, false);
  for (unsigned i = 0; i < W_VARIANTS; ++i) {
    snprintf(name, sizeof(name), "ps_main%08x", 0xa0000000u + i);
    quad[0][i] = pipeline("vs_main", name, sprite, 1, 0, false);
    quad[1][i] = pipeline("vs_main", name, sprite, 1, 0, true);
    lit[i] = pipeline("vs_main", name, &light, 1, WMTPixelFormatDepth32Float, i & 1);
    snprintf(name, sizeof(name), "ps_main%08x", 0xb0000000u + i);
    big[i] = pipeline("vs_main", name, scene, 2, WMTPixelFormatDepth32Float, i & 1);
  }
  full = pipeline("vs_full", "ps_mainc0000000", post, 1, 0, false);
  wide = pipeline("vs_main", "ps_maina0000000", &many, 1, 0, false);

  unsigned n = 0;
  for (unsigned i = 0; i < W_SHADOW; ++i, ++n) {
    struct pass *p = &passes[n];
    open_pass(p, n, NULL, 0, &shadow[i % 4], i < 4, n % 4 == 0);
    depth_mode(true);
    use(p, shade[0], true);
    for (unsigned k = 0; k < 14; ++k) draw(p, 20, 1 + k % 3, k & 1, false, true);
    close_pass(n);
  }
  for (unsigned i = 0; i < W_SPRITE; ++i, ++n) {
    struct pass *p = &passes[n];
    open_pass(p, n, &sprite[i % 4], 1, NULL, i < 4, true);
    use(p, quad[i & 1][i % 12], true);
    for (unsigned k = 0; k < 4; ++k) draw(p, 10, 2, false, i & 1, false);
    use(p, quad[i & 1][(i + 1) % 12], true);
    for (unsigned k = 0; k < 3; ++k) draw(p, 10, 2, true, i & 1, false);
    use(p, quad[i & 1][i % 12], false); // the same pipeline again
    draw(p, 10, 2, false, i & 1, false);
    close_pass(n);
  }
  for (unsigned i = 0; i < W_LIGHT; ++i, ++n) {
    struct pass *p = &passes[n];
    open_pass(p, n, &light, 1, &z, !i, true);
    for (unsigned k = 0; k < 3; ++k) {
      const unsigned variant = (i + k) % 12;
      depth_mode(k == 0);
      use(p, lit[variant], true);
      draw(p, 50, 1, false, variant & 1, k == 0);
    }
    PUSH(wmtcmd_render_draw_indirect, WMTRenderCommandDrawIndirect, .primitive_type = WMTPrimitiveTypeTriangle,
         .indirect_args_buffer = arguments);
    ++p->draws; ++p->indirect; p->blended += (i + 2) % 12 & 1;
    close_pass(n);
  }
  for (unsigned i = 0; i < W_COMPUTE; ++i, ++n) {
    static obj_handle_t pso;
    if (!pso) {
      struct WMTComputePipelineInfo info = {.compute_function = function("cs_main")};
      struct unixcall_mtldevice_newcomputepso v = {.device = (obj_handle_t)device, .info = {.ptr = &info}};
      _MTLDevice_newComputePipelineState(&v);
      assert((pso = v.ret_pso));
    }
    struct pass *p = &passes[n];
    *p = (struct pass){.kind = P_COMPUTE, .draws = 2, .switches = 1, .pipelines = 1, .vertices = 2 * 64 * 1024};
    tail = (struct wmtcmd_base **)&p->head;
    PUSH(wmtcmd_compute_fence_op, WMTComputeCommandWaitForFence, .fence = fences[n - 1]);
    PUSH(wmtcmd_compute_setpso, WMTComputeCommandSetPSO, .pso = pso, .threadgroup_size = {64, 1, 1});
    PUSH(wmtcmd_compute_setbuffer, WMTComputeCommandSetBuffer, .buffer = scratch);
    for (unsigned k = 0; k < 2; ++k) PUSH(wmtcmd_compute_dispatch, WMTComputeCommandDispatch, .size = {1024, 1, 1});
    PUSH(wmtcmd_compute_fence_op, WMTComputeCommandUpdateFence, .fence = fences[n]);
  }
  for (unsigned i = 0; i < W_SCENE; ++i, ++n) {
    struct pass *p = &passes[n];
    open_pass(p, n, scene, 2, &scene_z, !i, true);
    for (unsigned k = 0; k < 12; ++k) {
      depth_mode(!(k & 1));
      use(p, big[k], true);
      for (unsigned d = 0; d < 6; ++d) draw(p, 40, 1, d & 1, k & 1, !(k & 1));
    }
    close_pass(n);
  }
  for (unsigned i = 0; i < W_POST; ++i, ++n) {
    struct pass *p = &passes[n];
    open_pass(p, n, &post[i % 3], 1, NULL, false, true);
    use(p, full, true);
    draw(p, 1, 1, false, false, false);
    close_pass(n);
  }
  struct pass *p = &passes[n];
  open_pass(p, n, &many, 1, NULL, true, true);
  p->info.colors[0].store_action = WMTStoreActionMultisampleResolve;
  p->info.colors[0].resolve_texture = flat.texture;
  p->store = WMTStoreActionMultisampleResolve;
  use(p, wide, true);
  draw(p, 30, 4, false, false, false);
  close_pass(n++);
  assert(n == W_PASSES);
  tail = &upload_head;
  PUSH(wmtcmd_blit_copy_from_buffer_to_buffer, WMTBlitCommandCopyFromBufferToBuffer, .src = copy_a, .dst = copy_b,
       .copy_length = 1 << 20);
  // Copies that only the upload queue touches. The last one has no target.
  const obj_handle_t from = target_in(true, WMTPixelFormatRG11B10Float, 256, 256, 1).texture,
                     to = target(WMTPixelFormatRG11B10Float, 256, 256, 1).texture;
  MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:256 height:256 mipmapped:NO];
  d.storageMode = MTLStorageModePrivate;
  const obj_handle_t asset = (obj_handle_t)[device newTextureWithDescriptor:d];
  PUSH(wmtcmd_blit_copy_texture, WMTBlitCommandCopyTexture, .src = from, .dst = to);
  PUSH(wmtcmd_blit_copy_from_texture_to_texture, WMTBlitCommandCopyFromTextureToTexture, .src = from, .dst = to,
       .src_size = {256, 256, 1});
  PUSH(wmtcmd_blit_copy_from_texture_to_texture, WMTBlitCommandCopyFromTextureToTexture, .src = from, .dst = to,
       .src_size = {64, 32, 1});
  PUSH(wmtcmd_blit_copy_from_texture_to_buffer_withblitoption, WMTBlitCommandCopyFromTextureToBufferWithBlitOption,
       .src = from, .size = {256, 256, 1}, .dst = copy_b, .bytes_per_row = 1024);
  PUSH(wmtcmd_blit_copy_from_buffer_to_texture_withblitoption, WMTBlitCommandCopyFromBufferToTextureWithBlitOption,
       .src = copy_a, .size = {128, 128, 1}, .dst = to, .bytes_per_row = 1024);
  PUSH(wmtcmd_blit_copy_from_buffer_to_texture_withblitoption, WMTBlitCommandCopyFromBufferToTextureWithBlitOption,
       .src = copy_a, .size = {256, 256, 1}, .dst = asset, .bytes_per_row = 1024);
}

static void retire(void) {
  // The renderer polls each of its own command buffers in order.
  double busy = 0, first = 0, last = 0;
  unsigned frames = 0;
  for (;;) {
    dispatch_semaphore_wait(retired, DISPATCH_TIME_FOREVER);
    const unsigned i = atomic_fetch_add(&received, 1);
    obj_handle_t cmd = pending[i % 256];
    if (!cmd) break;
    struct unixcall_generic_obj_uint64_ret v = {.handle = cmd & ~1ull};
    _MTLCommandBuffer_status(&v);
    if (v.ret < MTLCommandBufferStatusCompleted) {
      plain(_MTLCommandBuffer_waitUntilCompleted, v.handle);
      _MTLCommandBuffer_status(&v);
    }
    assert(v.ret == MTLCommandBufferStatusCompleted);
    const double start = [(id<MTLCommandBuffer>)v.handle GPUStartTime], end = [(id<MTLCommandBuffer>)v.handle GPUEndTime];
    if (end > start) {
      if (!first) first = start;
      if (end > last) { busy += end - fmax(start, last); last = end; }
    }
    [(id)v.handle release];
    if (!(cmd & 1)) continue;
    if (spans) { spans[frames].busy = busy; spans[frames].first = first; spans[frames++].last = last; }
    busy = first = 0;
    dispatch_semaphore_signal(flight);
  }
  dispatch_semaphore_signal(stopped);
}
static void commit(obj_handle_t cmd, bool last) {
  [(id)cmd retain];
  if (cmd) plain(_MTLCommandBuffer_commit, cmd);
  pending[atomic_fetch_add(&sent, 1) % 256] = cmd | last;
  dispatch_semaphore_signal(retired);
}
static void begin(void) {
  flight = dispatch_semaphore_create(W_FLIGHT);
  retired = dispatch_semaphore_create(0);
  stopped = dispatch_semaphore_create(0);
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{ @autoreleasepool { retire(); } });
}
static void drain(void) {
  for (unsigned i = 0; i < W_FLIGHT; ++i) dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
  for (unsigned i = 0; i < W_FLIGHT; ++i) dispatch_semaphore_signal(flight);
}
static void finish(void) {
  drain();
  pending[atomic_fetch_add(&sent, 1) % 256] = 0;
  dispatch_semaphore_signal(retired);
  dispatch_semaphore_wait(stopped, DISPATCH_TIME_FOREVER);
}

// Both recorders write in the background. A busy Mac can be behind at the end.
static void written(void) {
  for (unsigned i = 0; i < 8 && p_worker; ++i) dispatch_sync(p_worker, ^{});
  for (bool busy = true; busy; usleep(busy ? 200 : 0)) {
    os_unfair_lock_lock(&h_lock);
    busy = h_printing;
    os_unfair_lock_unlock(&h_lock);
  }
}

static void run_pass(obj_handle_t cmd, const struct pass *p) {
  obj_handle_t encoder;
  if (p->kind == P_COMPUTE) {
    encoder = number(_MTLCommandBuffer_computeCommandEncoder, cmd, 0);
    encode(_MTLComputeCommandEncoder_encodeCommands, encoder, p->head);
  } else {
    encoder = number(_MTLCommandBuffer_renderCommandEncoder, cmd, (uint64_t)&p->info);
    encode(_MTLRenderCommandEncoder_encodeCommands, encoder, p->head);
  }
  plain(_MTLCommandEncoder_endEncoding, encoder);
}
// Handles a present without a window. The callback comes when the test says so.
@interface Quiet : NSObject { @public id owner; void (^answer)(id<MTLDrawable>); double when; }
@end
@implementation Quiet
- (id)layer { return owner; }
- (void)addPresentedHandler:(void (^)(id<MTLDrawable>))block { answer = [block copy]; }
- (CFTimeInterval)presentedTime { return when; }
- (void)dealloc { [answer release]; [super dealloc]; }
@end
static id layers[2];

static obj_handle_t event;
static uint64_t promised;
static void event_op(NTSTATUS (*f)(void *), obj_handle_t cmd, obj_handle_t on, uint64_t value) {
  struct unixcall_generic_obj_obj_uint64_noret v = {.handle = cmd, .arg0 = on, .arg1 = value};
  f(&v);
}
static void frame(id drawable, const struct pass *last) {
  @autoreleasepool {
    obj_handle_t cmd;
    const bool ahead = event && ++promised % 8 == 0;
    if (event && !ahead) {
      cmd = make(_MTLCommandQueue_commandBuffer, uploads);
      event_op(_MTLCommandBuffer_encodeSignalEvent, cmd, event, promised);
      plain(_MTLCommandBuffer_commit, cmd);
    }
    if (event) {
      cmd = make(_MTLCommandQueue_commandBuffer, queue);
      event_op(_MTLCommandBuffer_encodeWaitForEvent, cmd, event, promised);
      if (promised % 8 == 4) { // a new fence that the CPU signals first
        const obj_handle_t other = make(_MTLDevice_newSharedEvent, (obj_handle_t)device);
        struct unixcall_generic_obj_uint64_noret v = {.handle = other, .arg = 5};
        _MTLSharedEvent_signalValue(&v);
        event_op(_MTLCommandBuffer_encodeWaitForEvent, cmd, other, 5);
        [(id)other release];
      }
      commit(cmd, false);
    }
    if (ahead) { // the wait above went first
      cmd = make(_MTLCommandQueue_commandBuffer, uploads);
      event_op(_MTLCommandBuffer_encodeSignalEvent, cmd, event, promised);
      plain(_MTLCommandBuffer_commit, cmd);
    }
    cmd = make(_MTLCommandQueue_commandBuffer, uploads);
    obj_handle_t blit = make(_MTLCommandBuffer_blitCommandEncoder, cmd);
    encode(_MTLBlitCommandEncoder_encodeCommands, blit, upload_head);
    plain(_MTLCommandEncoder_endEncoding, blit);
    plain(_MTLCommandBuffer_commit, cmd);
    for (unsigned b = 0, i = 0; b < W_BUFFERS; ++b) {
      cmd = make(_MTLCommandQueue_commandBuffer, queue);
      for (const unsigned end = (b + 1) * W_PASSES / W_BUFFERS; i < end; ++i) run_pass(cmd, &passes[i]);
      if (b == W_BUFFERS - 1) for (unsigned k = 0; k < extra; ++k) run_pass(cmd, extra < 100 ? &present : &passes[W_PASSES - 2]);
      commit(cmd, false);
    }
    cmd = make(_MTLCommandQueue_commandBuffer, queue);
    if (last) run_pass(cmd, last);
    if ([drawable isKindOfClass:[Quiet class]]) {
      if (h_on()) h_submit((id)cmd, drawable);
    } else {
      struct unixcall_generic_obj_obj_noret v = {.handle = cmd, .arg = (obj_handle_t)drawable};
      _MTLCommandBuffer_presentDrawable(&v);
    }
    commit(cmd, true);
  }
}
static uint64_t pixels(void) {
  // Reads this fixture's own target. The bridge is not involved.
  const unsigned pitch = result.width * 8, size = pitch * result.height;
  id<MTLBuffer> b = [device newBufferWithLength:size options:MTLResourceStorageModeShared];
  id<MTLCommandBuffer> cmd = [(id<MTLCommandQueue>)queue commandBuffer];
  id<MTLBlitCommandEncoder> e = [cmd blitCommandEncoder];
  [e waitForFence:(id<MTLFence>)fences[W_PASSES - 1]];
  [e copyFromTexture:(id)result.texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
          sourceSize:MTLSizeMake(result.width, result.height, 1) toBuffer:b destinationOffset:0
      destinationBytesPerRow:pitch destinationBytesPerImage:size];
  [e endEncoding];
  [cmd commit];
  [cmd waitUntilCompleted];
  const uint64_t h = p_hash(1, b.contents, size);
  [b release];
  return h;
}
// The clock of CLOCK_THREAD_CPUTIME_ID is wrong under translation.
static double cpu_thread(void) {
  struct thread_basic_info t;
  mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT;
  mach_port_t self = mach_thread_self();
  thread_info(self, THREAD_BASIC_INFO, (thread_info_t)&t, &n);
  mach_port_deallocate(mach_task_self(), self);
  return t.user_time.seconds + t.system_time.seconds + 1e-6 * (t.user_time.microseconds + t.system_time.microseconds);
}
static double cpu_all(void) {
  struct rusage r;
  getrusage(RUSAGE_SELF, &r);
  return r.ru_utime.tv_sec + r.ru_stime.tv_sec + 1e-6 * (r.ru_utime.tv_usec + r.ru_stime.tv_usec);
}

static void truth(void) {
  for (unsigned i = 0; i < W_PASSES; ++i) {
    const struct pass *p = &passes[i];
    printf("ROW %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %llu\n", i, p->kind, p->width, p->height,
           p->samples, p->colors, p->formats[0], p->formats[1], p->depth, p->load, p->store, p->draws, p->indirect,
           p->switches, p->pipelines, p->blended, p->writes, p->instances, p->kind == P_RENDER,
           p->info.colors[0].resolve_texture != 0, p->placed, (unsigned long long)p->vertices);
  }
}
static Quiet *quiet(unsigned layer) {
  Quiet *q = [[Quiet alloc] init];
  q->owner = layers[layer];
  return q;
}
static void answer(Quiet *q, double when) {
  q->when = when;
  if (q->answer) q->answer((id<MTLDrawable>)q);
  [q release];
}

// Offscreen cases. Display times are synthetic: 10 ms apart unless changed.
// They start this many seconds ahead. A busy Mac needs longer than 10 ms for a
// frame, and no picture may appear before it was asked for.
enum { AHEAD = 30 };
static int offscreen(const char *mode) {
  const bool halt = !strcmp(mode, "halt"), flood = !strcmp(mode, "flood"), stall = !strcmp(mode, "stall"),
             stuck = !strcmp(mode, "stuck"), die = !strcmp(mode, "kill"), answers = !strcmp(mode, "answers");
  const unsigned count = stall ? 100 : stuck || answers || !strcmp(mode, "limit") ? 90 : 40;
  obj_handle_t never = 0;
  double shown = CACurrentMediaTime() + AHEAD;
  if (!strcmp(mode, "truth")) event = make(_MTLDevice_newSharedEvent, (obj_handle_t)device);
  begin();
  for (unsigned i = 1; i <= count; ++i) {
    if (stall && i == 10) dispatch_suspend(p_worker);
    if (stall && i == 90) {
      // Every slot is taken by now. Frames were lost, and nothing waited.
      dispatch_resume(p_worker);
      dispatch_sync(p_worker, ^{});
    }
    if (stuck && i == 5) never = make(_MTLCommandQueue_commandBuffer, uploads);
    extra = flood && i == 20 ? P_ROWS : i == 30 ? 12 : 0;
    if (flood && i == 25) // more command buffers than one frame may hold
      for (unsigned k = 0; k < P_BUFFERS + 20; ++k) { @autoreleasepool { commit(make(_MTLCommandQueue_commandBuffer, queue), false); } }
    dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
    Quiet *q = quiet(halt && i > 20);
    frame(q, NULL);
    shown += i == 20 ? .045 : .010;
    if (answers && i % 10 == 3) continue; // no callback at all
    if (answers && i % 10 == 6) { answer(q, 0); continue; } // never displayed
    // Metal reports a display time after the GPU work it shows.
    drain();
    answer(q, shown);
    if (die && i == 35) { fflush(stdout); kill(getpid(), SIGKILL); }
  }
  if (never) plain(_MTLCommandBuffer_commit, never);
  finish();
  written();
  printf("PIXELS %016llx\n", (unsigned long long)pixels());
  return 0;
}

// A pass of its own for a thread that is not the renderer's.
struct side_pass { struct target t; struct pass p; const struct wmtcmd_base *again; };
static struct side_pass *side_pass(unsigned first) {
  struct side_pass *s = calloc(1, sizeof(*s));
  s->t = target(WMTPixelFormatRGBA8Unorm, 256, 256, 1);
  obj_handle_t pso[4];
  char name[32];
  for (unsigned i = 0; i < 4; ++i) {
    snprintf(name, sizeof(name), "ps_main%08x", 0xa0000000u + (first + i) % W_VARIANTS);
    pso[i] = pipeline("vs_main", name, &s->t, 1, 0, false);
  }
  open_pass(&s->p, 0, &s->t, 1, NULL, true, false);
  for (unsigned i = 0; i < 2; ++i) { use(&s->p, pso[i], true); draw(&s->p, 10, 1, false, false, false); }
  tail = (struct wmtcmd_base **)&s->again; // two new pipelines, then an old one
  for (unsigned i = 0; i < 3; ++i) { use(&s->p, pso[i < 2 ? i + 2 : 0], i < 2); draw(&s->p, 10, 1, false, false, false); }
  return s;
}
static void side_encode(obj_handle_t cmd, const struct side_pass *s) {
  const obj_handle_t encoder = number(_MTLCommandBuffer_renderCommandEncoder, cmd, (uint64_t)&s->p.info);
  encode(_MTLRenderCommandEncoder_encodeCommands, encoder, s->p.head);
  encode(_MTLRenderCommandEncoder_encodeCommands, encoder, s->again);
  plain(_MTLCommandEncoder_endEncoding, encoder);
}
static void step(double *shown) {
  dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
  Quiet *q = quiet(0);
  frame(q, NULL);
  drain();
  answer(q, *shown += .010);
}
// A pass stays open on another thread while the renderer presents. Its frame
// is given up after 48 more, and after 64 its slot belongs to a new frame. The
// thread goes on with the open pass at the first point and adds one at the second.
static void late(void) {
  const dispatch_semaphore_t parked = dispatch_semaphore_create(0), go = dispatch_semaphore_create(0);
  const obj_handle_t other = number(_MTLDevice_newCommandQueue, (obj_handle_t)device, 32);
  const struct side_pass *s = side_pass(3);
  double shown = CACurrentMediaTime() + AHEAD;
  begin();
  for (unsigned i = 1; i <= 80; ++i) {
    if (i == 2)
      [NSThread detachNewThreadWithBlock:^{ @autoreleasepool {
        const obj_handle_t cmd = make(_MTLCommandQueue_commandBuffer, other);
        const obj_handle_t encoder = number(_MTLCommandBuffer_renderCommandEncoder, cmd, (uint64_t)&s->p.info);
        encode(_MTLRenderCommandEncoder_encodeCommands, encoder, s->p.head);
        dispatch_semaphore_signal(parked);
        dispatch_semaphore_wait(go, DISPATCH_TIME_FOREVER);
        encode(_MTLRenderCommandEncoder_encodeCommands, encoder, s->again);
        plain(_MTLCommandEncoder_endEncoding, encoder);
        dispatch_semaphore_signal(parked);
        dispatch_semaphore_wait(go, DISPATCH_TIME_FOREVER);
        side_encode(cmd, s);
        plain(_MTLCommandBuffer_commit, cmd);
        plain(_MTLCommandBuffer_waitUntilCompleted, cmd);
        dispatch_semaphore_signal(parked);
      } }];
    if (i == 57 || i == 66) {
      dispatch_sync(p_worker, ^{});
      dispatch_semaphore_signal(go);
    }
    if (i == 2 || i == 57 || i == 66) dispatch_semaphore_wait(parked, DISPATCH_TIME_FOREVER);
    step(&shown);
  }
  finish();
}
// Four queues on four threads next to the renderer. Each thread alternates
// between two command buffers, so their passes interleave in one store. A few
// rounds a frame, or a busy Mac fits more buffers into one than are recorded.
static void threads(void) {
  enum { ROUNDS = 5 };
  __block _Atomic(bool) stop = false;
  __block _Atomic(unsigned) now = 0;
  const dispatch_group_t group = dispatch_group_create();
  double shown = CACurrentMediaTime() + AHEAD;
  begin();
  for (unsigned k = 0; k < 4; ++k) {
    const struct side_pass *s = side_pass(3 * k);
    const obj_handle_t other = number(_MTLDevice_newCommandQueue, (obj_handle_t)device, 32);
    dispatch_group_enter(group);
    [NSThread detachNewThreadWithBlock:^{
      unsigned frame = 0, left = ROUNDS;
      while (!atomic_load(&stop)) @autoreleasepool {
        const unsigned current = atomic_load(&now);
        if (current != frame) { frame = current; left = ROUNDS; }
        if (!left) { usleep(100); continue; }
        --left;
        const obj_handle_t cmd[2] = {make(_MTLCommandQueue_commandBuffer, other), make(_MTLCommandQueue_commandBuffer, other)};
        for (unsigned i = 0; i < 4; ++i) side_encode(cmd[i & 1], s);
        for (unsigned i = 0; i < 2; ++i) plain(_MTLCommandBuffer_commit, cmd[i]);
        plain(_MTLCommandBuffer_waitUntilCompleted, cmd[1]);
        usleep(500);
      }
      dispatch_group_leave(group);
    }];
  }
  for (unsigned i = 1; i <= 60; ++i) { atomic_store(&now, i); step(&shown); }
  atomic_store(&stop, true);
  dispatch_group_wait(group, DISPATCH_TIME_FOREVER);
  finish();
}

struct sample { double wall, cpu, all, begin; };
static double *displays;
// Arms: 0 no recording, 1 frame intervals only, 2 frame intervals and passes.
static void arm(unsigned n) {
  drain();
  usleep(60000); // display callbacks of the last frames
  if (p_worker) dispatch_sync(p_worker, ^{});
  os_unfair_lock_lock(&h_lock);
  h_stop = !n;
  if (!n) h_next = h_seq + 1;
  os_unfair_lock_unlock(&h_lock);
  if (h_seq) {
    atomic_store(&h_pipe.read, atomic_load(&h_pipe.write));
    atomic_store(&h_pipe.armed, n != 0);
  }
  p_ready = n == 2;
}
static void bench(CAMetalLayer *layer, unsigned cycles, unsigned length) {
  static const unsigned order[6] = {0, 1, 2, 2, 1, 0};
  const unsigned total = cycles * 6 * length;
  struct sample *s = calloc(total, sizeof(*s));
  displays = calloc(total, sizeof(double));
  enum { WARM = 60 };
  spans = calloc(total + WARM, sizeof(*spans));
  begin();
  for (unsigned warm = 0; warm < WARM; ++warm) { // creates both recorders
    @autoreleasepool {
      dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
      id<CAMetalDrawable> d = (id)make(_MetalLayer_nextDrawable, (obj_handle_t)layer);
      present.info.colors[0].texture = (obj_handle_t)d.texture;
      frame(d, &present);
    }
  }
  for (unsigned i = 0; i < total; ++i) {
    if (i % length == 0) arm(order[i / length % 6]);
    @autoreleasepool {
      dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
      id<CAMetalDrawable> d = (id)make(_MetalLayer_nextDrawable, (obj_handle_t)layer);
      present.info.colors[0].texture = (obj_handle_t)d.texture;
      [d addPresentedHandler:^(id<MTLDrawable> x) { displays[i] = x.presentedTime; }];
      s[i].all = cpu_all(); s[i].cpu = cpu_thread(); s[i].begin = s[i].wall = CACurrentMediaTime();
      frame(d, &present);
      s[i].wall = CACurrentMediaTime() - s[i].wall; s[i].cpu = cpu_thread() - s[i].cpu;
    }
  }
  arm(0);
  p_ready = true;
  finish();
  usleep(200000);
  for (unsigned i = 0; i < total; ++i)
    printf("SAMPLE %u %u %u %.3f %.3f %.3f %.3f %.3f %.3f %.3f\n", i / length, order[i / length % 6], i % length,
           s[i].wall * 1e6, s[i].cpu * 1e6, i + 1 < total ? (s[i + 1].all - s[i].all) * 1e6 : 0, displays[i] * 1e6,
           spans[i + WARM].busy * 1e6, spans[i + WARM].first * 1e6, spans[i + WARM].last * 1e6);
}

// Nanoseconds a call for the parts too small to show in a whole frame.
static void cost(void) {
  enum { N = 200000, ROUNDS = 9 };
  event = make(_MTLDevice_newSharedEvent, (obj_handle_t)device);
  begin();
  for (unsigned i = 0; i < 8; ++i) {
    dispatch_semaphore_wait(flight, DISPATCH_TIME_FOREVER);
    Quiet *q = quiet(0);
    frame(q, NULL);
    drain();
    answer(q, CACurrentMediaTime());
  }
  const id<MTLTexture> plain_ = (id)passes[W_PASSES - 1].info.colors[0].texture, viewed = (id)passes[W_SHADOW + 3].info.colors[0].texture;
  obj_handle_t cmd = make(_MTLCommandQueue_commandBuffer, uploads), blit = make(_MTLCommandBuffer_blitCommandEncoder, cmd);
  assert(p_now.row && p_now.encoder == blit && p_placed(viewed) && !p_placed(plain_));
  const struct wmtcmd_base *copies = upload_head->next.ptr;
  const char *names[5] = {"attachment", "attachment through a view", "six copies", "fence signal", "fence wait"};
  for (unsigned k = 0; k < 5; ++k) {
    double best = 1e9;
    for (unsigned r = 0; r < ROUNDS; ++r) {
      const uint64_t from = p_clock();
      for (unsigned i = 0; i < N; ++i) {
        if (k < 2) atomic_fetch_add_explicit(&p_waits, p_placed(k ? viewed : plain_), memory_order_relaxed);
        if (k == 2) p_walk_blit(blit, copies);
        if (k == 3) p_signal(event, i);
        if (k == 4) p_wait(event, i);
      }
      best = fmin(best, (double)(p_clock() - from) / N);
    }
    printf("COST %.1f %s\n", best, names[k]);
  }
  plain(_MTLCommandEncoder_endEncoding, blit);
  plain(_MTLCommandBuffer_commit, cmd);
  finish();
}

int main(int argc, char **argv) {
  assert(argc > 1);
  setvbuf(stdout, NULL, _IOFBF, 1 << 20);
  @autoreleasepool {
    layers[0] = [[NSObject alloc] init]; layers[1] = [[NSObject alloc] init];
    scene();
    struct target t = target(WMTPixelFormatBGRA8Unorm, 1600, 1000, 1);
    open_pass(&present, 0, &t, 1, NULL, false, false);
    use(&present, pipeline("vs_full", "ps_mainc0000001", &t, 1, 0, false), true);
    draw(&present, 1, 1, false, false, false);
    truth();
    if (!strcmp(argv[1], "cost")) { cost(); return 0; }
    if (!strcmp(argv[1], "late") || !strcmp(argv[1], "threads")) {
      (argv[1][0] == 'l' ? late : threads)();
      written();
      printf("PIXELS %016llx\n", (unsigned long long)pixels());
      return 0;
    }
    if (strcmp(argv[1], "screen")) return offscreen(argv[1]);
    const unsigned cycles = atoi(argv[2]), length = atoi(argv[3]);
    const bool sync = atoi(argv[4]);
    [NSApplication sharedApplication];
    // Takes neither focus nor input.
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    NSRect at = NSMakeRect(40, 40, 400, 250);
    NSWindow *window = [[NSWindow alloc] initWithContentRect:at styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered defer:NO];
    CAMetalLayer *layer = [CAMetalLayer layer];
    layer.device = device;
    layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    layer.drawableSize = CGSizeMake(1600, 1000);
    layer.displaySyncEnabled = sync;
    window.contentView.wantsLayer = YES;
    window.contentView.layer = layer;
    window.ignoresMouseEvents = YES;
    window.level = NSFloatingWindowLevel;
    [window orderFrontRegardless];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{
      bench(layer, cycles, length);
      fflush(stdout);
      exit(0);
    });
    [NSApp run];
  }
  return 0;
}
