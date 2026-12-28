// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include "Metal.hpp"
#include "log/log.hpp"
#include "thread.hpp"
#include "util_string.hpp"
#include <array>
#include <cstdint>
#include <mutex>
#include <unordered_map>
#include <vector>

namespace dxmt {

// DXMT_LAB_RESIDENCY=sets. Metal makes the memory of a new resource resident
// inside commit(), which can take tens of milliseconds. A residency set allows
// one thread at a time, but a queue accepts up to 32 sets. So each thread that
// adds or removes memory owns one set during its own Metal calls. Another
// thread takes another set and does not wait.
//
// Residency: add() returns after its own commit, as before. The application
// cannot use a resource before the call that creates it returns.
// Lifetime: remove() never waits for a set in use. It leaves a reference with
// the owner, which removes the allocation right after its current call. Until
// that commit the memory exists and its address is not given out again.
// Locks: lock_ covers the fields below only. It is never held during a Metal
// residency call, a final release or while taking any other lock.
class ResidencySets {
public:
  // More than the ten threads seen behind one commit while a game loads.
  static constexpr unsigned count = 16;

  // The device's own set comes first. A single thread uses only that one, with
  // the same Metal calls as without this option.
  bool
  initialize(WMT::Device device, WMT::ResidencySet first) {
    sets_[0].metal = first;
    for (unsigned i = 1; i < count; ++i) {
      WMT::Reference<WMT::Error> error;
      sets_[i].metal = device.newResidencySet(0, error);
      if (!sets_[i].metal)
        return false;
    }
    return true;
  }

  ~ResidencySets() {
    Logger::info(str::format("LABRESIDENCY sets=", count, " added=", added_, " elsewhere=", elsewhere_,
                             " handed=", handed_, " waited=", waited_));
  }

  // For a new queue, before its first submission.
  void
  attach(WMT::CommandQueue queue) {
    for (unsigned i = 0; i < count; ++i) {
      {
        std::unique_lock<dxmt::mutex> lock(lock_);
        idle_.wait(lock, [&] { return !sets_[i].busy; });
        sets_[i].busy = true;
      }
      queue.addResidencySet(sets_[i].metal);
      give(i);
    }
  }

  void
  add(WMT::Allocation allocation) {
    const unsigned i = take(allocation.handle);
    sets_[i].metal.addAllocations(&allocation, 1);
    sets_[i].metal.commit();
    give(i);
  }

  // The caller still holds its own reference here.
  void
  remove(WMT::Allocation allocation) {
    unsigned i = 0;
    {
      std::lock_guard<dxmt::mutex> lock(lock_);
      if (auto entry = where_.find(allocation.handle); entry != where_.end()) {
        i = entry->second;
        where_.erase(entry);
      }
      if (sets_[i].busy) {
        sets_[i].leaving.emplace_back(allocation);
        ++handed_;
        return;
      }
      sets_[i].busy = true;
    }
    sets_[i].metal.removeAllocations(&allocation, 1);
    sets_[i].metal.commit();
    give(i);
  }

private:
  using Allocations = std::vector<WMT::Reference<WMT::Allocation>>;
  struct Set {
    WMT::Reference<WMT::ResidencySet> metal; // for the owner only
    bool busy = false;                       // it has an owner
    uint32_t user = 0;                       // the thread that last added to it
    uint64_t last = 0;                       // and when, as a count of additions
    Allocations leaving;                     // the owner must remove these
  };

  // Needs lock_. Returns count while every set has an owner. A thread goes back
  // to the set it added to last, or else takes the one unused for longest. So a
  // set mostly holds the memory of one thread, and its owner seldom has to free
  // what another thread created.
  unsigned
  pick(obj_handle_t allocation) {
    const uint32_t self = this_thread::get_id();
    unsigned i = count;
    for (unsigned k = 0; k < count; ++k) {
      if (sets_[k].busy)
        continue;
      if (sets_[k].user == self) {
        i = k;
        break;
      }
      if (i == count || sets_[k].last < sets_[i].last)
        i = k;
    }
    if (i == count)
      return i;
    if (i) {
      where_.insert_or_assign(allocation, uint8_t(i));
      ++elsewhere_;
    }
    sets_[i].user = self;
    sets_[i].last = ++added_;
    sets_[i].busy = true;
    return i;
  }

  unsigned
  take(obj_handle_t allocation) {
    {
      std::lock_guard<dxmt::mutex> lock(lock_);
      if (const unsigned i = pick(allocation); i < count)
        return i;
      ++waited_;
    }
    StallScope stall(WMT_STALL_MEMORY_LOCK);
    std::unique_lock<dxmt::mutex> lock(lock_);
    unsigned i = count;
    idle_.wait(lock, [&] { return (i = pick(allocation)) < count; });
    return i;
  }

  // Remove what other threads left here before the set is free again. The
  // test and the change of owner share one lock, so nothing is left behind.
  void
  give(unsigned i) {
    for (;;) {
      Allocations leaving;
      {
        std::lock_guard<dxmt::mutex> lock(lock_);
        if (sets_[i].leaving.empty()) {
          sets_[i].busy = false;
          break;
        }
        leaving.swap(sets_[i].leaving);
      }
      sets_[i].metal.removeAllocations(leaving.data(), leaving.size());
      sets_[i].metal.commit();
      // The references end here, after the commit and without the lock.
    }
    idle_.notify_all();
  }

  dxmt::mutex lock_;
  dxmt::condition_variable idle_;
  std::array<Set, count> sets_;
  // Only allocations outside the first set.
  std::unordered_map<obj_handle_t, uint8_t> where_;
  uint64_t added_ = 0, elsewhere_ = 0, handed_ = 0, waited_ = 0;
};

} // namespace dxmt
