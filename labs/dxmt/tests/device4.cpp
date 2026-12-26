// DXMT ID3D12Device4 committed texture, heap and validation probe.
// Native Metal hardware is required. No window or client files.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <dxgi1_4.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
using Microsoft::WRL::ComPtr;
static int failed = 0;
static void expect(const char* name, HRESULT got, HRESULT want = S_OK) {
    printf("%s hr=%08lx expected=%08lx%s\n",name,(unsigned long)got,(unsigned long)want,got == want ? "" : " FAIL");
    failed += got != want;
}
int main(){
    setvbuf(stdout,nullptr,_IONBF,0);
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    ComPtr<IDXGIFactory1> factory; ComPtr<IDXGIAdapter1> adapter; ComPtr<ID3D12Device4> d;
    if(FAILED(CreateDXGIFactory1(IID_PPV_ARGS(&factory))) || FAILED(factory->EnumAdapters1(0,&adapter)))return 2;
    DXGI_ADAPTER_DESC1 a={}; if(FAILED(adapter->GetDesc1(&a))||(a.Flags&DXGI_ADAPTER_FLAG_SOFTWARE))return 3;
    printf("adapter=%ls\n",a.Description);
    expect("CreateDevice4",D3D12CreateDevice(adapter.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&d)));
    if(!d) return 4;
    D3D12_HEAP_PROPERTIES props={};props.Type=D3D12_HEAP_TYPE_DEFAULT;props.CreationNodeMask=props.VisibleNodeMask=1;
    D3D12_RESOURCE_DESC t={}; t.Dimension=D3D12_RESOURCE_DIMENSION_TEXTURE2D;t.Width=3016;t.Height=1702;
    t.DepthOrArraySize=1;t.MipLevels=1;t.Format=DXGI_FORMAT_R16G16B16A16_FLOAT;t.SampleDesc.Count=1;
    t.Flags=D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS|D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    ComPtr<ID3D12Resource> v0,v1;
    expect("ordinary",d->CreateCommittedResource(&props,D3D12_HEAP_FLAG_NONE,&t,D3D12_RESOURCE_STATE_COMMON,nullptr,IID_PPV_ARGS(&v0)));
    expect("Device4.create",d->CreateCommittedResource1(&props,D3D12_HEAP_FLAG_NONE,&t,D3D12_RESOURCE_STATE_COMMON,nullptr,nullptr,IID_PPV_ARGS(&v1)));
    if(v1){
        auto check=v1->GetDesc();
        if(t.Width!=check.Width || t.Height!=check.Height || t.Format!=check.Format || t.Flags!=check.Flags) failed++;
        v1.Reset();
    }
    v0.Reset();
    expect("Device4.resource validation",d->CreateCommittedResource1(&props,D3D12_HEAP_FLAG_NONE,&t,D3D12_RESOURCE_STATE_COMMON,nullptr,nullptr,__uuidof(ID3D12Resource),nullptr),S_FALSE);
    D3D12_HEAP_DESC h={};h.Properties=props;h.SizeInBytes=16777216;
    ComPtr<ID3D12Heap> heap;
    expect("Device4.heap",d->CreateHeap1(&h,nullptr,IID_PPV_ARGS(&heap)));
    if(heap && heap->GetDesc().SizeInBytes != h.SizeInBytes) failed++;
    heap.Reset();
    expect("Device4.heap validation",d->CreateHeap1(&h,nullptr,__uuidof(ID3D12Heap),nullptr),S_FALSE);
    h.SizeInBytes=0;
    expect("empty heap",d->CreateHeap1(&h,nullptr,IID_PPV_ARGS(&heap)),E_INVALIDARG);
    if(heap)failed++;
    t.Dimension=D3D12_RESOURCE_DIMENSION_UNKNOWN;
    expect("invalid resource",d->CreateCommittedResource1(&props,D3D12_HEAP_FLAG_NONE,&t,D3D12_RESOURCE_STATE_COMMON,nullptr,nullptr,IID_PPV_ARGS(&v1)),E_INVALIDARG);
    if(v1)failed++;
    h.SizeInBytes=65536;h.Flags=D3D12_HEAP_FLAG_HARDWARE_PROTECTED;
    if(SUCCEEDED(d->CreateHeap1(&h,nullptr,IID_PPV_ARGS(&heap)))||heap)failed++;
    printf("%s %d unexpected results\n",failed?"FAIL":"PASS",failed);
    return failed?1:0;
}
