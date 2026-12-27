// SPDX-License-Identifier: LGPL-2.1-or-later
// Use the applied buffer methods, owner vector and reference counting with a fake device.
#include <array>
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <future>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <utility>
#include "winemetal.h"
#include "util_flags.hpp"
#include "util_svector.hpp"
#include "rc/util_rc_ptr.hpp"
#include "dxmt_allocation.hpp"

namespace WMT {
struct Device { bool supportsFamily(unsigned) const { return true; } };
struct Heap {};
struct Native {
  std::atomic<unsigned> calls{0}, made{0}, released{0};
  WMTPixelFormat fail{}, nil{}, hold{};
  std::promise<void> entered, resume;
};
struct Texture { std::shared_ptr<WMTPixelFormat> format; };
template<class T> using Reference = T;
struct Buffer {
  Native *n;
  Texture newTexture(WMTTextureInfo &info, uint64_t offset, uint64_t length) {
    assert(!offset && info.width==1024 && length==4096);
    ++n->calls;
    auto f=info.pixel_format;
    if(f==n->fail) throw std::bad_alloc();
    if(f==n->hold) {
      n->entered.set_value();
      n->resume.get_future().wait();
    }
    info.gpu_resource_id=0;
    if(f==n->nil) return {};
    info.gpu_resource_id=0x123400000000ull | uint32_t(f);
    ++n->made;
    return {std::shared_ptr<WMTPixelFormat>(new WMTPixelFormat(f),
            [owner=n](auto *p){ delete p; ++owner->released; })};
  }
};
}

