// SPDX-License-Identifier: LGPL-2.1-or-later
// CPU tests of the production cache with synthetic handles, logging and shader inputs.
#include <array>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <sstream>
#include <thread>
#include <utility>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr,"line %d: %s\n",__LINE__,#x); std::abort(); } } while (0)
struct D3D12_SHADER_BYTECODE { const void *pShaderBytecode; size_t BytecodeLength; };

namespace WMT {
struct Function { unsigned handle = 0; explicit operator bool() const { return handle != 0; } };
// An immutable ID per fake object makes late release and accidental borrowing observable.
struct Record { std::atomic<unsigned> refs{0}; unsigned label = 0; };
static Record objects[65536];
static std::atomic<unsigned> created{0}, live{0};
template<class T> struct Reference : T {
  Reference() = default;
  explicit Reference(unsigned h) { this->handle = h; }
  Reference(const Reference &o) {
    this->handle=o.handle;
    if (o.handle) CHECK(objects[o.handle].refs.fetch_add(1)>0);
  }
  Reference(Reference &&o) { this->handle=std::exchange(o.handle,0); }
  Reference &operator=(Reference o) { std::swap(this->handle,o.handle); return *this; }
  ~Reference() {
    if (!this->handle) return;
    unsigned previous=objects[this->handle].refs.fetch_sub(1);
    CHECK(previous!=0);
    if (previous==1) --live;
  }
};
static Reference<Function> make(unsigned label) {
  auto h=++created; CHECK(h<std::size(objects));
  objects[h].label=label; objects[h].refs=1; ++live;
  return Reference<Function>(h);
}
static void check(unsigned h,unsigned label) {
  CHECK(h && objects[h].refs.load()>0 && objects[h].label==label);
}
}

