// SPDX-License-Identifier: LGPL-2.1-or-later
// CPU tests of the production memory comparison behind DXMT_LAB_OVERLAP.
// Every unclear answer has to be Unknown or Conflict, never Free.
#include "../frame_overlap.hpp"
#include <cstdio>
#include <random>
#include <thread>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "line %d: %s\n", __LINE__, #x); std::abort(); } } while (0)
using namespace dxmt;
using Range = MemoryRange;

struct Accesses {
  uint32_t complete = 1, count = 0;
  struct { uint32_t parameter, qword, offset, count, kind; } ranges[32] = {};
};
static constexpr uint64_t heap = 0x100000, base = 0x40000000;
static constexpr uint32_t stride = 32;

static auto table(uint32_t n = 64) {
  auto t = std::make_shared<DescriptorMemory>(n, stride);
  CHECK(bool(*t));
  t->base = base;
  return t;
}
static auto noBacking = [](uint64_t) { return Range::unknown(); };
static auto backing = [](uint64_t at) { return Range::bytes(at, 0x1000 - (at & 0xfff)); };

// A pass that draws to [target, target+256) and reads one slot of t.
static PassAccesses draw(const std::shared_ptr<DescriptorMemory> &t, uint64_t target, uint32_t slot) {
  PassAccesses p;
  p.target(Range::bytes(target, 256));
  Accesses a;
  a.count = 1;
  a.ranges[0] = {0, 0, slot, 1, uint32_t(AccessKind::Table)};
  uint64_t argument = base;
  uint32_t offset = 0;
  p.shader(&a, t, &argument, &offset, 1, 1, noBacking);
  CHECK(p.complete);
  return p;
}
static PassAccesses writes(Range r) { PassAccesses p; p.write(r); return p; }
static PassAccesses reads(Range r) { PassAccesses p; p.read(r); return p; }

static void ranges() {
  CHECK(!Range::unknown().known() && !Range::unknown().empty() && Range::none().empty() && Range::none().known());
  CHECK(!Range::bytes(0, 4).known() && !Range::bytes(Range::object_bit, 4).known());
  CHECK(!Range::bytes(heap, UINT64_MAX).known() && !Range::object(nullptr).known() && Range::bytes(heap, 0).empty());
  const auto a = Range::bytes(heap, 256);
  CHECK(a.overlaps(Range::bytes(heap + 255, 1)) && !a.overlaps(Range::bytes(heap + 256, 1)) && !a.overlaps(Range::none()));
  CHECK(a.overlaps(Range::unknown()));
  int x[2] = {};
  CHECK(Range::object(x).overlaps(Range::object(x)) && !Range::object(x).overlaps(Range::object(x + 1)));
  CHECK(!Range::object(x).overlaps(a));
}

static void rows() {
  auto t = table(4);
  CHECK(!t->memory(0).known() && t->counter(0).empty());  // Never written.
  t->set(0, Range::bytes(heap, 64), heap + 4096);
  CHECK(t->memory(0).begin == heap && t->memory(0).end == heap + 64 && t->counter(0).begin == heap + 4096);
  t->copy(1, *t, 0);
  CHECK(t->memory(1).begin == heap && t->counter(1).begin == heap + 4096);
  t->copy(1, *t, 2);
  CHECK(!t->memory(1).known());  // Copying a fresh row stays unknown.
  t->set(0, Range::none());
  CHECK(t->memory(0).empty() && t->memory(0).known() && t->counter(0).empty());
  t->set(0, Range::unknown());
  CHECK(!t->memory(0).known());
}

