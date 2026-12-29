// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// Converted shader stages kept across launches. Included by winemetal_unix.c only.
//
// Apple already keeps compiled pipelines on disk, keyed by the converted code.
// The conversion in front of it is a pure function of the shader bytes, the
// compile arguments and this converter, yet it is repeated in every process.
// Only that conversion is stored. No Metal object, draw or wait is affected.
//
// DXMT_LAB_STAGE_STORE=reuse   take a stored conversion, else convert and store it
// DXMT_LAB_STAGE_STORE=verify  always convert, then compare with the stored bytes
// DXMT_LAB_STAGE_STORE_PATH    absolute folder, default "stages" next to Apple's cache
// DXMT_LAB_STAGE_STORE_MB      size bound, 16 to 4096, default 512
// DXMT_LAB_STAGE_STORE_KEY=converter  keep the entries when only the rest of the renderer changed (patch 90)
//
// Every failure means an ordinary conversion. An entry is one immutable file,
// renamed into place when complete. Its name is the key and its contents carry
// the key and a checksum, so writers in several processes need no lock.
//
// If a stored conversion ever disagrees with a fresh one, the key is incomplete.
// That entry is removed and a marker keeps this build away from the folder, in
// every process and later launch, until the folder is deleted. With the key of
// patch 90 it keeps away every build that has the same converter.

#include <CommonCrypto/CommonDigest.h>
#include <dirent.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach-o/loader.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

// Without the header there is no name for the converter, and the key of patch 90
// does not exist. The renderer then does not even know its setting.
#if __has_include("converter_id.h")
#include "converter_id.h"
#endif
#ifdef DXMT_CONVERTER_ID
_Static_assert(sizeof(DXMT_CONVERTER_ID) == 65, "a SHA-256 in hexadecimal");
#if defined(__x86_64__)
#include <xmmintrin.h>
#endif
#endif

enum { SS_OFF, SS_VERIFY, SS_REUSE };
enum { SS_REFLECTION = 1, SS_STAGE, SS_GEOMETRY_VERTEX, SS_GEOMETRY };
enum { SS_HEX = 2 * CC_SHA256_DIGEST_LENGTH, SS_MAX_SHADER = 4 << 20, SS_MAX_CODE = 32 << 20, SS_MAX_QUEUED = 64 << 20, SS_MAX_TOUCHES = 4096 };

static const char ss_magic[8] = {'D', 'X', 'S', 'T', 'A', 'G', 'E', '1'};
struct ss_digest { unsigned char b[CC_SHA256_DIGEST_LENGTH]; };
struct ss_reads { uint32_t count, slots[16][3], quads; };
struct ss_head {
  char magic[8];
  struct ss_digest key, sum; // sum covers this header, with sum itself zero, and the data
  uint32_t kind, reserved;
  uint64_t size;
  struct ss_reads reads;
};
_Static_assert(sizeof(struct ss_head) == 88 + 200 && sizeof(struct ss_reads) == 200, "no hidden padding");

// Handles given to the PE side. The converter returns aligned heap pointers, so
// a set low bit marks ours. Handles from the 32-bit thunks are never ours.
struct ss_shader {
  pthread_mutex_t lock;
  sm50_shader_t real; // created on the first miss
  struct ss_digest digest;
  size_t size;
  unsigned char bytes[];
};
struct ss_file { struct ss_head head; unsigned char data[]; };

static struct {
  int mode, dir;
  bool lasting; // patch 90, the key names the converter and not the whole build
  struct ss_digest base; // converter build, OS build, hardware model and layout
  char marker[9 + 2 * 16 + 1]; // names the converter build alone
  char lasting_marker[9 + 2 * 16 + 1]; // names the converter of patch 90, if it has a name
  uint64_t limit;
  dispatch_queue_t writer;
  // Writer queue only.
  uint64_t used;
  unsigned failures;
} ss = {.dir = -1};
static _Atomic(uint64_t) ss_lookups, ss_hits, ss_stored, ss_checked, ss_bad, ss_mismatches, ss_unwritten, ss_queued, ss_touching;
static atomic_bool ss_closed;

