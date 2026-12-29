// SPDX-License-Identifier: LGPL-2.1-or-later
// One still scene, presented many times, for patch 82. The renderer changes the version of the pipelines every few frames, and nobody may see it.
// Each pass reaches the queue in another way: recorded for this frame, recorded once and run again, recorded on another thread long before,
// with indirect draws, with a pipeline that an earlier pass had set, and as two lists in one tile pass. The last two have a wall in front of
// one half and a pixel shader with its own depth, drawn directly and indirectly. Offscreen. The window is never shown.
// versions12.exe FRAMES PIPELINES. check82_wine.py builds and runs it.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define WIDL_EXPLICIT_AGGREGATE_RETURNS
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_5.h>
#include <wrl/client.h>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "VERSIONS12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

enum Pass { Direct, Again, Early, Indirect, IndirectRoot, Inherited, Joined, Mixed, Hidden, HiddenIndirect, Passes };
constexpr UINT Height = 256, Slots = 3, Ahead = 13, Ring = Ahead + 1, Sprites = 24;
constexpr auto Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
static UINT width(UINT pass) { return 256 + 16 * pass; } // so that a recording can tell them apart
struct Constants { float limit, gain; UINT base; float unused; };
constexpr Constants keeps{0, .7f, 5, 0}, drops{.05f, .4f, 31, 0};

