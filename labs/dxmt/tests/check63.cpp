// The residency functions of the DX12 device and residency_sets.hpp against a
// strict stand-in for Metal. check63.py extracts the functions from the source.
#include "Metal.hpp"
#include "thread.hpp"
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <random>
#include <set>
#include <string>
#include <unistd.h>

using Clock = std::chrono::steady_clock;
[[noreturn]] static void fail(const char *what) {
  std::fprintf(stderr, "FAIL %s\n", what);
  std::fflush(stderr);
  _exit(1);
}
static void need(bool ok, const char *what) {
  if (!ok) fail(what);
}

// Allocations come from a small pool, so a freed handle soon returns as another object.
struct Metal {
  struct Set;
  struct Object {
    std::atomic<int> refs{0};
    std::atomic<Set *> resident{nullptr}; // committed to this set
    std::atomic<int> member{0};           // in a set, committed or not
  };
  struct Set {
    std::atomic<bool> used{false}; // a call is in progress
    // Deliberately plain. ThreadSanitizer reports an owner that does not follow the last one.
    std::set<Object *> has, add, remove;
    std::atomic<bool> hold{false}, held{false}; // keep a commit from returning
    std::atomic<int> pass{0};                    // but let this many go
  };
  std::mutex pool;
  std::vector<Object *> unused;
  std::vector<std::unique_ptr<Object>> every;
  std::vector<std::unique_ptr<Set>> sets;
  std::atomic<int> live{0}, refuse{-1};
  std::atomic<unsigned> slow{0}, commits{0};
  std::mutex text;
  std::string trace;
  bool tracing = false;

  void say(const char *what, const void *set, size_t n) {
    if (!tracing) return;
    std::lock_guard<std::mutex> lock(text);
    for (size_t i = 0; i < sets.size(); ++i)
      if (sets[i].get() == set) trace += what + std::to_string(i) + (n ? "x" + std::to_string(n) : "") + " ";
  }
  obj_handle_t make() {
    std::lock_guard<std::mutex> lock(pool);
    if (unused.empty()) {
      every.push_back(std::make_unique<Object>());
      unused.push_back(every.back().get());
    }
    Object *o = unused.back();
    unused.pop_back();
    need(o->refs.exchange(1) == 0 && !o->member && !o->resident, "a handle was given out twice");
    ++live;
    return obj_handle_t(o);
  }
} metal;

