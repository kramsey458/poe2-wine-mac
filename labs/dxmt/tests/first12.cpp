// SPDX-License-Identifier: LGPL-2.1-or-later
// An invented effect with its own depth, drawn through D3D12 in every kind of pass that the option of patch 78 tells apart.
// Offscreen. No assets or input. check78_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <functional>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "FIRST12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

constexpr UINT W = 320, H = 192, N = 64;
constexpr DXGI_FORMAT formats[]{DXGI_FORMAT_R11G11B10_FLOAT, DXGI_FORMAT_R32G32B32A32_FLOAT};
constexpr auto GE = D3D12_COMPARISON_FUNC_GREATER_EQUAL, LE = D3D12_COMPARISON_FUNC_LESS_EQUAL, ALWAYS = D3D12_COMPARISON_FUNC_ALWAYS;

static std::vector<char> load(const std::string &name) {
  std::vector<char> v;
  if (FILE *f = std::fopen(name.c_str(), "rb")) {
    v.resize(1 << 20);
    v.resize(std::fread(v.data(), 1, v.size(), f));
    std::fclose(f);
  }
  if (v.empty())
    fail(name.c_str());
  return v;
}
static DWORD WINAPI watchdog(void *) {
  Sleep(90000);
  fail("timeout");
}
struct Constants {
  float view[16], eye[4], turned, at, share;
  UINT seed;
};
struct Depth {
  ComPtr<ID3D12Resource> image;
  D3D12_CPU_DESCRIPTOR_HANDLE writes, reads;
  DXGI_FORMAT format;
};
enum Stencil { None, Keeps, Counts, Shows };