static void verdicts() {
  auto t = table();
  t->set(3, Range::bytes(heap, 256));
  FrameTail tail;
  CHECK(tail.add(draw(t, heap + 0x1000, 3)));
  const auto free = [&](const PassAccesses &p) { return tail.check(&p) == FrameTail::Free; };
  const auto hit = [&](const PassAccesses &p) { return tail.check(&p) == FrameTail::Conflict; };
  CHECK(tail.check(nullptr) == FrameTail::Unknown);
  CHECK(free(reads(Range::bytes(heap, 256))));  // Two readers.
  CHECK(hit(writes(Range::bytes(heap + 255, 1))) && free(writes(Range::bytes(heap + 256, 1))));
  CHECK(hit(reads(Range::bytes(heap + 0x1000, 1))) && hit(writes(Range::bytes(heap + 0x10ff, 1))));
  CHECK(free(reads(Range::bytes(heap + 0x1100, 1))) && hit(writes(Range::bytes(heap - 8, 0x4000))));
  CHECK(tail.write(Range::unknown()) == FrameTail::Unknown && tail.write(Range::none()) == FrameTail::Free);
  // The presenter reads the back buffer by identity.
  int image = 0, other = 0;
  CHECK(tail.read(Range::object(&image)));
  CHECK(tail.write(Range::object(&image)) == FrameTail::Conflict && tail.write(Range::object(&other)) == FrameTail::Free);
  // An early dispatch is checked with the table as it is now.
  PassAccesses early;
  Accesses a;
  a.count = 1;
  a.ranges[0] = {0, 0, 8, 1, uint32_t(AccessKind::TableWrite)};
  uint64_t argument = base;
  uint32_t offset = 0;
  early.shader(&a, t, &argument, &offset, 1, 1, noBacking);
  CHECK(early.complete && early.write_slots.size() == 1);
  CHECK(tail.check(&early) == FrameTail::Unknown);
  t->set(8, Range::bytes(heap + 0x3000, 256));
  CHECK(tail.check(&early) == FrameTail::Free);
  t->set(8, Range::bytes(heap + 0x3000, 256), heap + 128);  // Its counter is what the tail reads.
  CHECK(tail.check(&early) == FrameTail::Conflict);
  t->set(8, Range::bytes(heap, 4));
  CHECK(tail.check(&early) == FrameTail::Conflict);
  tail.clear();
  CHECK(tail.check(&early) == FrameTail::Free && !tail.ranges());
}

static void refuse() {
  auto t = table();
  FrameTail tail;
  CHECK(!tail.add(draw(t, heap, 3)));  // Unwritten slot.
  t->set(3, Range::bytes(heap, 256));
  auto p = draw(t, heap + 0x1000, 3);
  CHECK(tail.add(p));
  p.write(Range::bytes(heap + 0x9000, 4));
  CHECK(!tail.add(p));  // A pass that can write outside its attachments.
  p = draw(t, heap + 0x1000, 3);
  p.slot(5, true);
  CHECK(!tail.add(p));
  p = draw(t, heap + 0x1000, 3);
  p.targets.clear();
  CHECK(!tail.add(p));
  p = draw(t, heap + 0x1000, 3);
  p.target(Range::unknown());
  CHECK(!p.complete && !tail.add(p) && tail.check(&p) == FrameTail::Unknown);
  p.clear();
  CHECK(p.complete && p.targets.empty() && !p.table);
  // Overflow is incomplete, not truncated.
  for (size_t i = 0; i < PassAccesses::limit; ++i) p.read(Range::bytes(heap + i * 512, 256));
  CHECK(p.complete);
  p.read(Range::bytes(1, 1));
  CHECK(!p.complete);
  FrameTail full;
  for (size_t i = 0; i < 4096; ++i) CHECK(full.read(Range::bytes(heap + i * 512, 256)));
  CHECK(!full.read(Range::bytes(1, 1)));
}

