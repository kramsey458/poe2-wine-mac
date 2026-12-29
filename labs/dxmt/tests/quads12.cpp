// SPDX-License-Identifier: LGPL-2.1-or-later
// Quads without indices for patch 84, one still scene presented many times. Each case is a pass of its own width, so that a recording tells
// them apart. All draw into the same corner of it. Offscreen. The window is never shown. quads12.exe FRAMES. check84_wine.py builds and runs it.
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
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;
[[noreturn]] static void fail(const char *where, HRESULT hr = E_FAIL) {
  std::fprintf(stderr, "QUADS12 error %s 0x%08lx\n", where, (unsigned long)hr);
  std::fflush(stderr);
  ExitProcess(2);
}
#define OK(call) do { const HRESULT status_ = (call); if (FAILED(status_)) fail(#call, status_); } while (0)

enum How { Plain, Both, Again, Indirect, Right, Wrong, Strip, Wire, Equal };
struct Case { const char *name, *vs; UINT vertices, instances, start, first; How how; };
constexpr UINT Quads = 6831, Whole = Quads * 6, Most = 65532;
static const Case cases[] = {
    {"whole", "vs_trail", Whole, 3, 0, 0, Plain},
    {"second", "vs_trail", Whole, 3, 6, 0, Plain},
    {"shifted", "vs_trail", Whole, 3, 1000, 5, Plain},
    {"far", "vs_trail", Whole, 1, 70001, 0, Plain},
    {"half", "vs_trail", Whole - 3, 3, 0, 0, Plain},
    {"short", "vs_trail", 9, 2, 2, 1, Plain},
    {"most", "vs_trail", Most, 2, 0, 0, Plain},
    {"late", "vs_late", 6000, 2, 0, 0, Plain},
    {"instance", "vs_instance", 6000, 3, 12, 5, Plain},
    {"wire", "vs_trail", 6000, 1, 0, 0, Wire},
    {"equal", "vs_trail", 6000, 2, 0, 0, Equal},
    {"again", "vs_trail", 6000, 2, 0, 0, Again},
    {"eight", "vs_trail", 8, 2, 4, 1, Plain},       // no multiple of three
    {"ten", "vs_trail", 10, 1, 0, 0, Plain},
    {"odd", "vs_trail", Most - 1, 1, 0, 0, Plain},
    {"thin", "vs_trail", 6, 700, 3, 2, Plain},      // one quad, many instances
    {"last", "vs_trail", 6000, 2, 0x7fffffffu, 0, Plain},
    {"both", "vs_trail", 6000, 2, 0, 0, Both},      // strip, list and strip again with one pipeline
    // From here on every draw stays as the program gave it.
    {"high", "vs_trail", 6000, 2, 0x80000000u, 0, Plain},
    {"top", "vs_trail", 6000, 2, 0xffffffffu - 5999, 0, Plain},
    {"five", "vs_trail", 5, 2, 0, 0, Plain},
    {"over", "vs_trail", Most + 6, 2, 0, 0, Plain},
    {"one", "vs_trail", 3, 2, 0, 0, Plain},
    {"strip", "vs_trail", 6000, 1, 0, 0, Strip},
    {"indirect", "vs_trail", 6000, 2, 0, 0, Indirect},
    {"turned", "vs_turned", 6000, 2, 0, 0, Plain},
    {"fifth", "vs_fifth", 6000, 2, 0, 0, Plain},
    {"number", "vs_number", 6000, 2, 0, 0, Plain},
    {"buffer", "vs_buffer", 6000, 2, 0, 0, Plain},
    {"write", "vs_write", 6000, 2, 0, 0, Plain},
    {"round", "vs_round", 6000, 2, 0, 0, Plain},
    // The program's own indices, in the order 0 1 2 3 2 1 and with a wrongly turned second triangle.
    {"right", "vs_trail", Whole, 3, 0, 0, Right},
    {"wrong", "vs_trail", Whole, 3, 0, 0, Wrong},
    // What these four would show if their corners were used again.
    {"turned-again", "vs_turned", 6000, 2, 0, 0, Right},
    {"fifth-again", "vs_fifth", 6000, 2, 0, 0, Right},
    {"number-again", "vs_number", 6000, 2, 0, 0, Right},
    {"buffer-again", "vs_buffer", 6000, 2, 0, 0, Right},
};
constexpr UINT Cases = sizeof(cases) / sizeof(*cases), Side = 128, Slots = 3;
static const DXGI_FORMAT formats[2] = {DXGI_FORMAT_R32G32B32A32_UINT, DXGI_FORMAT_R32G32B32A32_FLOAT};
static UINT width(UINT i) { return 256 + 16 * i; }