using Object = Metal::Object;
using Set = Metal::Set;
struct Inside {
  Set *s;
  explicit Inside(obj_handle_t h) : s(reinterpret_cast<Set *>(h)) { need(!s->used.exchange(true, std::memory_order_relaxed), "two threads used one residency set"); }
  ~Inside() { s->used.store(false, std::memory_order_relaxed); }
};
static Set *setOf(obj_handle_t h) {
  for (auto &s : metal.sets)
    if (obj_handle_t(s.get()) == h) return s.get();
  return nullptr;
}
extern "C" {
void NSObject_retain(obj_handle_t h) {
  if (h && !setOf(h)) need(reinterpret_cast<Object *>(h)->refs.fetch_add(1) > 0, "retained a freed allocation");
}
void NSObject_release(obj_handle_t h) {
  if (!h || setOf(h)) return;
  auto *o = reinterpret_cast<Object *>(h);
  const int before = o->refs.fetch_sub(1);
  need(before > 0, "released a freed allocation");
  if (before > 1) return;
  need(!o->member && !o->resident, "freed an allocation that a residency set still holds");
  std::lock_guard<std::mutex> lock(metal.pool);
  metal.unused.push_back(o);
  --metal.live;
}
obj_handle_t MTLDevice_newResidencySet(obj_handle_t, uint64_t, obj_handle_t *) {
  if (int(metal.sets.size()) == metal.refuse) return 0;
  metal.sets.push_back(std::make_unique<Set>());
  return obj_handle_t(metal.sets.back().get());
}
void MTLResidencySet_addAllocations(obj_handle_t h, const obj_handle_t *a, uint64_t n) {
  Inside in(h);
  metal.say("add", in.s, n);
  for (uint64_t i = 0; i < n; ++i) {
    auto *o = reinterpret_cast<Object *>(a[i]);
    need(o->refs > 0 && !o->member.exchange(1), "added an allocation twice");
    in.s->add.insert(o);
  }
}
void MTLResidencySet_removeAllocations(obj_handle_t h, const obj_handle_t *a, uint64_t n) {
  Inside in(h);
  metal.say("remove", in.s, n);
  for (uint64_t i = 0; i < n; ++i) {
    auto *o = reinterpret_cast<Object *>(a[i]);
    need(o->refs > 0 && in.s->has.count(o) && in.s->remove.insert(o).second, "removed an allocation from the wrong set");
  }
}
void MTLResidencySet_commit(obj_handle_t h) {
  Inside in(h);
  metal.say("commit", in.s, 0);
  ++metal.commits;
  if (in.s->hold) {
    in.s->held = true;
    while (in.s->hold && in.s->pass <= 0) std::this_thread::sleep_for(std::chrono::microseconds(50));
    if (in.s->hold) --in.s->pass;
    in.s->held = false;
  }
  if (const unsigned us = metal.slow) std::this_thread::sleep_for(std::chrono::microseconds(us));
  for (auto *o : in.s->add) {
    in.s->has.insert(o);
    o->resident = in.s;
  }
  for (auto *o : in.s->remove) {
    in.s->has.erase(o);
    o->resident = nullptr;
    o->member = 0;
  }
  in.s->add.clear();
  in.s->remove.clear();
}
struct Queue {
  std::mutex lock;
  std::set<Set *> sets;
};
void MTLCommandQueue_addResidencySet(obj_handle_t queue, obj_handle_t h) {
  Inside in(h);
  metal.say("attach", in.s, 0);
  auto *q = reinterpret_cast<Queue *>(queue);
  std::lock_guard<std::mutex> lock(q->lock);
  need(q->sets.insert(in.s).second, "attached a set twice");
}
}

#include "residency_sets.hpp"

// What the extracted functions use.
using HRESULT = int;
using D3D12_GPU_VIRTUAL_ADDRESS = uint64_t;
constexpr HRESULT S_OK = 0;
enum class BufferAllocationFlag { AllocatedOnHeap };
struct BufferAllocation {
  obj_handle_t handle = 0;
  uint64_t address = 0;
  bool placed = false;
  struct Flags {
    bool placed;
    bool test(BufferAllocationFlag) const { return placed; }
  };
  uint64_t gpuAddress() const { return address; }
  Flags flags() const { return {placed}; }
  WMT::Buffer buffer() const {
    WMT::Buffer b;
    b.handle = handle;
    return b;
  }
};
static std::string option;
namespace env {
static std::string getEnvVar(const char *name) { return std::string(name) == "DXMT_LAB_RESIDENCY" ? option : ""; }
}
using namespace dxmt;
struct Device {
  dxmt::mutex residency_lock_;
  uint32_t residency_owner_ = 0;
  WMT::Reference<WMT::ResidencySet> residency_set_;
  std::map<uint64_t, BufferAllocation *> interval_map_;
  std::unique_ptr<ResidencySets> residency_sets_;
  WMT::Device GetMTLDevice() { return {}; }
  Device() {
    metal.sets.clear();
    WMT::Reference<WMT::Error> error;
    residency_set_ = GetMTLDevice().newResidencySet(0, error);
#include "setup.inc"
  }
#include "device.inc"
  void attach(Queue &queue) {
    WMT::CommandQueue q;
    q.handle = obj_handle_t(&queue);
    AttachResidency(q);
  }
};

