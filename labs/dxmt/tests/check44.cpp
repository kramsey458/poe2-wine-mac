// CPU-only contract test. All generated includes contain text from the tested patch,
// except the two lists of mock handle initializers and the marked race rendezvous.
#include <algorithm>
#include <atomic>
#include <barrier>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <latch>
#include <future>
#include <chrono>
#include <string_view>
#include <thread>
#include <vector>

static std::string_view policy;
namespace env {
std::string_view getEnvVar(std::string_view name) {
  return name=="DXMT_LAB_STAGE_CACHE" ? policy : "";
}
}
namespace Logger { void info(int) {} }
namespace str { int format(const char *,unsigned){return 0;} }
#include "policy.inc"
#include "stats.inc"

struct Token {
  static inline std::atomic<int> live{0};
  Token(){++live;}
  ~Token(){--live;}
};
namespace WMT {
using ComputePipelineState=Token; using Function=Token; using DepthStencilState=Token;
template<class T> using Reference=std::shared_ptr<T>;
}
#include "uav.inc"
#include "rtv.inc"

constexpr int workers=4;
static std::barrier gate(workers);
static std::atomic<unsigned> builds{}, winners{}, losers{};
static thread_local int missing=-1, throwing=-1, slot;
static std::latch published(1), winnerDone(1);
static thread_local bool race=false, failWinner=false, late=false, leader=false, privateFailure=false;
static void beforeCas(){
  gate.arrive_and_wait();
  if(late && !leader) published.wait();
}
static void decision(bool seed,bool building,bool ready){
  if(late)assert(seed==leader);
  if(seed){++winners;if(failWinner) missing=18;}
  else {
    assert(late?ready:building);
    if(privateFailure) throwing=12;
    ++losers;
  }
  if(!late)gate.arrive_and_wait();
}
static auto makeHandle(){
  if(slot==throwing){
    // If a private builder fails after publication, the winner still owns the cache.
    if(privateFailure) winnerDone.wait();
    throw std::bad_alloc{};
  }
  return slot++==missing?nullptr:std::make_shared<Token>();
}
struct Compute : ClearUAVPrograms {
  void initializePrograms(){
    ++builds; slot=0;
#include "fill_uav.inc"
    assert(slot==10);
  }
};
struct Graphics : ClearRTVPrograms {
  void initializePrograms(){
#include "fill_rtv.inc"
    assert(slot==19);
  }
};

using UINT=uint32_t;
constexpr UINT D3D12_COMMAND_LIST_TYPE_COPY=3;
constexpr size_t kCPUHeapSize=4194304,kGPUHeapSize=4194304;
constexpr int WMTResourceStorageModeShared=0,WMTResourceHazardTrackingModeUntracked=1,E_OUTOFMEMORY=-1;
struct WMTBufferInfo {size_t length,options,gpu_address;struct {void *p;void *get(){return p;}} memory;};
struct MTLD3D12Device {
#include "table.inc"
  ~MTLD3D12Device(){
#include "drop.inc"
  }
  int mapError=0;
  MTLD3D12Device &GetMTLDevice(){return *this;}
  std::unique_ptr<char[]> newBuffer(WMTBufferInfo &info){
    if(mapError==1) return {};
    auto p=std::make_unique<char[]>(info.length);
    if(!mapError) info.memory.p=p.get();
    return p;
  }
};