int main() {
  CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr);
  ComPtr<ID3D12Device> d;
  OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(&d)));
  ComPtr<ID3D12CommandQueue> queue;
  const D3D12_COMMAND_QUEUE_DESC qd{};
  OK(d->CreateCommandQueue(&qd, IID_PPV_ARGS(&queue)));
  ComPtr<ID3D12Fence> fence;
  OK(d->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
  UINT64 ticket = 0;

  // Every list keeps its allocator, since some are executed again.
  struct List {
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cmd;
    ID3D12GraphicsCommandList *operator->() const { return cmd.Get(); }
  };
  auto list = [&] {
    List l;
    OK(d->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&l.alloc)));
    OK(d->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, l.alloc.Get(), nullptr, IID_PPV_ARGS(&l.cmd)));
    return l;
  };
  auto run = [&](std::vector<ID3D12CommandList *> lists) {
    queue->ExecuteCommandLists(UINT(lists.size()), lists.data());
    OK(queue->Signal(fence.Get(), ++ticket));
    OK(fence->SetEventOnCompletion(ticket, nullptr));
    OK(d->GetDeviceRemovedReason());
  };
  auto finish = [&](List &l) {
    OK(l->Close());
    run({l.cmd.Get()});
  };

  auto resource = [&](D3D12_HEAP_TYPE type, D3D12_RESOURCE_DESC r, D3D12_RESOURCE_STATES state, const D3D12_CLEAR_VALUE *clear = nullptr) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type = type;
    r.MipLevels = r.SampleDesc.Count = 1;
    ComPtr<ID3D12Resource> out;
    OK(d->CreateCommittedResource(&h, D3D12_HEAP_FLAG_NONE, &r, state, clear, IID_PPV_ARGS(&out)));
    return out;
  };
  auto texture = [&](UINT w, UINT h, UINT16 layers, DXGI_FORMAT format, D3D12_RESOURCE_FLAGS flags, D3D12_RESOURCE_STATES state) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.Width = w; r.Height = h; r.DepthOrArraySize = layers; r.Format = format; r.Flags = flags;
    return resource(D3D12_HEAP_TYPE_DEFAULT, r, state);
  };
  auto buffer = [&](D3D12_HEAP_TYPE type, UINT64 bytes, D3D12_RESOURCE_STATES state) {
    D3D12_RESOURCE_DESC r{};
    r.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    r.Width = bytes; r.Height = r.DepthOrArraySize = 1; r.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return resource(type, r, state);
  };
  auto heap = [&](D3D12_DESCRIPTOR_HEAP_TYPE type, UINT count, bool visible) {
    const D3D12_DESCRIPTOR_HEAP_DESC h{type, count, visible ? D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE : D3D12_DESCRIPTOR_HEAP_FLAG_NONE, 0};
    ComPtr<ID3D12DescriptorHeap> out;
    OK(d->CreateDescriptorHeap(&h, IID_PPV_ARGS(&out)));
    return out;
  };
  auto barrier = [](List &l, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    l->ResourceBarrier(1, &b);
  };

  auto views = heap(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 1, true), colors = heap(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 2, false),
       depths = heap(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 32, false);
  UINT used_depths = 0;
  auto depth = [&](DXGI_FORMAT format, UINT16 layers = 1, bool hide = false, DXGI_FORMAT stored = DXGI_FORMAT_UNKNOWN) {
    Depth out;
    out.format = format;
    out.image = texture(W, H, layers, stored ? stored : format, D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL | (hide ? D3D12_RESOURCE_FLAG_DENY_SHADER_RESOURCE : D3D12_RESOURCE_FLAG_NONE),
                        D3D12_RESOURCE_STATE_DEPTH_WRITE);
    for (bool reads : {false, true}) {
      D3D12_DEPTH_STENCIL_VIEW_DESC v{};
      v.Format = format;
      v.ViewDimension = layers > 1 ? D3D12_DSV_DIMENSION_TEXTURE2DARRAY : D3D12_DSV_DIMENSION_TEXTURE2D;
      if (layers > 1)
        v.Texture2DArray = {0, 1, 1};
      v.Flags = reads ? D3D12_DSV_FLAG_READ_ONLY_DEPTH : D3D12_DSV_FLAG_NONE;
      auto at = depths->GetCPUDescriptorHandleForHeapStart();
      at.ptr += used_depths++ * d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
      d->CreateDepthStencilView(out.image.Get(), &v, at);
      (reads ? out.reads : out.writes) = at;
    }
    return out;
  };

  auto noise = texture(N, N, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST);
  auto upload = buffer(D3D12_HEAP_TYPE_UPLOAD, N * N * 16, D3D12_RESOURCE_STATE_GENERIC_READ);
  float *texel = nullptr;
  OK(upload->Map(0, nullptr, reinterpret_cast<void **>(&texel)));
  UINT seed = 48313;
  for (UINT i = 0; i < N * N * 4; ++i) {
    seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5;
    texel[i] = (seed >> 8) / 16777216.f;
  }
  upload->Unmap(0, nullptr);
  ComPtr<ID3D12Resource> image[2], back[2];
  D3D12_CPU_DESCRIPTOR_HANDLE rtv[2];
  const UINT pitch[2]{W * 4, W * 16}; // Multiples of 256.
  {
    auto l = list();
    D3D12_TEXTURE_COPY_LOCATION to{}, from{};
    to.pResource = noise.Get();
    from.pResource = upload.Get();
    from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    from.PlacedFootprint.Footprint = {DXGI_FORMAT_R32G32B32A32_FLOAT, N, N, 1, N * 16};
    l->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    barrier(l, noise.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
    finish(l);
  }
  d->CreateShaderResourceView(noise.Get(), nullptr, views->GetCPUDescriptorHandleForHeapStart());
  for (UINT i = 0; i < 2; ++i) {
    image[i] = texture(W, H, 1, formats[i], D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, D3D12_RESOURCE_STATE_RENDER_TARGET);
    back[i] = buffer(D3D12_HEAP_TYPE_READBACK, UINT64(pitch[i]) * H, D3D12_RESOURCE_STATE_COPY_DEST);
    rtv[i] = colors->GetCPUDescriptorHandleForHeapStart();
    rtv[i].ptr += i * d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    d->CreateRenderTargetView(image[i].Get(), nullptr, rtv[i]);
  }

  const D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 0, 0, 0};
  D3D12_ROOT_PARAMETER params[2]{};
  params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
  params[0].Constants = {0, 0, sizeof(Constants) / 4};
  params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
  params[1].DescriptorTable = {1, &range};
  const D3D12_ROOT_SIGNATURE_DESC rd{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
  ComPtr<ID3DBlob> blob;
  OK(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, nullptr));
  ComPtr<ID3D12RootSignature> root;
  OK(d->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
  const std::vector<char> vs = load("first12-vs.bin"), effect = load("first12-ps.bin"), fill = load("first12-fill.bin"), reveal = load("first12-reveal.bin");
  auto pipeline = [&](const std::vector<char> &ps, D3D12_COMPARISON_FUNC func, bool writes, DXGI_FORMAT format, Stencil stencil = None, bool blind = false, INT bias = 0) {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature = root.Get();
    p.VS = {vs.data(), vs.size()};
    p.PS = {ps.data(), ps.size()};
    for (auto &target : p.BlendState.RenderTarget)
      target = {TRUE, FALSE, D3D12_BLEND_SRC_ALPHA, D3D12_BLEND_INV_SRC_ALPHA, D3D12_BLEND_OP_ADD, D3D12_BLEND_ZERO, D3D12_BLEND_ONE, D3D12_BLEND_OP_ADD,
                D3D12_LOGIC_OP_NOOP, UINT8(blind ? 0 : D3D12_COLOR_WRITE_ENABLE_ALL)};
    p.SampleMask = ~0u;
    p.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    p.RasterizerState.DepthClipEnable = TRUE;
    p.RasterizerState.DepthBias = bias;
    p.RasterizerState.SlopeScaledDepthBias = bias / 1e5f;
    p.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    if (&ps != &fill || blind) {
      p.NumRenderTargets = 2;
      p.RTVFormats[0] = formats[0];
      p.RTVFormats[1] = formats[1];
    }
    p.DSVFormat = format;
    p.SampleDesc.Count = 1;
    auto &z = p.DepthStencilState;
    z.DepthEnable = TRUE;
    z.DepthWriteMask = writes ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    z.DepthFunc = func;
    z.StencilEnable = stencil != None;
    z.StencilReadMask = z.StencilWriteMask = 0xff;
    z.FrontFace = {D3D12_STENCIL_OP_KEEP, stencil == Counts ? D3D12_STENCIL_OP_INCR_SAT : D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP,
                   stencil == Shows ? D3D12_COMPARISON_FUNC_NOT_EQUAL : ALWAYS};
    z.BackFace = z.FrontFace;
    ComPtr<ID3D12PipelineState> out;
    OK(d->CreateGraphicsPipelineState(&p, IID_PPV_ARGS(&out)));
    return out;
  };

  // An eye far from the origin, a near plane at 10 and no far plane. Its depth is 10 / distance.
  Constants base{};
  const float eye[]{41234.5f, -28765.25f, 1510.75f}, look[]{.9529f, .1906f, -.2358f};
  for (UINT k = 0; k < 3; ++k) {
    base.view[12 + k] = look[k];
    base.view[15] -= look[k] * eye[k];
    base.eye[k] = eye[k];
  }
  base.view[11] = 10;
  auto begin = [&](List &l, const Depth *z, D3D12_CPU_DESCRIPTOR_HANDLE view, bool targets, const Constants &c, float far_end = 1) {
    ID3D12DescriptorHeap *heaps[]{views.Get()};
    const D3D12_VIEWPORT area{0, 0, W, H, 0, far_end};
    const D3D12_RECT all{0, 0, W, H};
    l->OMSetRenderTargets(targets ? 2 : 0, targets ? rtv : nullptr, FALSE, z ? &view : nullptr);
    l->RSSetViewports(1, &area);
    l->RSSetScissorRects(1, &all);
    l->SetGraphicsRootSignature(root.Get());
    l->SetDescriptorHeaps(1, heaps);
    l->SetGraphicsRootDescriptorTable(1, views->GetGPUDescriptorHandleForHeapStart());
    l->SetGraphicsRoot32BitConstants(0, sizeof(c) / 4, &c, 0);
    l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
  };
  auto draw = [&](List &l, ID3D12PipelineState *p, UINT layers = 1) {
    l->SetPipelineState(p);
    l->DrawInstanced(3, layers, 0, 0);
  };
  // The depth buffer in front of a case, in a pass of its own. level < 0: everything it can hold.
  auto prepare = [&](List &l, const Depth &z, float level, const Constants &c, ID3D12PipelineState *p) {
    auto mine = c;
    mine.at = level;
    mine.share = level < 0 ? 0 : 2;
    begin(l, &z, z.writes, false, mine);
    draw(l, p);
  };
  auto clear = [&](List &l) {
    for (UINT i = 0; i < 2; ++i) {
      const float black[4]{};
      l->ClearRenderTargetView(rtv[i], black, 0, nullptr);
    }
  };
  auto report = [&](const char *name, UINT64 more = 0) {
    auto l = list();
    for (UINT i = 0; i < 2; ++i) {
      barrier(l, image[i].Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
      D3D12_TEXTURE_COPY_LOCATION out{}, in{};
      in.pResource = image[i].Get();
      out.pResource = back[i].Get();
      out.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
      out.PlacedFootprint.Footprint = {formats[i], W, H, 1, pitch[i]};
      l->CopyTextureRegion(&out, 0, 0, 0, &in, nullptr);
      barrier(l, image[i].Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
    }
    finish(l);
    UINT64 hash = 1469598103934665603ull ^ more;
    UINT lit = 0;
    for (UINT i = 0; i < 2; ++i) {
      const UINT *data = nullptr;
      OK(back[i]->Map(0, nullptr, reinterpret_cast<void **>(const_cast<UINT **>(&data))));
      for (UINT k = 0; k < pitch[i] / 4 * H; ++k)
        hash = (hash ^ data[k]) * 1099511628211ull;
      if (!i)
        lit = UINT(std::count_if(data, data + W * H, [](UINT v) { return v != 0; }));
      back[i]->Unmap(0, nullptr);
    }
    std::printf("FIRST12 case %s hash %016llx lit %u of %u\n", name, (unsigned long long)hash, lit, W * H);
  };

  constexpr auto D32 = DXGI_FORMAT_D32_FLOAT, D32S8 = DXGI_FORMAT_D32_FLOAT_S8X24_UINT, D16 = DXGI_FORMAT_D16_UNORM;
  auto usual = [&](DXGI_FORMAT f) { return pipeline(effect, GE, false, f); };
  const auto any = depth(D32), both = depth(D32S8);
  const auto any_fill = pipeline(fill, ALWAYS, true, D32), both_fill = pipeline(fill, ALWAYS, true, D32S8);
  const auto any_draw = usual(D32), both_draw = usual(D32S8);
  const auto away = pipeline(fill, ALWAYS, true, D32, None, true); // Within the pass of the effect, without colors.
  const auto writer = pipeline(effect, GE, true, D32), counter = pipeline(effect, GE, false, D32S8, Counts);
  const auto show = pipeline(reveal, GE, false, D32), show_stencil = pipeline(reveal, ALWAYS, false, D32S8, Shows);
  auto simple = [&](const char *name, const Depth &z, ID3D12PipelineState *p, ID3D12PipelineState *filler, bool reads, const Constants &c, float far_end = 1) {
    auto l = list();
    prepare(l, z, -1, c, filler);
    clear(l);
    begin(l, &z, reads ? z.reads : z.writes, true, c, far_end);
    draw(l, p, 3);
    finish(l);
    report(name);
  };

  // Passes that the option may use. Then those in which it must do nothing.
  simple("read-only", any, any_draw.Get(), any_fill.Get(), true, base);
  simple("writable", any, any_draw.Get(), any_fill.Get(), false, base);
  auto holes = base;
  holes.share = .4f;
  holes.seed = 7;
  simple("with-stencil", both, both_draw.Get(), both_fill.Get(), true, holes);
  simple("stencil-kept", both, pipeline(effect, GE, false, D32S8, Keeps).Get(), both_fill.Get(), false, base);
  auto turned = base;
  turned.turned = 1;
  simple("less", any, pipeline(effect, LE, false, D32).Get(), any_fill.Get(), true, turned);
  { // The same closed list again, with another depth buffer in between.
    auto one = list(), again = list(), two = list();
    prepare(one, any, -1, base, any_fill.Get());
    clear(one);
    auto other = base;
    other.seed = 21;
    prepare(two, any, -1, other, any_fill.Get());
    begin(again, &any, any.writes, true, base);
    draw(again, any_draw.Get(), 2);
    for (auto *l : {&one, &again, &two})
      OK((*l)->Close());
    run({one.cmd.Get(), again.cmd.Get()});
    run({two.cmd.Get(), again.cmd.Get()});
    report("list-again");
  }
  D3D12_INDIRECT_ARGUMENT_DESC a{};
  a.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
  const D3D12_COMMAND_SIGNATURE_DESC sd{sizeof(D3D12_DRAW_ARGUMENTS), 1, &a, 0};
  ComPtr<ID3D12CommandSignature> signature;
  OK(d->CreateCommandSignature(&sd, nullptr, IID_PPV_ARGS(&signature)));
  auto args = buffer(D3D12_HEAP_TYPE_UPLOAD, 256, D3D12_RESOURCE_STATE_GENERIC_READ);
  D3D12_DRAW_ARGUMENTS *data = nullptr;
  OK(args->Map(0, nullptr, reinterpret_cast<void **>(&data)));
  *data = {3, 2, 0, 0};
  args->Unmap(0, nullptr);
  { // A direct draw and an indirect one in one pass. Only the first may leave early.
    auto l = list();
    prepare(l, any, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.reads, true, base);
    draw(l, any_draw.Get());
    l->ExecuteIndirect(signature.Get(), 1, args.Get(), 0, nullptr, 0);
    draw(l, any_draw.Get());
    finish(l);
    report("indirect");
  }
  { // Old walls everywhere, then a clear at the start of the pass.
    auto l = list();
    prepare(l, any, 1, base, any_fill.Get());
    clear(l);
    l->ClearDepthStencilView(any.writes, D3D12_CLEAR_FLAG_DEPTH, 0, 0, 0, nullptr);
    begin(l, &any, any.writes, true, base);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("cleared");
  }
  { // Old walls everywhere, then a draw in the same pass takes them away.
    auto l = list();
    prepare(l, any, 1, base, any_fill.Get());
    clear(l);
    auto none = base;
    none.at = 0;
    none.share = 2;
    begin(l, &any, any.writes, true, none);
    draw(l, away.Get());
    l->SetGraphicsRoot32BitConstants(0, sizeof(base) / 4, &base, 0);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("moved-away");
  }
  { // The same across two lists of one submission, which the driver may join to one pass.
    auto one = list(), two = list();
    prepare(one, any, 1, base, any_fill.Get());
    clear(one);
    begin(one, &any, any.writes, true, base);
    draw(one, any_draw.Get());
    auto none = base;
    none.at = 0;
    none.share = 2;
    begin(two, &any, any.writes, true, none);
    draw(two, away.Get());
    two->SetGraphicsRoot32BitConstants(0, sizeof(base) / 4, &base, 0);
    draw(two, any_draw.Get(), 2);
    OK(one->Close());
    OK(two->Close());
    run({one.cmd.Get(), two.cmd.Get()});
    report("two-lists");
  }
  { // A clear of a part between two draws is a pass of the driver.
    auto l = list();
    prepare(l, any, 1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.writes, true, base);
    draw(l, any_draw.Get());
    const D3D12_RECT half{0, 0, W / 2, H};
    l->ClearDepthStencilView(any.writes, D3D12_CLEAR_FLAG_DEPTH, 0, 0, 1, &half);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("half-cleared");
  }
  { // The effect writes its depth, and a last draw shows what it left.
    auto l = list();
    prepare(l, any, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.writes, true, base);
    draw(l, writer.Get(), 3);
    auto level = base;
    level.at = .008f;
    l->SetGraphicsRoot32BitConstants(0, sizeof(level) / 4, &level, 0);
    draw(l, show.Get());
    finish(l);
    report("writes-depth");
  }
  { // The stencil counts what the depth test drops, and a last draw shows it.
    auto l = list();
    prepare(l, both, -1, base, both_fill.Get());
    clear(l);
    l->ClearDepthStencilView(both.writes, D3D12_CLEAR_FLAG_STENCIL, 0, 0, 0, nullptr);
    begin(l, &both, both.writes, true, base);
    draw(l, counter.Get(), 2);
    draw(l, show_stencil.Get());
    finish(l);
    report("stencil-counts");
  }
  simple("half-range", any, any_draw.Get(), any_fill.Get(), true, base, .005f);
  simple("array", depth(D32, 2), any_draw.Get(), any_fill.Get(), true, base);
  simple("denied", depth(D32, 1, true), any_draw.Get(), any_fill.Get(), true, base);
  simple("16-bit", depth(D16), usual(D16).Get(), pipeline(fill, ALWAYS, true, D16).Get(), true, base);

  // A bias moves the tested depth, but not one that the shader writes.
  simple("bias-nearer", any, pipeline(effect, GE, false, D32, None, false, 1000000).Get(), any_fill.Get(), true, base);
  simple("bias-away", any, pipeline(effect, GE, false, D32, None, false, -1000000).Get(), any_fill.Get(), true, base);
  simple("bias-less-away", any, pipeline(effect, LE, false, D32, None, false, 1000000).Get(), any_fill.Get(), true, turned);
  simple("bias-less-nearer", any, pipeline(effect, LE, false, D32, None, false, -1000000).Get(), any_fill.Get(), true, turned);
  simple("typeless", depth(D32, 1, false, DXGI_FORMAT_R32_TYPELESS), any_draw.Get(), any_fill.Get(), true, base);
  simple("typeless-stencil", depth(D32S8, 1, false, DXGI_FORMAT_R32G8X24_TYPELESS), both_draw.Get(), both_fill.Get(), false, base);
  auto none = base;
  none.at = 0;
  none.share = 2;
  { // Two viewports, one, another range of depths, a part, and the other direction of the test, all in one pass.
    const D3D12_VIEWPORT area[]{{0, 0, W, H, 0, 1}, {0, 0, W, H, 0, 1}}, low{0, 0, W, H, 0, .005f}, part{13, 7, W / 2, H / 2, 0, 1};
    const D3D12_RECT all[]{{0, 0, W, H}, {0, 0, W, H}};
    const auto less_draw = pipeline(effect, LE, false, D32);
    auto l = list();
    prepare(l, any, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.reads, true, base);
    l->RSSetViewports(2, area);
    l->RSSetScissorRects(2, all);
    draw(l, any_draw.Get());
    l->RSSetViewports(1, area);
    l->DrawInstanced(3, 1, 0, 1);
    l->RSSetViewports(1, &low);
    l->DrawInstanced(3, 1, 0, 2);
    l->RSSetViewports(1, &part);
    l->DrawInstanced(3, 1, 0, 3);
    l->RSSetViewports(1, area);
    draw(l, less_draw.Get());
    draw(l, any_draw.Get());
    finish(l);
    report("viewports");
  }
  { // Old walls everywhere. An indirect draw in the same pass takes them away, between two direct ones.
    auto l = list();
    prepare(l, any, 1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.writes, true, base);
    draw(l, any_draw.Get());
    l->SetGraphicsRoot32BitConstants(0, sizeof(none) / 4, &none, 0);
    l->SetPipelineState(away.Get());
    l->ExecuteIndirect(signature.Get(), 1, args.Get(), 0, nullptr, 0);
    l->SetGraphicsRoot32BitConstants(0, sizeof(base) / 4, &base, 0);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("indirect-writes");
  }
  { // Indirect draws come first and in between. The binding of the pass must survive them.
    auto l = list();
    prepare(l, any, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.reads, true, base);
    for (UINT k = 0; k < 4; ++k) {
      l->SetPipelineState(any_draw.Get());
      l->ExecuteIndirect(signature.Get(), 1, args.Get(), 0, nullptr, 0);
      l->DrawInstanced(3, 1, 0, k);
    }
    finish(l);
    report("indirect-first");
  }
  { // The effect behind walls, then a copy replaces the depth buffer, then the effect again.
    const auto fresh = depth(D32);
    auto l = list();
    prepare(l, any, 1, base, any_fill.Get());
    prepare(l, fresh, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.writes, true, base);
    draw(l, any_draw.Get());
    barrier(l, any.image.Get(), D3D12_RESOURCE_STATE_DEPTH_WRITE, D3D12_RESOURCE_STATE_COPY_DEST);
    barrier(l, fresh.image.Get(), D3D12_RESOURCE_STATE_DEPTH_WRITE, D3D12_RESOURCE_STATE_COPY_SOURCE);
    l->CopyResource(any.image.Get(), fresh.image.Get());
    barrier(l, any.image.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    begin(l, &any, any.writes, true, base);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("copied");
  }
  { // No depth buffer at all.
    auto l = list();
    clear(l);
    begin(l, nullptr, {}, true, base);
    draw(l, any_draw.Get(), 2);
    finish(l);
    report("no-depth");
  }
  { // The number of samples that pass is part of the result.
    ComPtr<ID3D12QueryHeap> queries;
    const D3D12_QUERY_HEAP_DESC hd{D3D12_QUERY_HEAP_TYPE_OCCLUSION, 2, 0};
    OK(d->CreateQueryHeap(&hd, IID_PPV_ARGS(&queries)));
    auto result = buffer(D3D12_HEAP_TYPE_READBACK, 256, D3D12_RESOURCE_STATE_COPY_DEST);
    auto l = list();
    prepare(l, any, -1, base, any_fill.Get());
    clear(l);
    begin(l, &any, any.reads, true, holes);
    for (UINT k = 0; k < 2; ++k) {
      l->BeginQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, k);
      draw(l, any_draw.Get(), 1 + 3 * k);
      l->EndQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, k);
    }
    l->ResolveQueryData(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0, 2, result.Get(), 0);
    finish(l);
    const UINT64 *got = nullptr;
    OK(result->Map(0, nullptr, reinterpret_cast<void **>(const_cast<UINT64 **>(&got))));
    std::printf("FIRST12 samples %llu %llu\n", (unsigned long long)got[0], (unsigned long long)got[1]);
    const UINT64 passed = got[0] * 1000003 + got[1];
    result->Unmap(0, nullptr);
    report("query", passed);
  }
  { // The depth buffer changes in front of every pass, in one list. A late read would show an older one.
    auto l = list();
    clear(l);
    for (UINT k = 0; k < 24; ++k) {
      auto c = base;
      c.seed = 3 + 5 * k;
      c.share = .5f;
      prepare(l, any, k % 5 == 4 ? 1 : -1, c, any_fill.Get());
      begin(l, &any, k & 1 ? any.writes : any.reads, true, c);
      draw(l, any_draw.Get(), 2);
    }
    finish(l);
    report("alternating");
  }
  { // The same in 24 submissions of two lists without a wait.
    std::vector<List> keep;
    for (UINT k = 0; k < 24; ++k) {
      auto c = base;
      c.seed = 11 + 7 * k;
      c.share = .5f;
      auto one = list(), two = list();
      if (!k)
        clear(one);
      prepare(one, any, k % 5 == 4 ? 1 : -1, c, any_fill.Get());
      begin(two, &any, k & 1 ? any.writes : any.reads, true, c);
      draw(two, any_draw.Get(), 2);
      OK(one->Close());
      OK(two->Close());
      ID3D12CommandList *lists[]{one.cmd.Get(), two.cmd.Get()};
      queue->ExecuteCommandLists(2, lists);
      keep.push_back(one);
      keep.push_back(two);
    }
    run({});
    report("submissions");
  }

  // The time of many layers behind a wall and in front of nothing.
  for (float level : {1.f, 0.f}) {
    std::vector<double> times;
    for (UINT k = 0; k < 8; ++k) {
      auto a = list(), b = list();
      prepare(a, any, level, base, any_fill.Get());
      finish(a);
      begin(b, &any, any.reads, true, base);
      draw(b, any_draw.Get(), 2000);
      LARGE_INTEGER from, to, rate;
      QueryPerformanceCounter(&from);
      finish(b);
      QueryPerformanceCounter(&to);
      QueryPerformanceFrequency(&rate);
      times.push_back(double(to.QuadPart - from.QuadPart) * 1e6 / double(rate.QuadPart));
    }
    std::sort(times.begin(), times.end());
    std::printf("FIRST12 time %s %.0f us\n", level ? "hidden" : "visible", times[2]);
  }
  std::printf("FIRST12 end\n");
  std::fflush(stdout);
  return 0;
}