static WMT::Allocation as(obj_handle_t h) {
  WMT::Allocation a;
  a.handle = h;
  return a;
}
static Object *object(obj_handle_t h) { return reinterpret_cast<Object *>(h); }
static void until(const std::function<bool()> &done, const char *what) {
  const auto end = Clock::now() + std::chrono::seconds(20);
  while (!done()) {
    need(Clock::now() < end, what);
    std::this_thread::sleep_for(std::chrono::microseconds(50));
  }
}
// The GPU's view. Everything a submission uses is resident through this queue.
static void usable(Queue &q, obj_handle_t h) {
  std::lock_guard<std::mutex> lock(q.lock);
  auto *o = object(h);
  need(o->refs > 0, "the GPU used freed memory");
  need(q.sets.count(o->resident.load()), "the GPU used memory that was not resident");
}

// Calls Metal exactly as before while one thread works at a time.
static void traces() {
  std::string seen[2];
  for (int on = 0; on < 2; ++on) {
    option = on ? "sets" : "";
    metal.trace.clear();
    metal.tracing = true;
    {
      Device d;
      Queue q;
      d.attach(q);
      metal.trace.clear();
      std::vector<obj_handle_t> h;
      for (int i = 0; i < 3; ++i) h.push_back(metal.make());
      BufferAllocation own{h[2], 4096, false}, placed{h[2], 65536, true};
      need(d.RegisterResidency(as(h[0])) == S_OK && d.RegisterResidency(as(h[1])) == S_OK, "register");
      need(d.RegisterResidencyAndVA(&own) == S_OK && d.RegisterResidencyAndVA(&placed) == S_OK, "register address");
      uint64_t at = 7;
      need(!d.LookupBufferByVA(4095, &at) && at == 0, "found a buffer below the first");
      need(d.LookupBufferByVA(5000, &at) == &own && at == 904, "wrong buffer or offset");
      need(d.LookupBufferByVA(65536, &at) == &placed && at == 0, "wrong placed buffer");
      for (auto x : h) usable(q, x);
      d.UnregisterResidencyAndVA(&placed);
      need(d.LookupBufferByVA(65536, &at) == &own && at == 61440, "a removed buffer was found");
      d.UnregisterResidency(as(h[0]));
      d.UnregisterResidencyAndVA(&own);
      need(!d.LookupBufferByVA(5000, &at), "the last buffer was found");
      d.UnregisterResidency(as(h[1]));
      for (auto x : h) NSObject_release(x);
      seen[on] = metal.trace;
    }
    metal.tracing = false;
    need(metal.live == 0, "an allocation leaked");
  }
  need(seen[0] == seen[1], "one thread makes other Metal calls than before");
  need(seen[0] == "add0x1 commit0 add0x1 commit0 add0x1 commit0 remove0x1 commit0 remove0x1 commit0 remove0x1 commit0 ", "unexpected Metal calls");
}

struct Loader {
  Device &d;
  BufferAllocation a{metal.make(), 0, false};
  std::thread thread;
  // With an address the thread also uses the lock of the address map.
  explicit Loader(Device &d, uint64_t address = 0) : d(d) {
    a.address = address;
    thread = std::thread([this] { a.address ? this->d.RegisterResidencyAndVA(&a) : this->d.RegisterResidency(as(a.handle)); });
  }
  void end() {
    thread.join();
    a.address ? d.UnregisterResidencyAndVA(&a) : d.UnregisterResidency(as(a.handle));
    NSObject_release(a.handle);
  }
};
static int used() {
  return int(std::count_if(metal.sets.begin(), metal.sets.end(), [](auto &s) { return s->held.load(); }));
}