namespace dxmt {
// Stand in for the driver's SRW lock. Hold a shared lock from outside
// Lookup so the reader/reader overlap check needs no timing guesses.
struct shared_mutex : std::shared_mutex {
  static inline thread_local shared_mutex *latest=nullptr;
  shared_mutex(){ latest=this; }
  ~shared_mutex(){ if(latest==this) latest=nullptr; }
};
namespace str {
template<class... Args> std::string format(Args&&... args) {
  std::ostringstream os; (os<<...<<args); return os.str();
}
}
struct Count {
  unsigned attempts=0,vs=0,ps=0,reused=0,verified=0,stored=0,evicted=0,bypass=0,bytes=0,mismatch=0;
};
struct Logger {
  static inline std::mutex lock;
  static inline Count last;
  static void info(const std::string &line) {
    Count c; std::string topic,mode;
    std::istringstream in(line);
    CHECK(in>>topic>>mode>>c.attempts>>c.vs>>c.ps>>c.reused>>c.verified
            >>c.stored>>c.evicted>>c.bypass>>c.bytes>>c.mismatch);
    CHECK(topic=="LABSTAGES" && (mode=="reuse"||mode=="verify") && c.bytes<=8*1024*1024);
    std::lock_guard guard(lock); last=c;
  }
};
}
#include "shader_cache.hpp"
using Store=dxmt::GraphicsShaderCache;
using Lookup=Store::Lookup;
using Reflection=MTL_SHADER_REFLECTION;
using Reads=SM50_SHADER_VERTEX_READS_DATA;
using Accesses=SM50_SHADER_ACCESSES_DATA;
using dxmt::Logger;
struct Args {
  bool vs,tracked,accessed;
  std::vector<unsigned char> code;
  unsigned label,root=3,air=31337;
  SM50_SHADER_COMMON_DATA common{nullptr,SM50_SHADER_COMMON,SM50_SHADER_METAL_310,SM50_SHADER_FLAG_PIXEL_LOOPS};
  SM50_IA_INPUT_ELEMENT elements[32]{{0,1,4,2,1,7}};
  SM50_SHADER_IA_INPUT_LAYOUT_DATA ia{&common,SM50_SHADER_IA_INPUT_LAYOUT,SM50_INDEX_BUFFER_FORMAT_NONE,2,1,elements};
  SM50_SHADER_PSO_PIXEL_SHADER_DATA ps{&common,SM50_SHADER_PSO_PIXEL_SHADER,~0u,false,false,0,{7}};
  Reads reads{};
  Accesses accesses{};
  SM50_SHADER_ROOT_SIGNATURE_DATA sig{};
  Reflection actual{};
  Args(unsigned id,bool vertex=false,size_t len=16,bool embed=false,bool track=true,bool access=false)
    : vs(vertex),tracked(vs&&track),accessed(access),code(len,0x51),label(id) {
    CHECK(len>=sizeof(id)); std::memcpy(code.data(),&id,sizeof(id));
    if (vs) actual.VertexInputs={SM50_OUTPUTS_ONLY,SM50_VERTEX_BUFFERS,id&1?SM50_VERTEX_EMPTY:0u};
    else actual.PixelShader={1,id&1,SM50_OUTPUTS_ONLY};
    if (tracked) { reads.next=&ia; reads.type=SM50_SHADER_VERTEX_READS; }
    void *next=vs?(tracked?static_cast<void*>(&reads):&ia):static_cast<void*>(&ps);
    if (accessed) { accesses.next=next; accesses.type=SM50_SHADER_ACCESSES; next=&accesses; }
    sig={next,SM50_SHADER_ROOT_SIGNATURE,embed?static_cast<const void*>(code.data()):&root,embed?len:sizeof(root)};
  }
  Args(const Args&)=delete;
  bool reflect(Lookup &l,Reflection &r) { return l.reflect({code.data(),code.size()},vs,r); }
  bool find(Lookup &l,const Reflection &r) {
    return l.find(sig,common,vs?&ia:nullptr,tracked?&reads:nullptr,vs?nullptr:&ps,r,accessed?&accesses:nullptr);
  }
  Reads compiledReads() {
    Reads r=reads;
    if(tracked) { r.count=2; r.slots[0]={1,3,5}; r.slots[1]={label,4,7}; }
    return r;
  }
  Accesses compiledAccesses() {
    Accesses r=accesses;
    if(accessed) { r.complete=1; r.count=2; r.ranges[0]={1,2,3,4,0}; r.ranges[1]={label,5,6,7,1}; }
    return r;
  }
  void compile(Lookup &l) {
    auto fn=WMT::make(label);
    if(accessed) l.compiled({&air,sizeof(air)},compiledReads(),fn,actual,compiledAccesses());
    else l.compiled({&air,sizeof(air)},compiledReads(),fn,actual);
    WMT::check(fn.handle,label);
  }
  void exercise(Store &s,bool verify,int expect=-1) {
    Lookup l(&s);
    Reflection ref{};
    bool cached=reflect(l,ref);
    CHECK(!verify||!cached);
    if(!cached) ref=actual;
    CHECK(l.validate(ref,actual));
    bool hit=find(l,ref);
    if(expect!=-1) CHECK(hit==bool(expect));
    if(!hit) {compile(l);return;}
    CHECK(!verify); WMT::check(l.handle(),label);
    if(tracked) {
      CHECK(reads.next==&ia && reads.type==SM50_SHADER_VERTEX_READS && reads.count==2);
      CHECK(reads.slots[0].parameter==1 && reads.slots[0].qword==3 && reads.slots[0].offset==5);
      CHECK(reads.slots[1].parameter==label && reads.slots[1].qword==4 && reads.slots[1].offset==7);
    }
    if(accessed) {
      auto same=compiledAccesses(); void *next=vs?(tracked?static_cast<void*>(&reads):&ia):static_cast<void*>(&ps);
      CHECK(accesses.next==next && accesses.type==SM50_SHADER_ACCESSES && accesses.complete==1 && accesses.count==2);
      CHECK(!std::memcmp(accesses.ranges,same.ranges,2*sizeof(same.ranges[0])));
    }
    if(!(label%7)) std::this_thread::yield();
    WMT::check(l.handle(),label);
  }
};
static void basic(bool verify,bool vs) {
  {
    Store s(verify);
    { Args a(39,vs); a.exercise(s,verify,0); a.code[0]^=1; a.root=13; a.air=1; }
    CHECK(WMT::live==(verify?0u:1u));
    Args(39,vs).exercise(s,verify,!verify);
    Args(39,!vs).exercise(s,verify,0);
    Args(39,vs,16,true).exercise(s,verify,0);
    Args(39,vs,16,true).exercise(s,verify,!verify);
    Args(39,vs,17).exercise(s,verify,0);
    Args a(39,vs);
    a.code.back()^=1; a.exercise(s,verify,0);
  }
  auto c=Logger::last;
  CHECK(c.attempts==7 && c.stored==5 && !c.mismatch && !WMT::live);
  CHECK(c.reused==(verify?0u:2u) && c.verified==(verify?2u:0u));
}
static void live_reader(bool vs) {
  Store cache(false);
  Args(41,vs).exercise(cache,false,0);
  auto *gate=dxmt::shared_mutex::latest;
  CHECK(gate);
  {
    std::shared_lock reader(*gate);
    std::thread second([&] {
      Lookup lookup(&cache);
      Args same(41,vs);
      Reflection refl{};
      CHECK(same.reflect(lookup,refl) && same.find(lookup,refl));
      WMT::check(lookup.handle(),41);
      // No writer may replace a slot while this reader holds the gate.
      Args(42,vs).exercise(cache,false,0);
    });
    second.join();
  }
  Args(42,vs).exercise(cache,false,0);
  Args(42,vs).exercise(cache,false,1);
}
static void changes(bool vs) {
  Store s(false);
  Args(19,vs).exercise(s,false,0);
  auto miss=[&](auto mutate) {
    Args a(19,vs); mutate(a);
    Lookup l(&s); Reflection ref{};
    CHECK(a.reflect(l,ref)); CHECK(!a.find(l,ref));
  };
  miss([](Args &a){++a.root;});
  miss([](Args &a){a.common.flags=SM50_SHADER_FLAG_QUAD_EXIT;});
  miss([](Args &a){a.common.metal_version=SM50_SHADER_METAL_320;});
  miss([](Args &a){a.common.next=&a;});
  if(vs) {
    miss([](Args &a){++a.elements[0].step_rate;});
    miss([](Args &a){++a.elements[0].aligned_byte_offset;});
    miss([](Args &a){a.ia.num_elements=33;});
    miss([](Args &a){a.reads.count=1;});
    Args(19,true,16,false,false).exercise(s,false,0);
    for(int i=0;i<2;++i) { Args a(20,true); a.ia.num_elements=32; a.exercise(s,false,i); }
  } else {
    miss([](Args &a){--a.ps.sample_mask;});
    miss([](Args &a){a.ps.pixel_formats[7]=17;});
    miss([](Args &a){a.ps.dual_source_blending=true;});
    miss([](Args &a){a.ps.disable_depth_output=true;});
    miss([](Args &a){a.ps.unorm_output_reg_mask=7;});
  }
}
static void corrupt(unsigned which) {
  {
    bool verify=which>1;
    Store s(verify);
    Args(17,true).exercise(s,verify,0);
    Args a(17,true); Lookup l(&s); Reflection ref{};
    if (!a.reflect(l,ref)) ref=a.actual;
    if (which==0) { ++ref.VertexInputs.BuffersOnly; CHECK(!a.find(l,ref)); }
    else if(which==1) { ++a.actual.VertexInputs.NoInputs; CHECK(!l.validate(ref,a.actual)); }
    else {
      CHECK(!a.find(l,ref));
      auto reads=a.compiledReads();
      if(which==2) ++reads.slots[0].qword;
      else ++a.air;
      l.compiled({&a.air,sizeof(a.air)},reads,WMT::make(17),a.actual);
    }
    Args retry(17,true); Lookup other(&s);
    CHECK(!retry.reflect(other,ref) && !retry.find(other,retry.actual));
  }
  CHECK(Logger::last.mismatch==1 && !WMT::live);
}
static void conflict(bool vs) {
  {
    Store s(true);
    Args(29,vs).exercise(s,true,0);
    Args b(29,vs);
    ++b.root;
    if(vs) ++b.actual.VertexInputs.OutputsOnly;
    else ++b.actual.PixelShader.HasCoverageOutput;
    b.exercise(s,true,0);
  }
  CHECK(Logger::last.mismatch==1 && Logger::last.stored==1 && !WMT::live);
}
// Both workers miss before either publishes. Serial interleaving makes the
// late duplicate and the cross-root verification paths deterministic.
static void overlap(bool verify,bool otherRoot,unsigned fault) {
  {
    Store s(verify);
    Args a(17),b(17);
    if(otherRoot) ++b.root;
    if(fault==1) ++b.actual.PixelShader.HasCoverageOutput;
    if(fault==2) ++b.air;
    Lookup x(&s),y(&s); Reflection rx{},ry{};
    CHECK(!a.reflect(x,rx) && !b.reflect(y,ry));
    CHECK(!a.find(x,a.actual) && !b.find(y,b.actual));
    a.compile(x); b.compile(y);
  }
  auto c=Logger::last;
  bool conflict=fault==1 || (verify && !otherRoot && fault==2);
  CHECK(c.mismatch==unsigned(conflict) && !WMT::live);
  CHECK(c.stored==(otherRoot && !conflict?2u:1u) && c.stored+c.bypass==2);
}
static void caps(unsigned n,size_t bytes,bool parallel=false) {
  {
    Store s(false);
    std::vector<std::unique_ptr<Args>> args;
    std::vector<std::unique_ptr<Lookup>> pins;
    for(unsigned i=0;i<n;++i) {
      Args(i,false,bytes,true).exercise(s,false,0);
      args.push_back(std::make_unique<Args>(i,false,bytes,true));
      pins.push_back(std::make_unique<Lookup>(&s));
      auto &a=*args.back(); auto &l=*pins.back();
      Reflection ref{};
      CHECK(a.reflect(l,ref) && a.find(l,ref));
      CHECK(!a.reflect(l,ref) && !a.find(l,ref));
    }
    CHECK(WMT::live==n);
    if(parallel) {
      for(unsigned count=1;count<=8;++count) {
        std::vector<std::thread> workers;
        for(unsigned i=0;i<count;++i) workers.emplace_back([&,i]{
          Args(500+i,false,bytes,true).exercise(s,false,0);
        });
        for(auto &worker:workers) worker.join();
      }
    }
    Args(400,false,bytes,true).exercise(s,false,0);
    CHECK(WMT::live==n);
    for(unsigned i=0;i<n;++i) WMT::check(pins[i]->handle(),i);
    pins.pop_back();
    Args(401,false,bytes,true).exercise(s,false,0);
    Args(401,false,bytes,true).exercise(s,false,1);
    CHECK(WMT::live==n);
  }
  auto c=Logger::last;
  CHECK(!c.mismatch && c.stored==n+1 && c.evicted==1 && c.bypass==(parallel?37u:1u) && c.bytes==n*(bytes+64) && !WMT::live);
}
static void bounds() {
  {
    Store s(true);
    constexpr unsigned max=512*1024;
    Args(42,false,max-64,true).exercise(s,true,0);
    Args(44,false,max-68,true).exercise(s,true,0);
    Args(44,false,max-68,true).exercise(s,true,0);
    Args(45,false,max-63,true).exercise(s,true,0);
    CHECK(!WMT::live);
  }
  CHECK(Logger::last.stored==1 && Logger::last.bypass==2 && Logger::last.bytes==512*1024 && Logger::last.verified==1);
  {
    Store s(false);
    Args a(2);
    Lookup none(nullptr); Reflection tmp{};
    CHECK(!a.reflect(none,tmp) && !a.find(none,a.actual));
    for(auto bad : {D3D12_SHADER_BYTECODE{nullptr,2},{a.code.data(),0},{a.code.data(),512*1024+1}}) {
      Lookup l(&s); CHECK(!l.reflect(bad,false,tmp) && !a.find(l,a.actual));
    }
    Lookup l(&s); CHECK(!a.reflect(l,tmp) && !a.find(l,a.actual));
    l.compiled({&a.air,sizeof(a.air)},{},{},a.actual);
  }
  CHECK(Logger::last.bypass==1 && !Logger::last.stored && !WMT::live);
}
static void race(unsigned workers,bool verify) {
  constexpr unsigned rounds=311;
  {
    Store s(verify);
    Args(19,true).exercise(s,verify,0);
    Args(19,true).exercise(s,verify,!verify);
    std::atomic<unsigned> ready{0};
    std::vector<std::thread> pool;
    for (unsigned t=0;t<workers;++t) pool.emplace_back([&,t]{
      ++ready;
      while(ready<workers) std::this_thread::yield();
      for (unsigned step=0;step<rounds;++step) {
        unsigned id=step%3? 1+(step*13+t*7)%29 : 50+step*5+t;
        Args a(id,id&1,32+id%47);
        a.exercise(s,verify);
      }
    });
    for(auto &thread:pool) thread.join();
    Args(10001).exercise(s,verify,0);
  }
  auto c=Logger::last;
  CHECK(!WMT::live && !c.mismatch && c.attempts==workers*rounds+3);
  CHECK(c.stored>=c.evicted && c.stored-c.evicted<=128);
  CHECK(c.reused+c.verified+c.stored+c.bypass==c.attempts);
  CHECK(verify ? (!c.reused && c.verified>0) : (!c.verified && c.reused>0));
}
// The list of memory accesses is one more output. Functions compiled with and
// without it never replace each other, and a changed list is a mismatch.
static void accesses(bool verify,bool vs) {
  {
    Store s(verify);
    Args(61,vs).exercise(s,verify,0);
    Args(61,vs,16,false,true,true).exercise(s,verify,0);
    Args(61,vs,16,false,true,true).exercise(s,verify,!verify);
    Args(61,vs).exercise(s,verify,!verify);
    for(unsigned bad=0;bad<4;++bad) {
      Args a(61,vs,16,false,true,true); Lookup l(&s); Reflection ref{};
      if(bad==0) a.accesses.count=1;
      if(bad==1) a.accesses.complete=1;
      if(bad==2) a.accesses.type=SM50_SHADER_COMMON;
      if(bad==3) a.accesses.next=&a.common;
      if(!a.reflect(l,ref)) ref=a.actual;
      CHECK(!a.find(l,ref));
    }
  }
  CHECK(Logger::last.stored==2 && !Logger::last.mismatch && !WMT::live);
  if(!verify) return;
  for(unsigned bad=0;bad<3;++bad) {
    {
      Store s(true);
      Args(61,vs,16,false,true,true).exercise(s,true,0);
      Args a(61,vs,16,false,true,true); Lookup l(&s); Reflection ref{};
      CHECK(!a.reflect(l,ref) && !a.find(l,a.actual));
      auto other=a.compiledAccesses();
      if(bad==0) other.complete=0;
      if(bad==1) --other.count;
      if(bad==2) ++other.ranges[1].offset;
      l.compiled({&a.air,sizeof(a.air)},a.compiledReads(),WMT::make(61),a.actual,other);
    }
    CHECK(Logger::last.mismatch==1 && !WMT::live);
  }
}
int main() {
  for(bool vs : {false,true}) {
    basic(false,vs); basic(true,vs); live_reader(vs); changes(vs); conflict(vs);
    accesses(false,vs); accesses(true,vs);
  }
  for(unsigned test=0;test<4;++test) corrupt(test);
  for(bool verify:{false,true})
    for(bool other:{false,true})
      for(unsigned fault=0;fault<3;++fault) overlap(verify,other,fault);
  caps(128,32); caps(16,512*1024-64); caps(128,64*1024-64,true); bounds();
  for(unsigned threads=1;threads<=8;++threads) {
    race(threads,false); race(threads,true);
  }
  CHECK(!WMT::live);
  std::printf("shader cache passed, threads 1..8, worker calls 22428, fake objects %u, live %u\n",
              WMT::created.load(),WMT::live.load());
  return 0;
}
