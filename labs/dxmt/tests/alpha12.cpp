// Blended DX12 draws whose pixels often have an alpha of exactly zero. For each kind of pipeline it prints a hash of
// both colors, a hash of depth and stencil, and the samples of an occlusion query around the draws. The query tells
// from outside whether the renderer discarded the pixels without alpha. Offscreen.
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <vector>
using Microsoft::WRL::ComPtr;

static std::vector<char> load(const char *name) {
  std::vector<char> v;
  if (FILE *f = std::fopen(name, "rb")) { v.resize(1 << 20); v.resize(std::fread(v.data(), 1, v.size(), f)); std::fclose(f); }
  return v;
}
static void fail(const char *what, HRESULT hr = E_FAIL) { std::printf("ALPHA12 failed %s %08lx\n", what, (unsigned long)hr); std::exit(1); }
#define OK(x) do { const HRESULT hr_ = (x); if (FAILED(hr_)) fail(#x, hr_); } while (0)
constexpr UINT width = 641, height = 359;
enum { Add = 1, Wide = 2, DepthWrite = 4, StencilWrite = 8, Premultiplied = 16, SecondPremultiplied = 32, High = 64, FourSamples = 128, OwnDepth = 256 };
struct Case { const char *name; unsigned flags; bool discards; };
// The last column says whether a pixel without alpha has no effect at all.
static const Case cases[] = {
    {"over", 0, true}, {"add", Add, true}, {"with-alpha", Wide, true}, {"own-depth", OwnDepth, true}, {"own-depth-write", OwnDepth | DepthWrite, false}, {"higher-limit", High, false},
    {"depth-write", DepthWrite, false}, {"stencil-write", StencilWrite, false}, {"premultiplied", Premultiplied, false},
    {"second-premultiplied", SecondPremultiplied, false}, {"four-samples", FourSamples, false}};

