// The patched bridge thunks and stage_store.h against a mock converter. The mock
// writes every input it can observe into its output, by its own code. A key that
// misses an input therefore returns the wrong text instead of passing quietly.
#import <Foundation/Foundation.h>
#include <errno.h>
#include <fcntl.h>
#include <fenv.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdarg.h>
#include <sys/stat.h>
#include <unistd.h>
#include "airconv_thunks.h"

typedef int NTSTATUS;
#define STATUS_SUCCESS 0
#define H_TIMER(kind)
#ifndef MOCK_BUILD
#define MOCK_BUILD "first"
#endif
// Stands for any difference between two converter builds.
__attribute__((used)) static const char build_text[] = "mock converter build " MOCK_BUILD;

NSString *MTLGetShaderCachePath(void) {
  const char *p = getenv("MOCK_APPLE_CACHE");
  return p ? [NSString stringWithUTF8String:p] : nil;
}

static void need(bool ok, const char *what) {
  if (!ok) {
    fprintf(stderr, "FAIL %s\n", what);
    _Exit(1);
  }
}

// Mock converter
struct text { size_t used, size; char *p; };
static void say(struct text *t, const char *f, ...) {
  va_list a, b;
  va_start(a, f);
  va_copy(b, a);
  int n = vsnprintf(NULL, 0, f, a);
  if (t->used + n + 1 > t->size) t->p = realloc(t->p, t->size = 2 * (t->used + n + 1));
  t->used += vsnprintf(t->p + t->used, n + 1, f, b);
  va_end(a);
  va_end(b);
}
struct mock_shader { size_t size; unsigned char bytes[]; };
static atomic_uint initialized, compiled, live_shaders, live_codes;

static void mock_reflect(const unsigned char *bytes, size_t size, struct MTL_SHADER_REFLECTION *r) {
  memset(r, 0, sizeof(*r));
  for (size_t i = 0; i < size; ++i) r->ThreadgroupSize[i % 3] = r->ThreadgroupSize[i % 3] * 131 + bytes[i];
  r->UAVSlotMask = size;
  r->ConstantBufferSlotMask = bytes[0];
}
int SM50Initialize(const void *bytes, size_t size, sm50_shader_t *out, struct MTL_SHADER_REFLECTION *r, sm50_error_t *error) {
  atomic_fetch_add(&initialized, 1);
  if (*(const char *)bytes == 'F') {
    if (error) *error = strdup("bad shader");
    return 1;
  }
  if (error) *error = NULL;
  struct mock_shader *s = malloc(sizeof(*s) + size);
  memcpy(s->bytes, bytes, s->size = size);
  mock_reflect(s->bytes, size, r);
  if (getenv("MOCK_REFLECT")) r->NumArguments = 7;
  atomic_fetch_add(&live_shaders, 1);
  *out = s;
  return 0;
}
void SM50Destroy(sm50_shader_t s) { free(s); atomic_fetch_sub(&live_shaders, 1); }