namespace dxmt {
using namespace std::chrono_literals;
using WMT::Native;
struct mutex : std::mutex {
  static inline thread_local std::promise<void> *attempt=nullptr;
  void lock() {
    if(auto *p=std::exchange(attempt,nullptr)) p->set_value();
    std::mutex::lock();
  }
};
struct DXMT_RESOURCE_RESIDENCY_STATE {};
static unsigned MTLGetTexelSize(WMTPixelFormat) { return 4; }
static WMTTextureUsage &operator|=(WMTTextureUsage &a,WMTTextureUsage b) {
  return a=WMTTextureUsage(uint32_t(a)|uint32_t(b));
}
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunused-parameter" // BufferViewKey's constructor tag
#include "types.inc"
#pragma clang diagnostic pop
struct BufferAllocation final : Allocation {
#include "cache.inc"
  explicit BufferAllocation(Native &n):obj_{&n},info_{},suballocation_size_(4096) {}
  auto flags() const { return flags_; }
  void free() override { delete this; }
};
#include "methods.inc"

static Rc<Buffer> make(bool concurrent=true) {
  if(!concurrent) return new Buffer(4096,{});
  struct { uint64_t Width=4096; } desc_;
  struct { WMT::Device GetMTLDevice() { return {}; } } device;
  auto *device_=&device;
  Rc<Buffer> buffer;
#include "init.inc"
  return buffer;
}
constexpr std::array formats={WMTPixelFormatR32Float,WMTPixelFormatR32Uint,WMTPixelFormatR32Sint,
  WMTPixelFormatRGBA8Unorm,WMTPixelFormatRGBA8Uint,WMTPixelFormatRGBA8Sint,
  WMTPixelFormatBGRA8Unorm,WMTPixelFormatBGRX8Unorm};

static void verify(const BufferView &v,WMTPixelFormat f) {
  assert(v.texture.format && *v.texture.format==f && v.suballocation_texel==1024);
  assert(v.gpu_resource_id==(0x123400000000ull | uint32_t(f)));
}

static void retry(bool concurrent) {
  Native n,next;
  {
    auto b=make(concurrent);
    std::array<BufferViewKey,formats.size()> keys;
    for(unsigned i=0;i<formats.size();++i) {
      keys[i]=b->createView({formats[i]});
      assert(uint64_t(keys[i])==(0xffffffff00000000ull | i));
    }
    b->rename(new BufferAllocation(n));
    n.fail=formats[2];
    n.nil=formats[4];
    bool threw=false;
    try { b->view_(keys.back()); } catch(const std::bad_alloc &) { threw=true; }
    assert(threw && n.calls==3 && n.made==2);
    n.fail=WMTPixelFormatInvalid;
    for(unsigned i=0;i<formats.size();++i) {
      auto k=b->createView({formats[i]});
      assert(k.index==i && b->pixelFormat(k)==formats[i]);
      auto &v=b->view_(uint64_t(k));
      if(formats[i]==n.nil) assert(!v.texture.format && !v.gpu_resource_id);
      else verify(v,formats[i]);
      assert(&b->residency(k)==&v.residency);
    }
    assert(n.calls==formats.size()+1 && n.made==formats.size()-1 && !n.released);
    auto *first=&b->view_(keys[0]);
    auto old=b->rename(new BufferAllocation(next));
    assert(&b->view_(keys[0],old.ptr())==first && &b->view_(keys[0])!=first);
    verify(*first,formats[0]);
    verify(b->view_(keys[4]),formats[4]);
    assert(next.made==formats.size() && !n.released);
    old=nullptr;
    assert(n.released==n.made);
  }
  assert(next.released==next.made);
}

static void blocked() {
  Native n;
  {
    auto b=make();
    b->rename(new BufferAllocation(n));
    auto k=b->createView({formats[0]});
    auto *first=&b->view_(k);
    auto mid=b->createView({formats[1]});
    auto cold=b->createView({formats[2]});
    n.hold=formats[2];
    auto request=[&]{ return &b->view_(cold); };
    auto writer=std::async(std::launch::async,request);
    assert(n.entered.get_future().wait_for(2s)==std::future_status::ready);
    // The writer has moved the first owner, published the second and stalled on the third.
    auto hits=std::async(std::launch::async,[&] {
      assert(b->createView({formats[0]}).index==k.index && &b->view_(k)==first);
      assert(&b->residency(k)==&first->residency && b->createView({formats[1]}).index==mid.index);
      verify(b->view_(mid),formats[1]);
    });
    assert(hits.wait_for(2s)==std::future_status::ready);
    hits.get();
    std::promise<void> attempt;
    auto duplicate=std::async(std::launch::async,[&]{ mutex::attempt=&attempt; return request(); });
    assert(attempt.get_future().wait_for(2s)==std::future_status::ready);
    assert(duplicate.wait_for(0s)==std::future_status::timeout);
    n.resume.set_value();
    assert(writer.get()==duplicate.get() && n.made==3);
  }
  assert(n.released==n.made);
}

static void concurrent() {
  Native n;
  {
    auto b=make();
    b->rename(new BufferAllocation(n));
    std::promise<void> start;
    auto go=start.get_future().share();
    std::array<std::thread,4> jobs;
    std::array<const BufferView *,4> common{};
    for(unsigned i=0;i<jobs.size();++i) jobs[i]=std::thread([&,i]{
      go.wait();
      common[i]=&b->view_(b->createView({formats[0]}));
      for(unsigned j=0;j<4096;++j) {
        auto f=formats[(i+j)%formats.size()];
        auto k=b->createView({f});
        auto &v=b->view_(k);
        verify(v,f);
        assert(k.index<formats.size() && b->pixelFormat(k)==f && &b->residency(k)==&v.residency);
      }
    });
    start.set_value();
    for(auto &t:jobs) t.join();
    for(auto *v:common) assert(v==common[0]);
    assert(n.calls==formats.size() && n.made==formats.size());
  }
  assert(n.released==n.made);
}
}

int main() {
  dxmt::retry(false);
  dxmt::retry(true);
  dxmt::blocked();
  dxmt::concurrent();
  std::puts("PASS typed buffers, exact keys, retry, nil, allocation lifetime, blocked fill and concurrent growth");
}
