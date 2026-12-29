// SPDX-License-Identifier: LGPL-2.1-or-later
// Invented effects drawn through D3D12, with the fate of every pixel worked out on the CPU as well. For patch 83.
// No assets or input. It presents to a window that is never shown. check83_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "FATE12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

constexpr UINT W = 512, H = 256, N = 64, SLOTS = 3;
constexpr DXGI_FORMAT FORMAT = DXGI_FORMAT_R16G16B16A16_FLOAT;
static float maps[N][N][4];

static std::vector<char> load(const char *name) {
  std::vector<char> v;
  if (FILE *f = std::fopen(name, "rb")) {
    v.resize(1 << 20);
    v.resize(std::fread(v.data(), 1, v.size(), f));
    std::fclose(f);
  }
  if (v.empty())
    fail(name);
  return v;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(90000);
  fail("timeout");
}

enum { Own, Plain, Writes, Kinds }; // Writes: the plain shader in a pipeline that writes depth
struct Values { float z, gain, limit; };
struct Fate { UINT entered, scene, alpha, other, hidden, landed; };
// faded: a pixel without color counts as dropped by alpha, as patch 75 does it.
// front: a pixel behind the depth buffer counts as dropped by the scene, as patch 78 does it.
static void judge(Fate &f, unsigned kind, const Values &v, const D3D12_RECT &r, bool faded, bool front) {
  for (LONG y = r.top; y < r.bottom; ++y)
    for (LONG x = r.left; x < r.right; ++x) {
      const float *m = maps[y % N][x % N], depth = kind == Own ? v.z + m[2] : v.z, alpha = m[1] * v.gain;
      if (kind == Plain && v.z < .5f)
        continue;
      ++f.entered;
      if (kind == Own && (depth < m[0] || (front && depth < .5f))) ++f.scene;
      else if (kind == Plain && v.limit > 1) ++f.other;
      else if (alpha < v.limit || (faded && alpha == 0)) ++f.alpha;
      else if (depth < .5f) ++f.hidden;
      else ++f.landed;
    }
}