static void describe(struct text *t, const char *kind, const struct mock_shader *a, const struct mock_shader *b,
                     struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *arg, const char *name) {
  say(t, "%s %s [", kind, name);
  for (size_t i = 0; i < a->size; ++i) say(t, "%02x", a->bytes[i]);
  if (b) say(t, "][");
  for (size_t i = 0; b && i < b->size; ++i) say(t, "%02x", b->bytes[i]);
  say(t, "]");
  for (; arg; arg = arg->next) {
    say(t, " t%u:", arg->type);
    switch (arg->type) {
    case SM50_SHADER_COMMON: { struct SM50_SHADER_COMMON_DATA *v = (void *)arg; say(t, "%u,%u", v->metal_version, v->flags); break; }
    case SM50_SHADER_PSO_PIXEL_SHADER: {
      struct SM50_SHADER_PSO_PIXEL_SHADER_DATA *v = (void *)arg;
      say(t, "%u,%d,%d,%u", v->sample_mask, v->dual_source_blending, v->disable_depth_output, v->unorm_output_reg_mask);
      for (int i = 0; i < 8; ++i) say(t, ",%u", v->pixel_formats[i]);
      break;
    }
    case SM50_SHADER_IA_INPUT_LAYOUT: {
      struct SM50_SHADER_IA_INPUT_LAYOUT_DATA *v = (void *)arg;
      say(t, "%u,%u", v->index_buffer_format, v->slot_mask);
      for (uint32_t i = 0; i < v->num_elements; ++i)
        say(t, ";%u,%u,%u,%u,%u,%u", v->elements[i].reg, v->elements[i].slot, v->elements[i].aligned_byte_offset,
            v->elements[i].format, v->elements[i].step_function, v->elements[i].step_rate);
      break;
    }
    case SM50_SHADER_PSO_GEOMETRY_SHADER: say(t, "%d", ((struct SM50_SHADER_PSO_GEOMETRY_SHADER_DATA *)arg)->strip_topology); break;
    case SM50_SHADER_GS_PASS_THROUGH: { struct SM50_SHADER_GS_PASS_THROUGH_DATA *v = (void *)arg; say(t, "%u,%d", v->DataEncoded, v->RasterizationDisabled); break; }
    case SM50_SHADER_ROOT_SIGNATURE: case SM50_SHADER_ROOT_SIGNATURE2: {
      struct SM50_SHADER_ROOT_SIGNATURE_DATA *v = (void *)arg;
      for (size_t i = 0; i < v->bytecode_length; ++i) say(t, "%02x", ((const unsigned char *)v->bytecode)[i]);
      break;
    }
    case SM50_SHADER_PSO_TESSELLATOR: say(t, "%u", ((struct SM50_SHADER_PSO_TESSELLATOR_DATA *)arg)->max_potential_tess_factor); break;
    default: break;
    }
  }
  say(t, " round %d", fegetround()); // of the thread that converts
  if (getenv("MOCK_SALT")) say(t, " salt %s", getenv("MOCK_SALT"));
  if (getenv("MOCK_BIG")) for (int i = 0; i < 1 << 15; ++i) say(t, "................................");
}
static int emit(const char *kind, sm50_shader_t a, sm50_shader_t b, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *args,
                const char *name, sm50_bitcode_t *code, sm50_error_t *error) {
  need(!((uintptr_t)a & 1) && !((uintptr_t)b & 1), "converter received a store handle");
  atomic_fetch_add(&compiled, 1);
  if (error) *error = NULL;
  if (!strcmp(name, "fail")) {
    if (error) *error = strdup("bad stage");
    return 1;
  }
  struct text *t = calloc(1, sizeof(*t));
  describe(t, kind, a, b, args, name);
  for (struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *arg = args; arg; arg = arg->next)
    if (arg->type == SM50_SHADER_VERTEX_READS) {
      struct SM50_SHADER_VERTEX_READS_DATA *v = (void *)arg;
      v->count = 1 + t->used % 16;
      for (uint32_t i = 0; i < v->count; ++i) v->slots[i].parameter = t->used + i, v->slots[i].qword = 3 * i, v->slots[i].offset = i ^ 9;
    }
  atomic_fetch_add(&live_codes, 1);
  *code = t;
  return 0;
}
int SM50Compile(sm50_shader_t s, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *a, const char *n, sm50_bitcode_t *c, sm50_error_t *e) { return emit("stage", s, NULL, a, n, c, e); }
int SM50CompileGeometryPipelineVertex(sm50_shader_t v, sm50_shader_t g, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *a, const char *n, sm50_bitcode_t *c, sm50_error_t *e) { return emit("gsv", v, g, a, n, c, e); }
int SM50CompileGeometryPipelineGeometry(sm50_shader_t v, sm50_shader_t g, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *a, const char *n, sm50_bitcode_t *c, sm50_error_t *e) { return emit("gsg", v, g, a, n, c, e); }
int SM50CompileTessellationPipelineHull(sm50_shader_t v, sm50_shader_t g, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *a, const char *n, sm50_bitcode_t *c, sm50_error_t *e) { return emit("hull", v, g, a, n, c, e); }
int SM50CompileTessellationPipelineDomain(sm50_shader_t v, sm50_shader_t g, struct SM50_SHADER_COMPILATION_ARGUMENT_DATA *a, const char *n, sm50_bitcode_t *c, sm50_error_t *e) { return emit("domain", v, g, a, n, c, e); }
void SM50GetCompiledBitcode(sm50_bitcode_t c, struct SM50_COMPILED_BITCODE *o) { o->Data = ((struct text *)c)->p; o->Size = ((struct text *)c)->used; }
void SM50DestroyBitcode(sm50_bitcode_t c) { free(((struct text *)c)->p); free(c); atomic_fetch_sub(&live_codes, 1); }
size_t SM50GetErrorMessage(sm50_error_t e, char *b, size_t n) { return snprintf(b, n, "%s", (char *)e); }
void SM50FreeError(sm50_error_t e) { free(e); }
void SM50GetArgumentsInfo(sm50_shader_t s, struct MTL_SM50_SHADER_ARGUMENT *c, struct MTL_SM50_SHADER_ARGUMENT *a) {
  need(!((uintptr_t)s & 1), "arguments received a store handle");
  (void)c;
  a->SM50BindingSlot = (uint32_t)((struct mock_shader *)s)->size;
}