static bool failHeap,failVector;
static int heaps;
static void *allocate(size_t n){
  if(failHeap)return nullptr;
  auto *p=std::malloc(n);assert(p);++heaps;return p;
}
static void release(void *p){if(p){--heaps;std::free(p);}}
template<class T> struct FaultAllocator {
  using value_type=T;
  T *allocate(size_t n){
    if(failVector) throw std::bad_alloc{};
    return std::allocator<T>{}.allocate(n);
  }
  void deallocate(T *p,size_t n){std::allocator<T>{}.deallocate(p,n);}
  bool operator==(const FaultAllocator &)const{return true;}
};
struct MTLD3D12CommandAllocatorImpl {
  MTLD3D12Device *device_; UINT type_;
  Compute clear_uav_; Graphics clear_rtv_;
  std::vector<void*,FaultAllocator<void*>> spilled_cpu_heap_;
  size_t cpu_heap_offset_=0,cpu_heap_capacity_=kCPUHeapSize,gpu_heap_offset_=0,gpu_heap_buffer_address_=0;
  void *cpu_heap_=nullptr,*gpu_heap_=nullptr;
  std::unique_ptr<char[]> gpu_heap_buffer_;
  MTLD3D12CommandAllocatorImpl(MTLD3D12Device &d,UINT Type):device_(&d),type_(Type){
#include "ctor.inc"
  ~MTLD3D12CommandAllocatorImpl(){for(auto p:spilled_cpu_heap_)release(p);release(cpu_heap_);}
  int Initialize();bool GrowCopyStorage(size_t);bool MapArgumentHeap();
  int QueryInterface(int,void**){std::abort();} // Throwing factory tests must not reach this.
};
#define malloc allocate
#define free release
bool
#include "grow.inc"
bool
#include "map.inc"
int
#include "init.inc"
  return 0;
}
#undef malloc
#undef free
using A=MTLD3D12CommandAllocatorImpl;
using Table=MTLD3D12Device::ClearPrograms;
using HRESULT=int;
static bool FAILED(int code){return code<0;}
static auto Com(A *p){return std::unique_ptr<A>(p);}
static int create(MTLD3D12Device &pDevice,UINT Type,void **ppCommandAllocator){
  constexpr int riid=0;
  try {
#include "factory.inc"

// Only the previous, unchanged record writer is simulated. Match the x64 layout.
struct alignas(8) BlitEncoderData {char bytes[40];};
struct alignas(8) wmtcmd_blit_copy_from_buffer_to_buffer {char bytes[56];};
enum class EncoderType {Empty,Blit};
static size_t align_forward_adjustment(void *p,size_t n){return -uintptr_t(p)&(n-1);}
#define unlikely(x) (x)
struct List {
  A *allocator_;
  UINT type_=D3D12_COMMAND_LIST_TYPE_COPY;
  bool packet_exhausted_=false;
  EncoderType list_current_encoder_type_=EncoderType::Empty;
  void *append(size_t size,size_t alignment=16){
    auto &a=*allocator_;
    auto start=(a.cpu_heap_offset_+alignment-1)&~(alignment-1);
    a.cpu_heap_offset_=start+size;
    assert(a.cpu_heap_offset_<a.cpu_heap_capacity_);
    return static_cast<char*>(a.cpu_heap_)+start;
  }
  template<class T> void StartCommandListPass(){append(sizeof(T),alignof(T));list_current_encoder_type_=EncoderType::Blit;}
  bool
#include "pre.inc"
    }
    return true;
  }
  void write(UINT Count,const UINT *pParams){
#include "write.inc"
    allocator_->gpu_heap_offset_=used+pad+Count*4;
    for(UINT i=0;i<Count;i++) *static_cast<UINT*>(append(56))=i;
  }
};

