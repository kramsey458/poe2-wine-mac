// No platform calls. Only the backing device, resources, and clear sink are test doubles.
#include <array>
#include <atomic>
#include <bit>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <new>
#include <optional>
#include <thread>
#include <type_traits>
#include <utility>
using UINT = uint32_t;
using UINT32 = UINT;
using UINT64 = uint64_t;
using FLOAT = float;
using WMTPixelFormat = UINT;
using WMTTextureType = UINT;
using HRESULT = int;
using LONG = int32_t;
#define STDMETHODCALLTYPE
enum { S_OK, E_INVALIDARG, E_OUTOFMEMORY, D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE = 1 };
struct D3D12_DESCRIPTOR_HEAP_DESC { UINT Type, NumDescriptors, Flags; };
struct D3D12_UNORDERED_ACCESS_VIEW_DESC {};
struct D3D12_SHADER_RESOURCE_VIEW_DESC {};
struct D3D12_RECT { LONG left, top, right, bottom; };
struct ID3D12DescriptorHeap { virtual ~ID3D12DescriptorHeap() = default; };
struct ID3D12Resource {};
struct D3D12_GPU_DESCRIPTOR_HANDLE {};
#include "keys.inc"
#include "../frame_overlap.hpp"
using dxmt::DescriptorMemory;
using dxmt::MemoryRange;

// Within this standalone executable only, reject exactly one column allocation.
// No other thread runs while an allocation failure is armed.
static unsigned rejectAllocation = 0;
void *operator new[](size_t bytes, const std::nothrow_t &) noexcept {
    if (rejectAllocation && !--rejectAllocation) return nullptr;
    try { return ::operator new[](bytes); }
    catch (const std::bad_alloc &) { return nullptr; }
}

static bool track, group, overlap, failMap;
[[maybe_unused]] static bool TrackFrameOverlap() { return overlap; }
static bool TrackVertexTextures() { return track; }
static bool UseGroupedBufferReads() { return group; }
enum class TextureAllocationFlag { AllocatedOnHeap };
struct TextureAllocation {
    std::shared_ptr<int> heap_has_buffers;
    TextureAllocation &flags() { return *this; }
    bool test(TextureAllocationFlag) const { return bool(heap_has_buffers); }
};
struct Texture {
    TextureAllocation allocation;
    struct View { uint64_t gpuResourceID; } srv;
    bool fail = false;
    TextureAllocation *current() { return &allocation; }
    View &view(TextureViewKey key) { if (fail) throw std::bad_alloc(); return srv; }
    UINT arrayLength(TextureViewKey v) { return v.index + 2; }
    UINT width(TextureViewKey v) { return v.index + 31; }
    UINT height(TextureViewKey v) { return v.index + 19; }
};
enum class BufferAllocationFlag {};
template<class T> struct Flags {};
struct Buffer {
    uint64_t address;
    void *mapped = nullptr;
    struct View { uint64_t gpu_resource_id; } srv{};
    bool fail = false;
    explicit Buffer(uint64_t va) : address(va), srv{va + 71} {}
    Buffer(size_t bytes, int) : address(0x61000000), mapped(std::malloc(bytes)) { assert(mapped); }
    ~Buffer() { std::free(mapped); }
    int allocate(Flags<BufferAllocationFlag>) { return 0; }
    void rename(int) {}
    Buffer *current() { return this; }
    uint64_t gpuAddress() { return address; }
    void *mappedMemory(int) { return failMap ? nullptr : mapped; }
    View &view_(BufferViewKey key) { if (fail) throw std::bad_alloc(); return srv; }
};
template<class T> struct Rc : std::unique_ptr<T> {
    void operator=(T *p) { this->reset(p); }
};
struct MTLD3D12Device {
    unsigned live = 0;
    int GetMTLDevice() { return 0; }
    void RegisterResidencyAndVA(Buffer *) { ++live; }
    void UnregisterResidencyAndVA(Buffer *) { assert(live); --live; }
};
template<class Base> struct MTLD3D12Pageable : Base {
    MTLD3D12Device *device_;
    explicit MTLD3D12Pageable(MTLD3D12Device *d) : device_(d) {}
};
// The real pair also handles placed, shared and oversized resources. Here
// only the choice of row and range is under test.
[[maybe_unused]] static MemoryRange TextureMemory(const TextureAllocation *t) { return MemoryRange::object(t); }
[[maybe_unused]] static MemoryRange BufferMemory(Buffer *b, BufferSlice s) {
    return MemoryRange::bytes(b->address + s.byteOffset, s.byteLength);
}
#include "types.inc"
// Force a late allocation failure after a valid Metal mapping, before registration.
static bool failMirror;
struct TestMirror : VertexMirror {
    TestMirror(uint64_t address, uint32_t count, uint32_t stride) : VertexMirror(address, count, stride) {
        if (failMirror) throw std::bad_alloc();
    }
};
#define VertexMirror TestMirror
#include "heap.inc"
#undef VertexMirror