// Calls that can wait for the disk are watched. Threads that ask for stages may
// open and read entries, but updating a timestamp belongs to the writer queue.
static __thread bool asking;
static int watched_futimens(int fd, const struct timespec *times) {
  need(!asking, "timestamp written by a thread that asked for a stage");
  return futimens(fd, times);
}
static int watched_openat(int dir, const char *name, int flags, ...) {
  int mode = 0;
  if (flags & O_CREAT) {
    va_list a;
    va_start(a, flags);
    mode = va_arg(a, int);
    va_end(a);
    if (getenv("MOCK_NO_MARKER") && strncmp(name, "new-", 4)) {
      errno = ENOSPC;
      return -1;
    }
  }
  return openat(dir, name, flags, mode);
}
#define futimens watched_futimens
#define openat watched_openat
#include "thunks.inc"
#undef openat
#undef futimens

// Every variant changes one input of a shared base.
enum { STAGE, GSV, GSG };
struct chain {
  struct SM50_SHADER_ROOT_SIGNATURE_DATA root, root2;
  struct SM50_SHADER_VERTEX_READS_DATA reads;
  struct SM50_SHADER_IA_INPUT_LAYOUT_DATA ia;
  struct SM50_SHADER_PSO_PIXEL_SHADER_DATA pixel;
  struct SM50_SHADER_PSO_GEOMETRY_SHADER_DATA geometry;
  struct SM50_SHADER_GS_PASS_THROUGH_DATA pass;
  struct SM50_SHADER_PSO_TESSELLATOR_DATA unknown;
  struct SM50_SHADER_COMMON_DATA common;
  struct SM50_IA_INPUT_ELEMENT elements[3];
  unsigned char signature[16], shader[16], other[16];
  size_t shader_size;
  const char *name;
  int kind;
  bool use[9];
  void *first;
};
enum { ROOT, ROOT2, READS, IA, PIXEL, GEOMETRY, PASS, UNKNOWN, COMMON };
static const unsigned flags[] = {FLAGS}; // every one in the header
enum { FLAG_COUNT = sizeof(flags) / sizeof(*flags), VARIANTS = 54 + FLAG_COUNT };
static bool make(struct chain *c, int v) {
  memset(c, 0xa5, sizeof(*c)); // padding must never reach the key
  for (int i = 0; i < 16; ++i) c->signature[i] = i, c->shader[i] = 40 + i, c->other[i] = 90 + i;
  c->shader_size = 16;
  c->name = "main";
  c->kind = STAGE;
  memset(c->use, 0, sizeof(c->use));
  c->use[ROOT] = c->use[COMMON] = true;
  c->root.type = SM50_SHADER_ROOT_SIGNATURE, c->root.bytecode = c->signature, c->root.bytecode_length = 12;
  c->root2.type = SM50_SHADER_ROOT_SIGNATURE2, c->root2.bytecode = c->signature, c->root2.bytecode_length = 12;
  memset(&c->reads, 0, sizeof(c->reads));
  c->reads.type = SM50_SHADER_VERTEX_READS;
  c->common.type = SM50_SHADER_COMMON, c->common.metal_version = 310, c->common.flags = 0;
  c->ia.type = SM50_SHADER_IA_INPUT_LAYOUT, c->ia.index_buffer_format = 0, c->ia.slot_mask = 1, c->ia.num_elements = 2, c->ia.elements = c->elements;
  for (int i = 0; i < 3; ++i) c->elements[i] = (struct SM50_IA_INPUT_ELEMENT){i, 0, 4 * i, 30, 0, 1};
  c->pixel.type = SM50_SHADER_PSO_PIXEL_SHADER, c->pixel.sample_mask = ~0u, c->pixel.dual_source_blending = c->pixel.disable_depth_output = false;
  c->pixel.unorm_output_reg_mask = 0;
  for (int i = 0; i < 8; ++i) c->pixel.pixel_formats[i] = 0;
  c->geometry.type = SM50_SHADER_PSO_GEOMETRY_SHADER, c->geometry.strip_topology = false;
  c->pass.type = SM50_SHADER_GS_PASS_THROUGH, c->pass.DataEncoded = 5, c->pass.RasterizationDisabled = false;
  c->unknown.type = SM50_SHADER_PSO_TESSELLATOR, c->unknown.max_potential_tess_factor = 4;
  bool stored = true;
  int k = v;
  if (k < 8) {
    switch (k) {
    case 1: c->shader[15] ^= 1; break;
    case 2: c->shader_size = 15; break;
    case 3: c->name = "main2"; break;
    case 4: c->signature[11] ^= 1; break;
    case 5: c->root.bytecode_length = 11; break;
    case 6: c->common.metal_version = 320; break;
    case 7: c->use[ROOT] = false; break;
    }
  } else if ((k -= 8) < FLAG_COUNT) {
    c->common.flags = flags[k];
  } else if ((k -= FLAG_COUNT) < 14) { // vertex, input layout and texture reads
    c->use[IA] = true, c->use[READS] = k != 1;
    switch (k) {
    case 2: c->ia.index_buffer_format = 1; break;
    case 3: c->ia.slot_mask = 3; break;
    case 4: c->ia.num_elements = 1; break;
    case 5: c->ia.num_elements = 3; break;
    case 6: c->ia.num_elements = 0; break;
    case 7: c->elements[1].reg = 9; break;
    case 8: c->elements[1].slot = 2; break;
    case 9: c->elements[1].aligned_byte_offset = 8; break;
    case 10: c->elements[1].format = 31; break;
    case 11: c->elements[1].step_function = 1; break;
    case 12: c->elements[1].step_rate = 2; break;
    case 13: c->elements[0].reg = 1, c->elements[1].reg = 0; break;
    }
  } else if ((k -= 14) < 13) { // pixel
    c->use[PIXEL] = true;
    if (k == 1) c->pixel.sample_mask = 1;
    if (k == 2) c->pixel.dual_source_blending = true;
    if (k == 3) c->pixel.disable_depth_output = true;
    if (k == 4) c->pixel.unorm_output_reg_mask = 1;
    if (k >= 5) c->pixel.pixel_formats[k - 5] = 80;
  } else if ((k -= 13) < 5) { // geometry
    c->kind = k & 1 ? GSG : GSV;
    c->use[GEOMETRY] = true;
    if (k >= 2) c->geometry.strip_topology = true;
    if (k == 4) c->other[3] ^= 1;
  } else if ((k -= 5) < 5) {
    c->use[PASS] = k < 3, c->use[ROOT2] = k >= 3;
    if (k == 1) c->pass.DataEncoded = 6;
    if (k == 2) c->pass.RasterizationDisabled = true;
    if (k == 4) c->root2.bytecode_length = 10;
  } else if ((k -= 5) < 4) { // never stored
    stored = false;
    if (k == 0) c->use[UNKNOWN] = true;
    if (k == 1) c->use[UNKNOWN] = true, c->unknown.max_potential_tess_factor = 5;
    if (k == 2) c->name = "fail";
    if (k == 3) c->use[READS] = true, c->reads.count = 2;
  } else { // same bytes, split differently between adjacent inputs
    k -= 4;
    if (k == 0) c->name = "main(", c->shader_size = 12;
    if (k == 1) c->use[ROOT2] = true, c->root.bytecode_length = 4, c->root2.bytecode = c->signature + 4, c->root2.bytecode_length = 8;
    if (k == 2) c->use[ROOT2] = true, c->root.bytecode_length = 8, c->root2.bytecode = c->signature + 8, c->root2.bytecode_length = 4;
    if (k == 3) c->use[ROOT] = false, c->use[ROOT2] = true;
    if (k == 4) c->use[COMMON] = false;
  }
  void *parts[] = {&c->root, &c->root2, &c->reads, &c->ia, &c->pixel, &c->geometry, &c->pass, &c->unknown, &c->common}, *next = NULL;
  for (int i = 9; i--;)
    if (c->use[i]) {
      memcpy(parts[i], &next, sizeof(next));
      next = parts[i];
    }
  c->first = next;
  return stored;
}

