// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <utility>
#include <vector>

// Decide whether the first encoders of a frame can run beside the last pass
// and the presentation of the previous one. This header only compares memory.
// It has no dependency on Direct3D or Metal, so a native test can cover it.
//
// Every question has a conservative answer. Memory without a known address,
// a table that cannot be read, and a list that grows too long all count as a
// conflict, and a conflict restores the original order.

namespace dxmt {

// A half-open range. Buffers use their GPU address. A texture placed in a heap
// uses the heap's GPU address plus its offset, so an alias of a buffer or of a
// different texture has the same numbers. Committed textures have no public
// address. The pointer to their only allocation stands in for one, with the
// top bit set to keep it out of the GPU's range.
struct MemoryRange {
  uint64_t begin = 0, end = UINT64_MAX;

  static constexpr uint64_t object_bit = UINT64_C(1) << 63;

  static constexpr MemoryRange unknown() { return {}; }
  static constexpr MemoryRange none() { return {1, 1}; }
  static MemoryRange object(const void *p) {
    if (!p) return unknown();
    const uint64_t key = uint64_t(reinterpret_cast<uintptr_t>(p)) | object_bit;
    return {key, key + 1};
  }
  static constexpr MemoryRange bytes(uint64_t at, uint64_t size) {
    if (!size) return none();
    if (!at || at >= object_bit || size > object_bit - at) return unknown();
    return {at, at + size};
  }

  constexpr bool empty() const { return begin >= end; }
  constexpr bool known() const { return end != UINT64_MAX; }
  constexpr bool overlaps(const MemoryRange &b) const {
    return !empty() && !b.empty() && begin < b.end && b.begin < end;
  }
  constexpr bool contains(const MemoryRange &b) const { return begin <= b.begin && b.end <= end; }
};

// One row per descriptor, written wherever the GPU's copy is written. Read it
// at submission. A root signature 1.0 table can change until then, and a list
// can be replayed with different contents. Fresh rows are all zero, which
// means unknown, so the pages of a large heap stay untouched until used.
class DescriptorMemory {
  struct Row {
    std::atomic<uint64_t> begin, end, counter;
  };
  static_assert(sizeof(Row) == 24 && std::atomic<uint64_t>::is_always_lock_free);
  struct Free {
    void operator()(void *p) const { std::free(p); }
  };
  std::unique_ptr<Row[], Free> rows_;

public:
  uint64_t base = 0;
  const uint32_t count, stride;

  DescriptorMemory(uint32_t count, uint32_t stride) :
      rows_(static_cast<Row *>(std::calloc(count ? count : 1, sizeof(Row)))), count(count), stride(stride) {}
  explicit operator bool() const { return bool(rows_); }

  void set(uint32_t i, MemoryRange r, uint64_t counter = 0) {
    if (r.empty()) r = MemoryRange::none();
    auto &row = rows_[i];
    row.begin.store(r.begin, std::memory_order_relaxed);
    row.end.store(r.end, std::memory_order_relaxed);
    row.counter.store(counter, std::memory_order_release);
  }
  void copy(uint32_t to, const DescriptorMemory &src, uint32_t from) {
    const auto &row = src.rows_[from];
    set(to, src.memory(from), row.counter.load(std::memory_order_relaxed));
  }
  MemoryRange memory(uint32_t i) const {
    const auto &row = rows_[i];
    const uint64_t begin = row.begin.load(std::memory_order_acquire), end = row.end.load(std::memory_order_acquire);
    return end ? MemoryRange{begin, end} : MemoryRange::unknown();
  }
  // Appending to a structured buffer writes a second, unrelated address.
  MemoryRange counter(uint32_t i) const {
    const uint64_t at = rows_[i].counter.load(std::memory_order_acquire);
    return at ? MemoryRange::bytes(at, 4) : MemoryRange::none();
  }
};

enum class AccessKind : uint32_t { Table = 0, TableWrite = 1, RootConstants = 2, Root = 3, RootWrite = 4 };

// Everything one encoder can touch, recorded with the list. Tables are kept
// as slots and resolved later. Root addresses are fixed when recorded. The
// allocator owns these records and reuses their storage after a reset.
struct PassAccesses {
  static constexpr size_t limit = 4096;
  std::shared_ptr<const DescriptorMemory> table;
  std::vector<uint32_t> read_slots, write_slots;
  std::vector<MemoryRange> reads, writes, targets;
  bool complete = true;

  void clear() {
    table.reset();
    read_slots.clear();
    write_slots.clear();
    reads.clear();
    writes.clear();
    targets.clear();
    complete = true;
  }

  template <class T, class Same>
  void push(std::vector<T> &list, const T &item, Same same) {
    // Consecutive draws mostly repeat a few inputs.
    const size_t recent = std::min<size_t>(list.size(), 16);
    for (size_t i = 0; i < recent; ++i)
      if (same(list[list.size() - 1 - i])) return;
    if (list.size() == limit)
      complete = false;
    else
      list.push_back(item);
  }
  void slot(uint32_t i, bool write) {
    push(write ? write_slots : read_slots, i, [&](uint32_t b) { return b == i; });
  }
  void memory(std::vector<MemoryRange> &list, MemoryRange r) {
    if (r.empty()) return;
    if (!r.known()) {
      complete = false;
      return;
    }
    push(list, r, [&](const MemoryRange &b) { return b.contains(r); });
  }
  void read(MemoryRange r) { memory(reads, r); }
  void write(MemoryRange r) { memory(writes, r); }
  void target(MemoryRange r) { memory(targets, r); }