using Heap = MTLD3D12DescriptorHeapImpl;
using Kind = ShaderVisibleDescriptorType;
using Words = std::array<uint64_t, 4>;
using D3D12_CPU_DESCRIPTOR_HANDLE = std::pair<MTLD3D12DescriptorHeap *, UINT>;
static auto GetShaderVisibleDescriptorHeap(int, D3D12_CPU_DESCRIPTOR_HANDLE h) { return h; }
struct Clear {
    void *resource = nullptr;
    uint64_t key = 0;
    LONG x = 0, y = 0, width = 0, height = 0;
    unsigned count = 0, ended = 0;
    void begin(auto, Buffer *b) { resource = b; }
    void begin(auto, Buffer *b, BufferViewKey k) { resource = b; key = k; }
    void begin(auto, Texture *t, TextureViewKey k) { resource = t; key = k; }
    void clear(LONG a, LONG b, LONG w, LONG h) { x = a; y = b; width = w; height = h; count++; }
    void end() { ended++; }
};
struct Sink { Clear clear_uav_; };
struct List {
    int device_ = 0;
    Sink *allocator_;
    void EndCommandListPass() {}
#include "clear.inc"
};

static constexpr UINT Slots = 257;
static void init(Heap &h, bool visible) {
    D3D12_DESCRIPTOR_HEAP_DESC desc{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Slots, UINT(visible)};
    assert(h.Initialize(&desc) == S_OK);
    assert(bool(h.vertex_mirror) == (track && visible));
    assert(h.zero_address_ == (visible && group ? 0x61000000ull + Slots * sizeof(Words) : 0));
    if (h.zero_address_) assert(h.mapped_argument_buffer_[Slots].ZeroFilled == Words{});
    for (UINT i = 0; i < Slots; ++i) {
        assert(h.GetUAV(i).type == Kind::Null);
        if (h.vertex_mirror) assert(!h.vertex_mirror->entries[i].load());
    }
}
struct Objects {
    std::shared_ptr<int> alias = std::make_shared<int>(0);
    Texture tex[3]{{{}, {100}}, {{alias}, {200}}, {{alias}, {300}}};
    Buffer raw{0x100000}, typed{0x200000}, counter{0x300000};
};
static Words bytes(const Heap &h, UINT i) {
    Words r;
    std::memcpy(r.data(), &h.mapped_argument_buffer_[i], sizeof(r));
    return r;
}
struct Expected {
    Kind kind = Kind::Null;
    uintptr_t identity = 0;
    Words gpu{};
    void *resource = nullptr;
    uint64_t key = 0;
    LONG x = 0, width = 0, height = 1;
    MemoryRange memory = MemoryRange::none(), counter = MemoryRange::none();

    void verify(Heap &h, UINT i) const {
        auto [tag, payload] = h.GetUAV(i);
        assert(tag == kind && bytes(h, i) == gpu);
        if (h.vertex_mirror) assert(h.vertex_mirror->entries[i].load() == identity);
        assert(bool(h.memory) == overlap);
        if (overlap) {
            const auto now = h.memory->memory(i), append = h.memory->counter(i);
            assert(now.begin == memory.begin && now.end == memory.end);
            assert(append.begin == counter.begin && append.end == counter.end);
        }
        if (kind == Kind::SRVTexture && track) assert(h.textureIdentity(i) == identity);
        if (!resource) return;
        for (int pass = 0; pass < 2; ++pass) {
            Sink sink{};
            List list{0, &sink};
            const UINT u[4]{};
            const float f[4]{};
            if (pass) list.ClearUnorderedAccessViewFloat({}, {&h, i}, nullptr, f, 0, nullptr);
            else list.ClearUnorderedAccessViewUint({}, {&h, i}, nullptr, u, 0, nullptr);
            auto &c = sink.clear_uav_;
            assert(c.ended == 1 && c.count == 1 && c.resource == resource && c.key == key);
            assert(c.x == x && !c.y && c.width == width && c.height == height);
        }
    }
    Expected copied(const Heap &dest) const {
        auto e = *this;
        if (dest.zero_address_ && (kind == Kind::Null || kind == Kind::SRVBuffer))
            e.gpu[3] = dest.zero_address_;
        return e;
    }
};