struct run { bool pair, scribble, twice; };
static sm50_shader_t start(const unsigned char *bytes, size_t size, bool scribble) {
  unsigned char *copy = malloc(size);
  memcpy(copy, bytes, size);
  struct MTL_SHADER_REFLECTION got, want;
  memset(&got, 0x5a, sizeof(got));
  sm50_shader_t s = NULL;
  sm50_error_t error = (void *)8;
  struct sm50_initialize_params p = {copy, size, &s, &got, &error, -1};
  thunk_SM50Initialize(&p);
  need(!p.ret && s && !error, "initialize");
  mock_reflect(bytes, size, &want);
  if (!getenv("MOCK_REFLECT")) need(!memcmp(&got, &want, sizeof(got)), "reflection");
  if (scribble) memset(copy, 'F', size); // the caller owned it only during the call
  free(copy);
  return s;
}
static void check(struct chain *c, struct chain *fresh, sm50_bitcode_t code) {
  need(code != NULL, "no code");
  struct mock_shader *a = malloc(sizeof(*a) + 16), *b = malloc(sizeof(*b) + 16);
  memcpy(a->bytes, fresh->shader, a->size = fresh->shader_size);
  memcpy(b->bytes, fresh->other, b->size = 16);
  sm50_bitcode_t want = NULL;
  const char *names[] = {"stage", "gsv", "gsg"};
  emit(names[fresh->kind], a, fresh->kind ? b : NULL, fresh->first, fresh->name, &want, NULL);
  atomic_fetch_sub(&compiled, 1);
  struct SM50_COMPILED_BITCODE got = {0}, exact = {0};
  struct sm50_get_compiled_bitcode_params p = {code, &got};
  thunk_SM50GetCompiledBitcode(&p);
  SM50GetCompiledBitcode(want, &exact);
  if (got.Size != exact.Size || memcmp(got.Data, exact.Data, exact.Size)) {
    fprintf(stderr, "wanted %.*s\nreceived %.*s\n", (int)MIN(exact.Size, 300), (char *)exact.Data, (int)MIN(got.Size, 300), (char *)got.Data);
    need(false, "wrong code");
  }
  if (c->use[READS])
    need(c->reads.count == fresh->reads.count && !memcmp(c->reads.slots, fresh->reads.slots, sizeof(c->reads.slots)), "texture reads");
  SM50DestroyBitcode(want);
  struct sm50_destroy_bitcode_params d = {code};
  thunk_SM50DestroyBitcode(&d);
  free(a);
  free(b);
}
static void single(int v, struct run r) {
  struct chain c, fresh;
  make(&c, v);
  make(&fresh, v);
  sm50_shader_t a = start(c.shader, c.shader_size, r.scribble), b = c.kind ? start(c.other, 16, r.scribble) : NULL;
  for (int round = 0; round < 1 + r.twice; ++round) {
    if (round) make(&c, v), make(&fresh, v);
    sm50_bitcode_t code = NULL;
    sm50_error_t error = (void *)8;
    int ret;
    if (c.kind == STAGE) {
      struct sm50_compile_params p = {a, c.first, c.name, &code, &error, -1};
      thunk_SM50Compile(&p);
      ret = p.ret;
    } else if (c.kind == GSV) {
      struct sm50_compile_geometry_pipeline_vertex_params p = {.vertex = a, .geometry = b, .vertex_args = c.first, .func_name = c.name, .bitcode = &code, .error = &error, .ret = -1};
      thunk_SM50CompileGeometryPipelineVertex(&p);
      ret = p.ret;
    } else {
      struct sm50_compile_geometry_pipeline_geometry_params p = {.vertex = a, .geometry = b, .geometry_args = c.first, .func_name = c.name, .bitcode = &code, .error = &error, .ret = -1};
      thunk_SM50CompileGeometryPipelineGeometry(&p);
      ret = p.ret;
    }
    if (!strcmp(c.name, "fail")) {
      need(ret == 1 && error && !strcmp(error, "bad stage") && !code, "failure must reach the caller");
      SM50FreeError(error);
    } else {
      need(!ret && !error, "compile");
      check(&c, &fresh, code);
    }
  }
  struct MTL_SM50_SHADER_ARGUMENT info = {0};
  struct sm50_get_arguments_info_params q = {.shader = a, .arguments = &info};
  if (r.twice) thunk_SM50GetArgumentsInfo(&q), need(info.SM50BindingSlot == c.shader_size, "arguments");
  struct sm50_destroy_params d = {a};
  thunk_SM50Destroy(&d);
  if (b) d.shader = b, thunk_SM50Destroy(&d);
}
#ifdef __x86_64__
// The optional request that converts a vertex and a pixel stage together.
static void pair(int vertex, int pixel, bool scribble) {
  struct chain v, p, fv, fp;
  make(&v, vertex), make(&fv, vertex), make(&p, pixel), make(&fp, pixel);
  sm50_shader_t vs = start(v.shader, v.shader_size, scribble), ps = start(p.shader, p.shader_size, scribble);
  sm50_bitcode_t vc = NULL, pc = NULL;
  sm50_error_t ve = NULL, pe = NULL;
  struct SM50_SHADER_TRANSLATE_PAIR_DATA r = {.header = {v.first, SM50_SHADER_TRANSLATE_PAIR_V1}, .size = sizeof(r), .pixel = ps,
      .args = p.first, .name = p.name, .code = &pc, .error = &pe, .result = -1};
  struct sm50_compile_params q = {vs, &r, v.name, &vc, &ve, -1};
  thunk_SM50Compile(&q);
  need(!q.ret && !ve, "paired vertex");
  if (!r.handled) {
    need(!pc, "unhandled pixel output");
    struct sm50_compile_params s = {ps, p.first, p.name, &pc, &pe, -1};
    thunk_SM50Compile(&s);
    r.result = s.ret;
  }
  need(!r.result && !pe, "paired pixel");
  check(&v, &fv, vc);
  check(&p, &fp, pc);
  struct sm50_destroy_params d = {vs};
  thunk_SM50Destroy(&d);
  d.shader = ps, thunk_SM50Destroy(&d);
}
#endif