static DWORD WINAPI watchdog(void *) {
  Sleep(75000);
  TerminateProcess(GetCurrentProcess(), 124);
  return 124;
}
static std::vector<char> load(const char *name) {
  std::vector<char> v(1 << 20);
  std::FILE *f = std::fopen((std::string("quads12-") + name + ".bin").c_str(), "rb");
  if (!f) fail(name);
  v.resize(std::fread(v.data(), 1, v.size(), f));
  std::fclose(f);
  return v;
}

struct App {
  ComPtr<ID3D12Device> device;
  ComPtr<ID3D12CommandQueue> queue;
  ComPtr<ID3D12RootSignature> root;
  ComPtr<ID3D12Fence> fence;
  ComPtr<ID3D12DescriptorHeap> colors, depths;
  ComPtr<ID3D12Resource> target[Cases][2], depth, offsets, indices, args, marks, back;
  ComPtr<ID3D12PipelineState> state[Cases], alone;
  ComPtr<ID3D12CommandSignature> signature;
  HANDLE event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
  UINT64 serial = 0;
  UINT step = 0;

  D3D12_CPU_DESCRIPTOR_HANDLE view(UINT i) {
    auto h = colors->GetCPUDescriptorHandleForHeapStart();
    h.ptr += i * step;
    return h;
  }
  ComPtr<ID3D12Resource> make(D3D12_HEAP_TYPE type, const D3D12_RESOURCE_DESC &d, D3D12_RESOURCE_STATES state) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    ComPtr<ID3D12Resource> r;
    OK(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &d, state, nullptr, IID_PPV_ARGS(&r)));
    return r;
  }
  ComPtr<ID3D12Resource> buffer(UINT64 size, D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state, D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width = size; d.Height = d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR; d.Flags = flags;
    return make(type, d, state);
  }
  template <class T> ComPtr<ID3D12Resource> filled(const std::vector<T> &data) {
    auto r = buffer(data.size() * sizeof(T), D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    void *p;
    OK(r->Map(0, nullptr, &p));
    std::memcpy(p, data.data(), data.size() * sizeof(T));
    r->Unmap(0, nullptr);
    return r;
  }
  ComPtr<ID3D12PipelineState> pipeline(const Case &c, bool depth_alone) {
    const auto vs = load(c.vs), ps = load("ps_all");
    const bool each = std::strstr(c.vs, "instance");
    D3D12_INPUT_ELEMENT_DESC in{"OFFSET", 0, DXGI_FORMAT_R32G32_FLOAT, 0, 0, each ? D3D12_INPUT_CLASSIFICATION_PER_INSTANCE_DATA : D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, each};
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {vs.data(), vs.size()};
    if (!depth_alone) g.PS = {ps.data(), ps.size()};
    if (each || std::strstr(c.vs, "buffer")) g.InputLayout = {&in, 1};
    for (UINT i = 0; i < 2 && !depth_alone; ++i) {
      g.BlendState.RenderTarget[i] = {FALSE, FALSE, D3D12_BLEND_ONE, D3D12_BLEND_ZERO, D3D12_BLEND_OP_ADD, D3D12_BLEND_ONE, D3D12_BLEND_ZERO, D3D12_BLEND_OP_ADD,
                                      D3D12_LOGIC_OP_NOOP, D3D12_COLOR_WRITE_ENABLE_ALL};
      g.RTVFormats[i] = formats[i];
      g.NumRenderTargets = 2;
    }
    g.BlendState.IndependentBlendEnable = TRUE;
    g.SampleMask = UINT_MAX;
    g.SampleDesc.Count = 1;
    g.RasterizerState.FillMode = c.how == Wire ? D3D12_FILL_MODE_WIREFRAME : D3D12_FILL_MODE_SOLID;
    g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    if (c.how == Equal) {
      g.DSVFormat = DXGI_FORMAT_D32_FLOAT;
      g.DepthStencilState.DepthEnable = TRUE;
      g.DepthStencilState.DepthFunc = depth_alone ? D3D12_COMPARISON_FUNC_LESS : D3D12_COMPARISON_FUNC_EQUAL;
      g.DepthStencilState.DepthWriteMask = depth_alone ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    }
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    ComPtr<ID3D12PipelineState> p;
    OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&p)));
    return p;
  }

  void start() {
    OK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)));
    D3D12_COMMAND_QUEUE_DESC q{};
    OK(device->CreateCommandQueue(&q, IID_PPV_ARGS(&queue)));
    OK(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence)));
    D3D12_ROOT_PARAMETER p[2]{};
    p[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
    p[0].Constants.Num32BitValues = 4;
    p[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    D3D12_ROOT_SIGNATURE_DESC r{2, p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT};
    ComPtr<ID3DBlob> blob, error;
    OK(D3D12SerializeRootSignature(&r, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &error));
    OK(device->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&root)));
    D3D12_INDIRECT_ARGUMENT_DESC a{};
    a.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    const D3D12_COMMAND_SIGNATURE_DESC s{sizeof(D3D12_DRAW_ARGUMENTS), 1, &a, 0};
    OK(device->CreateCommandSignature(&s, nullptr, IID_PPV_ARGS(&signature)));

    std::vector<D3D12_DRAW_ARGUMENTS> draws(Cases);
    for (UINT i = 0; i < Cases; ++i) draws[i] = {cases[i].vertices, cases[i].instances, cases[i].start, cases[i].first};
    args = filled(draws);
    std::vector<float> values(2 * 80000);
    for (size_t i = 0; i < values.size(); ++i) values[i] = float(i * 7919 % 10007) / 10007.f;
    offsets = filled(values);
    static const UINT16 orders[2][6] = {{0, 1, 2, 3, 2, 1}, {0, 1, 2, 2, 1, 3}};
    std::vector<UINT16> order(2 * Whole);
    for (UINT i = 0; i < 2 * Whole; ++i) order[i] = UINT16(i % Whole / 6 * 6 + orders[i / Whole][i % 6]);
    indices = filled(order);
    marks = buffer(256, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);

    D3D12_DESCRIPTOR_HEAP_DESC h{};
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV; h.NumDescriptors = 2 * Cases + Slots;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&colors)));
    step = device->GetDescriptorHandleIncrementSize(h.Type);
    h.Type = D3D12_DESCRIPTOR_HEAP_TYPE_DSV; h.NumDescriptors = 1;
    OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&depths)));
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    d.Height = 256; d.DepthOrArraySize = d.MipLevels = 1; d.SampleDesc.Count = 1;
    for (UINT i = 0; i < Cases; ++i) {
      state[i] = pipeline(cases[i], false);
      d.Width = width(i);
      d.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
      for (UINT k = 0; k < 2; ++k) {
        d.Format = formats[k];
        target[i][k] = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_RENDER_TARGET);
        device->CreateRenderTargetView(target[i][k].Get(), nullptr, view(2 * i + k));
      }
      if (cases[i].how == Equal) {
        alone = pipeline(cases[i], true);
        d.Format = DXGI_FORMAT_D32_FLOAT;
        d.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
        depth = make(D3D12_HEAP_TYPE_DEFAULT, d, D3D12_RESOURCE_STATE_DEPTH_WRITE);
        device->CreateDepthStencilView(depth.Get(), nullptr, depths->GetCPUDescriptorHandleForHeapStart());
      }
    }
    back = buffer(UINT64(Cases) * 2 * Side * Side * 16, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
  }

  void draw(ID3D12GraphicsCommandList *l, UINT i) {
    const Case &c = cases[i];
    switch (c.how) {
    case Indirect: l->ExecuteIndirect(signature.Get(), 1, args.Get(), i * sizeof(D3D12_DRAW_ARGUMENTS), nullptr, 0); break;
    case Right:
    case Wrong: l->DrawIndexedInstanced(c.vertices, c.instances, c.how == Wrong ? Whole : 0, INT(c.start), c.first); break;
    case Both:
      l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
      l->DrawInstanced(1500, 1, 600, 3);
      l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
      l->DrawInstanced(c.vertices, c.instances, c.start, c.first);
      l->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
      l->DrawInstanced(900, 1, 0, 1);
      break;
    default: l->DrawInstanced(c.vertices, c.instances, c.start, c.first);
    }
  }
  void pass(ID3D12GraphicsCommandList *l, UINT i) {
    const Case &c = cases[i];
    l->SetGraphicsRootSignature(root.Get());
    const struct { UINT quads; float gain; UINT unused[2]; } k{c.vertices / 6, 1.37f, {}};
    l->SetGraphicsRoot32BitConstants(0, 4, &k, 0);
    l->SetGraphicsRootUnorderedAccessView(1, marks->GetGPUVirtualAddress());
    const D3D12_VERTEX_BUFFER_VIEW v{offsets->GetGPUVirtualAddress(), 2 * 80000 * 4, 8};
    const D3D12_INDEX_BUFFER_VIEW x{indices->GetGPUVirtualAddress(), 2 * Whole * 2, DXGI_FORMAT_R16_UINT};
    l->IASetVertexBuffers(0, 1, &v);
    l->IASetIndexBuffer(&x);
    l->IASetPrimitiveTopology(c.how == Strip ? D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP : D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    const D3D12_VIEWPORT port{0, 0, float(Side), float(Side), 0, 1};
    const D3D12_RECT all{0, 0, LONG(Side), LONG(Side)};
    l->RSSetViewports(1, &port);
    l->RSSetScissorRects(1, &all);
    const auto to = view(2 * i), z = depths->GetCPUDescriptorHandleForHeapStart();
    const float none[4] = {};
    l->ClearRenderTargetView(view(2 * i), none, 0, nullptr);
    l->ClearRenderTargetView(view(2 * i + 1), none, 0, nullptr);
    if (c.how == Equal) {
      l->ClearDepthStencilView(z, D3D12_CLEAR_FLAG_DEPTH, 1, 0, 0, nullptr);
      l->OMSetRenderTargets(0, nullptr, FALSE, &z);
      l->SetPipelineState(alone.Get());
      draw(l, i);
    }
    l->OMSetRenderTargets(2, &to, TRUE, c.how == Equal ? &z : nullptr);
    l->SetPipelineState(state[i].Get());
    draw(l, i);
  }
  static void turn(ID3D12GraphicsCommandList *l, ID3D12Resource *r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
    D3D12_RESOURCE_BARRIER b{};
    b.Transition = {r, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, from, to};
    l->ResourceBarrier(1, &b);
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
      device->CreateRenderTargetView(image[i].Get(), nullptr, view(2 * Cases + i));
    }
    ComPtr<ID3D12CommandAllocator> alloc[3];
    ComPtr<ID3D12GraphicsCommandList> list[3]; // this frame's, one that runs again in each frame, and the copies
    for (UINT i = 0; i < 3; ++i) {
      OK(device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc[i])));
      OK(device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc[i].Get(), nullptr, IID_PPV_ARGS(&list[i])));
      for (UINT k = 0; i == 1 && k < Cases; ++k) if (cases[k].how == Again) pass(list[i].Get(), k);
      OK(list[i]->Close());
    }
    UINT64 first[Cases], hash[Cases];
    UINT painted[Cases], differ[Cases]{};
    for (UINT f = 0; f < frames; ++f) {
      for (UINT i = 0; i < 3; i += 2) {
        OK(alloc[i]->Reset());
        OK(list[i]->Reset(alloc[i].Get(), nullptr));
      }
      for (UINT i = 0; i < Cases; ++i) if (cases[i].how != Again) pass(list[0].Get(), i);
      auto *l = list[2].Get();
      for (UINT i = 0; i < 2 * Cases; ++i) {
        auto *t = target[i / 2][i % 2].Get();
        turn(l, t, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        D3D12_TEXTURE_COPY_LOCATION to{}, from{};
        to.pResource = back.Get(); to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        to.PlacedFootprint = {UINT64(i) * Side * Side * 16, {formats[i % 2], Side, Side, 1, Side * 16}};
        from.pResource = t; from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        const D3D12_BOX box{0, 0, 0, Side, Side, 1};
        l->CopyTextureRegion(&to, 0, 0, 0, &from, &box);
        turn(l, t, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
      }
      const UINT now = swap->GetCurrentBackBufferIndex();
      turn(l, image[now].Get(), D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
      const float black[4] = {};
      l->ClearRenderTargetView(view(2 * Cases + now), black, 0, nullptr);
      turn(l, image[now].Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PRESENT);
      OK(list[0]->Close());
      OK(l->Close());
      ID3D12CommandList *all[] = {list[1].Get(), list[0].Get(), list[1].Get(), list[1].Get(), l};
      queue->ExecuteCommandLists(5, all);
      OK(swap->Present(0, DXGI_PRESENT_ALLOW_TEARING));
      OK(queue->Signal(fence.Get(), ++serial));
      OK(fence->SetEventOnCompletion(serial, event));
      if (WaitForSingleObject(event, 20000)) fail("timeout");
      OK(device->GetDeviceRemovedReason());
      const UINT *data;
      OK(back->Map(0, nullptr, (void **)&data));
      for (UINT i = 0; i < Cases; ++i) {
        hash[i] = 1469598103934665603ull;
        painted[i] = 0;
        const UINT *at = data + UINT64(i) * 2 * Side * Side * 4;
        for (UINT k = 0; k < 2 * Side * Side * 4; ++k) hash[i] = (hash[i] ^ at[k]) * 1099511628211ull;
        for (UINT k = 0; k < Side * Side; ++k) painted[i] += at[4 * k + 3] != 0;
        if (!f) first[i] = hash[i];
        differ[i] += hash[i] != first[i];
      }
      back->Unmap(0, nullptr);
    }
    for (UINT i = 0; i < Cases; ++i)
      std::printf("QUADS12 pass %s %u %016llx painted %u differ %u\n", cases[i].name, width(i), (unsigned long long)first[i], painted[i], differ[i]);
  }
};

int main(int argc, char **argv) {
  const UINT frames = argc > 1 ? UINT(std::atoi(argv[1])) : 0;
  if (frames < 2 || frames > 1000) fail("arguments");
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = DefWindowProcW;
  wc.lpszClassName = L"DXMTQuads12";
  if (!RegisterClassW(&wc)) fail("RegisterClass");
  HWND window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, wc.lpszClassName, L"", WS_POPUP, 0, 0, 320, 180, nullptr, nullptr, wc.hInstance, nullptr);
  if (!window) fail("window");
  {
    App app;
    app.start();
    app.run(window, frames);
  }
  DestroyWindow(window);
  std::printf("QUADS12 end\n");
  std::fflush(stdout);
  return 0;
}