// Other threads sit in Metal and do not come back until this thread is done.
static void apart() {
  option = "sets";
  Device d;
  Queue q;
  d.attach(q);
  need(ResidencySets::count <= 32, "Metal allows 32 sets for a queue");
  need(metal.sets.size() == ResidencySets::count && q.sets.size() == ResidencySets::count, "a set is missing");
  auto early = metal.make(), other = metal.make();
  BufferAllocation gone{metal.make(), 1 << 22, false};
  d.RegisterResidency(as(early));
  d.RegisterResidencyAndVA(&gone);
  for (auto &s : metal.sets) s->hold = true;
  // The first one is in a removal, the others are adding.
  std::thread leaver([&] {
    d.UnregisterResidencyAndVA(&gone);
    NSObject_release(gone.handle);
  });
  until([&] { return used() == 1; }, "a removal did not start");
  std::vector<std::unique_ptr<Loader>> loaders;
  for (unsigned i = 1; i + 1 < ResidencySets::count; ++i) {
    loaders.push_back(std::make_unique<Loader>(d, i % 2 ? 4096 * i : 0));
    until([&] { return used() == int(i + 1); }, "a loader waited for another loader");
  }
  metal.sets.back()->hold = false;
  // This is the presenting thread. The watchdog of check63.py ends the test if it waits.
  uint64_t at;
  BufferAllocation own{other, 1 << 20, false}, placed{other, 1 << 24, true};
  d.RegisterResidencyAndVA(&placed);
  need(d.LookupBufferByVA((1 << 24) + 5, &at) == &placed && at == 5, "lookup");
  d.RegisterResidencyAndVA(&own);
  usable(q, other);
  d.UnregisterResidencyAndVA(&own);
  need(!object(other)->resident, "an allocation outside the first set stayed");
  d.UnregisterResidencyAndVA(&placed);
  NSObject_release(other);
  // Its set has another owner now. The memory must outlive this thread's reference.
  d.UnregisterResidency(as(early));
  NSObject_release(early);
  need(object(early)->refs == 1 && object(early)->resident, "memory was freed before its removal");
  const auto fresh = metal.make();
  need(fresh != early, "an address was given out before its removal");
  need(used() == ResidencySets::count - 1, "a loader came back too early");
  // With every set in use a thread has to wait, but for one of them only.
  metal.sets.back()->hold = true;
  loaders.push_back(std::make_unique<Loader>(d));
  until([&] { return used() == ResidencySets::count; }, "the last set was not used");
  std::atomic<bool> added{false};
  std::thread late([&] {
    d.RegisterResidency(as(fresh));
    added = true;
  });
  std::this_thread::sleep_for(std::chrono::milliseconds(20));
  need(!added, "two threads share a set");
  metal.sets[5]->hold = false;
  until([&] { return added.load(); }, "a waiting thread was not woken");
  need(object(fresh)->resident == metal.sets[5].get(), "a waiting thread took a set in use");
  need(object(early)->refs == 1, "freed without a removal");
  metal.sets[0]->hold = false;
  until([&] { return object(early)->refs == 0; }, "the owner left an allocation behind");
  for (auto &s : metal.sets) s->hold = false;
  late.join();
  leaver.join();
  for (auto &l : loaders) l->end();
  d.UnregisterResidency(as(fresh));
  NSObject_release(fresh);
  need(metal.live == 0, "an allocation leaked");
}

// An allocation is left with the owner while the owner removes an earlier one.
static void again() {
  option = "sets";
  Device d;
  Queue q;
  d.attach(q);
  auto a = metal.make(), b = metal.make(), c = metal.make();
  auto &first = *metal.sets[0];
  std::thread owner([&] {
    d.RegisterResidency(as(a));
    d.RegisterResidency(as(b));
    first.hold = true;
    d.RegisterResidency(as(c));
  });
  until([&] { return first.held.load(); }, "the owner did not start");
  d.UnregisterResidency(as(a));
  NSObject_release(a);
  const unsigned before = metal.commits;
  first.pass = 1;
  until([&] { return metal.commits > before && first.held; }, "the owner did not remove what was left");
  d.UnregisterResidency(as(b));
  NSObject_release(b);
  first.hold = false;
  owner.join();
  d.UnregisterResidency(as(c));
  NSObject_release(c);
  need(metal.live == 0 && first.has.empty(), "an allocation stayed behind");
}