struct job { struct run r; unsigned seed; int first, count; };
static void *work(void *p) {
  struct job *j = p;
  asking = true;
  if (getenv("MOCK_ROUND")) fesetround(FE_UPWARD);
  int order[VARIANTS];
  for (int i = 0; i < VARIANTS; ++i) order[i] = i;
  for (int i = VARIANTS; i > 1; --i) {
    int k = rand_r(&j->seed) % i, t = order[i - 1];
    order[i - 1] = order[k], order[k] = t;
  }
  for (int i = 0; i < j->count; ++i) {
    int v = order[i % VARIANTS];
#ifdef __x86_64__
    if (j->r.pair) {
      pair(13 + v % 14, 27 + v % 13, j->r.scribble);
      continue;
    }
#endif
    single(v, j->r);
  }
  return NULL;
}

// Every damaged byte, every truncation and an extra byte must read as a miss.
static void damage(void) {
  struct ss_digest key;
  memset(&key, 7, sizeof(key));
  need(ss_mode() == SS_REUSE, "store");
  struct ss_reads reads = {2, {{1, 2, 3}, {4, 5, 6}}};
  char data[40] = "converted", name[SS_HEX + 1];
  ss_name(name, &key);
  unsigned rejected = 0;
  for (int kind = 0; kind < 2; ++kind)
    for (size_t at = 0; at <= sizeof(struct ss_head) + sizeof(data); ++at) {
      ss_save(&key, SS_STAGE, &reads, data, sizeof(data));
      dispatch_sync(ss.writer, ^{});
      struct ss_file *f = ss_load(&key, SS_STAGE);
      need(f && f->head.size == sizeof(data) && !memcmp(f->data, data, sizeof(data)) && !memcmp(&f->head.reads, &reads, sizeof(reads)), "round trip");
      free(f);
      int fd = openat(ss.dir, name, O_RDWR);
      need(fd >= 0, "open entry");
      unsigned char b = 0;
      if (kind) need(at == sizeof(struct ss_head) + sizeof(data) ? pwrite(fd, &b, 1, at) == 1 : !ftruncate(fd, at), "truncate");
      else if (at < sizeof(struct ss_head) + sizeof(data)) {
        need(pread(fd, &b, 1, at) == 1, "read");
        b ^= 1u << at % 8;
        need(pwrite(fd, &b, 1, at) == 1, "write");
      } else {
        close(fd);
        continue;
      }
      close(fd);
      need(!ss_load(&key, SS_STAGE), "damaged entry accepted");
      need(faccessat(ss.dir, name, F_OK, 0), "damaged entry kept");
      ++rejected;
    }
  struct ss_digest other = key;
  other.b[0] ^= 1;
  ss_save(&key, SS_STAGE, &reads, data, sizeof(data));
  dispatch_sync(ss.writer, ^{});
  need(!ss_load(&key, SS_GEOMETRY), "wrong kind accepted");
  ss_save(&key, SS_STAGE, &reads, data, sizeof(data));
  dispatch_sync(ss.writer, ^{});
  char moved[SS_HEX + 1];
  ss_name(moved, &other);
  need(!renameat(ss.dir, name, ss.dir, moved) && !ss_load(&other, SS_STAGE), "entry accepted under another key");
  printf("rejected=%u\n", rejected);
}

