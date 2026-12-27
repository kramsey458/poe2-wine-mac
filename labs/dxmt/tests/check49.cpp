// SPDX-License-Identifier: LGPL-2.1-or-later
// Exercise actual registration, publication and reference counting with fake native views.
#include <array>
#include <atomic>
#include <bit>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <future>
#include <memory>
#include <mutex>
#include <new>
#include <shared_mutex>
#include <thread>
#include <variant>
#include <vector>
#include "winemetal.h"
#include "util_flags.hpp"
#include "util_svector.hpp"
#include "rc/util_rc_ptr.hpp"

namespace dxmt {
using namespace std::chrono_literals;
using mutex = std::mutex;
using shared_mutex = std::shared_mutex;
// Keep the native enum type for ORIGINAL_FORMAT on host compilers.
constexpr WMTPixelFormat operator&(WMTPixelFormat f,uint32_t mask) {
  return WMTPixelFormat(uint32_t(f)&mask);
}
#include "types.inc"
#include "slots.inc"
using Desc = TextureViewDescriptor;
using Key = TextureViewKey;

// Force optional index allocation failure, or a virtual empty bucket at
// the ordinal limit without allocating hundreds of millions of descriptors.
struct Index {
  std::unique_ptr<uint32_t[]> data;
  bool fail=false, limit=false;
  uint32_t empty=0;
  explicit operator bool() const { return limit || bool(data); }
  uint32_t &operator[](unsigned i) { return limit ? empty : data[i]; }
  void reset(uint32_t *p=nullptr) {
    data.reset(p);
    if (p && fail) data.reset();
  }
};
struct Native {
  std::atomic<unsigned> made{0}, released{0};
  unsigned fail=0, nil=0, hold=0;
  std::promise<void> entered, resume;
};
struct TextureAllocation;
struct TextureView {
  Native &native;
  unsigned id;
  Desc descriptor;
  bool valid;
  std::atomic<uint32_t> refcount_{0};
  void incRef();
  void decRef();
  TextureView(TextureAllocation *a, unsigned i=0, Desc d={});
  ~TextureView() { ++native.released; }
};
using TextureViewRef = Rc<TextureView>;
struct TextureAllocation {
  Native &native;
  uint32_t version_=0;
  Flags<TextureAllocationFlag> policy;
#include "cache.inc"
  auto flags() const { return policy; }
  TextureAllocation(Native &n, bool eager):native(n) {
    policy.set(eager ? TextureAllocationFlag::EagerViews : TextureAllocationFlag::PublishViews);
    if (!eager) views_.emplace<Published>();
  }
};
TextureView::TextureView(TextureAllocation *a, unsigned i, Desc d)
  :native(a->native),id(i),descriptor(d),valid(!i || i!=native.nil) {
  if (i && i==native.fail) throw std::bad_alloc();
  if (i && i==native.hold) {
    native.entered.set_value();
    native.resume.get_future().wait();
  }
  ++native.made;
}
struct Texture {
  WMTTextureInfo info_{};
  uint32_t version_=0;
  bool index_views_, measure_views_=true;
  std::atomic<uint32_t> resolved_{0};
  Index viewIndex_;
  small_vector<Desc,4> viewDescriptors_;
  shared_mutex mutex_;
  Key fullView;
  unsigned
#include "layers.inc"
  Desc baseDescriptor() const;
  Key createView(const Desc &);
  void prepareAllocationViews(TextureAllocation *);
  TextureView &view(Key,TextureAllocation *);
  explicit Texture(bool indexed):index_views_(indexed) {
    info_.type=WMTTextureType2DArray;
    info_.pixel_format=WMTPixelFormatRGBA8Unorm;
    info_.mipmap_level_count=4;
    info_.array_length=2048;
#include "base.inc"
  }
};
#include "methods.inc"

static Desc desc(unsigned n) {
  return {WMTPixelFormatRGBA8Unorm,WMTTextureType2DArray,n%4,1,n/4,1};
}
// Independent oracle, including cases where only a swizzle differs.
static bool equal(Desc a,Desc b) {
  return a.format==b.format && a.type==b.type && a.firstMiplevel==b.firstMiplevel &&
         a.miplevelCount==b.miplevelCount && a.firstArraySlice==b.firstArraySlice &&
         a.arraySize==b.arraySize;
}
static void keys(bool indexed) {
  Texture t(indexed);
  assert(t.createView(t.baseDescriptor()).index==0);
  // Deliberate wraparound cluster in the first 256-bucket index.
  std::vector<Desc> input;
  for (unsigned i=0;i<8192;++i) {
    auto d=desc(i);
    if ((viewBucket(d)&255)==255) input.push_back(d);
  }
  assert(input.size()>8);
  auto d=desc(0);
  input.push_back(d);
  for (unsigned i=0;i<6;++i) {
    auto x=d;
    if(i==0) x.format=WMTPixelFormat(WMTPixelFormatRGBA8Unorm|WMTPixelFormatAlphaIsOne);
    if(i==1) x.type=WMTTextureType2D;
    if(i==2) ++x.firstMiplevel;
    if(i==3) ++x.miplevelCount;
    if(i==4) ++x.firstArraySlice;
    if(i==5) ++x.arraySize;
    input.push_back(x);
  }
  for(unsigned i=0;i<512;i++) input.push_back(desc(i));
  std::vector<Desc> seen{t.baseDescriptor()};
  for(const auto &x:input) {
    unsigned i=0;
    while(i<seen.size() && !equal(x,seen[i])) ++i;
    if(i==seen.size()) seen.push_back(x);
    t.viewIndex_.fail=t.version_==128;
    auto k=t.createView(x);
    assert(k.index==i && k.mip_count==4 && k.mip_start==x.firstMiplevel && k.array_start==x.firstArraySlice);
    assert(k.mip_end==x.firstMiplevel+x.miplevelCount && k.array_end==x.firstArraySlice+x.arraySize);
    if(t.version_==65) assert(bool(t.viewIndex_)==indexed);
    if(t.version_==129) assert(!t.viewIndex_);
    assert(t.createView(x).index==i && t.version_==seen.size());
  }
  assert(bool(t.viewIndex_)==indexed);
  for(unsigned i=0;i<seen.size();++i) assert(t.createView(seen[i]).index==i);
  constexpr unsigned limit=1u<<Key::IndexBits;
  assert(Key(d,limit-1,4).index==limit-1);
  t.version_=limit;
  t.viewIndex_.limit=true;
  bool threw=false;
  auto extra=desc(8000);
  extra.format=WMTPixelFormatRGBA8Unorm_sRGB;
  try { t.createView(extra); } catch(const std::bad_alloc &) { threw=true; }
  assert(threw && t.version_==limit && t.viewDescriptors_.size()==seen.size());
}

static void retryAndRelease(bool indexed,bool eager) {
  Native n;
  Texture t(indexed);
  std::array<Key,513> keys;
  keys[0]=t.fullView;
  for(unsigned i=1;i<keys.size();++i) keys[i]=t.createView(desc(i-1));
  TextureViewRef base,first,last;
  {
    TextureAllocation a(n,eager);
    n.fail=5;
    n.nil=17;
    bool threw=false;
    try { t.view(keys[5],&a); } catch(const std::bad_alloc &) { threw=true; }
    assert(threw && n.made==(eager?5u:0u));
    n.fail=0;
    assert(t.view(keys[5],&a).id==5 && n.made==(eager?513u:1u));
    last=&t.view(keys.back(),&a);
    base=&t.view(keys[0],&a);
    first=&t.view(keys[1],&a);
    for(unsigned i=0;i<keys.size();++i) {
      auto &v=t.view(keys[i],&a);
      assert(v.id==i && v.valid==(i!=17) && &t.view(keys[i],&a)==&v);
      if(i) assert(equal(v.descriptor,desc(i-1)));
    }
    assert(n.made==keys.size() && n.released==0);
  }
  assert(n.released==510 && base->id==0 && first->id==1 && last->id==512);
  last=nullptr;
  assert(n.released==511);
  first=nullptr;
  base=nullptr;
  assert(n.made==n.released);
}
static void concurrent(bool indexed,bool eager) {
  Native n;
  Texture t(indexed);
  {
    TextureAllocation a(n,eager);
    std::array<TextureView*,8> common{};
    std::promise<void> start;
    auto gate=start.get_future().share();
    std::vector<std::thread> jobs;
    for(unsigned i=0;i<common.size();++i) jobs.emplace_back([&,i]{
      gate.wait();
      common[i]=&t.view(t.createView(desc(0)),&a);
      for(unsigned j=0;j<512;++j) {
        auto d=desc((j+37*i)%512);
        auto k=t.createView(d);
        auto &v=t.view(k,&a);
        assert(v.id==k.index && equal(v.descriptor,d) && t.createView(d).index==k.index);
      }
    });
    start.set_value();
    for(auto &j:jobs) j.join();
    for(auto v:common) assert(v==common.front());
    assert(t.version_==513 && n.made==(eager?513u:512u));
    if(indexed) {
      std::shared_lock reader(t.mutex_);
      auto duplicate=std::async(std::launch::async,[&]{return t.createView(desc(0));});
      assert(duplicate.wait_for(2s)==std::future_status::ready && duplicate.get().index==1);
    }
  }
  assert(n.made==n.released);
  std::printf("PASS indexed=%u eager=%u concurrent registration, growth, retry, nil and lifetime\n",
              unsigned(indexed),unsigned(eager));
}
static void blocked() {
  Native n;
  Texture t(true);
  TextureAllocation a(n,false);
  auto k=t.createView(desc(0));
  auto *hot=&t.view(k,&a);
  for(unsigned i=1;i<4;++i) t.createView(desc(i));
  auto cold=t.createView(desc(3));
  n.hold=4;
  auto request=[&]{return &t.view(cold,&a);};
  auto writer=std::async(std::launch::async,request);
  assert(n.entered.get_future().wait_for(2s)==std::future_status::ready);
  auto growth=std::async(std::launch::async,[&]{
    for(unsigned i=4;i<512;++i) t.createView(desc(i));
    return &t.view(k,&a);
  });
  std::promise<void> attempting;
  auto duplicate=std::async(std::launch::async,[&]{attempting.set_value(); return request();});
  assert(attempting.get_future().wait_for(2s)==std::future_status::ready);
  assert(growth.wait_for(2s)==std::future_status::ready && growth.get()==hot);
  assert(duplicate.wait_for(10ms)==std::future_status::timeout);
  n.resume.set_value();
  assert(duplicate.get()==writer.get() && n.made==2);
  std::puts("PASS blocked native call, held lookup, duplicate publication and independent growth");
}
}
int main() {
  for(bool indexed:{false,true}) {
    dxmt::keys(indexed);
    for(bool eager:{false,true}) {
      dxmt::retryAndRelease(indexed,eager);
      dxmt::concurrent(indexed,eager);
    }
  }
  dxmt::blocked();
  std::puts("PASS collisions, exact keys, optional index failure and ordinal limit");
}