// A thread that comes back finds its own set, so it seldom has to free what
// another thread created. A new thread takes the set unused for longest.
static void own() {
  option = "sets";
  Device d;
  Queue q;
  d.attach(q);
  std::vector<obj_handle_t> all;
  auto here = [&] {
    all.push_back(metal.make());
    d.RegisterResidency(as(all.back()));
    return object(all.back())->resident.load();
  };
  auto elsewhere = [&] {
    Set *set = nullptr;
    std::thread([&] { set = here(); }).join();
    return set;
  };
  Set *const mine = here();
  std::set<Set *> seen{mine};
  for (unsigned i = 1; i < ResidencySets::count; ++i) need(seen.insert(elsewhere()).second, "a new thread took a used set while others were unused");
  need(here() == mine, "a thread did not go back to its set");
  need(elsewhere() == metal.sets[1].get(), "a new thread did not take the set unused for longest");
  need(here() == mine, "a thread lost its set to one that had another choice");
  // Its own set has an owner now. It must take another one and not wait.
  mine->hold = true;
  std::thread leaver([&] { d.UnregisterResidency(as(all[0])); });
  until([&] { return mine->held.load(); }, "a removal did not start");
  need(here() != mine, "two threads share a set");
  mine->hold = false;
  leaver.join();
  for (size_t i = 1; i < all.size(); ++i) d.UnregisterResidency(as(all[i]));
  for (auto h : all) NSObject_release(h);
  need(metal.live == 0, "an allocation leaked");
}

// Without all sets the device works as if the option were off.
static void refused() {
  for (int at : {1, 7, int(ResidencySets::count) - 1}) {
    option = "sets";
    metal.refuse = at;
    metal.sets.clear();
    Device d;
    metal.refuse = -1;
    Queue q;
    d.attach(q);
    need(!d.residency_sets_ && q.sets.size() == 1, "a device with fewer sets");
    auto h = metal.make();
    d.RegisterResidency(as(h));
    usable(q, h);
    d.UnregisterResidency(as(h));
    NSObject_release(h);
  }
  for (const char *other : {"", "1", "set", "SETS", "sets "}) {
    option = other;
    Device d;
    need(!d.residency_sets_ && metal.sets.size() == 1, "on without being asked");
  }
}