// What a delayed timestamp may touch, with the writer held back until the end.
static void touches(void) {
  need(ss_mode() == SS_REUSE, "store");
  dispatch_sync(ss.writer, ^{});
  enum { USED, GONE, REPLACED, LINKED, FOLDER, REFRESHED, CASES };
  char data[40] = "converted", name[CASES][SS_HEX + 1];
  struct ss_digest key[CASES];
  const struct timespec old[2] = {{1000, 5}, {1000, 5}}, newer[2] = {{2000, 7}, {2000, 7}};
  for (int i = 0; i < CASES; ++i) {
    memset(key + i, 11 + i, sizeof(*key));
    ss_name(name[i], key + i);
    ss_save(key + i, SS_STAGE, NULL, data, sizeof(data));
  }
  dispatch_sync(ss.writer, ^{});
  for (int i = 0; i < CASES; ++i) need(!utimensat(ss.dir, name[i], old, 0), "age");
  int fd = openat(ss.dir, "outside", O_WRONLY | O_CREAT, 0600);
  need(fd >= 0 && !futimens(fd, old) && !close(fd), "outside");
  dispatch_suspend(ss.writer);
  asking = true;
  for (int i = 0; i < CASES; ++i) {
    struct ss_file *f = ss_load(key + i, SS_STAGE);
    need(f != NULL, "aged entry");
    free(f);
  }
  for (int i = 0; i < 2 * SS_MAX_TOUCHES; ++i) free(ss_load(key + USED, SS_STAGE));
  need(atomic_load(&ss_touching) == SS_MAX_TOUCHES, "waiting timestamps are bounded");
  asking = false;
  need(!unlinkat(ss.dir, name[GONE], 0) && !unlinkat(ss.dir, name[LINKED], 0) && !unlinkat(ss.dir, name[FOLDER], 0), "remove");
  need(!symlinkat("outside", ss.dir, name[LINKED]) && !mkdirat(ss.dir, name[FOLDER], 0700), "in place of an entry");
  need(!utimensat(ss.dir, name[FOLDER], old, 0), "age folder");
  // Another process renamed its own copy into place. It even has the same age.
  fd = openat(ss.dir, "new-1-1", O_WRONLY | O_CREAT, 0600);
  need(fd >= 0 && !futimens(fd, old) && !close(fd) && !renameat(ss.dir, "new-1-1", ss.dir, name[REPLACED]), "replace");
  need(!utimensat(ss.dir, name[REFRESHED], newer, 0), "refresh elsewhere");
  dispatch_resume(ss.writer);
  dispatch_sync(ss.writer, ^{});
  struct stat st;
  need(!fstatat(ss.dir, name[USED], &st, 0) && time(NULL) - st.st_mtime < 600, "use refreshes an entry");
  need(fstatat(ss.dir, name[GONE], &st, 0) && errno == ENOENT, "a removed entry stays removed");
  need(!fstatat(ss.dir, name[REPLACED], &st, 0) && st.st_mtime == 1000, "a replaced entry keeps its time");
  need(!fstatat(ss.dir, "outside", &st, 0) && st.st_mtime == 1000, "nothing is touched through a link");
  need(!fstatat(ss.dir, name[FOLDER], &st, 0) && st.st_mtime == 1000, "a folder keeps its time");
  need(!fstatat(ss.dir, name[REFRESHED], &st, 0) && st.st_mtime == 2000, "a refreshed entry keeps its time");
  need(!atomic_load(&ss_touching), "every timestamp was accounted for");
  puts("touched=1");
}