static DWORD WINAPI watchdog(void *) {
  Sleep(75000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
static double seconds() {
  LARGE_INTEGER f, t;
  QueryPerformanceFrequency(&f);
  QueryPerformanceCounter(&t);
  return double(t.QuadPart) / double(f.QuadPart);
}
static std::vector<char> load(const char *name) {
  std::vector<char> v(1 << 20);
  std::FILE *f = std::fopen((std::string("versions12-") + name + ".bin").c_str(), "rb");
  if (!f) fail(name);
  v.resize(std::fread(v.data(), 1, v.size(), f));
  std::fclose(f);
  return v;
}

struct Recorder {
  ComPtr<ID3D12CommandAllocator> alloc;
  ComPtr<ID3D12GraphicsCommandList> list;
};

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12DescriptorHeap> colors, views, depths;
  ComPtr<ID3D12Resource> target[Passes], wall[2], lights, fades, args, back;
  ComPtr<ID3D12PipelineState> fade, wide, plain, deep;
  ComPtr<ID3D12CommandSignature> draw, draw_root;
  std::vector<char> code[6];
  D3D12_PLACED_SUBRESOURCE_FOOTPRINT at[Passes]{};
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT64 serial = 0;
  UINT step = 0;

  D3D12_CPU_DESCRIPTOR_HANDLE view(UINT i) {
    auto h = colors->GetCPUDescriptorHandleForHeapStart();
    h.ptr += i * step;
    return h;
  }
  D3D12_CPU_DESCRIPTOR_HANDLE depth(UINT pass) {
    auto h = depths->GetCPUDescriptorHandleForHeapStart();
    h.ptr += (pass - Hidden) * device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_DSV);
    return h;
  }
  ComPtr<ID3D12Resource> make(D3D12_HEAP_TYPE type, const D3D12_RESOURCE_DESC &d, D3D12_RESOURCE_STATES state) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
    return r;
  }
  ComPtr<ID3D12Resource> buffer(UINT64 size, D3D12_HEAP_TYPE type) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = size; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return make(type, d, type == D3D12_HEAP_TYPE_READBACK ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_GENERIC_READ);
  }
  template <class T> void write(ID3D12Resource *r, const std::vector<T> &data) {
    void *p;
    OK(r->Map(0, nullptr, &p));
    std::memcpy(p, data.data(), data.size() * sizeof(T));
    r->Unmap(0, nullptr);
  }
  Recorder recorder(bool open = false) {
    Recorder r;
    OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&r.alloc)));
    OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, r.alloc.Get(), nullptr, IID_PPV_ARGS(&r.list)));
    if (!open) OK(r.list->Close());
    return r;
  }
  void wait() {
    OK(queue->Signal(fence.Get(), ++serial));
    OK(fence->SetEventOnCompletion(serial, event));
    if (WaitForSingleObject(event, 20000)) fail("timeout");
    OK(device->GetDeviceRemovedReason());
  }
  static void turn(ID3D12GraphicsCommandList *l, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    l->ResourceBarrier(1, &b);
  }

  // The number makes otherwise equal pipelines distinct.
  ComPtr<ID3D12PipelineState> pipeline(unsigned vs, unsigned ps, bool blend, unsigned number = 0) {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {code[vs].data(), code[vs].size()};
    g.PS = {code[ps].data(), code[ps].size()};
    auto &t = g.BlendState.RenderTarget[0];
    t.BlendEnable = blend;
    t.SrcBlend = blend ? D3D12_BLEND_SRC_ALPHA : D3D12_BLEND_ONE;
    t.DestBlend = !blend ? D3D12_BLEND_ZERO : number & 8 ? D3D12_BLEND_ONE : D3D12_BLEND_INV_SRC_ALPHA;
    t.SrcBlendAlpha = number & 16 ? D3D12_BLEND_SRC_ALPHA : D3D12_BLEND_ONE;
    t.DestBlendAlpha = blend ? D3D12_BLEND_INV_SRC_ALPHA : D3D12_BLEND_ZERO;
    t.BlendOp = t.BlendOpAlpha = D3D12_BLEND_OP_ADD;
    t.RenderTargetWriteMask = UINT8(D3D12_COLOR_WRITE_ENABLE_ALL & ~(number & 7));
    static const DXGI_FORMAT formats[] = {Format, DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_R32G32B32A32_FLOAT, DXGI_FORMAT_R10G10B10A2_UNORM};
    g.RTVFormats[0] = formats[number >> 5 & 3];
    g.NumRenderTargets = 1;
    g.SampleMask = UINT_MAX;
    g.SampleDesc.Count = 1;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    if (ps == 5) {
      g.DSVFormat = DXGI_FORMAT_D32_FLOAT;
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_LESS;
    }
    ComPtr<ID3D12PipelineState> p;
    OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&p)));
    return p;
  }

  void start() {
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    static const char *const names[] = {"vs_fade", "ps_fade", "ps_wide", "vs_plain", "ps_plain", "ps_deep"};
    for (unsigned i = 0; i < 6; ++i) code[i] = load(names[i]);
    D3D12_DESCRIPTOR_RANGE range{D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 1, 1, 0, 0};
    D3D12_ROOT_PARAMETER p[3]{};
    p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p[0].Constants.Num32BitValues = 4;
    p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_SRV;
    p[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    p[2].DescriptorTable = {1, &range};
    D3D12_ROOT_SIGNATURE_DESC r{3, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    fade = pipeline(0, 1, true);
    wide = pipeline(0, 2, false);
    plain = pipeline(3, 4, false);
    deep = pipeline(0, 5, true);

    D3D12_INDIRECT_ARGUMENT_DESC a[2]{};
    a[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    D3D12_COMMAND_SIGNATURE_DESC s{sizeof(D3D12_DRAW_ARGUMENTS), 1, a, 0};
    OK(device->CreateCommandSignature(&s, nullptr, IID_PPV_ARGS(&draw)));
    a[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT;
    a[0].Constant = {0, 0, 4};
    a[1].Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    s = {sizeof(Constants) + sizeof(D3D12_DRAW_ARGUMENTS), 2, a, 0};
    OK(device->CreateCommandSignature(&s, root.Get(), IID_PPV_ARGS(&draw_root)));

    // Two plain draws, then two that bring their constants.
    struct Rooted { Constants c; D3D12_DRAW_ARGUMENTS d; };
    const D3D12_DRAW_ARGUMENTS one{6, Sprites, 0, 0};
    std::vector<char> bytes(2 * sizeof(one) + 2 * sizeof(Rooted));
    std::memcpy(bytes.data(), &one, sizeof(one));
    std::memcpy(bytes.data() + sizeof(one), &one, sizeof(one));
    const Rooted two[] = {{keeps, one}, {drops, one}};
    std::memcpy(bytes.data() + 2 * sizeof(one), two, sizeof(two));
    args = buffer(bytes.size(), D3D12_HEAP_TYPE_UPLOAD);
    write(args.Get(), bytes);

    unsigned n = 7;
    auto next = [&] { n = n * 1664525u + 1013904223u; return float(n >> 8) / 16777216.f; };
    std::vector<float> values(64 * 4);
    for (auto &v : values) v = next();
    lights = buffer(values.size() * 4, D3D12_HEAP_TYPE_UPLOAD);
    write(lights.Get(), values);

    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = Passes + Slots;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&colors)));
    step = device->GetDescriptorHandleIncrementSize(h.Type);
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV; h.NumDescriptors = 1; h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&views)));

    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Width = d.Height = 16; d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
    fades = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_COPY_DEST);
    device->CreateShaderResourceView(fades.Get(), nullptr, views->GetCPUDescriptorHandleForHeapStart());
    std::vector<float> texels(16 * 16 * 4);
    for (auto &v : texels) v = next();
    auto upload = buffer(texels.size() * 4, D3D12_HEAP_TYPE_UPLOAD); // rows of 256 bytes, as a copy wants them
    write(upload.Get(), texels);
    auto once = recorder(true);
    D3D12_TEXTURE_COPY_LOCATION to{}, from{};
    to.pResource = fades.Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    from.pResource = upload.Get(); from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    from.PlacedFootprint.Footprint = {d.Format, 16, 16, 1, 256};
    once.list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
    turn(once.list.Get(), fades.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_ALL_SHADER_RESOURCE);
    h = {};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 2;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&depths)));
    for (UINT i = Hidden; i <= HiddenIndirect; ++i) { // Written once. All frames only test against it.
      auto w = d;
      w.Width = width(i); w.Height = Height; w.Format = DXGI_FORMAT_D32_FLOAT; w.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
      wall[i - Hidden] = make(D3D12_HEAP_TYPE_DEFAULT, w, D3D12_RESOURCE_STATE_DEPTH_WRITE);
      device->CreateDepthStencilView(wall[i - Hidden].Get(), nullptr, depth(i));
      const D3D12_RECT half{0, 0, LONG(width(i) / 2), LONG(Height)};
      once.list->ClearDepthStencilView(depth(i), D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
      once.list->ClearDepthStencilView(depth(i), D3D12_CLEAR_FLAG_DEPTH, .3f, 0, 1, &half);
    }
    OK(once.list->Close());
    ID3D12CommandList *l[] = {once.list.Get()};
    queue->ExecuteCommandLists(1, l);
    wait();

    UINT64 total = 0;
    d.Format = Format; d.Height = Height; d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    for (UINT i = 0; i < Passes; ++i) {
      d.Width = width(i);
      target[i] = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_RENDER_TARGET);
      device->CreateRenderTargetView(target[i].Get(), nullptr, view(i));
      UINT64 size;
      device->GetCopyableFootprints(&d, 0, 1, total, &at[i], nullptr, nullptr, &size);
      total = (at[i].Offset + size + 511) & ~511ull;
    }
    back = buffer(total, D3D12_HEAP_TYPE_READBACK);
  }

  void setup(ID3D12GraphicsCommandList *l) {
    l->SetGraphicsRootSignature(root.Get());
    ID3D12DescriptorHeap *heaps[] = {views.Get()};
    l->SetDescriptorHeaps(1, heaps);
    l->SetGraphicsRootShaderResourceView(1, lights->GetGPUVirtualAddress());
    l->SetGraphicsRootDescriptorTable(2, views->GetGPUDescriptorHandleForHeapStart());
    l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
  }
  void begin(ID3D12GraphicsCommandList *l, UINT pass, bool clear = true) {
    const auto v = view(pass);
    const float grey[] = {.2f, .3f, .4f, .5f};
    if (clear) l->ClearRenderTargetView(v, grey, 0, nullptr);
    const auto z = pass >= Hidden ? depth(pass) : D3D12_CPU_DESCRIPTOR_HANDLE{};
    l->OMSetRenderTargets(1, &v, FALSE, pass >= Hidden ? &z : nullptr);
    const D3D12_VIEWPORT port{0, 0, float(width(pass)), float(Height), 0, 1};
    const D3D12_RECT all{0, 0, LONG(width(pass)), LONG(Height)};
    l->RSSetViewports(1, &port);
    l->RSSetScissorRects(1, &all);
  }
  static void sprites(ID3D12GraphicsCommandList *l, const Constants &c) {
    l->SetGraphicsRoot32BitConstants(0, 4, &c, 0);
    l->DrawInstanced(6, Sprites, 0, 0);
  }
  // A whole pass in a list of its own.
  void single(const Recorder &r, UINT pass) {
    OK(r.alloc->Reset());
    OK(r.list->Reset(r.alloc.Get(), fade.Get()));
    auto *l = r.list.Get();
    setup(l);
    begin(l, pass);
    sprites(l, keeps);
    sprites(l, drops);
    OK(l->Close());
  }
  void direct(const Recorder &r) {
    OK(r.alloc->Reset());
    OK(r.list->Reset(r.alloc.Get(), nullptr));
    auto *l = r.list.Get();
    setup(l);
    l->SetPipelineState(fade.Get()); // The next four passes all use it.
    begin(l, Direct);
    sprites(l, keeps);
    sprites(l, drops);
    begin(l, Indirect);
    for (UINT i = 0; i < 2; ++i) {
      l->SetGraphicsRoot32BitConstants(0, 4, i ? &drops : &keeps, 0);
      l->ExecuteIndirect(draw.Get(), 1, args.Get(), i * sizeof(D3D12_DRAW_ARGUMENTS), nullptr, 0);
    }
    begin(l, IndirectRoot);
    l->ExecuteIndirect(draw_root.Get(), 2, args.Get(), 2 * sizeof(D3D12_DRAW_ARGUMENTS), nullptr, 0);
    begin(l, Inherited);
    sprites(l, keeps);
    sprites(l, drops);
    begin(l, Mixed);
    l->SetPipelineState(plain.Get());
    sprites(l, drops);
    l->SetPipelineState(fade.Get());
    sprites(l, keeps);
    l->SetPipelineState(wide.Get());
    sprites(l, {0, 0, 40, 0});
    l->SetPipelineState(fade.Get());
    sprites(l, drops);
    begin(l, Hidden);
    l->SetPipelineState(deep.Get());
    sprites(l, keeps);
    sprites(l, drops);
    begin(l, HiddenIndirect);
    l->ExecuteIndirect(draw_root.Get(), 2, args.Get(), 2 * sizeof(D3D12_DRAW_ARGUMENTS), nullptr, 0);
    OK(l->Close());
  }
  void joined(const Recorder &r, bool second) {
    OK(r.alloc->Reset());
    OK(r.list->Reset(r.alloc.Get(), fade.Get()));
    setup(r.list.Get());
    begin(r.list.Get(), Joined, !second);
    sprites(r.list.Get(), second ? drops : keeps);
    OK(r.list->Close());
  }
  void read(UINT64 (&hash)[Passes], UINT (&painted)[Passes]) {
    const unsigned char *bytes;
    OK(back->Map(0, nullptr, (void **)&bytes));
    for (UINT i = 0; i < Passes; ++i) {
      hash[i] = 1469598103934665603ull;
      painted[i] = 0;
      const UINT64 empty = *(const UINT64 *)(bytes + at[i].Offset);
      for (UINT y = 0; y < Height; ++y) {
        const auto *line = (const UINT64 *)(bytes + at[i].Offset + UINT64(y) * at[i].Footprint.RowPitch);
        for (UINT x = 0; x < width(i); ++x) {
          hash[i] = (hash[i] ^ line[x]) * 1099511628211ull;
          painted[i] += line[x] != empty;
        }
      }
    }
    back->Unmap(0, nullptr);
  }

  void run(HWND window, UINT frames) {
    ComPtr<IDXGIFactory5> factory;
    OK(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    DXGI_SWAP_CHAIN_DESC1 desc{};
    desc.Width = 320; desc.Height = 180; desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    desc.BufferCount = Slots; desc.SampleDesc.Count = 1; desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD; desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    ComPtr<IDXGISwapChain1> chain;
    ComPtr<IDXGISwapChain3> swap;
    OK(factory->CreateSwapChainForHwnd(queue.Get(), window, &desc, nullptr, nullptr, &chain));
    OK(chain.As(&swap));
    ComPtr<ID3D12Resource> image[Slots];
    for (UINT i = 0; i < Slots; ++i) {
      OK(swap->GetBuffer(i, IID_PPV_ARGS(&image[i])));
      device->CreateRenderTargetView(image[i].Get(), nullptr, view(Passes + i));
    }
    Recorder now = recorder(), again = recorder(), end = recorder(), pair[2] = {recorder(), recorder()}, early[Ring];
    single(again, Again);
    for (auto &r : early) { r = recorder(); single(r, Early); }
    UINT64 first[Passes], hash[Passes];
    UINT painted[Passes], differ[Passes]{};
    for (UINT f = 0; f < frames; ++f) {
      // This list is run Ahead frames from now, always in another block of 11.
      std::thread other([&] { if (f) single(early[(f + Ahead) % Ring], Early); });
      direct(now);
      joined(pair[0], false);
      joined(pair[1], true);
      other.join();
      const UINT i = swap->GetCurrentBackBufferIndex();
      OK(end.alloc->Reset());
      OK(end.list->Reset(end.alloc.Get(), nullptr));
      for (UINT k = 0; k < Passes; ++k) {
        turn(end.list.Get(), target[k].Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        D3D12_TEXTURE_COPY_LOCATION to{}, from{};
        to.pResource = back.Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; to.PlacedFootprint = at[k];
        from.pResource = target[k].Get(); from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        end.list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        turn(end.list.Get(), target[k].Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
      }
      turn(end.list.Get(), image[i].Get(), D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
      const float black[4] = {};
      end.list->ClearRenderTargetView(view(Passes + i), black, 0, nullptr);
      turn(end.list.Get(), image[i].Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PRESENT);
      OK(end.list->Close());
      ID3D12CommandList *a[] = {now.list.Get()}, *b[] = {again.list.Get(), early[f % Ring].list.Get()}, *c[] = {pair[0].list.Get(), pair[1].list.Get()},
                        *d[] = {end.list.Get()};
      queue->ExecuteCommandLists(1, a);
      queue->ExecuteCommandLists(2, b);
      queue->ExecuteCommandLists(2, c);
      queue->ExecuteCommandLists(1, d);
      OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
      wait();
      read(f ? hash : first, painted);
      for (UINT k = 0; f && k < Passes; ++k) differ[k] += hash[k] != first[k];
    }
    static const char *const names[] = {"direct", "again", "early", "indirect", "indirect-root", "inherited", "joined", "mixed", "hidden", "hidden-indirect"};
    for (UINT k = 0; k < Passes; ++k)
      std::printf("VERSIONS12 pass %s %u %016llx painted %u differ %u\n", names[k], width(k), (unsigned long long)first[k], painted[k], differ[k]);
  }

  // What a second version costs while pipelines are made, four threads at a time like in a game.
  void make_many(UINT count) {
    std::atomic<UINT> next{1};
    const double begin = seconds();
    std::vector<std::thread> threads;
    for (unsigned t = 0; t < 4; ++t)
      threads.emplace_back([&] { for (UINT i; (i = next++) <= count;) pipeline(0, 1, true, i); });
    for (auto &t : threads) t.join();
    std::printf("VERSIONS12 made %u pipelines in %.1f ms\n", count, (seconds() - begin) * 1e3);
  }
};

int main(int argc, char **argv) {
  const UINT frames = argc > 1 ? UINT(std::atoi(argv[1])) : 0, count = argc > 2 ? UINT(std::atoi(argv[2])) : 0;
  if (frames < 2 || frames > 2000 || count > 127) fail("arguments");
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = DefWindowProcW;
  wc.lpszClassName = L"DXMTVersions12";
  if (!RegisterClassW(&wc)) fail("RegisterClass");
  HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, wc.lpszClassName, L"", WS_POPUP, 0, 0, 320, 180, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window) fail("window");
  {
    App app;
    app.start();
    app.run(window, frames);
    if (count) app.make_many(count);
  }
  DestroyWindow(window);
  std::printf("VERSIONS12 end\n");
  std::fflush(stdout);
  return 0;
}