int main(int argc, char **argv) {
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  const unsigned frames = argc > 1 ? std::atoi(argv[1]) : 0;
  const bool faded = argc > 2 && std::strstr(argv[2], "faded");
  const bool front = argc > 2 && std::strstr(argv[2], "front"), apart = front || (argc > 2 && std::strstr(argv[2], "apart"));
  if (frames < 1 || frames > 1000)
    fail("arguments");
  std::setvbuf(stdout, nullptr, _IOFBF, 1 << 20); // The driver writes to the same log. Keep our lines whole.
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = DefWindowProcW;
  wc.lpszClassName = L"DXMTFate12";
  if (!RegisterClassW(&wc))
    fail("class");
  HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, wc.lpszClassName, L"", WS_POPUP, 0, 0, 320, 180, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window)
    fail("window");

  ComPtr<ID3D12Device> d;
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(&d)));
  ComPtr<ID3D12CommandQueue> queue;
  const D3D12_COMMAND_QUEUE_DESC qd{};
  OK(d->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)));
  ComPtr<ID3D12CommandAllocator> alloc[SLOTS];
  for (auto &a : alloc)
    OK(d->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&a)));
  ComPtr<ID3D12GraphicsCommandList> cmd;
  OK(d->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc[0].Get(), nullptr, IID_PPV_ARGS(&cmd)));
  ComPtr<ID3D12Fence> fence;
  OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  ComPtr<IDXGIFactory5> factory;
  OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
  DXGI_SWAP_CHAIN_DESC1 sd{};
  sd.Width = 320; sd.Height = 180; sd.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
  sd.BufferCount = SLOTS; sd.SampleDesc.Count = 1; sd.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
  sd.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD; sd.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
  ComPtr<IDXGISwapChain1> chain;
  ComPtr<IDXGISwapChain3> swap;
  OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &sd, nullptr, nullptr, &chain));
  OK(chain.As(&swap));

  auto resource = [&](D3D12_HEAP_TYPE type, D3D12_RESOURCE_DESC r, D3D12_RESOURCE_STATES state) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = type;
    r.DepthOrArraySize = r.MipLevels = r.SampleDesc.Count = 1;
    ComPtr<ID3D12Resource> out;
    OK(d->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &r, state, nullptr, IID_PPV_ARGS(&out)));
    return out;
  };
  auto texture = [&](UINT w, UINT h, DXGI_FORMAT format, D3D12_RESOURCE_FLAGS flags, D3D12_RESOURCE_STATES state) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Width = w; r.Height = h; r.Format = format; r.Flags = flags;
    return resource(D3D12_HEAP_TYPE_DEFAULT, r, state);
  };
  auto buffer = [&](D3D12_HEAP_TYPE type, UINT64 bytes, D3D12_RESOURCE_STATES state) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = bytes; r.Height = 1; r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return resource(type, r, state);
  };
  auto heap = [&](D3D12_DESCRIPTOR_HEAP_TYPE type, UINT count, bool visible) {
    const D3D12_DESCRIPTOR_HEAP_DESC h{type, count, visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
    ComPtr<ID3D12DescriptorHeap> out;
    OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&out)));
    return out;
  };

  UINT seed = 48313;
  auto pick = [&](UINT n) { seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5; return (seed >> 8) % n; };
  for (auto &row : maps)
    for (auto &m : row) {
      m[0] = (2 * pick(32) + 1) / 128.f + .25f; // never equal to a depth
      m[1] = pick(4) ? pick(9) / 8.f : 0;
      m[2] = pick(16) / 64.f;
      m[3] = pick(1 << 16) / 65536.f;
    }
  auto image = texture(N, N, DXGI_FORMAT_R32G32B32A32_FLOAT, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST);
  auto upload = buffer(D3D12_HEAP_TYPE_UPLOAD, sizeof(maps), D3D12_RESOURCE_STATE_GENERIC_READ);
  void *memory = nullptr;
  OK(upload->Map(0, nullptr, &memory));
  std::memcpy(memory, maps, sizeof(maps));
  upload->Unmap(0, nullptr);
  D3D12_TEXTURE_COPY_LOCATION to{}, from{};
  to.pResource = image.Get();
  from.pResource = upload.Get();
  from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
  from.PlacedFootprint.Footprint = {DXGI_FORMAT_R32G32B32A32_FLOAT, N, N, 1, N * 16};
  cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
  auto change = [&](ID3D12Resource *r, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, 0, before, after};
    cmd->ResourceBarrier(1, &b);
  };
  change(image.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
  auto views = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 1, true), targets = heap(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 1 + SLOTS, false),
       depths = heap(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1, false);
  d->CreateShaderResourceView(image.Get(), nullptr, views->GetCPUDescriptorHandleForHeapStart());
  auto color = texture(W, H, FORMAT, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, D3D12_RESOURCE_STATE_RENDER_TARGET);
  auto depth = texture(W, H, DXGI_FORMAT_D32_FLOAT, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL, D3D12_RESOURCE_STATE_DEPTH_WRITE);
  const auto rtv = targets->GetCPUDescriptorHandleForHeapStart(), dsv = depths->GetCPUDescriptorHandleForHeapStart();
  auto shown = [&](UINT i) {
    auto at = rtv;
    at.ptr += SIZE_T(i + 1) * d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    return at;
  };
  d->CreateRenderTargetView(color.Get(), nullptr, rtv);
  d->CreateDepthStencilView(depth.Get(), nullptr, dsv);
  ComPtr<ID3D12Resource> screen[SLOTS], back[SLOTS];
  for (UINT i = 0; i < SLOTS; ++i) {
    OK(swap->GetBuffer(i, IID_PPV_ARGS(&screen[i])));
    d->CreateRenderTargetView(screen[i].Get(), nullptr, shown(i));
    back[i] = buffer(D3D12_HEAP_TYPE_READBACK, W * H * 8, D3D12_RESOURCE_STATE_COPY_DEST);
  }

  const D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
  D3D12_ROOT_PARAMETER params[2]{};
  params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
  params[0].Constants = {0, 0, 3};
  params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
  params[1].DescriptorTable = {1, &range};
  const D3D12_ROOT_SIGNATURE_DESC rd{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
  ComPtr<ID3DBlob> blob;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
  ComPtr<ID3D12RootSignature> root;
  OK(d->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  const std::vector<char> vs = load("fate12-vs.bin"), ps[2]{load("fate12-own.bin"), load("fate12-plain.bin")};
  D3D12_GRAPHICS_PIPELINE_STATE_DESC pd{};
  pd.pRootSignature = root.Get();
  pd.VS = {vs.data(), vs.size()};
  pd.BlendState.RenderTarget[0] = {TRUE, FALSE, D3D12_BLEND_SRC_ALPHA, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD, D3D12_BLEND_ZERO,
                                   D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, D3D12_COLOR_WRITE_ENABLE_ALL};
  pd.SampleMask = ~0u;
  pd.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
  pd.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
  pd.RasterizerState.DepthClipEnable = TRUE;
  pd.DepthStencilState.DepthEnable = TRUE;
  pd.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL;
  pd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
  pd.NumRenderTargets = 1;
  pd.RTVFormats[0] = FORMAT;
  pd.DSVFormat = DXGI_FORMAT_D32_FLOAT;
  pd.SampleDesc.Count = 1;
  ComPtr<ID3D12PipelineState> pso[Kinds];
  for (unsigned i = 0; i < Kinds; ++i) {
    pd.PS = {ps[i != Own].data(), ps[i != Own].size()};
    pd.DepthStencilState.DepthWriteMask = i == Writes ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    OK(d->CreateGraphicsPipelineState(&pd, IID_PPV_ARGS(&pso[i])));
  }

  UINT64 done[SLOTS]{};
  auto finish = [&](UINT slot) { // Waits for the frame in this slot and prints its image.
    if (!done[slot])
      return;
    OK(fence->SetEventOnCompletion(done[slot], nullptr));
    OK(d->GetDeviceRemovedReason());
    const UINT64 *data = nullptr;
    OK(back[slot]->Map(0, nullptr, reinterpret_cast<void **>(const_cast<UINT64 **>(&data))));
    UINT64 hash = 1469598103934665603ull;
    UINT painted = 0;
    for (UINT k = 0; k < W * H; ++k) {
      hash = (hash ^ data[k]) * 1099511628211ull;
      painted += data[k] != 0;
    }
    back[slot]->Unmap(0, nullptr);
    std::printf("FATE12 image %llu %016llx %u\n", (unsigned long long)done[slot], (unsigned long long)hash, painted);
  };
  auto copy = [&](UINT slot) {
    D3D12_TEXTURE_COPY_LOCATION out{}, in{};
    in.pResource = color.Get();
    out.pResource = back[slot].Get();
    out.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    out.PlacedFootprint.Footprint = {FORMAT, W, H, 1, W * 8};
    cmd->CopyTextureRegion(&out, 0, 0, 0, &in, nullptr);
  };
  for (unsigned n = 1; n <= frames; ++n) {
    const UINT slot = n % SLOTS;
    finish(slot);
    if (n > 1) {
      OK(alloc[slot]->Reset());
      OK(cmd->Reset(alloc[slot].Get(), nullptr));
    }
    const float black[4]{};
    cmd->ClearRenderTargetView(rtv, black, 0, nullptr);
    cmd->ClearDepthStencilView(dsv, D3D12_CLEAR_FLAG_DEPTH, .5f, 0, 0, nullptr);
    cmd->OMSetRenderTargets(1, &rtv, FALSE, &dsv);
    const D3D12_VIEWPORT area{0, 0, W, H, 0, 1};
    cmd->RSSetViewports(1, &area);
    cmd->SetGraphicsRootSignature(root.Get());
    ID3D12DescriptorHeap *heaps[]{views.Get()};
    cmd->SetDescriptorHeaps(1, heaps);
    cmd->SetGraphicsRootDescriptorTable(1, views->GetGPUDescriptorHandleForHeapStart());
    cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    Fate fate[Kinds]{};
    const LONG move = LONG(n * 13 % 97);
    const struct { unsigned kind; Values v; D3D12_RECT r; } draws[]{
        {Writes, {.5f, .5f, .125f}, {17, 111, 120, 150 + move}}, // leaves the depth as it is
        {Own, {.40625f, 1, .25f}, {1 + move, 3, 300 + move, 201}},
        {Plain, {.625f, .5f, .125f}, {33, 1 + move / 2, 340, 180}},
        {Plain, {.625f, 1, 2}, {5, 5, 88 + move, 77}},
        {Own, {.5f, .75f, 0}, {211, 20, 401 + move, 249}},   // without a limit, only patch 75 drops faded pixels
        {Plain, {.375f, 1, .125f}, {0, 0, 512, 256}},        // hidden before it is shaded
        {Plain, {.75f, .25f, 0}, {101, 99, 330 + move, 243}},
        {Own, {.25f, 1, .125f}, {301, 1, 402, 100 + move}},  // hidden after it is shaded, in most places
        {Own, {.40625f, .5f, .125f}, {64, 64, 65, 65}},
        {Own, {.40625f, .5f, .125f}, {203, 77, 206, 78}},
    };
    for (const auto &x : draws) {
      cmd->SetPipelineState(pso[x.kind].Get());
      cmd->RSSetScissorRects(1, &x.r);
      cmd->SetGraphicsRoot32BitConstants(0, 3, &x.v, 0);
      cmd->DrawInstanced(3, 1, 0, 0);
      judge(fate[x.kind], x.kind, x.v, x.r, faded, front);
      if (apart && x.kind == Writes) { // A copy ends the pass. Nothing after it writes depth, so patch 78 may read it.
        change(color.Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        copy(slot);
        change(color.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
      }
    }
    for (unsigned i = 0; i < Writes; ++i) {
      const Fate &f = fate[i];
      std::printf("FATE12 fate %u %u %u %u %u %u %u %u\n", n, i, f.entered, f.scene, f.alpha, f.other, f.hidden, f.landed);
    }
    change(color.Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
    copy(slot);
    change(color.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
    const UINT now = swap->GetCurrentBackBufferIndex();
    change(screen[now].Get(), D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
    cmd->ClearRenderTargetView(shown(now), black, 0, nullptr);
    change(screen[now].Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PRESENT);
    OK(cmd->Close());
    ID3D12CommandList *lists[]{cmd.Get()};
    queue->ExecuteCommandLists(1, lists);
    OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
    OK(queue->Signal(fence.Get(), done[slot] = n));
    MSG m;
    while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE))
      DispatchMessageW(&m);
  }
  for (unsigned i = 1; i <= SLOTS; ++i)
    finish((frames + i) % SLOTS);
  for (auto &p : pso)
    p.Reset();
  DestroyWindow(window);
  std::printf("FATE12 end\n");
  std::fflush(stdout);
  return 0;
}