constexpr unsigned Kinds = 12;
static Expected write(Heap &h, Objects &o, UINT i, unsigned op, unsigned salt) {
    const unsigned n = salt % 11 + 1;
    TextureViewKey tkey(n);
    BufferViewKey key(n);
    BufferSlice slice{4 * n, 4 * (n + 5), n, n + 5};
    D3D12_SHADER_RESOURCE_VIEW_DESC nullS{};
    D3D12_UNORDERED_ACCESS_VIEW_DESC nullU{};
    Expected e;
    // reset() initialized otherwise-unused GPU words before the first write.
    e.gpu = bytes(h, i);
    auto &v = e.gpu;
    switch (op) {
    case 0:
        assert(h.AddShaderResourceView(i, &nullS) == S_OK);
        v = {0, 0, 0, h.zero_address_};
        break;
    case 1:
        assert(h.AddUnorderedAccessView(i, &nullU) == S_OK);
        v = {};
        break;
    case 2:
        assert(h.AddConstantBufferView(i, 256 * n, 512) == S_OK);
        e.kind = Kind::ConstantBuffer;
        v[0] = 256 * n; v[1] = 512;
        e.memory = {256 * n, 256 * n + 512};
        break;
    case 3: case 4: case 5: {
        auto &t = o.tex[op - 3];
        assert(h.AddShaderResourceView(i, &t, tkey, 4.75f) == S_OK);
        e.kind = Kind::SRVTexture;
        e.identity = op == 3 ? reinterpret_cast<uintptr_t>(&t.allocation) : reinterpret_cast<uintptr_t>(o.alias.get());
        v[0] = (op - 2) * 100;
        e.memory = MemoryRange::object(&t.allocation);
        v[1] = (uint64_t(n + 2) << 32) | 0x40980000u;
        break;
    }
    case 6:
        assert(h.AddUnorderedAccessView(i, &o.tex[1], tkey) == S_OK);
        e.kind = Kind::UAVTexture;
        e.resource = &o.tex[1]; e.key = n;
        e.width = n + 31; e.height = n + 19;
        v[0] = 200; v[1] = uint64_t(n + 2) << 32;
        e.memory = MemoryRange::object(&o.tex[1].allocation);
        break;
    case 7: case 8:
        if (op == 7) {
            assert(h.AddUnorderedAccessView(i, &o.typed, key, slice) == S_OK);
            e.kind = Kind::UAVTexelBuffer;
            e.resource = &o.typed; e.key = n;
            e.x = n; e.width = n + 5;
        } else {
            assert(h.AddShaderResourceView(i, &o.typed, key, slice) == S_OK);
            e.kind = Kind::SRVTexelBuffer;
        }
        v[0] = o.typed.address + 71;
        e.memory = {o.typed.address + 4 * n, o.typed.address + 4 * n + 4 * (n + 5)};
        v[1] = (uint64_t(n + 5) << 32) | n;
        break;
    case 9: case 10: case 11:
        if (op == 11) {
            assert(h.AddShaderResourceView(i, &o.raw, slice) == S_OK);
            e.kind = Kind::SRVBuffer;
            v[3] = h.zero_address_;
        } else {
            assert(h.AddUnorderedAccessView(i, &o.raw, slice, op == 10 ? &o.counter : nullptr, 16) == S_OK);
            e.kind = Kind::UAVBuffer;
            e.resource = &o.raw; e.x = n; e.width = n + 5;
            v[2] = op == 10 ? o.counter.address + 16 : 0;
            if (op == 10) e.counter = {o.counter.address + 16, o.counter.address + 20};
        }
        v[0] = o.raw.address + 4 * n;
        e.memory = {o.raw.address + 4 * n, o.raw.address + 4 * n + 4 * (n + 5)};
        v[1] = (n + 5) * 4;
        break;
    default: std::abort();
    }
    e.verify(h, i);
    return e;
}

