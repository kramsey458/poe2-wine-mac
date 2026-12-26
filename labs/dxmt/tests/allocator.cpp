// Isolate command recording reuse on a hardware D3D12 device. No GPU work
// is submitted here. The draw, compute and multi-list probes check execution.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <array>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
using Microsoft::WRL::ComPtr;
#define CHECK(call) do {HRESULT hr=(call); if (hr!=S_OK) {std::fprintf(stderr, #call " failed: %08lx\n",hr);return 1;}} while(0)
int main() {
    SetErrorMode(SEM_FAILCRITICALERRORS|SEM_NOGPFAULTERRORBOX|SEM_NOOPENFILEERRORBOX);
    ComPtr<ID3D12Device4> device;
    CHECK(D3D12CreateDevice(nullptr,D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&device)));
    constexpr UINT n=4, batches=28, steps=256;
    constexpr auto direct=D3D12_COMMAND_LIST_TYPE_DIRECT;
    std::array<ComPtr<ID3D12CommandAllocator>,n> allocs;
    std::array<ComPtr<ID3D12GraphicsCommandList>,n> lists;
    for(UINT i=0;i<n;i++) {
        CHECK(device->CreateCommandAllocator(direct,IID_PPV_ARGS(&allocs[i])));
        CHECK(device->CreateCommandList1(0,direct,D3D12_COMMAND_LIST_FLAG_NONE,IID_PPV_ARGS(&lists[i])));
        CHECK(lists[i]->Reset(allocs[i].Get(),nullptr));
        if (SUCCEEDED(allocs[i]->Reset())) return 2;
        CHECK(lists[i]->Close());
    }
    LARGE_INTEGER hz,beg,end;
    if(!QueryPerformanceFrequency(&hz)||hz.QuadPart<=0)return 2;
    std::array<double,batches> times;
    for(UINT pass=0;pass<=batches;pass++){
        if (!QueryPerformanceCounter(&beg))return 2;
        for(UINT i=0;i<steps;i++){
            auto a=allocs[i%n].Get();
            auto l=lists[i%n].Get();
            CHECK(a->Reset());
            CHECK(l->Reset(a,nullptr));
            CHECK(l->Close());
        }
        if (!QueryPerformanceCounter(&end))return 2;
        if (pass) times[pass-1] = 1.e6*(end.QuadPart-beg.QuadPart)/hz.QuadPart/steps;
    }
    std::sort(times.begin(),times.end());
    CHECK(device->GetDeviceRemovedReason());
    std::printf("PASS allocator cycles=%u batches=%u mean_cycle_median_us=%.5f p95_us=%.5f\n",
                steps*batches,batches,(times[13]+times[14])*.5,times[26]);
}
