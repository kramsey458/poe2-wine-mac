// SPDX-License-Identifier: LGPL-2.1-or-later
// An invented effect that fades out, drawn through D3D12 with the option of patch 77.
// Offscreen. No assets or input. check77_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstring>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "FADE12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

constexpr UINT W = 512, H = 256, N = 64;
constexpr DXGI_FORMAT formats[]{DXGI_FORMAT_R11G11B10_FLOAT, DXGI_FORMAT_R32G32B32A32_FLOAT};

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
  Sleep(60000);
  fail("timeout");
}

int main() {
  CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr);
  ComPtr<ID3D12Device> d;
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(&d)));
  ComPtr<ID3D12CommandQueue> queue;
  const D3D12_COMMAND_QUEUE_DESC qd{};
  OK(d->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)));
  ComPtr<ID3D12CommandAllocator> alloc;
  OK(d->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
  ComPtr<ID3D12GraphicsCommandList> cmd;
  OK(d->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&cmd)));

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

  // The factor: values around the limit, zero, negative numbers and noise.
  auto fades = texture(N, N, DXGI_FORMAT_R32G32B32A32_FLOAT, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST);
  auto upload = buffer(D3D12_HEAP_TYPE_UPLOAD, N * N * 16, D3D12_RESOURCE_STATE_GENERIC_READ);
  float *texel = nullptr;
  OK(upload->Map(0, nullptr, reinterpret_cast<void **>(&texel)));
  UINT seed = 48313;
  auto noise = [&] { seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5; return (seed >> 8) / 16777216.f; };
  const float odd[]{.25f, .24999999f, .25000003f, .2499f, .2501f, 0, -0.f, -1};
  for (UINT i = 0; i < N * N; ++i, texel += 4) {
    const float pick = noise();
    texel[0] = pick < .5f ? noise() : odd[UINT(noise() * 8)];
    texel[1] = noise() < .5f ? 1.f : noise();
    texel[2] = noise();
    texel[3] = noise();
  }
  upload->Unmap(0, nullptr);
  D3D12_TEXTURE_COPY_LOCATION to{}, from{};
  to.pResource = fades.Get();
  from.pResource = upload.Get();
  from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
  from.PlacedFootprint.Footprint = {DXGI_FORMAT_R32G32B32A32_FLOAT, N, N, 1, N * 16};
  cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
  D3D12_RESOURCE_BARRIER b{};
  b.Transition = {fades.Get(), 0, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE};
  cmd->ResourceBarrier(1, &b);
  auto views = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 1, true), targets = heap(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 2, false);
  d->CreateShaderResourceView(fades.Get(), nullptr, views->GetCPUDescriptorHandleForHeapStart());

  const D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
  D3D12_ROOT_PARAMETER params[2]{};
  params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
  params[0].Constants = {0, 0, 2};
  params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
  params[1].DescriptorTable = {1, &range};
  const D3D12_ROOT_SIGNATURE_DESC rd{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
  ComPtr<ID3DBlob> blob;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
  ComPtr<ID3D12RootSignature> root;
  OK(d->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  const std::vector<char> vs = load("fade12-vs.bin"), ps = load("fade12-ps.bin");
  D3D12_GRAPHICS_PIPELINE_STATE_DESC pd{};
  pd.pRootSignature = root.Get();
  pd.VS = {vs.data(), vs.size()};
  pd.PS = {ps.data(), ps.size()};
  pd.BlendState.RenderTarget[0] = {TRUE, FALSE, D3D12_BLEND_SRC_ALPHA, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD, D3D12_BLEND_ZERO,
                                   D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD, D3D12_LOGIC_OP_NOOP, D3D12_COLOR_WRITE_ENABLE_ALL};
  pd.SampleMask = ~0u;
  pd.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
  pd.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
  pd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
  pd.NumRenderTargets = 2;
  pd.RTVFormats[0] = formats[0];
  pd.RTVFormats[1] = formats[1];
  pd.SampleDesc.Count = 1;
  ComPtr<ID3D12PipelineState> pso;
  OK(d->CreateGraphicsPipelineState(&pd, IID_PPV_ARGS(&pso)));

  ComPtr<ID3D12Resource> image[2], back[2];
  D3D12_CPU_DESCRIPTOR_HANDLE rtv[2];
  const UINT step = d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV), pitch[2]{W * 4, W * 16};
  for (UINT i = 0; i < 2; ++i) {
    image[i] = texture(W, H, formats[i], D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, D3D12_RESOURCE_STATE_RENDER_TARGET);
    back[i] = buffer(D3D12_HEAP_TYPE_READBACK, UINT64(pitch[i]) * H, D3D12_RESOURCE_STATE_COPY_DEST);
    rtv[i] = targets->GetCPUDescriptorHandleForHeapStart();
    rtv[i].ptr += i * step;
    d->CreateRenderTargetView(image[i].Get(), nullptr, rtv[i]);
    const float clear[4]{};
    cmd->ClearRenderTargetView(rtv[i], clear, 0, nullptr);
  }
  cmd->OMSetRenderTargets(2, rtv, FALSE, nullptr);
  const D3D12_VIEWPORT area{0, 0, W, H, 0, 1};
  cmd->RSSetViewports(1, &area);
  cmd->SetGraphicsRootSignature(root.Get());
  ID3D12DescriptorHeap *heaps[]{views.Get()};
  cmd->SetDescriptorHeaps(1, heaps);
  cmd->SetGraphicsRootDescriptorTable(1, views->GetGPUDescriptorHandleForHeapStart());
  cmd->SetPipelineState(pso.Get());
  cmd->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
  for (LONG i = 0; i < 4; ++i) { // Each quarter has its own share of lost pixels.
    const D3D12_RECT part{i * LONG(W / 4), 0, (i + 1) * LONG(W / 4), LONG(H)};
    const float values[][2]{{.25f, 1}, {.25f, .5f}, {.25f, 3}, {0, 1}};
    cmd->RSSetScissorRects(1, &part);
    cmd->SetGraphicsRoot32BitConstants(0, 2, values[i], 0);
    for (UINT layer = 0; layer < 2; ++layer)
      cmd->DrawInstanced(3, 1, 0, 0);
  }
  for (UINT i = 0; i < 2; ++i) {
    b.Transition = {image[i].Get(), 0, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE};
    cmd->ResourceBarrier(1, &b);
    D3D12_TEXTURE_COPY_LOCATION out{}, in{};
    in.pResource = image[i].Get();
    out.pResource = back[i].Get();
    out.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    out.PlacedFootprint.Footprint = {formats[i], W, H, 1, pitch[i]};
    cmd->CopyTextureRegion(&out, 0, 0, 0, &in, nullptr);
  }
  OK(cmd->Close());
  ID3D12CommandList *lists[]{cmd.Get()};
  queue->ExecuteCommandLists(1, lists);
  ComPtr<ID3D12Fence> fence;
  OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  OK(queue->Signal(fence.Get(), 1));
  OK(fence->SetEventOnCompletion(1, nullptr));
  OK(d->GetDeviceRemovedReason());
  for (UINT i = 0; i < 2; ++i) {
    const UINT *data = nullptr;
    OK(back[i]->Map(0, nullptr, reinterpret_cast<void **>(const_cast<UINT **>(&data))));
    UINT64 hash = 1469598103934665603ull;
    UINT kept[4]{};
    for (UINT k = 0; k < pitch[i] / 4 * H; ++k)
      hash = (hash ^ data[k]) * 1099511628211ull;
    for (UINT y = 0; y < H; ++y)
      for (UINT x = 0; x < W; ++x)
        kept[x * 4 / W] += data[(y * W + x) * (i ? 4 : 1)] != 0;
    std::printf("FADE12 target %u hash %016llx kept %u %u %u %u of %u\n", i, (unsigned long long)hash, kept[0], kept[1], kept[2], kept[3], W / 4 * H);
  }
  std::printf("FADE12 end\n");
  std::fflush(stdout);
  return 0;
}