static void reset(Heap &h) {
    D3D12_SHADER_RESOURCE_VIEW_DESC d{};
    for (unsigned i = 0; i < Slots; ++i) assert(h.AddShaderResourceView(i, &d) == S_OK);
}
static void exercise(MTLD3D12Device &dev) {
    Objects o;
    Heap gpu(&dev);
    init(gpu, true);
    reset(gpu);
    std::array<Expected, Slots> expected{};
    {
        Heap a(&dev), b(&dev);
        init(a, false); init(b, false);
        reset(a); reset(b);
        // Exhaust every old/new pair on direct writes and both copy destinations.
        for (unsigned before = 0; before < Kinds; ++before) {
            for (unsigned after = 0; after < Kinds; ++after) {
                unsigned i = (before * 97 + after * 7) % Slots, j = Slots - 1 - i;
                write(a, o, i, before, i);
                write(b, o, j, before, i);
                write(gpu, o, i, before, i);
                auto e = write(a, o, i, after, j);
                a.CopyDescriptors(i, &b, j, 1);
                e.verify(b, j);
                b.CopyDescriptors(j, &gpu, i, 1);
                e.copied(gpu).verify(gpu, i);
            }
        }
        // Same-heap disjoint copy, then eight concurrent adjacent writers. No
        // worker modifies a slot owned by another, including during copies.
        auto e = write(a, o, 0, 7, 18);
        a.CopyDescriptors(0, &a, Slots - 1, 1);
        e.verify(a, Slots - 1);
        std::thread workers[8];
        for (unsigned k = 0; k < 8; ++k) {
            workers[k] = std::thread([&, k] {
                for (unsigned rep = 0; rep < 24; ++rep) {
                    for (unsigned i = k; i < Slots; i += 8) {
                        unsigned salt = (rep + 17) * (i + 23);
                        auto model = write(a, o, i, (rep + i * 7) % Kinds, salt);
                        a.CopyDescriptors(i, &b, i, 1);
                        b.CopyDescriptors(i, &gpu, i, 1);
                        model.copied(gpu).verify(gpu, i);
                        expected[i] = model.copied(gpu);
                    }
                }
            });
        }
        for (auto &w : workers) w.join();
        b.CopyDescriptors(0, &gpu, 0, Slots);
        // Updating the staging source must not invalidate any copy.
        reset(b);
    }
    for (unsigned i = 0; i < Slots; ++i) expected[i].verify(gpu, i);
    D3D12_SHADER_RESOURCE_VIEW_DESC d{};
    assert(gpu.AddShaderResourceView(Slots, &d) == E_INVALIDARG);
    assert(gpu.AddShaderResourceView(0, static_cast<D3D12_SHADER_RESOURCE_VIEW_DESC *>(nullptr)) == E_INVALIDARG);
    assert(gpu.AddConstantBufferView(UINT32_MAX, 0, 0) == E_INVALIDARG);
    expected[0].verify(gpu, 0);
}

static bool unwinds(MTLD3D12Device &dev, bool typed) {
    Objects o;
    Heap a(&dev);
    init(a, false);
    reset(a);
    write(a, o, 0, 9, 4);
    auto gpu = bytes(a, 0);
    // Never read through a possibly stale union tag. The first word of each
    // variant is an initialized pointer and can be compared as object bytes.
    std::array<std::byte, sizeof(void *)> ptr{};
    std::memcpy(ptr.data(), &a.GetUAV(0).payload, ptr.size());
    try {
        o.typed.fail = o.tex[1].fail = true;
        if (typed) a.AddUnorderedAccessView(0, &o.typed, BufferViewKey(1), {});
        else a.AddUnorderedAccessView(0, &o.tex[1], TextureViewKey(1));
        std::abort();
    } catch (const std::bad_alloc &) {}
    auto [tag, payload] = a.GetUAV(0);
    return tag == Kind::UAVBuffer && !std::memcmp(ptr.data(), &payload, ptr.size()) && bytes(a, 0) == gpu;
}
int main() {
    MTLD3D12Device dev;
    for (bool identity : {false, true}) for (bool guards : {false, true}) for (bool ranges : {false, true}) {
        track = identity; group = guards; overlap = ranges;
        for (UINT visible = 0; visible <= 1; ++visible) {
            for (unsigned column = 1; column <= 2u + unsigned(track && !visible); ++column) {
                Heap h(&dev);
                D3D12_DESCRIPTOR_HEAP_DESC desc{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Slots, visible};
                rejectAllocation = column;
                assert(h.Initialize(&desc) == E_OUTOFMEMORY && !rejectAllocation && !dev.live);
            }
        }
        exercise(dev);
        assert(!dev.live);
    }
    overlap = false;
    std::weak_ptr<int> weak;
    std::shared_ptr<VertexMirror> retained;
    uintptr_t identity = 0;
    {
        Objects o;
        Heap h(&dev);
        init(h, true);
        reset(h);
        identity = write(h, o, Slots - 1, 4, 0).identity;
        weak = o.alias;
        retained = h.vertex_mirror;
    }
    assert(!dev.live && weak.expired() && retained->entries[Slots - 1].load() == identity);
    {
        Heap h(&dev);
        failMap = true;
        D3D12_DESCRIPTOR_HEAP_DESC desc{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Slots, 1};
        assert(h.Initialize(&desc) == E_OUTOFMEMORY);
        failMap = false;
    }
    assert(!dev.live);
    {
        Heap h(&dev);
        track = failMirror = true;
        D3D12_DESCRIPTOR_HEAP_DESC desc{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, Slots, 1};
        assert(h.Initialize(&desc) == E_OUTOFMEMORY);
        failMirror = false;
    }
    assert(!dev.live);
    const bool tex = unwinds(dev, false), typed = unwinds(dev, true);
    std::printf("1152 overwrite pairs, 49344 adjacent copy chains, mirrors, memory ranges, lifetime and mapping passed. "
                "Cold failure preserved slot texture=%u texel=%u\n", unsigned(tex), unsigned(typed));
    return !tex || !typed;
}