static void missingHandles(){
  MTLD3D12Device d;
  for(missing=0;missing<19;missing++){
    A bad(d,0);
    assert(d.clear_programs.status==Table::Empty && Token::live==18);
    assert(!bad.clear_uav_.complete() || !bad.clear_rtv_.complete());
  }
  missing=-1;
  {
    A ok(d,2);assert(d.clear_programs.status==Table::Ready);
    // Failure after a complete publication must not orphan the cached handles.
    failHeap=true;assert(ok.Initialize()==E_OUTOFMEMORY);failHeap=false;
  }
  void *output=&d;
  failHeap=true;
  assert(create(d,0,&output)==E_OUTOFMEMORY && !output);
  failHeap=false;
  assert(Token::live==19 && builds==20);
  A hit(d,0);
  assert(hit.clear_uav_.complete() && hit.clear_rtv_.complete() && builds==20);
  assert(hit.clear_uav_.cs_clear_buffer_uint_.use_count()==2);
  assert(hit.clear_rtv_.depth_readonly_state_.use_count()==2);
}
static void seedUnwind(){
  for(int failedAt=0;failedAt<19;++failedAt){
    MTLD3D12Device d;
    throwing=failedAt;
    void *result=&d;
    if(create(d,0,&result)!=E_OUTOFMEMORY || result || d.clear_programs.status!=Table::Empty || Token::live){
      std::fprintf(stderr,"failed seed did not unwind cleanly at handle %d\n",failedAt);
      std::exit(1);
    }
    throwing=-1;
    { A retry(d,0); assert(d.clear_programs.status==Table::Ready); }
    assert(Token::live==19);
  }
}
static void contend(bool fail,bool slow=false,bool failPrivate=false){
  MTLD3D12Device d;
  builds=winners=losers=0;
  std::thread group[workers];
  for(int i=0;i<workers;i++)group[i]=std::thread([&,i]{
    race=true;failWinner=fail;late=slow;leader=i==0;privateFailure=failPrivate;
    try {
      A a(d,0);
      assert(throwing<0);
      if(late && leader)published.count_down();
      if(privateFailure)winnerDone.count_down();
      assert(a.clear_uav_.complete() && a.clear_rtv_.complete()==(missing<0));
    } catch (const std::bad_alloc &) {
      assert(privateFailure && throwing==12);
    }
  });
  for(auto &t:group)t.join();
  const unsigned made=slow?1:workers;
  assert(winners==1 && losers==workers-1 && builds==made);
  assert(d.clear_programs.status==(fail?Table::Empty:Table::Ready));
  assert(Token::live==(fail?0:19));
  {A retry(d,2);assert(d.clear_programs.status==Table::Ready);}
  for(auto &t:group)t=std::thread([&]{
    for(unsigned i=0;i<64;i++){
      A a(d,i%3);
      assert(a.clear_uav_.cs_clear_buffer_uint_==d.clear_programs.compute.cs_clear_buffer_uint_);
      assert(a.clear_rtv_.depth_readonly_state_==d.clear_programs.graphics.depth_readonly_state_);
    }
  });
  for(auto &t:group)t.join();
  assert(builds==made+unsigned(fail) && Token::live==19);
}
static void capacity(){
  MTLD3D12Device d;
  {A a(d,3);failHeap=true;assert(a.Initialize()==E_OUTOFMEMORY);failHeap=false;}
  for(unsigned fault=0;fault<3;fault++){
    A a(d,3);assert(!Token::live && !a.Initialize() && !a.gpu_heap_ && a.cpu_heap_capacity_==16384);
    List l{&a};void *old=a.cpu_heap_;UINT *first=nullptr;
    for(unsigned i=0;i<247;i++){
      assert(l.PreBlit());auto *p=static_cast<UINT*>(l.append(56));*p=i+1;
      if(!first)first=p;
    }
    assert(a.cpu_heap_==old && heaps==1);auto used=a.cpu_heap_offset_;
    failHeap=fault==1;failVector=fault==2;
    assert(l.PreBlit()==!fault);
    failHeap=failVector=false;
    assert(*first==1);
    if(fault){
      assert(!l.PreBlit() && a.cpu_heap_==old && a.cpu_heap_offset_==used && heaps==1);
      assert(a.spilled_cpu_heap_.empty());
    }else{
      assert(a.cpu_heap_!=old && a.spilled_cpu_heap_.at(0)==old && heaps==2);
      assert(a.cpu_heap_capacity_==kCPUHeapSize);
    }
  }
  for(int delta=-1;delta<=16;delta++){
    A a(d,3);assert(!a.Initialize());List l{&a};
    a.cpu_heap_offset_=16384-(582+delta);
    assert(l.PreBlit() && a.spilled_cpu_heap_.size()==size_t(delta<=0));
    l.append(256);l.append(256);
  }
  UINT dummy=0;
  for(int error:{1,2,0}){
    A a(d,3);assert(!a.Initialize());List l{&a};d.mapError=error;
    l.write(0,&dummy);l.write(1,nullptr);assert(!a.gpu_heap_);
    a.gpu_heap_offset_=kGPUHeapSize-31;l.write(4,&dummy);
    if(error){
      assert(!a.gpu_heap_ && !a.gpu_heap_buffer_ && !a.cpu_heap_offset_ && !l.PreBlit());
    }else{
      assert(!l.packet_exhausted_ && a.gpu_heap_offset_==kGPUHeapSize);
      l.write(1,&dummy);assert(l.packet_exhausted_);
    }
  }
  {A a(d,3);assert(!a.Initialize());List l{&a};l.write(UINT32_MAX,&dummy);
   assert(!a.gpu_heap_ && !a.cpu_heap_offset_ && l.packet_exhausted_);}
  {A a(d,3);assert(!a.Initialize());List l{&a};l.write(65536,&dummy);
   assert(!l.packet_exhausted_ && a.cpu_heap_capacity_==kCPUHeapSize+71);}
}
int main(int argc,char **argv){
  policy=argc==2?argv[1]:"";
  const bool enabled=policy=="reuse";
  assert(reusePrograms()==enabled);
  if(enabled){
    // Fail within a fixed budget if a future publication change blocks a creator.
    std::promise<void> complete;
    auto done=complete.get_future();
    std::thread watchdog([&]{
      if(done.wait_for(std::chrono::seconds(15))!=std::future_status::ready)std::_Exit(124);
    });
    missingHandles();assert(!Token::live);
    seedUnwind();assert(!Token::live);
    contend(false);assert(!Token::live);
    contend(true);assert(!Token::live);
    contend(false,true);assert(!Token::live);
    contend(false,false,true);assert(!Token::live);
    complete.set_value();watchdog.join();
    capacity();
  }else{
    MTLD3D12Device d;A a(d,0),b(d,3);
    assert(builds==2 && Token::live==38 && d.clear_programs.status==Table::Empty);
    assert(!b.Initialize() && b.gpu_heap_ && b.cpu_heap_capacity_==kCPUHeapSize);
  }
  assert(!heaps && !Token::live);
  std::puts(enabled?"PASS reuse missing=19 seed_throws=19 races=4 hits=1024 heap_failures=4 map_failures=2":
                    policy.empty()?"PASS default private clears, eager COPY":"PASS verify private clears, eager COPY");
}