static void ss_report(void) {
  fprintf(stderr, "\nLABSTORE %s lookups=%llu hits=%llu stored=%llu checked=%llu bad=%llu mismatches=%llu unwritten=%llu\n",
          ss.mode == SS_VERIFY ? "verify" : "reuse", atomic_load(&ss_lookups), atomic_load(&ss_hits), atomic_load(&ss_stored),
          atomic_load(&ss_checked), atomic_load(&ss_bad), atomic_load(&ss_mismatches), atomic_load(&ss_unwritten));
}

__attribute__((destructor)) static void ss_exit(void) {
  if (atomic_load(&ss_lookups))
    ss_report();
}

static void ss_put(CC_SHA256_CTX *h, const void *p, size_t n) {
  while (n) {
    CC_LONG part = n > 1u << 30 ? 1u << 30 : (CC_LONG)n;
    CC_SHA256_Update(h, p, part);
    p = (const char *)p + part;
    n -= part;
  }
}
static void ss_u32(CC_SHA256_CTX *h, uint32_t n) { ss_put(h, &n, sizeof(n)); }
static void ss_blob(CC_SHA256_CTX *h, const void *p, uint64_t n) {
  ss_put(h, &n, sizeof(n));
  ss_put(h, p, n);
}

static bool ss_is_entry(const char *name) { return strlen(name) == SS_HEX && strspn(name, "0123456789abcdef") == SS_HEX; }
static bool ss_is_partial(const char *name) { return !strncmp(name, "new-", 4) && strspn(name + 4, "0123456789-") == strlen(name + 4); }
static void ss_name(char out[SS_HEX + 1], const struct ss_digest *key) {
  for (unsigned i = 0; i < sizeof(key->b); ++i)
    snprintf(out + 2 * i, 3, "%02x", key->b[i]);
}

