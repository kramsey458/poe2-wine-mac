// Review of patch 63. How much work for other threads can one call of a drawing thread take on?
// check63_drain.py builds this together with the strict stand-in for Metal in check63.cpp.
#define main author_main
#pragma clang diagnostic ignored "-Wreturn-type" // only main may end without a return
#include "check63.cpp"
#undef main

// One thread created everything, so all of it is in the first set, as after an ordinary load.
// A drawing thread releases one small buffer. Meanwhile loading threads release theirs, and
// each release arrives while the previous Metal call is still running. Returns how many Metal
// commits had to end before the drawing thread's one call came back.
static unsigned commitsInOneRelease(bool on, unsigned others) {
  option = on ? "sets" : "";
  Device d;
  Queue q;
  d.attach(q);
  const auto mine = metal.make();
  std::vector<obj_handle_t> theirs;
  d.RegisterResidency(as(mine));
  for (unsigned i = 0; i < others; ++i) {
    theirs.push_back(metal.make());
    d.RegisterResidency(as(theirs.back()));
  }
  auto &first = *metal.sets[0];
  need(first.has.size() == others + 1, "a single thread did not stay in the first set");
  first.hold = true;
  std::atomic<bool> back{false};
  std::thread draw([&] {
    d.UnregisterResidency(as(mine));
    back = true;
  });
  until([&] { return first.held.load(); }, "the drawing thread's own removal did not start");
  std::vector<std::thread> loaders;
  std::atomic<unsigned> released{0};
  unsigned passed = 0;
  for (unsigned i = 0; i < others && !back; ++i) {
    // Without the option this thread waits for the lock. With it, it returns at once.
    loaders.emplace_back([&, h = theirs[i]] {
      d.UnregisterResidency(as(h));
      NSObject_release(h);
      ++released;
    });
    if (on) until([&] { return released > i; }, "a release waited for a set in use");
    else std::this_thread::sleep_for(std::chrono::milliseconds(5));
    const unsigned before = metal.commits;
    first.pass = 1;
    ++passed;
    until([&] { return back || (metal.commits > before && first.held); }, "nothing went on");
    if (!on) std::this_thread::sleep_for(std::chrono::milliseconds(20)); // the drawing thread may need a moment to return
  }
  const unsigned result = back ? passed : others + 1;
  first.hold = false;
  draw.join();
  for (auto &t : loaders) t.join();
  for (unsigned i = unsigned(loaders.size()); i < others; ++i) {
    d.UnregisterResidency(as(theirs[i]));
    NSObject_release(theirs[i]);
  }
  NSObject_release(mine);
  need(metal.live == 0 && first.has.empty(), "an allocation stayed behind");
  return result;
}

int main(int argc, char **argv) {
  const unsigned others = argc > 1 ? unsigned(std::atoi(argv[1])) : 64;
  const unsigned limit = argc > 2 ? unsigned(std::atoi(argv[2])) : 4;
  std::thread([] {
    std::this_thread::sleep_for(std::chrono::seconds(60));
    fail("stuck");
  }).detach();
  const unsigned off = commitsInOneRelease(false, others), on = commitsInOneRelease(true, others);
  std::printf("one release of the drawing thread, %u releases by loading threads: %u commits without the option, %u%s with it\n",
              others, off, on, on > others ? " or more" : "");
  std::fflush(stdout);
  need(off == 1, "the old path did more than its own commit");
  need(on <= limit, "one call of the drawing thread has no bound: it goes on as long as other threads release memory");
}