int main() {
  setvbuf(stdout, nullptr, _IONBF, 0);
  ComPtr<ID3D12Device> device;
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
  ComPtr<ID3D12CommandQueue> queue;
  D3D12_COMMAND_QUEUE_DESC qd{};
  OK(device->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)));
  D3D12_ROOT_PARAMETER rp[2]{};
  rp[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS; rp[0].Constants.Num32BitValues = 4;
  rp[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
  D3D12_ROOT_SIGNATURE_DESC rd{2, rp, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
  ComPtr<ID3DBlob> blob, error;
  ComPtr<ID3D12RootSignature> root;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
  OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  const std::vector<char> code[3] = {load("alpha-vs.bin"), load("alpha-ps.bin"), load("alpha-deep.bin")};
  for (auto &x : code) if (x.empty()) fail("shader files");
  auto make = [&](D3D12_HEAP_TYPE type, D3D12_RESOURCE_DESC d, D3D12_RESOURCE_STATES state, const D3D12_CLEAR_VALUE *clear) {
    D3D12_HEAP_PROPERTIES heap{}; heap.Type = type;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, state, clear, IID_PPV_ARGS(&r)));
    return r;
  };
  auto buffer = [&](UINT64 size, bool back) {
    D3D12_RESOURCE_DESC d{}; d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER; d.Width = size;
    d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return make(back ? D3D12_HEAP_TYPE_READBACK : D3D12_HEAP_TYPE_UPLOAD, d, back ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_GENERIC_READ, nullptr);
  };
  auto lights = buffer(64 * 16, false);
  float *l; OK(lights->Map(0, nullptr, (void **)&l));
  for (unsigned i = 0, n = 7; i < 256; ++i) { n = n * 1664525u + 1013904223u; l[i] = float(n >> 8) / 16777216.f; }
  lights->Unmap(0, nullptr);
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  ComPtr<ID3D12Fence> fence; OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  UINT64 serial = 0;

  for (const auto &c : cases) {
    const DXGI_FORMAT format = c.flags & Wide ? DXGI_FORMAT_R16G16B16A16_FLOAT : DXGI_FORMAT_R11G11B10_FLOAT, deep = DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
    const UINT samples = c.flags & FourSamples ? 4 : 1;
    D3D12_RESOURCE_DESC d{}; d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D; d.Width = width; d.Height = height;
    d.DepthOrArraySize = d.MipLevels = 1; d.Format = format; d.SampleDesc.Count = samples; d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    D3D12_CLEAR_VALUE cv{}; cv.Format = format; cv.Color[0] = .1f; cv.Color[1] = .2f; cv.Color[2] = .3f; cv.Color[3] = .4f;
    ComPtr<ID3D12Resource> image[3];
    for (int i = 0; i < 2; i++) image[i] = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_RENDER_TARGET, &cv);
    D3D12_CLEAR_VALUE cz{}; cz.Format = deep; cz.DepthStencil.Depth = .1f;
    d.Format = deep; d.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
    image[2] = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_DEPTH_WRITE, &cz);
    ComPtr<ID3D12DescriptorHeap> rtv, dsv;
    D3D12_DESCRIPTOR_HEAP_DESC h{}; h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = 2; OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&rtv)));
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 1; OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&dsv)));
    D3D12_CPU_DESCRIPTOR_HANDLE views[2] = {rtv->GetCPUDescriptorHandleForHeapStart(), rtv->GetCPUDescriptorHandleForHeapStart()}, z = dsv->GetCPUDescriptorHandleForHeapStart();
    views[1].ptr += device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    for (int i = 0; i < 2; i++) device->CreateRenderTargetView(image[i].Get(), nullptr, views[i]);
    device->CreateDepthStencilView(image[2].Get(), nullptr, z);

    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {code[0].data(), code[0].size()}; auto &ps = code[c.flags & OwnDepth ? 2 : 1]; g.PS = {ps.data(), ps.size()};
    g.BlendState.IndependentBlendEnable = !!(c.flags & SecondPremultiplied);
    for (int i = 0; i < 2; i++) {
      auto &t = g.BlendState.RenderTarget[i];
      const bool one = c.flags & Premultiplied || (i && c.flags & SecondPremultiplied);
      t.BlendEnable = TRUE; t.SrcBlend = one ? D3D12_BLEND_ONE : D3D12_BLEND_SRC_ALPHA; t.DestBlend = c.flags & Add ? D3D12_BLEND_ONE : D3D12_BLEND_INV_SRC_ALPHA;
      t.SrcBlendAlpha = D3D12_BLEND_ONE; t.DestBlendAlpha = D3D12_BLEND_INV_SRC_ALPHA; t.BlendOp = t.BlendOpAlpha = D3D12_BLEND_OP_ADD;
      t.RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL; g.RTVFormats[i] = format;
    }
    g.NumRenderTargets = 2; g.SampleMask = UINT_MAX; g.SampleDesc.Count = samples; g.DSVFormat = deep;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID; g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE; g.RasterizerState.DepthClipEnable = TRUE;
    auto &s = g.DepthStencilState;
    s.DepthEnable = TRUE; s.DepthFunc = D3D12_COMPARISON_FUNC_GREATER_EQUAL; s.DepthWriteMask = c.flags & DepthWrite ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    s.StencilEnable = !!(c.flags & StencilWrite); s.StencilReadMask = s.StencilWriteMask = 255;
    s.FrontFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_INCR, D3D12_COMPARISON_FUNC_ALWAYS}; s.BackFace = s.FrontFace;
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    ComPtr<ID3D12PipelineState> pipeline; OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&pipeline)));

    ComPtr<ID3D12QueryHeap> queries; D3D12_QUERY_HEAP_DESC hq{D3D12_QUERY_HEAP_TYPE_OCCLUSION, 1, 0}; OK(device->CreateQueryHeap(&hq, IID_PPV_ARGS(&queries)));
    auto seen = buffer(8, true);
    ComPtr<ID3D12CommandAllocator> alloc; OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)));
    ComPtr<ID3D12GraphicsCommandList> list; OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.Get(), nullptr, IID_PPV_ARGS(&list)));
    for (auto v : views) list->ClearRenderTargetView(v, cv.Color, 0, nullptr);
    list->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH | D3D12_CLEAR_FLAG_STENCIL, .1f, 0, 0, nullptr);
    list->OMSetRenderTargets(2, views, FALSE, &z);
    list->SetGraphicsRootSignature(root.Get());
    const D3D12_VIEWPORT port{0, 0, float(width), float(height), 0, 1}; const D3D12_RECT all{0, 0, LONG(width), LONG(height)};
    list->RSSetViewports(1, &port); list->RSSetScissorRects(1, &all); list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    list->SetGraphicsRootShaderResourceView(1, lights->GetGPUVirtualAddress()); list->SetPipelineState(pipeline.Get());
    list->BeginQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
    for (UINT i = 0; i < 3; i++) {
      struct { float ref; UINT base, turns; float gain; } k{c.flags & High ? .3f : 0.f, i * 17, 3, 1.5f};
      list->SetGraphicsRoot32BitConstants(0, 4, &k, 0);
      list->DrawInstanced(6, 40, 0, 0);
    }
    list->EndQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0);
    list->ResolveQueryData(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0, 1, seen.Get(), 0);
    // Both colors, resolved if they have several samples, then depth and stencil.
    ComPtr<ID3D12Resource> single[2], back[4]; UINT64 sizes[4]{}; UINT rows[4]{}; UINT64 bytes[4]{}; D3D12_PLACED_SUBRESOURCE_FOOTPRINT at[4]{};
    const int parts = samples > 1 ? 2 : 4;
    for (int i = 0; i < parts; i++) {
      ID3D12Resource *from = image[i < 2 ? i : 2].Get();
      D3D12_RESOURCE_BARRIER b{}; b.Transition = {from, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, i < 2 ? D3D12_RESOURCE_STATE_RENDER_TARGET : D3D12_RESOURCE_STATE_DEPTH_WRITE,
                                                  samples > 1 ? D3D12_RESOURCE_STATE_RESOLVE_SOURCE : D3D12_RESOURCE_STATE_COPY_SOURCE};
      if (i < 3) list->ResourceBarrier(1, &b);
      auto desc = from->GetDesc();
      if (samples > 1) {
        desc.SampleDesc.Count = 1; desc.Alignment = 0;
        single[i] = make(D3D12_HEAP_TYPE_DEFAULT, desc, D3D12_RESOURCE_STATE_RESOLVE_DEST, &cv);
        list->ResolveSubresource(single[i].Get(), 0, from, 0, format);
        from = single[i].Get();
        b.Transition = {from, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_RESOLVE_DEST, D3D12_RESOURCE_STATE_COPY_SOURCE};
        list->ResourceBarrier(1, &b);
      }
      device->GetCopyableFootprints(&desc, i == 3, 1, 0, &at[i], &rows[i], &bytes[i], &sizes[i]);
      back[i] = buffer(sizes[i], true);
      D3D12_TEXTURE_COPY_LOCATION to{}, src{}; to.pResource = back[i].Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; to.PlacedFootprint = at[i];
      src.pResource = from; src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; src.SubresourceIndex = i == 3;
      list->CopyTextureRegion(&to, 0, 0, 0, &src, nullptr);
    }
    OK(list->Close());
    ID3D12CommandList *run[] = {list.Get()}; queue->ExecuteCommandLists(1, run);
    OK(queue->Signal(fence.Get(), ++serial)); OK(fence->SetEventOnCompletion(serial, event));
    if (WaitForSingleObject(event, 30000)) fail("timeout");
    OK(device->GetDeviceRemovedReason());
    UINT64 hash[2] = {1469598103934665603ull, 1469598103934665603ull}, changed = 0;
    for (int i = 0; i < parts; i++) {
      const unsigned char *p; OK(back[i]->Map(0, nullptr, (void **)&p));
      for (UINT y = 0; y < rows[i]; y++) for (UINT64 x = 0; x < bytes[i]; x++) {
        const unsigned char v = p[y * SIZE_T(at[i].Footprint.RowPitch) + x];
        hash[i > 1] = (hash[i > 1] ^ v) * 1099511628211ull;
        changed += i < 2 && v != p[x % 4]; // Anything but the first pixel, which no sprite covers alone.
      }
      back[i]->Unmap(0, nullptr);
    }
    UINT64 *count; OK(seen->Map(0, nullptr, (void **)&count));
    std::printf("ALPHA12 %s %d %016llx %016llx %llu %llu\n", c.name, c.discards, (unsigned long long)hash[0], (unsigned long long)hash[1], (unsigned long long)*count, (unsigned long long)changed);
    seen->Unmap(0, nullptr);
  }
  std::puts("ALPHA12 end");
}
