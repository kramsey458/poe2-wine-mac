// SPDX-License-Identifier: LGPL-2.1-or-later
// What stays behind after pipelines or small textures are made and released, and what the thread gives back when it ends. Offscreen.
// The number of small readback buffers tells check66_wine.py which phase a line of the memory account belongs to.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "LEFTOVER12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

static ComPtr<ID3D12Device> device;
static ComPtr<ID3D12RootSignature> root;
static std::vector<char> vs, ps;
static std::vector<ComPtr<ID3D12Resource>> phases;
static std::vector<char> load(const char *path) {
  std::FILE *f = std::fopen(path, "rb");
  if (!f) fail(path);
  std::vector<char> data(1 << 20);
  data.resize(std::fread(data.data(), 1, data.size(), f));
  std::fclose(f);
  return data;
}
static void phase() { // The account sums its numbers once a second.
  D3D12_HEAP_PROPERTIES props{};
  props.Type = D3D12_HEAP_TYPE_READBACK;
  D3D12_RESOURCE_DESC d{};
  d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
  d.Width = 65536;
  d.Height = d.DepthOrArraySize = d.MipLevels = 1;
  d.SampleDesc.Count = 1;
  d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
  phases.emplace_back();
  OK(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&phases.back())));
  Sleep(2300);
}
// Every number gives another conversion of both shaders, so nothing can be shared.
static ComPtr<ID3D12PipelineState> build(unsigned i) {
  D3D12_INPUT_ELEMENT_DESC in[] = {{"POSITION", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, i % 16, (i / 16) * 4, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0}};
  D3D12_GRAPHICS_PIPELINE_STATE_DESC d{};
  d.pRootSignature = root.Get();
  d.VS = {vs.data(), vs.size()};
  d.PS = {ps.data(), ps.size()};
  d.InputLayout = {in, 1};
  d.SampleMask = 0x80000001u | (i << 1);
  d.BlendState.RenderTarget[0].RenderTargetWriteMask = 15;
  d.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
  d.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
  d.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
  d.NumRenderTargets = 1;
  d.RTVFormats[0] = DXGI_FORMAT_R8G8B8A8_UNORM;
  d.SampleDesc.Count = 1;
  ComPtr<ID3D12PipelineState> p;
  OK(device->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(&p)));
  return p;
}
static unsigned count, first, pictures;
// Small textures in heaps of 8 MiB, each with one view, as the game makes thousands.
static void paint(std::vector<ComPtr<ID3D12Heap>> &heaps, std::vector<ComPtr<ID3D12Resource>> &all, ID3D12DescriptorHeap *table) {
  constexpr UINT64 each = 65536, room = 8 << 20;
  const auto at = table->GetCPUDescriptorHandleForHeapStart();
  const UINT step = device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
  for (unsigned i = 0; i < pictures; ++i) {
    if (i % (room / each) == 0) {
      D3D12_HEAP_DESC h{};
      h.SizeInBytes = room;
      h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
      h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES;
      heaps.emplace_back();
      OK(device->CreateHeap(&h, IID_PPV_ARGS(&heaps.back())));
    }
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = d.Height = 64;
    d.DepthOrArraySize = 1;
    d.MipLevels = 7;
    d.Format = DXGI_FORMAT_BC7_UNORM;
    d.SampleDesc.Count = 1;
    all.emplace_back();
    OK(device->CreatePlacedResource(heaps.back().Get(), i % (room / each) * each, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&all.back())));
    device->CreateShaderResourceView(all.back().Get(), nullptr, {at.ptr + SIZE_T(i) * step});
  }
}
static HANDLE built, released, go;
static DWORD WINAPI builder(void *) {
  std::vector<ComPtr<ID3D12PipelineState>> all;
  std::vector<ComPtr<ID3D12Heap>> heaps;
  std::vector<ComPtr<ID3D12Resource>> textures;
  ComPtr<ID3D12DescriptorHeap> table;
  D3D12_DESCRIPTOR_HEAP_DESC t{};
  t.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
  t.NumDescriptors = pictures + 1;
  OK(device->CreateDescriptorHeap(&t, IID_PPV_ARGS(&table)));
  for (unsigned i = 0; i < count; ++i) all.push_back(build(first + i));
  paint(heaps, textures, table.Get());
  SetEvent(built);
  WaitForSingleObject(go, INFINITE);
  all.clear();
  textures.clear();
  heaps.clear();
  table.Reset();
  SetEvent(released);
  WaitForSingleObject(go, INFINITE);
  return 0;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(75000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
int main(int argc, char **argv) { // pipelines for each round, rounds, the number of the first one, textures for each round
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  count = argc > 1 ? std::atoi(argv[1]) : 100;
  const unsigned rounds = argc > 2 ? std::atoi(argv[2]) : 2;
  first = 1 + (argc > 3 ? std::atoi(argv[3]) : 0);
  pictures = argc > 4 ? std::atoi(argv[4]) : 0;
  vs = load("C:\\leftover-vs.dxil");
  ps = load("C:\\leftover-ps.dxil");
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  D3D12_ROOT_PARAMETER p[2]{};
  p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_CBV;
  p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
  D3D12_ROOT_SIGNATURE_DESC r{};
  r.NumParameters = 2;
  r.pParameters = p;
  r.Flags = D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT;
  ComPtr<ID3DBlob> blob, error;
  OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
  OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  build(0); // Whatever is made only once.
  built = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  released = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  go = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  phase();
  for (unsigned i = 0; i < rounds; ++i, first += count) {
    HANDLE thread = CreateThread(nullptr, 0, builder, nullptr, 0, nullptr);
    WaitForSingleObject(built, INFINITE);
    phase(); // alive
    SetEvent(go);
    WaitForSingleObject(released, INFINITE);
    phase(); // released
    SetEvent(go);
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
    phase(); // thread ended
  }
  std::printf("LEFTOVER12 end\n");
  std::fflush(stdout);
  ExitProcess(0);
}