// Loading threads, releasing threads, two submitting threads and late queues.
// Returns the longest time a submitting thread spent in one call.
static double stress(bool on, unsigned threads, unsigned rounds, unsigned slow, unsigned seed) {
  option = on ? "sets" : "";
  Device d;
  Queue queues[4];
  d.attach(queues[0]);
  d.attach(queues[1]);
  metal.slow = slow;
  struct Item {
    BufferAllocation a;
    std::atomic<int> uses{0};
  };
  std::mutex lock;
  std::deque<std::shared_ptr<Item>> ready;
  std::atomic<unsigned> loading{threads};
  std::atomic<uint64_t> address{1 << 20};
  std::atomic<double> longest{0};
  auto create = [&](unsigned kind) {
    auto item = std::make_shared<Item>();
    item->a = {metal.make(), address.fetch_add(1 << 16), false};
    if (kind) d.RegisterResidencyAndVA(&item->a);
    else d.RegisterResidency(as(item->a.handle));
    item->a.placed = !kind; // here: has no address
    return item;
  };
  auto destroy = [&](Item &item) {
    if (item.a.placed) d.UnregisterResidency(as(item.a.handle));
    else d.UnregisterResidencyAndVA(&item.a);
    NSObject_release(item.a.handle);
  };
  std::vector<std::thread> all;
  for (unsigned t = 0; t < threads; ++t)
    all.emplace_back([&, t] {
      std::mt19937 random(seed * 101 + t);
      for (unsigned i = 0; i < rounds; ++i) {
        auto item = create(random() % 3);
        for (auto &q : {&queues[0], &queues[1]}) usable(*q, item->a.handle);
        std::shared_ptr<Item> old;
        {
          std::lock_guard<std::mutex> guard(lock);
          ready.push_back(item);
          if (ready.size() > 24 && !ready.front()->uses) {
            old = ready.front();
            ready.pop_front();
          }
        }
        if (old) destroy(*old);
      }
      --loading;
    });
  for (unsigned t = 0; t < 2; ++t)
    all.emplace_back([&, t] {
      std::mt19937 random(seed * 211 + t);
      double peak = 0;
      auto timed = [&](auto &&call) {
        const auto start = Clock::now();
        call();
        peak = std::max(peak, std::chrono::duration<double, std::milli>(Clock::now() - start).count());
      };
      while (loading) {
        std::vector<std::shared_ptr<Item>> now;
        {
          std::lock_guard<std::mutex> guard(lock);
          for (auto &item : ready)
            if (random() % 2) {
              ++item->uses;
              now.push_back(item);
            }
        }
        for (auto &item : now) {
          uint64_t at = 1;
          if (!item->a.placed)
            timed([&] { need(d.LookupBufferByVA(item->a.address + 9, &at) == &item->a && at == 9, "a live buffer was not found"); });
          usable(queues[t], item->a.handle);
        }
        // Creating is timed without this thread's own commit.
        const auto start = Clock::now();
        auto mine = create(1);
        peak = std::max(peak, std::chrono::duration<double, std::milli>(Clock::now() - start).count() - slow / 1000.);
        usable(queues[t], mine->a.handle);
        // Still in use by the GPU. Another thread now removes other memory.
        std::this_thread::sleep_for(std::chrono::microseconds(random() % 200));
        for (auto &item : now) {
          usable(queues[t], item->a.handle);
          --item->uses;
        }
        usable(queues[t], mine->a.handle);
        destroy(*mine);
      }
      double was = longest;
      while (was < peak && !longest.compare_exchange_weak(was, peak)) {}
    });
  std::thread late([&] {
    for (unsigned t = 2; t < 4; ++t) {
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
      if (on) d.attach(queues[t]); // Without the option this call takes no lock, as before.
    }
  });
  for (auto &t : all) t.join();
  late.join();
  for (auto &item : ready) destroy(*item);
  metal.slow = 0;
  need(metal.live == 0 && d.interval_map_.empty(), "an allocation leaked");
  for (auto &s : metal.sets) need(s->has.empty() && s->add.empty() && s->remove.empty(), "a set still holds an allocation");
  if (on) need(queues[2].sets.size() == ResidencySets::count && queues[3].sets.size() == ResidencySets::count, "a late queue lacks a set");
  return longest;
}

int main(int argc, char **argv) {
  const unsigned rounds = argc > 1 ? unsigned(std::atoi(argv[1])) : 400;
  std::thread([] {
    std::this_thread::sleep_for(std::chrono::seconds(100));
    fail("stuck");
  }).detach();
  traces();
  std::puts("PASS one thread makes the same Metal calls as before");
  apart();
  again();
  own();
  std::puts("PASS no wait behind 15 threads in Metal, late removal, address reuse, all sets in use");
  refused();
  std::puts("PASS off by default and without all sets");
  for (unsigned seed = 1; seed <= 3; ++seed) {
    stress(true, 10, rounds, 0, seed);
    stress(true, 24, rounds / 4, 200, seed);
    stress(false, 10, rounds / 4, 0, seed);
  }
  std::puts("PASS stress");
  const double before = stress(false, 10, 20, 10000, 9), after = stress(true, 10, 20, 10000, 9);
  std::printf("PASS simulation, 10 loaders and 10 ms commits: longest wait %.2f ms before, %.2f ms after\n", before, after);
  need(before > 9 && after < before, "the option did not shorten the wait");
}