// Anything but a clear "no such file" counts as distrust.
static bool ss_distrusted(void) { return !faccessat(ss.dir, ss.marker, F_OK, AT_SYMLINK_NOFOLLOW) || errno != ENOENT; }
static bool ss_mark(const char *marker) {
  int fd = openat(ss.dir, marker, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
  const bool marked = fd >= 0 || errno == EEXIST;
  if (fd >= 0)
    close(fd);
  return marked;
}
static void ss_tell_distrusted(void) {
  char folder[PATH_MAX];
  if (fcntl(ss.dir, F_GETPATH, folder))
    strcpy(folder, "the stage folder");
  fprintf(stderr, "\nLABSTORE distrusted, converting normally. A check of this build found a wrong entry. Delete %s to start again\n", folder);
}
// Writer queue, now and then. Another process may have found the mismatch.
static void ss_recheck(void *unused) {
  if (ss_distrusted() && !atomic_exchange(&ss_closed, true))
    ss_tell_distrusted();
}

// A disagreement means the key is incomplete, so no entry of this build can be
// trusted. Only verification gets here, and it has already converted. Remove the
// entry first: that must happen even if the marker cannot be created. Creating
// an empty file is atomic, and it does not matter which process or thread wins.
static void ss_mismatch(const char *what, const struct ss_digest *key) {
  atomic_store(&ss_closed, true);
  char name[SS_HEX + 1];
  ss_name(name, key);
  const bool removed = !unlinkat(ss.dir, name, 0) || errno == ENOENT;
  const bool marked = ss_mark(ss.marker);
  // What fails under the key of one build cannot hold under the wider one.
  if (!ss.lasting && *ss.lasting_marker)
    ss_mark(ss.lasting_marker);
  if (!atomic_fetch_add(&ss_mismatches, 1)) {
    fprintf(stderr, "\nLABSTORE mismatch in %s, store disabled %s. The entry %s\n", what,
            marked ? "for this build" : "for this session only, because the marker could not be written",
            removed ? "was removed" : "could not be removed");
    ss_report();
    if (marked)
      ss_tell_distrusted();
  }
}

// Recency for ss_trim, on the writer queue because it can wait for the disk.
struct ss_touch { ino_t file; struct timespec used; char name[SS_HEX + 1]; };
static void ss_refresh(void *context) {
  struct ss_touch *t = context;
  struct stat st;
  int fd = openat(ss.dir, t->name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
  if (fd >= 0) {
    // Only the file that was read. It may be gone, replaced or refreshed by now.
    if (!fstat(fd, &st) && st.st_ino == t->file && !memcmp(&st.st_mtimespec, &t->used, sizeof(t->used)))
      futimens(fd, NULL);
    close(fd);
  }
  atomic_fetch_sub(&ss_touching, 1);
  free(t);
}
static void ss_used(const char *name, const struct stat *st) {
  struct ss_touch *t = NULL;
  // Skipping one is harmless. The next use tries again.
  if (atomic_fetch_add(&ss_touching, 1) >= SS_MAX_TOUCHES || !(t = malloc(sizeof(*t)))) {
    atomic_fetch_sub(&ss_touching, 1);
    return;
  }
  t->file = st->st_ino;
  t->used = st->st_mtimespec;
  memcpy(t->name, name, sizeof(t->name));
  dispatch_async_f(ss.writer, t, ss_refresh);
}

struct ss_old { time_t used; uint64_t size; char name[SS_HEX + 1]; };
static int ss_older(const void *a, const void *b) {
  time_t x = ((const struct ss_old *)a)->used, y = ((const struct ss_old *)b)->used;
  return (x > y) - (x < y);
}

// Writer queue. Count every process's entries, then drop the least recently
// used until a quarter is free. Files not named like an entry are never touched.
static void ss_trim(void *unused) {
  int fd = openat(ss.dir, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
  DIR *d = fd < 0 ? NULL : fdopendir(fd);
  if (!d) {
    if (fd >= 0) close(fd);
    return;
  }
  struct ss_old *list = NULL;
  size_t count = 0, room = 0;
  uint64_t total = 0;
  bool complete = true;
  for (struct dirent *e; (e = readdir(d));) {
    struct stat st;
    const bool partial = ss_is_partial(e->d_name);
    if ((!partial && !ss_is_entry(e->d_name)) || fstatat(ss.dir, e->d_name, &st, AT_SYMLINK_NOFOLLOW) || !S_ISREG(st.st_mode))
      continue;
    if (partial) {
      if (time(NULL) - st.st_mtime > 3600) unlinkat(ss.dir, e->d_name, 0);
      continue;
    }
    if (count == room) {
      struct ss_old *more = realloc(list, (room = room ? 2 * room : 1024) * sizeof(*list));
      if (!more) { complete = false; break; }
      list = more;
    }
    list[count].used = st.st_mtime;
    list[count].size = (uint64_t)st.st_blocks * 512;
    memcpy(list[count].name, e->d_name, SS_HEX + 1);
    total += list[count++].size;
  }
  closedir(d);
  if (complete && total > ss.limit) {
    qsort(list, count, sizeof(*list), ss_older);
    for (size_t i = 0; i < count && total > ss.limit / 4 * 3; ++i)
      if (!unlinkat(ss.dir, list[i].name, 0) || errno == ENOENT)
        total -= list[i].size;
  }
  free(list);
  ss.used = total;
}

#ifdef DXMT_CONVERTER_ID
// The converter is named by the code that was linked in, see converter_id.py.
// Whatever else can reach its output is added here or in ss_begin. The first
// line differs from the one below, so no entry can answer for both keys.
static void ss_lasting(CC_SHA256_CTX *h) {
  static const char format[] = "DXMT converted stage, format 1, by converter", words[] = DXMT_CONVERTER_WORDS;
  ss_put(h, format, sizeof(format));
  ss_put(h, DXMT_CONVERTER_ID, 64);
  for (const char *w = words; *w; w += strlen(w) + 1) {
    const char *value = getenv(w);
    ss_blob(h, w, strlen(w)); // the rule that finds them can change without the converter
    ss_u32(h, value != NULL);
    ss_blob(h, value ? value : "", value ? strlen(value) : 0);
  }
}
static bool ss_lasts(void) {
  const char *key = getenv("DXMT_LAB_STAGE_STORE_KEY");
  return key && !strcmp(key, "converter");
}
// Folding a constant can use the processor's own arithmetic, in the mode of the
// calling thread. A paired conversion runs its worker in the same mode.
static void ss_arithmetic(CC_SHA256_CTX *h) {
#if defined(__x86_64__)
  uint16_t x87;
  __asm__ volatile("fnstcw %0" : "=m"(x87));
  ss_u32(h, _mm_getcsr() & 0xe040); // rounding, and small numbers taken as zero
  ss_u32(h, x87 & 0x0f00);          // rounding and precision
#else
  ss_blob(h, &(uint64_t){__builtin_arm_rsr64("fpcr")}, sizeof(uint64_t));
#endif
}
#else
static void ss_lasting(CC_SHA256_CTX *h) {}
static bool ss_lasts(void) { return false; }
static void ss_arithmetic(CC_SHA256_CTX *h) {}
#endif

// The start of every key.
static void ss_begin(CC_SHA256_CTX *h, uint32_t kind) {
  CC_SHA256_Init(h);
  ss_put(h, &ss.base, sizeof(ss.base));
  ss_u32(h, kind);
  if (ss.lasting)
    ss_arithmetic(h);
}

static bool ss_identity(struct ss_digest *out) {
  // The linker derives this UUID from the contents of the whole bridge, which
  // includes the converter and its LLVM. Any rebuild that differs gets new keys.
  Dl_info info;
  const struct mach_header_64 *m;
  const unsigned char *uuid = NULL;
  if (!dladdr((const void *)ss_identity, &info) || !(m = info.dli_fbase) || m->magic != MH_MAGIC_64)
    return false;
  const char *p = (const char *)(m + 1);
  for (uint32_t i = 0; i < m->ncmds; ++i) {
    const struct load_command *c = (const void *)p;
    if (c->cmd == LC_UUID) uuid = ((const struct uuid_command *)c)->uuid;
    p += c->cmdsize;
  }
  char os[64] = {0}, model[64] = {0};
  size_t os_size = sizeof(os) - 1, model_size = sizeof(model) - 1;
  if (!uuid || sysctlbyname("kern.osversion", os, &os_size, NULL, 0) || sysctlbyname("hw.model", model, &model_size, NULL, 0))
    return false;
  CC_SHA256_CTX h;
  CC_SHA256_Init(&h);
  static const char format[] = "DXMT converted stage, format 1";
#ifdef DXMT_CONVERTER_ID
  snprintf(ss.lasting_marker, sizeof(ss.lasting_marker), "distrust-%.32s", DXMT_CONVERTER_ID);
#endif
  if ((ss.lasting = ss_lasts())) {
    ss_lasting(&h);
    strcpy(ss.marker, ss.lasting_marker);
  } else {
    ss_put(&h, format, sizeof(format));
    ss_put(&h, uuid, 16);
    strcpy(ss.marker, "distrust-");
    for (unsigned i = 0; i < 16; ++i)
      snprintf(ss.marker + 9 + 2 * i, 3, "%02x", uuid[i]);
  }
  ss_blob(&h, os, strlen(os));
  ss_blob(&h, model, strlen(model));
  ss_u32(&h, AIRCONV_VERSION);
  ss_u32(&h, sizeof(struct MTL_SHADER_REFLECTION));
  CC_SHA256_Final(out->b, &h);
  return true;
}

#ifndef DXMT_NO_PRIVATE_API
extern NSString *MTLGetShaderCachePath(void);
#endif

static void ss_open(void) {
  const char *mode = getenv("DXMT_LAB_STAGE_STORE"), *path = getenv("DXMT_LAB_STAGE_STORE_PATH"), *size = getenv("DXMT_LAB_STAGE_STORE_MB");
  const int wanted = !mode ? SS_OFF : !strcmp(mode, "reuse") ? SS_REUSE : !strcmp(mode, "verify") ? SS_VERIFY : SS_OFF;
  if (!wanted)
    return;
  @autoreleasepool {
    NSString *folder = nil;
    if (path && *path)
      folder = *path == '/' ? [NSString stringWithUTF8String:path] : nil;
#ifndef DXMT_NO_PRIVATE_API
    else
      folder = [[MTLGetShaderCachePath() stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"stages"];
#endif
    struct stat st;
    if (folder.length && [folder hasPrefix:@"/"] &&
        [[NSFileManager defaultManager] createDirectoryAtPath:folder withIntermediateDirectories:YES
                                                   attributes:@{NSFilePosixPermissions : @0700} error:nil])
      ss.dir = open(folder.fileSystemRepresentation, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    // Stored code will run on the GPU. Accept only this user's private folder.
    if (ss.dir >= 0 && (fstat(ss.dir, &st) || st.st_uid != geteuid() || (st.st_mode & 022))) {
      close(ss.dir);
      ss.dir = -1;
    }
  }
  if (ss.dir < 0 || !ss_identity(&ss.base)) {
    fprintf(stderr, "\nLABSTORE unavailable, converting normally\n");
    return;
  }
  if (ss_distrusted()) {
    ss_tell_distrusted();
    return;
  }
  long mb = size ? strtol(size, NULL, 10) : 512;
  ss.limit = (uint64_t)(mb < 16 ? 16 : mb > 4096 ? 4096 : mb) << 20;
  ss.writer = dispatch_queue_create("dxmt.stage-store", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0));
  ss.mode = wanted;
  if (ss.lasting)
    fprintf(stderr, "\nLABSTORE entries last as long as converter %.12s\n", ss.marker + 9);
  dispatch_async_f(ss.writer, NULL, ss_trim);
}
static int ss_mode(void) {
  static dispatch_once_t once;
  dispatch_once(&once, ^{ ss_open(); });
  return atomic_load_explicit(&ss_closed, memory_order_relaxed) ? SS_OFF : ss.mode;
}

static void ss_sum(struct ss_digest *out, const struct ss_file *f) {
  struct ss_head head = f->head;
  memset(&head.sum, 0, sizeof(head.sum));
  CC_SHA256_CTX h;
  CC_SHA256_Init(&h);
  ss_put(&h, &head, sizeof(head));
  ss_put(&h, f->data, head.size);
  CC_SHA256_Final(out->b, &h);
}

static struct ss_file *ss_load(const struct ss_digest *key, uint32_t kind) {
  char name[SS_HEX + 1];
  ss_name(name, key);
  int fd = openat(ss.dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
  if (fd < 0)
    return NULL;
  struct stat st;
  struct ss_file *f = NULL;
  bool good = false;
  if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size > (off_t)sizeof(*f) && st.st_size <= (off_t)(sizeof(*f) + SS_MAX_CODE) &&
      (f = malloc(st.st_size))) {
    size_t got = 0;
    for (ssize_t n; got < (size_t)st.st_size && ((n = read(fd, (char *)f + got, st.st_size - got)) > 0 || (n < 0 && errno == EINTR));)
      got += n > 0 ? n : 0;
    struct ss_digest sum;
    if (got == (size_t)st.st_size && !memcmp(f->head.magic, ss_magic, sizeof(ss_magic)) && f->head.size == got - sizeof(*f) &&
        f->head.kind == kind && !memcmp(&f->head.key, key, sizeof(*key)) && f->head.reads.count <= 16 && f->head.reads.quads <= 1) {
      ss_sum(&sum, f);
      good = !memcmp(&sum, &f->head.sum, sizeof(sum));
    }
  }
  close(fd);
  // Once a day is enough for ss_trim.
  if (good && time(NULL) - st.st_mtime > 86400)
    ss_used(name, &st);
  if (good)
    return f;
  // Truncated, damaged or foreign. Removing it lets this process replace it.
  free(f);
  unlinkat(ss.dir, name, 0);
  if (!atomic_fetch_add(&ss_bad, 1))
    fprintf(stderr, "\nLABSTORE damaged entry removed, converting normally\n");
  return NULL;
}

static void ss_write(void *context) {
  struct ss_file *f = context;
  const size_t size = sizeof(*f) + f->head.size;
  static unsigned serial;
  char part[64], name[SS_HEX + 1];
  bool done = false;
  ss_name(name, &f->head.key);
  // The same stage may be converted again before its first copy is written.
  if (!faccessat(ss.dir, name, F_OK, AT_SYMLINK_NOFOLLOW)) {
    atomic_fetch_sub(&ss_queued, size);
    free(f);
    return;
  }
  if (ss.failures < 8) {
    ss_sum(&f->head.sum, f);
    snprintf(part, sizeof(part), "new-%d-%u", getpid(), ++serial);
    int fd = openat(ss.dir, part, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd >= 0) {
      size_t put = 0;
      for (ssize_t n; put < size && ((n = write(fd, (char *)f + put, size - put)) > 0 || (n < 0 && errno == EINTR));)
        put += n > 0 ? n : 0;
      // A crash may still leave a named but incomplete file. The checksum finds it.
      done = !close(fd) && put == size && !renameat(ss.dir, part, ss.dir, name);
      if (!done)
        unlinkat(ss.dir, part, 0);
    }
    ss.failures = done ? 0 : ss.failures + 1;
    if (ss.failures == 8)
      fprintf(stderr, "\nLABSTORE cannot write, continuing without new entries\n");
  }
  atomic_fetch_add(done ? &ss_stored : &ss_unwritten, 1);
  atomic_fetch_sub(&ss_queued, size);
  free(f);
  if (done && (ss.used += (size + 4095) & ~4095ull) > ss.limit)
    ss_trim(NULL);
}

static void ss_save(const struct ss_digest *key, uint32_t kind, const struct ss_reads *reads, const void *data, uint64_t size) {
  const uint64_t total = sizeof(struct ss_file) + size;
  if (!data || !size || size > SS_MAX_CODE)
    return;
  struct ss_file *f = NULL;
  if (atomic_fetch_add(&ss_queued, total) + total > SS_MAX_QUEUED || !(f = malloc(total))) {
    atomic_fetch_sub(&ss_queued, total);
    atomic_fetch_add(&ss_unwritten, 1);
    return;
  }
  f->head = (struct ss_head){.key = *key, .kind = kind, .size = size};
  memcpy(f->head.magic, ss_magic, sizeof(ss_magic));
  if (reads)
    f->head.reads = *reads;
  memcpy(f->data, data, size);
  dispatch_async_f(ss.writer, f, ss_write);
}

static struct ss_shader *ss_ours(sm50_shader_t handle) {
  return (uintptr_t)handle & 1 ? (struct ss_shader *)((uintptr_t)handle - 1) : NULL;
}

// The converter's own handle, made now if the store had answered so far.
static sm50_shader_t ss_real(sm50_shader_t handle) {
  struct ss_shader *s = ss_ours(handle);
  if (!s)
    return handle;
  pthread_mutex_lock(&s->lock);
  if (!s->real) {
    struct MTL_SHADER_REFLECTION unused = {0};
    sm50_error_t error = NULL;
    if (SM50Initialize(s->bytes, s->size, &s->real, &unused, &error))
      s->real = NULL;
    if (error)
      SM50FreeError(error);
  }
  sm50_shader_t real = s->real;
  pthread_mutex_unlock(&s->lock);
  return real;
}

static int ss_initialize(struct sm50_initialize_params *p) {
  const int mode = ss_mode();
  struct ss_shader *s;
  if (!mode || !p->bytecode || !p->bytecode_size || p->bytecode_size > SS_MAX_SHADER || !p->shader || !p->reflection ||
      !(s = calloc(1, sizeof(*s) + p->bytecode_size)))
    return SM50Initialize(p->bytecode, p->bytecode_size, p->shader, p->reflection, p->error);
  // The caller may release its shader before a late miss needs it.
  memcpy(s->bytes, p->bytecode, s->size = p->bytecode_size);
  CC_SHA256(s->bytes, (CC_LONG)s->size, s->digest.b);

  struct ss_digest key;
  CC_SHA256_CTX h;
  ss_begin(&h, SS_REFLECTION);
  ss_put(&h, &s->digest, sizeof(s->digest));
  CC_SHA256_Final(key.b, &h);
  struct ss_file *f = ss_load(&key, SS_REFLECTION);
  if (f && f->head.size != sizeof(struct MTL_SHADER_REFLECTION)) {
    free(f);
    f = NULL;
  }
  int ret = 0;
  if (f && mode == SS_REUSE) {
    memcpy(p->reflection, f->data, sizeof(struct MTL_SHADER_REFLECTION));
    if (p->error)
      *p->error = NULL;
  } else {
    // Some fields are only written for some stages. Start from known bytes.
    struct MTL_SHADER_REFLECTION fresh;
    memset(&fresh, 0, sizeof(fresh));
    ret = SM50Initialize(s->bytes, s->size, &s->real, &fresh, p->error);
    if (!ret) {
      if (!f)
        ss_save(&key, SS_REFLECTION, NULL, &fresh, sizeof(fresh));
      else if (memcmp(f->data, &fresh, sizeof(fresh)))
        ss_mismatch("reflection", &key);
      memcpy(p->reflection, &fresh, sizeof(fresh));
    }
  }
  free(f);
  if (ret) {
    free(s);
    return ret;
  }
  pthread_mutex_init(&s->lock, NULL);
  *p->shader = (sm50_shader_t)((uintptr_t)s | 1);
  return 0;
}

static void ss_destroy(sm50_shader_t handle) {
  struct ss_shader *s = ss_ours(handle);
  if (!s) {
    SM50Destroy(handle);
    return;
  }
  if (s->real)
    SM50Destroy(s->real);
  pthread_mutex_destroy(&s->lock);
  free(s);
}

// Field by field, never padding or pointers. An argument this does not know
// could change the output, so its conversion is never stored.
static bool ss_arguments(CC_SHA256_CTX *h, const void *chain, struct SM50_SHADER_VERTEX_READS_DATA **reads) {
  for (unsigned n = 0; chain; ++n) {
    struct SM50_SHADER_COMPILATION_ARGUMENT_DATA any;
    memcpy(&any, chain, sizeof(any));
    if (n == 16)
      return false;
    ss_u32(h, any.type);
    switch (any.type) {
    case SM50_SHADER_COMMON: {
      struct SM50_SHADER_COMMON_DATA v;
      memcpy(&v, chain, sizeof(v));
      ss_u32(h, v.metal_version);
      ss_u32(h, v.flags);
      break;
    }
    case SM50_SHADER_PSO_PIXEL_SHADER: {
      struct SM50_SHADER_PSO_PIXEL_SHADER_DATA v;
      memcpy(&v, chain, sizeof(v));
      ss_u32(h, v.sample_mask);
      ss_u32(h, v.dual_source_blending);
      ss_u32(h, v.disable_depth_output);
      ss_u32(h, v.unorm_output_reg_mask);
      ss_put(h, v.pixel_formats, sizeof(v.pixel_formats));
      break;
    }
    case SM50_SHADER_IA_INPUT_LAYOUT: {
      struct SM50_SHADER_IA_INPUT_LAYOUT_DATA v;
      memcpy(&v, chain, sizeof(v));
      if (v.num_elements > 256 || (v.num_elements && !v.elements))
        return false;
      ss_u32(h, v.index_buffer_format);
      ss_u32(h, v.slot_mask);
      ss_u32(h, v.num_elements);
      for (uint32_t i = 0; i < v.num_elements; ++i) {
        const struct SM50_IA_INPUT_ELEMENT *e = v.elements + i;
        const uint32_t fields[] = {e->reg, e->slot, e->aligned_byte_offset, e->format, e->step_function, e->step_rate};
        ss_put(h, fields, sizeof(fields));
      }
      break;
    }
    case SM50_SHADER_PSO_GEOMETRY_SHADER: {
      struct SM50_SHADER_PSO_GEOMETRY_SHADER_DATA v;
      memcpy(&v, chain, sizeof(v));
      ss_u32(h, v.strip_topology);
      break;
    }
    case SM50_SHADER_GS_PASS_THROUGH: {
      struct SM50_SHADER_GS_PASS_THROUGH_DATA v;
      memcpy(&v, chain, sizeof(v));
      ss_u32(h, v.DataEncoded);
      ss_u32(h, v.RasterizationDisabled);
      break;
    }
    case SM50_SHADER_ROOT_SIGNATURE:
    case SM50_SHADER_ROOT_SIGNATURE2: {
      struct SM50_SHADER_ROOT_SIGNATURE_DATA v;
      memcpy(&v, chain, sizeof(v));
      if (v.bytecode_length > SS_MAX_SHADER || (v.bytecode_length && !v.bytecode))
        return false;
      ss_blob(h, v.bytecode, v.bytecode_length);
      break;
    }
    case SM50_SHADER_VERTEX_READS: {
      // An output of the conversion. It is stored with the code.
      struct SM50_SHADER_VERTEX_READS_DATA *v = (void *)chain;
      if (*reads || v->count)
        return false;
      *reads = v;
      break;
    }
    default:
      return false;
    }
    chain = any.next;
  }
  ss_u32(h, 0);
  return true;
}

struct ss_ticket {
  bool active;
  uint32_t kind;
  struct ss_digest key;
  struct SM50_SHADER_VERTEX_READS_DATA *reads;
  struct ss_file *expected; // verify only
};

// True when the stored conversion has been returned. Otherwise convert with the
// real handles and pass the result to ss_finish, whatever it is.
static bool ss_find(struct ss_ticket *t, uint32_t kind, sm50_shader_t a, sm50_shader_t b, const void *args, const char *name,
                    sm50_bitcode_t *code, sm50_error_t *error) {
  *t = (struct ss_ticket){.kind = kind};
  const struct ss_shader *first = ss_ours(a), *second = ss_ours(b);
  const int mode = ss_mode();
  if (!mode || !first || (b && !second) || !name || !code)
    return false;
  CC_SHA256_CTX h;
  ss_begin(&h, kind);
  ss_put(&h, &first->digest, sizeof(first->digest));
  if (second)
    ss_put(&h, &second->digest, sizeof(second->digest));
  ss_blob(&h, name, strlen(name));
  if (!ss_arguments(&h, args, &t->reads))
    return false;
  CC_SHA256_Final(t->key.b, &h);
  t->active = true;

  struct ss_file *f = ss_load(&t->key, kind);
  const uint64_t n = atomic_fetch_add(&ss_lookups, 1) + 1;
  if (f)
    atomic_fetch_add(&ss_hits, 1);
  if (n == 16 || n % 256 == 0) {
    ss_report();
    dispatch_async_f(ss.writer, NULL, ss_recheck);
  }
  if (!f)
    return false;
  if (mode == SS_VERIFY) {
    t->expected = f;
    return false;
  }
  if (t->reads) {
    t->reads->count = f->head.reads.count;
    memcpy(t->reads->slots, f->head.reads.slots, sizeof(t->reads->slots));
    t->reads->quads = f->head.reads.quads;
  }
  if (error)
    *error = NULL;
  *code = (sm50_bitcode_t)((uintptr_t)f | 1);
  return true;
}

static void ss_finish(struct ss_ticket *t, int ret, const sm50_bitcode_t *code) {
  if (!t->active)
    return;
  struct ss_file *old = t->expected;
  struct SM50_COMPILED_BITCODE out = {0};
  struct ss_reads reads = {0};
  if (!ret && *code)
    SM50GetCompiledBitcode(*code, &out);
  if (t->reads && t->reads->count <= 16) {
    reads.count = t->reads->count;
    memcpy(reads.slots, t->reads->slots, sizeof(reads.slots));
    reads.quads = t->reads->quads;
  }
  if (old) {
    // Only successful conversions are stored, so a failure is a mismatch too.
    if (!out.Data || out.Size != old->head.size || memcmp(out.Data, old->data, out.Size) || memcmp(&reads, &old->head.reads, sizeof(reads)))
      ss_mismatch("converted code", &t->key);
    else
      atomic_fetch_add(&ss_checked, 1);
    free(old);
  } else if (out.Data && ss_mode()) {
    ss_save(&t->key, t->kind, &reads, out.Data, out.Size);
  }
  t->active = false;
}

// The conversion did not run here. The caller asks again if it still needs it.
static void ss_cancel(struct ss_ticket *t) {
  free(t->expected);
  *t = (struct ss_ticket){0};
}

static void ss_bitcode(sm50_bitcode_t handle, struct SM50_COMPILED_BITCODE *out) {
  if ((uintptr_t)handle & 1) {
    struct ss_file *f = (struct ss_file *)((uintptr_t)handle - 1);
    out->Data = f->data;
    out->Size = f->head.size;
  } else {
    SM50GetCompiledBitcode(handle, out);
  }
}

static void ss_destroy_bitcode(sm50_bitcode_t handle) {
  if ((uintptr_t)handle & 1)
    free((void *)((uintptr_t)handle - 1));
  else
    SM50DestroyBitcode(handle);
}
