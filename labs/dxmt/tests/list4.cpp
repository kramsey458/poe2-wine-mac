// Private DXMT offscreen regression exercise. No window, swap chain, shaders or external data.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>

using Microsoft::WRL::ComPtr;
using Type = D3D12_COMMAND_LIST_TYPE;
using List = ID3D12GraphicsCommandList;
constexpr auto direct = D3D12_COMMAND_LIST_TYPE_DIRECT;
constexpr auto compute = D3D12_COMMAND_LIST_TYPE_COMPUTE;
constexpr auto copy_type = D3D12_COMMAND_LIST_TYPE_COPY;
constexpr auto none = D3D12_COMMAND_LIST_FLAG_NONE;
static unsigned checks;

static bool check_hr(HRESULT got, HRESULT wanted, const char *expr, int line) {
    ++checks;
    if (got == wanted)
        return true;
    std::fprintf(stderr, "FAIL line %d %s got 0x%08lx expected 0x%08lx\n", line, expr,
                 static_cast<unsigned long>(got), static_cast<unsigned long>(wanted));
    return false;
}
#define EXPECT(expr, wanted) do { if (!check_hr((expr), (wanted), #expr, __LINE__)) return false; } while (0)
#define OK(expr) EXPECT(expr, S_OK)
#define CHECK(expr) do { ++checks; if (!(expr)) { std::fprintf(stderr, "FAIL line %d %s\n", __LINE__, #expr); return false; } } while (0)

static bool invalid_requests(ID3D12Device4 *d) {
    const auto bad = [&](UINT mask, Type type, D3D12_COMMAND_LIST_FLAGS flags, REFIID iid, HRESULT expected) {
        void *out = d;
        EXPECT(d->CreateCommandList1(mask, type, flags, iid, &out), expected);
        CHECK(out == nullptr);
        return true;
    };
    CHECK(bad(2, direct, none, __uuidof(List), E_INVALIDARG));
    CHECK(bad(3, direct, none, __uuidof(List), E_INVALIDARG));
    CHECK(bad(0, direct, static_cast<D3D12_COMMAND_LIST_FLAGS>(1), __uuidof(List), E_INVALIDARG));
    CHECK(bad(0, D3D12_COMMAND_LIST_TYPE_BUNDLE, none, __uuidof(List), E_INVALIDARG));
    CHECK(bad(0, D3D12_COMMAND_LIST_TYPE_VIDEO_DECODE, none, __uuidof(List), E_INVALIDARG));
    CHECK(bad(0, static_cast<Type>(99), none, __uuidof(List), E_INVALIDARG));
    CHECK(bad(0, direct, none, __uuidof(ID3D12GraphicsCommandList3), E_NOINTERFACE));
    CHECK(bad(0, direct, none, __uuidof(ID3D12Fence), E_NOINTERFACE));
    EXPECT(d->CreateCommandList1(0, direct, none, __uuidof(List), nullptr), S_FALSE);
    EXPECT(d->CreateCommandList1(2, direct, none, __uuidof(List), nullptr), E_INVALIDARG);
    void *out = d;
    EXPECT(d->CreateCommandList(0, direct, nullptr, nullptr, __uuidof(List), &out), E_INVALIDARG);
    CHECK(out == nullptr);
    return true;
}

static bool lifecycle(ID3D12Device4 *d, Type type) {
    ComPtr<ID3D12CommandAllocator> a, b, wrong;
    OK(d->CreateCommandAllocator(type, IID_PPV_ARGS(&a)));
    OK(d->CreateCommandAllocator(type, IID_PPV_ARGS(&b)));
    const auto other = type == direct ? copy_type : direct;
    OK(d->CreateCommandAllocator(other, IID_PPV_ARGS(&wrong)));
    ComPtr<ID3D12CommandList> base;
    OK(d->CreateCommandList1(0, type, none, IID_PPV_ARGS(&base)));
    CHECK(base && base->GetType() == type);
    ComPtr<ID3D12Device4> owner;
    OK(base->GetDevice(IID_PPV_ARGS(&owner)));
    CHECK(owner.Get() == d);
    ComPtr<List> list;
    OK(base.As(&list));
    ComPtr<ID3D12GraphicsCommandList2> peer;
    OK(d->CreateCommandList1(1, type, none, IID_PPV_ARGS(&peer)));
    CHECK(peer && peer->GetType() == type);
    EXPECT(list->Close(), E_FAIL);
    EXPECT(peer->Close(), E_FAIL);
    EXPECT(list->Reset(nullptr, nullptr), E_INVALIDARG);
    EXPECT(list->Reset(wrong.Get(), nullptr), E_INVALIDARG);
    OK(wrong->Reset());
    OK(list->Reset(a.Get(), nullptr));
    EXPECT(a->Reset(), E_FAIL);
    EXPECT(list->Reset(b.Get(), nullptr), E_FAIL);
    OK(b->Reset());
    EXPECT(peer->Reset(a.Get(), nullptr), E_INVALIDARG);
    EXPECT(peer->Close(), E_FAIL);
    EXPECT(a->Reset(), E_FAIL);
    OK(peer->Reset(b.Get(), nullptr));
    OK(list->Close());
    EXPECT(list->Close(), E_FAIL);
    OK(a->Reset());
    OK(peer->Close());
    OK(list->Reset(b.Get(), nullptr));
    OK(list->Close());
    CHECK(list->GetType() == type);
    OK(b->Reset());

    void *out = d;
    EXPECT(d->CreateCommandList(0, type, a.Get(), nullptr, __uuidof(ID3D12Fence), &out), E_NOINTERFACE);
    CHECK(out == nullptr);
    OK(a->Reset());
    EXPECT(d->CreateCommandList(0, type, a.Get(), nullptr, __uuidof(List), nullptr), S_FALSE);
    OK(a->Reset());
    out = d;
    EXPECT(d->CreateCommandList(0, type, wrong.Get(), nullptr, __uuidof(List), &out), E_INVALIDARG);
    CHECK(out == nullptr);
    out = d;
    EXPECT(d->CreateCommandList(2, type, a.Get(), nullptr, __uuidof(List), &out), E_INVALIDARG);
    CHECK(out == nullptr);
    ComPtr<List> legacy;
    OK(d->CreateCommandList(0, type, a.Get(), nullptr, IID_PPV_ARGS(&legacy)));
    CHECK(legacy && legacy->GetType() == type);
    EXPECT(a->Reset(), E_FAIL);
    out = d;
    EXPECT(d->CreateCommandList(0, type, a.Get(), nullptr, __uuidof(List), &out), E_INVALIDARG);
    CHECK(out == nullptr);
    EXPECT(a->Reset(), E_FAIL);
    OK(legacy->Close());
    OK(legacy->Reset(a.Get(), nullptr));
    legacy.Reset(); // Abandon a recording without closing it.
    OK(a->Reset());
    OK(list->Reset(a.Get(), nullptr));
    OK(list->Close());
    std::printf("PASS lifecycle type=%d\n", static_cast<int>(type));
    return true;
}

static bool run() {
    ComPtr<ID3D12Device4> d;
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&d)));
    CHECK(d && d->GetNodeCount() == 1);
    CHECK(invalid_requests(d.Get()));
    for (auto type : {direct, compute, copy_type})
        CHECK(lifecycle(d.Get(), type));
    OK(d->GetDeviceRemovedReason());
    return true;
}

int main() {
    if (!run()) return 1;
    std::printf("PASS list4 checks=%u\n", checks);
    return 0;
}
