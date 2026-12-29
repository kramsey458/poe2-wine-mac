// Which pass wrote the inputs of a vertex stage last? Compares patch 76 with a plain model of memory.
// check76.py extracts waits.inc from the patched source.
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <memory>
#include <random>
#include <string>
#include <vector>

namespace env { static std::string getEnvVar(const char *) { return "1"; } }
static bool TrackVertexTextures() { return true; }
struct HeapBufferPages { uint64_t capacity; uint32_t id; };
struct TextureAllocation {
  std::shared_ptr<const HeapBufferPages> heap_buffer_pages;
  uint64_t placement_begin = 0, placement_bytes = 0;
};
struct SM50_SHADER_VERTEX_READS_DATA {
  uint32_t count;
  struct { uint32_t parameter, qword, offset; } slots[4];
};
#include "waits.inc"

static std::mt19937_64 random_source(76);
static unsigned rnd(unsigned n) { return unsigned(random_source() % n); }
static void require(bool good, const char *what) {
  if (!good) { std::printf("FAIL %s\n", what); std::exit(1); }
}

// Heap 0 stands for all memory outside of heaps.
struct Image { unsigned heap; uint64_t begin, end; uintptr_t key; };
static bool shared(const Image &a, const Image &b) { return a.heap == b.heap && a.begin < b.end && b.begin < a.end; }

int main(int, char **argv) {
  static_assert(sizeof(uintptr_t) == 8);
  const unsigned rounds = unsigned(std::atoi(argv[1])), images = 96, slots = 24;
  constexpr uint64_t page = 4096, megabyte = 1 << 20;
  std::vector<std::shared_ptr<HeapBufferPages>> heaps;
  // The largest heap that fits, a tiny one, and heaps whose numbers fall on the same bit of the filter.
  const struct { uint64_t bytes; uint32_t id; } sizes[] = {
      {UINT32_MAX, 1}, {64 << 10, 2}, {64 * megabyte, 65}, {64 * megabyte, 3}, {16 * megabyte, 67}, {16 * megabyte, (1u << 23) - 1}};
  for (auto s : sizes) heaps.push_back(std::make_shared<HeapBufferPages>(HeapBufferPages{s.bytes, s.id}));

  // What cannot be described has no key.
  auto key = [&](const std::shared_ptr<HeapBufferPages> &heap, uint64_t begin, uint64_t bytes) {
    TextureAllocation a;
    a.heap_buffer_pages = heap; a.placement_begin = begin; a.placement_bytes = bytes;
    return VertexWaits::range(a);
  };
  auto large = std::make_shared<HeapBufferPages>(HeapBufferPages{UINT64_C(1) << 32, 9}), late = std::make_shared<HeapBufferPages>(HeapBufferPages{megabyte, 1u << 23});
  require(!key(nullptr, 0, page) && !key(large, 0, page) && !key(late, 0, page) && !key(heaps[1], 0, 0) &&
          !key(heaps[1], 65536, page) && !key(heaps[1], 0, 65537) && !key(heaps[1], page, UINT64_MAX), "a range that cannot be named");
  require(key(heaps[0], UINT32_MAX - 1, 1) && VertexWaits::last(key(heaps[0], 0, UINT32_MAX)) == (1u << 20) - 1, "the last page");

  uint64_t checks = 0, waits = 0, none = 0, everything = 0, rough = 0;
  auto table = std::make_shared<VertexMirror>(0, slots, 32);
  for (unsigned round = 0; round < rounds; ++round) {
    // Coarse rounds place at any byte, so that two images can share a page. Then a wait too many is right.
    const bool aligned = round % 4, crowded = round % 16 == 1;
    std::vector<Image> all;
    for (unsigned i = 0; i < images; ++i) {
      Image t{};
      if (rnd(3)) {
        const unsigned h = 1 + rnd(unsigned(heaps.size()));
        const uint64_t capacity = heaps[h - 1]->capacity, unit = aligned ? page : 1, most = capacity / unit;
        const uint64_t first = random_source() % most, count = 1 + random_source() % std::min<uint64_t>(most - first, rnd(4) ? 64 * page / unit : most);
        t = {h, first * unit, (first + count) * unit, 0};
        t.key = key(heaps[h - 1], t.begin, t.end - t.begin);
      } else {
        // Allocations are aligned, and nothing else shares their memory.
        t = {0, uint64_t(i + 1) << 30, (uint64_t(i + 1) << 30) + 1, (uintptr_t(i + 1) << 30) + 16 * rnd(4096)};
      }
      require(t.key, "a key for every image");
      all.push_back(t);
    }
    LastWrites writes;
    TextureWrites plain;
    writes.clear();
    plain = {};
    std::vector<std::pair<uint32_t, Image>> history;
    uint32_t step = rnd(1u << 30), unnamed = 0;
    const uint32_t start = step;
    const unsigned passes = crowded ? 400 : 1 + rnd(60);
    for (unsigned p = 0; p < passes; ++p) {
      ++step;
      for (unsigned n = crowded ? 9 : rnd(3); n; --n) {
        if (!rnd(400)) {
          writes.add(0, step);
          plain.add(0);
          unnamed = step;
          continue;
        }
        const Image &t = all[rnd(images)];
        writes.add(t.key, step);
        plain.add(VertexWaits::coarse(t.key));
        history.push_back({step, t});
      }
      VertexAccesses reads;
      reads.table = table;
      reads.complete = true;
      uint32_t want = 0;
      bool unknown = false;
      for (unsigned s = 0; s < 1 + rnd(slots); ++s) {
        reads.slots.push_back(s);
        const unsigned kind = rnd(200);
        if (kind == 0) {
          table->entries[s] = 0;
          unknown = true;
        } else if (kind < 40) {
          table->entries[s] = VertexWaits::NoTexture;
        } else {
          const Image &t = all[rnd(images)];
          table->entries[s] = t.key;
          want = std::max(want, unnamed);
          for (auto &[when, made] : history)
            if (shared(made, t)) want = std::max(want, when);
        }
      }
      const uint32_t got = reads.last(writes);
      ++checks;
      if (unknown) {
        require(got == LastWrites::Everything, "an unknown input waits for everything");
        ++everything;
        continue;
      }
      require(got == 0 || (got > start && got <= step), "a step of this chain");
      require(got >= want, "no vertex stage starts before its inputs exist");
      if (aligned && !writes.unknown) require(got == want, "no wait for a pass that wrote something else");
      if (reads.independent(plain)) require(!got, "never later than the ordinary rule");
      waits += got != 0;
      none += got == 0;
      rough += got > want;
    }
  }
  VertexAccesses empty;
  empty.complete = true;
  LastWrites writes;
  writes.clear();
  require(empty.last(writes) == LastWrites::Everything, "a stage without a table");
  std::printf("PASS waits rounds=%u checks=%llu wait=%llu none=%llu everything=%llu rough=%llu\n", rounds, (unsigned long long)checks,
              (unsigned long long)waits, (unsigned long long)none, (unsigned long long)everything, (unsigned long long)rough);
}