// Another process leaves its marker between this one's start and its own mismatch.
static void marked(void) {
  need(ss_mode() == SS_VERIFY, "store");
  int fd = openat(ss.dir, ss.marker, O_WRONLY | O_CREAT | O_EXCL, 0600);
  need(fd >= 0 && !close(fd), "marker");
  struct ss_digest key;
  memset(&key, 3, sizeof(key));
  ss_mismatch("this test", &key);
  need(ss_mode() == SS_OFF, "closed");
  puts("marked=1");
}

int main(int argc, char **argv) {
  need(argc > 1, "command");
  if (!strcmp(argv[1], "marked")) {
    marked();
    return 0;
  }
  if (!strcmp(argv[1], "damage")) {
    damage();
    return 0;
  }
  if (!strcmp(argv[1], "touches")) {
    touches();
    return 0;
  }
  struct job jobs[16];
  pthread_t threads[16];
  const int n = argc > 2 ? atoi(argv[2]) : 1, count = argc > 3 ? atoi(argv[3]) : VARIANTS;
  need(n > 0 && n <= 16, "threads");
  for (int i = 0; i < n; ++i) {
    jobs[i] = (struct job){{strchr(argv[1], 'p'), strchr(argv[1], 's'), strchr(argv[1], 't')}, 17u * i + (unsigned)getpid(), 0, count};
    need(!pthread_create(threads + i, NULL, work, jobs + i), "thread");
  }
  for (int i = 0; i < n; ++i) pthread_join(threads[i], NULL);
  if (!strchr(argv[1], 's')) {
    // A rejected shader keeps the converter's own error and handle.
    sm50_shader_t s = NULL;
    sm50_error_t error = NULL;
    struct MTL_SHADER_REFLECTION r;
    struct sm50_initialize_params p = {"Fbad", 4, &s, &r, &error, -1};
    const unsigned before = atomic_load(&initialized);
    thunk_SM50Initialize(&p);
    need(p.ret == 1 && !s && error && !strcmp(error, "bad shader"), "initialize error");
    need(atomic_load(&initialized) == before + 1, "initialize once");
    atomic_fetch_sub(&initialized, 1);
    SM50FreeError(error);
  }
  if (ss.writer) dispatch_sync(ss.writer, ^{});
  need(!atomic_load(&live_shaders) && !atomic_load(&live_codes), "leaked converter handle");
  printf("initialized=%u compiled=%u hits=%llu stored=%llu checked=%llu bad=%llu mismatches=%llu unwritten=%llu queued=%llu mode=%d\n",
         atomic_load(&initialized), atomic_load(&compiled), atomic_load(&ss_hits), atomic_load(&ss_stored), atomic_load(&ss_checked),
         atomic_load(&ss_bad), atomic_load(&ss_mismatches), atomic_load(&ss_unwritten), atomic_load(&ss_queued), ss.mode);
  return 0;
}