static void arguments() {
  auto t = table(16), other = table(16);
  uint64_t args[4] = {base + 4 * stride, heap + 0x10, 0, 0};
  uint32_t offsets[3] = {0, 1, 2};
  const auto run = [&](Accesses a, std::shared_ptr<DescriptorMemory> on = nullptr, uint32_t parameters = 3) {
    PassAccesses p;
    p.shader(&a, on ? on : t, args, offsets, parameters, 4, backing);
    return p;
  };
  const auto one = [](uint32_t parameter, uint32_t qword, uint32_t offset, uint32_t count, AccessKind kind) {
    Accesses a;
    a.count = 1;
    a.ranges[0] = {parameter, qword, offset, count, uint32_t(kind)};
    return a;
  };
  auto p = run(one(0, 0, 2, 3, AccessKind::Table));
  CHECK(p.complete && p.read_slots == (std::vector<uint32_t>{6, 7, 8}) && p.table == t);
  CHECK(run(one(0, 0, 0, 12, AccessKind::Table)).complete && !run(one(0, 0, 0, 13, AccessKind::Table)).complete);
  CHECK(!run(one(0, 0, 12, 1, AccessKind::Table)).complete && !run(one(0, 0, 0, UINT32_MAX, AccessKind::Table)).complete);
  CHECK(!run(one(0, 0, UINT32_MAX, 1, AccessKind::TableWrite)).complete);
  CHECK(!run(one(3, 0, 0, 1, AccessKind::Table)).complete);  // No such parameter.
  CHECK(!run(one(0, 1, 0, 1, AccessKind::Table)).complete);  // Offsets disagree.
  CHECK(!run(one(0, 0, 0, 1, AccessKind(9))).complete);
  p = run(one(1, 1, 0, 1, AccessKind::Root));
  CHECK(p.complete && p.reads.size() == 1 && p.reads[0].begin == heap + 0x10 && p.reads[0].end == heap + 0x1000);
  CHECK(run(one(1, 1, 0, 1, AccessKind::RootWrite)).writes.size() == 1);
  p = run(one(1, 1, 0, 1, AccessKind::RootConstants));
  CHECK(p.reads[0].end - p.reads[0].begin == 65536);
  p = run(one(2, 2, 0, 1, AccessKind::Root));  // Null.
  CHECK(p.complete && p.reads.empty());
  CHECK(!run(one(2, 2, 0, 1, AccessKind::Table)).complete);  // A null table is not a proof.
  args[0] = base + 5;
  CHECK(!run(one(0, 0, 0, 1, AccessKind::Table)).complete);
  args[0] = base - stride;
  CHECK(!run(one(0, 0, 0, 1, AccessKind::Table)).complete);
  args[0] = base;
  Accesses incomplete = one(0, 0, 0, 1, AccessKind::Table);
  incomplete.complete = 0;
  CHECK(!run(incomplete).complete);
  incomplete.complete = 1;
  incomplete.count = 33;
  CHECK(!run(incomplete).complete);
  // Unknown backing, no accesses, no heap and a second heap.
  PassAccesses q;
  auto root = one(1, 1, 0, 1, AccessKind::Root), slots = one(0, 0, 0, 1, AccessKind::Table);
  q.shader(&root, t, args, offsets, 3, 4, noBacking);
  CHECK(!q.complete);
  q.clear();
  q.shader(static_cast<Accesses *>(nullptr), t, args, offsets, 3, 4, backing);
  CHECK(!q.complete);
  q.clear();
  q.shader(&slots, std::shared_ptr<DescriptorMemory>(), args, offsets, 3, 4, backing);
  CHECK(!q.complete);
  q.clear();
  q.shader(&slots, t, args, offsets, 3, 4, backing);
  q.shader(&slots, other, args, offsets, 3, 4, backing);
  CHECK(!q.complete);
  q.clear();
  q.shader(&slots, t, args, static_cast<uint32_t *>(nullptr), 3, 4, backing);
  CHECK(!q.complete);
}

// Compare with one flag per byte of a small address space.
static unsigned random_sets() {
  std::mt19937 rng(20);
  const auto pick = [&](unsigned n) { return unsigned(rng() % n); };
  constexpr unsigned space = 512;
  unsigned free = 0, total = 0;
  for (unsigned round = 0; round < 20000; ++round) {
    bool read[space] = {}, written[space] = {};
    auto t = table(8);
    FrameTail tail;
    const auto some = [&](unsigned longest) {
      const unsigned at = pick(space - longest), size = pick(longest + 1);
      return std::pair{at, size};
    };
    const auto mark = [](bool *to, auto r) { std::fill_n(to + r.first, r.second, true); };
    const auto range = [](auto r) { return Range::bytes(heap + r.first, r.second); };
    for (unsigned passes = 1 + pick(3); passes--;) {
      PassAccesses p;
      auto target = some(24);
      target.second++;
      p.target(range(target));
      mark(written, target);
      for (unsigned n = pick(4); n--;) { auto r = some(24); p.read(range(r)); mark(read, r); }
      CHECK(tail.add(p));
      if (pick(2)) {  // Ask between changes, so sorting and appending mix.
        const unsigned at = pick(space);
        CHECK((tail.write(Range::bytes(heap + at, 1)) == FrameTail::Conflict) == (read[at] || written[at]));
      }
    }
    PassAccesses early;
    early.table = t;
    bool conflict = false;
    for (uint32_t i = 0; i < 2 + pick(3); ++i) {
      auto r = some(16);
      const bool write = pick(2), slot = pick(2);
      for (unsigned b = r.first; b < r.first + r.second; ++b) conflict |= written[b] || (write && read[b]);
      if (slot) { t->set(i, range(r)); early.slot(i, write); }
      else if (write) early.write(range(r));
      else early.read(range(r));
    }
    CHECK(tail.check(&early) == (conflict ? FrameTail::Conflict : FrameTail::Free));
    free += !conflict;
    ++total;
  }
  CHECK(free > total / 10 && free < total * 9 / 10);
  return total;
}

int main() {
  ranges(); rows(); verdicts(); refuse(); arguments();
  const unsigned sets = random_sets();
  std::printf("frame overlap passed, %u random sets\n", sets);
}
