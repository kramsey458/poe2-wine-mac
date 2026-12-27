// SPDX-License-Identifier: LGPL-2.1-or-later
// Real sizing code, mock native call. No device or graphics commands.
#include <array>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdio>
#include <memory>
#include <thread>
#include <vector>
#include "winemetal.h"
namespace str {template<class... A> int format(A...) { return 0; }}
namespace Logger {void info(int) {}}
#include "site.inc"
#include "cache.inc"
#include "pages.inc"
using UINT64=uint64_t;
using Site=TextureSizeSite;
enum { E_INVALIDARG=-1, S_OK=0, S_FALSE=1, D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT=65536 };
struct Heap {
  uint64_t SizeInBytes;
  Heap GetDesc() const { return *this; }
};
static WMTTextureInfo info(unsigned w=317, unsigned h=193) {
  WMTTextureInfo i{};
  i.type=WMTTextureType2D; i.pixel_format=WMTPixelFormatRGBA8Unorm;
  i.width=w; i.height=h; i.depth=i.array_length=i.mipmap_level_count=i.sample_count=1;
  i.usage=WMTTextureUsage(21);
  i.options=WMTResourceHazardTrackingModeUntracked;
  return i;
}
static WMTSizeAndAlign oracle(const WMTTextureInfo &i) {
  uint32_t full=i.width*i.height*4;
  if (i.mipmap_level_count>1) full+=full/3;
  return {uint32_t((full+4095)&~4095),4096};
}
static bool eq(WMTSizeAndAlign a,WMTSizeAndAlign b) {return a.size==b.size && a.align==b.align;}
struct Device {
  TextureSizes table;
  unsigned queries=0, allocations=0;
  uint64_t extent=0;
  Device(bool verify):table(verify){}
  WMTSizeAndAlign GetTextureSize(WMTTextureInfo &i, Site site) {
    return table.get(i,site,[&] {++queries;return oracle(i);});
  }
  int placement(Heap *pHeap, uint64_t HeapOffset, WMTTextureInfo texture_info, bool validate_only) {
    auto device_=this;
#include "placement.inc"
    extent=allocation_bytes;
    ++allocations;
    return S_OK;
  }
  int top(WMTTextureInfo InfoOut) {
    auto owner=this;
#include "top.inc"
    return S_OK;
  }
};
static void test_shape() {
  TextureSizes t(false);
  const auto a=info();
  for(unsigned j=0;j<11;j++){
    auto b=a;
    switch(j){
      case 0:b.pixel_format=WMTPixelFormatRGBA16Float;break;
      case 1:b.width++;break;
      case 2:b.height++;break;
      case 3:b.depth++;break;
      case 4:b.array_length++;break;
      case 5:b.type=WMTTextureType2DArray;break;
      case 6:b.mipmap_level_count++;break;
      case 7:b.sample_count++;break;
      case 8:b.usage=WMTTextureUsage(23);break;
      case 9:b.options=WMTResourceStorageModePrivate;break;
      case 10:b.options=WMTResourceOptions(uint64_t(b.options)|(uint64_t(1)<<40));break;
    }
    assert(t.key(a)!=t.key(b));
    bool seen=false;
    auto out=t.get(a,Site::Request,[]{return WMTSizeAndAlign{4096,256};});
    assert(out.size==4096);
    out=t.get(b,Site::Placement,[&]{seen=true;return WMTSizeAndAlign{8192,256};});
    assert(seen&&out.size==8192);
  }
  auto b=a; b.gpu_resource_id=8; b.mach_port=7; b.reserved=99;
  t.get(a,Site::Request,[]{return WMTSizeAndAlign{4096,256};});
  assert(t.get(b,Site::Placement,[]{assert(false);return WMTSizeAndAlign{};}).size==4096);
  TextureSizes u(false);
  assert(u.get(b,Site::Placement,[]{return WMTSizeAndAlign{16384,8192};}).size==16384);
  for (auto bad:{WMTSizeAndAlign{}, {0,4096}, {UINT32_MAX,4096}, {4096,0}, {4096,3}}) {
    TextureSizes missing(false);
    for(unsigned n=0;n!=2;++n) {
      unsigned calls=0;
      auto v=missing.get(a,Site::Placement,[&]{++calls;return bad;});
      assert(calls==1&&eq(v,bad));
    }
  }
  TextureSizes check(true);
  check.get(a,Site::Request,[]{return WMTSizeAndAlign{8192,2048};});
  assert(check.get(a,Site::Placement,[]{return WMTSizeAndAlign{8192,4096};}).align==4096);
  assert(check.get(a,Site::Placement,[]{return WMTSizeAndAlign{4096,2048};}).size==4096);
  assert(check.stats[1].mismatches==2&&check.stats[1].hits==2&&check.stats[1].calls==2);
  puts("PASS exact keys, 64-bit options, outputs ignored, independent devices, nil fallback, mismatch detector");
}
static void test_heap(bool verify) {
  Device d(verify);
  Heap heap{4*1024*1024};
  auto x=info();
  for(unsigned j=0;j<3;++j)
    assert(d.placement(&heap,j*(1024*1024),x,false)==S_OK);
  assert(d.allocations==3 && d.queries==(verify?3u:1u));
  if(verify) assert(d.table.stats[1].hits==2 && d.table.stats[1].calls==3);
  auto raw=oracle(x).size;
  assert(d.extent==raw);
  auto end=heap.SizeInBytes-raw;
  assert(d.placement(&heap,end,x,true)==S_FALSE);
  for(uint64_t off: std::array<uint64_t,4>{end+1,heap.SizeInBytes,heap.SizeInBytes+1,UINT64_MAX})
    assert(d.placement(&heap,off,x,true)==E_INVALIDARG && d.placement(&heap,off,x,false)==E_INVALIDARG);
  assert(d.allocations==3);
  HeapBufferPages pages(heap.SizeInBytes);
  pages.observe(heap.SizeInBytes-1,1);
  assert(!pages.clear(end,d.extent) && pages.clear(0,d.extent));
  Device small(verify);
  x=info(128,128);
  x.mipmap_level_count=8;
  assert(small.top(x)==S_OK);
  auto req=small.GetTextureSize(x,Site::Request);
  assert(req.size>65536 && req.align==4096);
  auto rounded=(req.size+65535)&~65535;
  assert(rounded>req.size);
  Heap exact{req.size};
  assert(small.top(x)==S_OK && small.placement(&exact,0,x,false)==S_OK && small.extent==req.size);
  assert(small.queries==(verify?4u:2u));
  x.width++;
  assert(small.top(x)==E_INVALIDARG && small.top(x)==E_INVALIDARG);
  printf("PASS verify=%u placed=3 native=%u, exact bounds, validate-only, overflow, page overlap and small mip\n",
         verify,verify?3u:1u);
}
static void concurrent() {
  auto i=info(); TextureSizes t(false);
  auto v=t.get(i,Site::Placement,[&]{
    return t.get(i,Site::Request,[&]{return oracle(i);});
  });
  assert(eq(v,oracle(i)));
  for(auto &s:t.slots) {assert(!s.busy.test_and_set());}
  bool made=false;
  auto answer=t.get(i,Site::Request,[&]{made=true;return oracle(i);});
  assert(eq(answer,oracle(i))&&made);
  for(auto &s:t.slots) s.busy.clear();
  std::atomic<unsigned> ready{0};
  std::vector<std::thread> threads;
  for(unsigned n=0;n<8;++n) threads.emplace_back([&,n]{
    ++ready;while(ready<8) std::this_thread::yield();
    for(unsigned trial=0;trial<10000;++trial) {
      auto x=info(63+17*((trial+n)%37),64+((trial/8)%11));
      x.options=WMTResourceOptions(uint64_t(n)<<32);
      auto ref=oracle(x);ref.size+=n*4096;
      assert(eq(t.get(x,Site::Placement,[&]{return ref;}),ref));
    }
  });
  for(auto &job:threads) job.join();
  puts("PASS re-entry, contention bypass and 80000 concurrent exact results");
}
int main() {
  printf("storage=%zu slot=%zu\n",sizeof(TextureSizes),sizeof(TextureSizes::Slot));
  test_shape();test_heap(false);test_heap(true);concurrent();
}