  // Accesses is the converter's list for one shader and one root signature.
  // A root buffer view has no length. backing() finds the end of its memory.
  template <class Accesses, class Backing>
  void shader(const Accesses *used, const std::shared_ptr<DescriptorMemory> &active, const uint64_t *arguments,
              const uint32_t *offsets, uint32_t parameters, uint32_t words, Backing backing) {
    if (!complete) return;
    if (!used || !used->complete || used->count > std::size(used->ranges) || (used->count && !offsets)) {
      complete = false;
      return;
    }
    for (uint32_t n = 0; n < used->count && complete; ++n) {
      const auto &r = used->ranges[n];
      const auto kind = AccessKind(r.kind);
      if (r.parameter >= parameters || r.qword >= words || offsets[r.parameter] != r.qword) {
        complete = false;
        return;
      }
      const uint64_t start = arguments[r.qword];
      const bool write = kind == AccessKind::TableWrite || kind == AccessKind::RootWrite;
      if (kind == AccessKind::RootConstants || kind == AccessKind::Root || kind == AccessKind::RootWrite) {
        if (!start) continue; // A null view reads zero and drops writes.
        const auto range = kind == AccessKind::RootConstants ? MemoryRange::bytes(start, 65536) : backing(start);
        memory(write ? writes : reads, range);
        continue;
      }
      if ((kind != AccessKind::Table && kind != AccessKind::TableWrite) || !active || !*active || !active->base ||
          !active->stride || (table && table != active) || start < active->base ||
          (start - active->base) % active->stride) {
        complete = false;
        return;
      }
      table = active;
      const uint64_t first = (start - active->base) / active->stride + r.offset;
      if (first >= active->count || r.count > active->count - first) {
        complete = false;
        return;
      }
      for (uint32_t i = 0; i < r.count && complete; ++i) slot(uint32_t(first) + i, write);
    }
  }
};

// The passes that later work may overtake: the last render passes to a back
// buffer, then its presentation. They write only attachments.
class FrameTail {
  static constexpr size_t limit = 4096;
  // Sorted and merged on the first question after a change.
  struct Ranges {
    std::vector<MemoryRange> list;
    bool sorted = true;

    bool add(MemoryRange r) {
      if (r.empty()) return true;
      if (!r.known() || list.size() == limit) return false;
      if (list.size() && list.back().contains(r)) return true;
      list.push_back(r);
      sorted = false;
      return true;
    }
    bool hits(MemoryRange r) {
      if (r.empty() || list.empty()) return false;
      if (!sorted) {
        std::sort(list.begin(), list.end(), [](const auto &a, const auto &b) { return a.begin < b.begin; });
        size_t kept = 0;
        for (size_t i = 1; i < list.size(); ++i) {
          if (list[i].begin <= list[kept].end)
            list[kept].end = std::max(list[kept].end, list[i].end);
          else
            list[++kept] = list[i];
        }
        list.resize(kept + 1);
        sorted = true;
      }
      auto next = std::partition_point(list.begin(), list.end(), [&](const auto &b) { return b.end <= r.begin; });
      return next != list.end() && next->begin < r.end;
    }
    void clear() {
      list.clear();
      sorted = true;
    }
  } reads_, writes_;

public:
  void clear() {
    reads_.clear();
    writes_.clear();
  }
  bool read(MemoryRange r) { return reads_.add(r); }

  // False if anything is unknown, or if a shader can write memory.
  bool add(const PassAccesses &pass) {
    if (!pass.complete || !pass.write_slots.empty() || !pass.writes.empty() || pass.targets.empty()) return false;
    for (const auto &r : pass.targets)
      if (!writes_.add(r)) return false;
    for (const auto &r : pass.reads)
      if (!reads_.add(r)) return false;
    for (uint32_t i : pass.read_slots)
      if (!reads_.add(pass.table->memory(i))) return false;
    return true;
  }

  enum Verdict { Free, Unknown, Conflict };
  Verdict write(const MemoryRange &r) {
    if (!r.known()) return Unknown;
    return writes_.hits(r) || reads_.hits(r) ? Conflict : Free;
  }
  Verdict check(const PassAccesses *pass) {
    if (!pass || !pass->complete) return Unknown;
    for (const auto &r : pass->writes)
      if (auto v = write(r)) return v;
    for (uint32_t i : pass->write_slots) {
      if (auto v = write(pass->table->memory(i))) return v;
      if (auto v = write(pass->table->counter(i))) return v;
    }
    for (const auto &r : pass->reads)
      if (writes_.hits(r)) return Conflict;
    for (uint32_t i : pass->read_slots) {
      const auto r = pass->table->memory(i);
      if (!r.known()) return Unknown;
      if (writes_.hits(r)) return Conflict;
    }
    return Free;
  }
  size_t ranges() const { return reads_.list.size() + writes_.list.size(); }
};

} // namespace dxmt
