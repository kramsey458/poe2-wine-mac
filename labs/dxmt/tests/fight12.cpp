// SPDX-License-Identifier: LGPL-2.1-or-later
// The scene of capture12.cpp without a window, paced to one frame every 11.1 ms, and what a fight may add to it, one at a time.
// It times every DX12 call itself. check_fight.py builds and runs it.
#define main capture_main
#include "capture12.cpp"
#undef main
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <deque>
#include <functional>
#include <map>
#include <mutex>
#include <random>
#include <string>
#include <thread>

using Pipeline = ComPtr<ID3D12PipelineState>;
using Resource = ComPtr<ID3D12Resource>;
constexpr double Period = 1e6 / 90;
constexpr UINT Workers = 4;

struct Cost { UINT count = 0; double total = 0, longest = 0; };
using Meter = std::map<std::string, Cost>;
static thread_local Meter meter;
template <class F> static void timed(const char *name, F work) {
  const double begin = now();
  work();
  const double us = now() - begin;
  auto &c = meter[name];
  ++c.count; c.total += us; c.longest = std::max(c.longest, us);
}
static void print(const char *who, UINT frame) {
  for (auto &[name, c] : meter)
    if (c.total >= 300) std::printf("HELD12 %s %u %s %u %.1f %.1f\n", who, frame, name.c_str(), c.count, c.total, c.longest);
  meter.clear();
}

// Threads that build things while the main thread goes on, as the game has.
struct Pool {
  std::mutex mutex, output;
  std::condition_variable wake;
  std::deque<std::function<void()>> jobs;
  std::vector<std::thread> threads;
  std::atomic<UINT> open{0}, frame{0};
  bool stop = false;
  Pool() {
    for (UINT i = 0; i < Workers; ++i) threads.emplace_back([this] {
      for (;;) {
        std::function<void()> job;
        {
          std::unique_lock lock(mutex);
          wake.wait(lock, [&] { return stop || !jobs.empty(); });
          if (jobs.empty()) return;
          job = std::move(jobs.front());
          jobs.pop_front();
        }
        job();
        {
          std::lock_guard lock(output);
          print("worker", frame);
        }
        --open;
      }
    });
  }
  ~Pool() {
    { std::lock_guard lock(mutex); stop = true; }
    wake.notify_all();
    for (auto &t : threads) t.join();
  }
  void add(std::function<void()> job) {
    ++open;
    { std::lock_guard lock(mutex); jobs.push_back(std::move(job)); }
    wake.notify_one();
  }
};

// Other work of the game: threads that compute for 3 ms and rest for 1 ms, over 4 MiB of memory each.
struct Load {
  std::vector<std::thread> threads;
  std::atomic<bool> stop{false};
  Load(UINT count) {
    for (UINT i = 0; i < count; ++i) threads.emplace_back([this, i] {
      std::vector<UINT64> data(1 << 19, i + 1);
      UINT64 x = i + 1;
      while (!stop) {
        const double end = now() + 3000;
        while (now() < end) for (UINT k = 0; k < 4096; ++k) { x = x * 6364136223846793005u + 1442695040888963407u; data[x >> 45] += x; }
        Sleep(1);
      }
    });
  }
  ~Load() { stop = true; for (auto &t : threads) t.join(); }
};

struct Fight : App {
  struct Extra { ComPtr<ID3D12CommandAllocator> alloc; ComPtr<ID3D12GraphicsCommandList> list; };
  struct Frame { double begin, ready, recorded, submitted, done; };
  Pool pool;
  std::mt19937 random;
  std::vector<ComPtr<ID3DBlob>> fresh, seen;  // Shaders that Metal never saw, and those that it did.
  size_t next_fresh = 0;
  ComPtr<ID3DBlob> vertex;
  std::mutex made_lock;
  std::vector<Pipeline> made;                 // Finished on a worker, drawn with in the next frame.
  std::vector<Resource> resources, uploads;
  std::vector<ComPtr<ID3D12Heap>> heaps;
  std::vector<ComPtr<ID3D12DescriptorHeap>> tables;
  std::vector<Resource> crowd;                // What a game has already.
  Extra extra[Slots];
  std::vector<Extra> burst[Slots];
  std::vector<Pipeline> kept;
  ComPtr<ID3D12QueryHeap> queries;
  Resource answers;
  D3D12_COMMAND_LIST_TYPE type = D3D12_COMMAND_LIST_TYPE_DIRECT;

  // About as costly as the pipelines of a real game: some hundred instructions with branches.
  static std::string text(std::mt19937 &random, UINT statements) {
    auto number = [&] { return std::to_string(1 + (random() % 1000000) / 1e6); };
    std::string s = "struct V { float4 p : SV_Position; float2 u : TEXCOORD0; };\nfloat4 ps(V v) : SV_Target0 {\n  float4 a = v.u.xyxy * " + number() + ", b = a.wzyx;\n";
    for (UINT i = 0; i < statements; ++i) {
      s += "  a = frac(a * " + number() + " + sin(b.yzwx * " + number() + "));\n  b = max(b * a.x, sqrt(abs(a.zwxy - " + number() + ")));\n";
      if (i % 8 == 7) s += "  if (a.y > " + number() + " - 1.0) { b += cos(a * " + number() + "); a = lerp(a, b, b.w); }\n";
    }
    return s + "  return (a + b) / 8.0;\n}\n";
  }
  // One shader is compiled. The others are copies with constants of their own, which are new to Metal.
  void shaders(UINT count, UINT seed, UINT statements) {
    std::mt19937 own(42);
    const std::string s = text(own, statements);
    ComPtr<ID3DBlob> first, error;
    const HRESULT hr = D3DCompile(s.data(), s.size(), "fight", nullptr, nullptr, "ps", "ps_5_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &first, &error);
    if (FAILED(hr)) { if (error) std::fwrite(error->GetBufferPointer(), 1, error->GetBufferSize(), stderr); fail("shader", hr); }
    // Constants of the source lie between 1 and 2 with random low bits. Leave exact values such as 1.0 alone.
    std::vector<size_t> places;
    const auto *words = static_cast<const UINT32 *>(first->GetBufferPointer());
    for (size_t i = 5; i < first->GetBufferSize() / 4; ++i)
      if ((words[i] >> 23) == 0x7f && words[i] & 0xff) places.push_back(i);
    if (places.size() < statements) fail("constants");
    std::mt19937 random(seed);
    for (UINT n = 0; n < count; ++n) {
      ComPtr<ID3DBlob> copy;
      OK(D3DCreateBlob(first->GetBufferSize(), &copy));
      auto *to = static_cast<UINT32 *>(copy->GetBufferPointer());
      std::memcpy(to, words, first->GetBufferSize());
      for (size_t i : places) to[i] = 0x3f800000 | (random() & 0x7fffff) | 1;
      fresh.push_back(copy);
    }
    std::printf("SHADER12 %zu bytes, %zu constants\n", size_t(first->GetBufferSize()), places.size());
    vertex = compile("full", "vs_5_0", "0");
  }
  Pipeline build(ID3DBlob *pixel) {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g{};
    g.pRootSignature = root.Get();
    g.VS = {vertex->GetBufferPointer(), vertex->GetBufferSize()};
    g.PS = {pixel->GetBufferPointer(), pixel->GetBufferSize()};
    g.SampleMask = ~0u; g.SampleDesc.Count = 1;
    g.NumRenderTargets = 1; g.RTVFormats[0] = DXGI_FORMAT_R8_UNORM;
    g.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
    g.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID; g.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
    g.RasterizerState.DepthClipEnable = TRUE;
    g.BlendState.RenderTarget[0].RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
    Pipeline out;
    timed("CreateGraphicsPipelineState", [&] { OK(device->CreateGraphicsPipelineState(&g, IID_PPV_ARGS(&out))); });
    return out;
  }
  ID3DBlob *cold() {
    if (next_fresh == fresh.size()) fail("no shader left");
    seen.push_back(fresh[next_fresh++]);
    return seen.back().Get();
  }
  ID3DBlob *warm() { return seen[random() % seen.size()].Get(); }
  void background(UINT count, bool never_seen) {
    for (UINT i = 0; i < count; ++i) pool.add([this, pixel = never_seen ? cold() : warm()] {
      auto pso = build(pixel);
      std::lock_guard lock(made_lock);
      made.push_back(std::move(pso));
    });
  }

  static D3D12_RESOURCE_DESC plain(UINT64 bytes) {
    D3D12_RESOURCE_DESC b{};
    b.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    b.Width = bytes; b.Height = b.DepthOrArraySize = b.MipLevels = 1; b.SampleDesc.Count = 1;
    b.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return b;
  }
  Resource upload(UINT64 bytes, bool write = true) {
    D3D12_HEAP_PROPERTIES mapped{};
    mapped.Type = D3D12_HEAP_TYPE_UPLOAD;
    const auto b = plain(bytes);
    Resource out;
    timed("CreateCommittedResource", [&] { OK(device->CreateCommittedResource(&mapped, D3D12_HEAP_FLAG_NONE, &b, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr, IID_PPV_ARGS(&out))); });
    void *data = nullptr;
    timed("Map", [&] { OK(out->Map(0, nullptr, &data)); });
    if (write) timed("first-writes", [&] { std::memset(data, 0x5a, size_t(bytes)); });
    return out;
  }
  void buffers(std::vector<Resource> &out, UINT count, UINT64 bytes) { for (UINT i = 0; i < count; ++i) out.push_back(upload(bytes)); }
  ComPtr<ID3D12Heap> room(UINT64 bytes) {
    D3D12_HEAP_DESC h{};
    h.SizeInBytes = bytes; h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT; h.Flags = D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES;
    ComPtr<ID3D12Heap> out;
    timed("CreateHeap", [&] { OK(device->CreateHeap(&h, IID_PPV_ARGS(&out))); });
    return out;
  }
  void textures(std::vector<Resource> &out, ID3D12Heap *heap, UINT count, UINT size) {
    D3D12_RESOURCE_DESC t{};
    t.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    t.Width = t.Height = size; t.DepthOrArraySize = t.MipLevels = 1; t.SampleDesc.Count = 1; t.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    const UINT64 step = device->GetResourceAllocationInfo(0, 1, &t).SizeInBytes;
    for (UINT i = 0; i < count; ++i) {
      Resource one;
      timed("CreatePlacedResource", [&] { OK(device->CreatePlacedResource(heap, i * step, &t, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&one))); });
      out.push_back(one);
    }
  }
  void fill(ID3D12GraphicsCommandList *list, const std::vector<Resource> &textures, ID3D12Resource *source, UINT size) {
    D3D12_TEXTURE_COPY_LOCATION from{}, to{};
    from.pResource = source; from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    from.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, size, size, 1, size * 4};
    to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    for (auto &t : textures) { to.pResource = t.Get(); list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr); }
  }
  void create(Extra &e) {
    timed("CreateCommandAllocator", [&] { OK(device->CreateCommandAllocator(type, IID_PPV_ARGS(&e.alloc))); });
    timed("CreateCommandList", [&] { OK(device->CreateCommandList(0, type, e.alloc.Get(), nullptr, IID_PPV_ARGS(&e.list))); });
  }
  void begin(Extra &e, bool reset = true) {
    if (reset) { OK(e.alloc->Reset()); OK(e.list->Reset(e.alloc.Get(), nullptr)); }
    e.list->SetGraphicsRootSignature(root.Get());
    e.list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
  }
  void more_draws(ID3D12GraphicsCommandList *list) {  // 1,152 draws
    for (UINT i = 0; i < 64; ++i) pass(list, i, nullptr, &shadows[i % 4], false, 0, {shadow.Get()}, 14, 20);
    for (UINT i = 0; i < 32; ++i) pass(list, i, &sprites[i % 4], nullptr, false, 2, {sprite[i & 1][i % Shaders].Get(), sprite[i & 1][(i + 1) % Shaders].Get()}, 4, 10);
  }
  void execute(ID3D12GraphicsCommandList *list) {
    ID3D12CommandList *one = list;
    timed("ExecuteCommandLists", [&] { queue->ExecuteCommandLists(1, &one); });
  }
  void finish(const char *what) {
    timed(what, [&] { wait(serial); });
  }

  void prepare(UINT cold_shaders, UINT seed, UINT statements, UINT existing) {
    const double a = now();
    shaders(cold_shaders, seed, statements);
    const double b = now();
    init(nullptr);
    random.seed(seed);
    background(8, true);
    while (pool.open) Sleep(1);
    for (auto &p : made) kept.push_back(p);
    made.clear();
    buffers(crowd, existing, 65536);
    for (auto &e : extra) { create(e); OK(e.list->Close()); }
    D3D12_QUERY_HEAP_DESC q{D3D12_QUERY_HEAP_TYPE_OCCLUSION, 64, 0};
    OK(device->CreateQueryHeap(&q, IID_PPV_ARGS(&queries)));
    D3D12_HEAP_PROPERTIES back{};
    back.Type = D3D12_HEAP_TYPE_READBACK;
    const auto d = plain(4096);
    OK(device->CreateCommittedResource(&back, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&answers)));
    meter.clear();
    std::printf("READY12 shaders %.0f ms, scene %.0f ms, %zu bytes a shader\n", (b - a) / 1000, (now() - b) / 1000, size_t(fresh[0]->GetBufferSize()));
  }

  // What happens at the start of an event's frame, before the scene is recorded. A burst adds work to the frame's extra list.
  void event(const std::string &name, UINT image, std::vector<Pipeline> &draw, std::vector<ID3D12GraphicsCommandList *> &run, UINT &heavier, bool &ask) {
    Extra &e = extra[image];
    if (name == "draw_cold") draw.push_back(build(cold()));
    else if (name == "draw_warm") draw.push_back(build(warm()));
    else if (name == "wait_cold") {
      background(1, true);
      timed("wait-for-worker", [&] { while (pool.open) Sleep(0); });
    }
    else if (name == "back_cold") background(50, true);
    else if (name == "back_warm") background(50, false);
    else if (name == "buffers") buffers(uploads, 900, 16384);
    else if (name == "buffers_back") pool.add([this] { buffers(uploads, 900, 16384); });
    else if (name == "big_buffer") buffers(uploads, 1, 32 << 20);
    else if (name == "textures" || name == "textures_back") {
      auto work = [this] { heaps.push_back(room(32 << 20)); textures(resources, heaps.back().Get(), 100, 256); };
      if (name == "textures") {
        work();
        begin(e); fill(e.list.Get(), resources, crowd_source(), 256); OK(e.list->Close());
        run.push_back(e.list.Get());
      } else pool.add(work);
    }
    else if (name == "heaps") {
      begin(e);
      for (UINT i = 0; i < 13; ++i) {
        heaps.push_back(room(8 << 20));
        std::vector<Resource> one;
        textures(one, heaps.back().Get(), 1, 256);
        fill(e.list.Get(), one, crowd_source(), 256);
        resources.push_back(one[0]);
      }
      OK(e.list->Close());
      run.push_back(e.list.Get());
    }
    else if (name == "descriptors") {
      D3D12_DESCRIPTOR_HEAP_DESC h{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 100000, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
      ComPtr<ID3D12DescriptorHeap> shown, hidden;
      timed("CreateDescriptorHeap", [&] { OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&shown))); });
      h.NumDescriptors = 5000; h.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
      timed("CreateDescriptorHeap", [&] { OK(device->CreateDescriptorHeap(&h, IID_PPV_ARGS(&hidden))); });
      const UINT step = device->GetDescriptorHandleIncrementSize(h.Type);
      D3D12_SHADER_RESOURCE_VIEW_DESC v{};
      v.Format = DXGI_FORMAT_R8G8B8A8_UNORM; v.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
      v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING; v.Texture2D.MipLevels = 1;
      auto to = hidden->GetCPUDescriptorHandleForHeapStart();
      timed("CreateShaderResourceView", [&] { for (UINT i = 0; i < 5000; ++i, to.ptr += step) device->CreateShaderResourceView(sprites[i % 4].resource.Get(), &v, to); });
      auto target = shown->GetCPUDescriptorHandleForHeapStart(), from = hidden->GetCPUDescriptorHandleForHeapStart();
      timed("CopyDescriptorsSimple", [&] { for (UINT i = 0; i < 5000; i += 10, target.ptr += 10 * step, from.ptr += 10 * step) device->CopyDescriptorsSimple(10, target, from, h.Type); });
      tables.push_back(shown); tables.push_back(hidden);
    }
    else if (name == "lists") {
      auto &b = burst[image];
      b.assign(18, {});
      for (auto &x : b) {
        create(x);
        begin(x, false);
        for (UINT i = 0; i < 4; ++i) pass(x.list.Get(), i, nullptr, &shadows[i], false, 0, {shadow.Get()}, 14, 20);
        OK(x.list->Close());
        run.push_back(x.list.Get());
      }
    }
    else if (name == "draws") heavier = 20;
    else if (name == "queries") ask = true;
    else if (name == "free") {
      UINT count = UINT(resources.size() + uploads.size());
      timed("Release", [&] { resources.clear(); uploads.clear(); tables.clear(); });
      timed("Release-heaps", [&] { heaps.clear(); });
      meter["Release"].count = count;
    }
    else if (name != "none") fail(name.c_str());
  }
  ID3D12Resource *crowd_source() {
    if (!source_) { source_ = upload(256 * 256 * 4); }
    return source_.Get();
  }
  Resource source_;

  void play(const std::vector<std::string> &names, UINT gap) {
    std::vector<Frame> frames;
    frames.reserve(60000);
    std::vector<double> done(60000);
    std::atomic<UINT64> submitted{0};
    std::atomic<bool> stop{false};
    std::thread watch([&] {  // The time at which each frame's work ended, as the game could see it.
      HANDLE e = CreateEventW(nullptr, FALSE, FALSE, nullptr);
      for (UINT64 n = 1;; ++n) {
        while (submitted < n) { if (stop) { CloseHandle(e); return; } Sleep(1); }
        OK(fence->SetEventOnCompletion(n, e));
        if (WaitForSingleObject(e, 10000) != WAIT_OBJECT_0) fail("completion");
        done[n] = now();
      }
    });
    size_t next = 0;
    UINT quiet = 0, heavier = 0;
    bool burst_open = false;
    double due = now();
    const UINT64 first = serial;
    if (first) fail("serial");
    for (;;) {
      const bool idle = !pool.open;
      quiet = idle && !heavier ? quiet + 1 : 0;
      std::string name;
      if (quiet >= gap) {
        if (burst_open) { name = "free"; burst_open = false; }
        else if (next == names.size()) break;
        else name = names[next++];
        burst_open = name.find("buffer") != name.npos || name.find("textures") != name.npos || name == "heaps" || name == "descriptors";
        quiet = 0;
        std::printf("EVENT12 %zu %s\n", frames.size(), name.c_str());
      }
      if (frames.size() + 1 >= done.size()) fail("frames");
      pool.frame = UINT(frames.size());
      due = std::max(due + Period, now() - Period);  // At most one late frame is caught up.
      while (now() < due) { if (due - now() > 2500) Sleep(1); else YieldProcessor(); }
      Frame f{};
      f.begin = now();
      const UINT image = UINT(serial % Slots);
      Slot &s = slot[image];
      timed("wait-for-GPU", [&] { wait(s.last); });
      f.ready = now();
      std::vector<Pipeline> draw;
      std::vector<ID3D12GraphicsCommandList *> run;
      bool ask = false;
      if (!name.empty()) event(name, image, draw, run, heavier, ask);
      { std::lock_guard lock(made_lock); for (auto &p : made) draw.push_back(std::move(p)); made.clear(); }
      if (!draw.empty() || ask || heavier) {
        Extra &e = extra[image];
        if (run.empty()) {
          begin(e);
          timed("record-extra", [&] {
            for (auto &p : draw) { pass(e.list.Get(), 0, &posts[0], nullptr, false, 0, {p.Get()}, 1, 1); kept.push_back(p); }
            if (heavier) for (UINT i = 0; i < 3; ++i) more_draws(e.list.Get());
            if (ask) {
              for (UINT i = 0; i < 64; ++i) {
                e.list->BeginQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, i);
                pass(e.list.Get(), i, &posts[0], nullptr, false, 0, {post.Get()}, 1, 1);
                e.list->EndQuery(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, i);
              }
              e.list->ResolveQueryData(queries.Get(), D3D12_QUERY_TYPE_OCCLUSION, 0, 64, answers.Get(), 0);
            }
          });
          OK(e.list->Close());
          run.push_back(e.list.Get());
        }
      }
      if (heavier) --heavier;
      timed("record-scene", [&] { record(s, back[image]); });
      f.recorded = now();
      for (auto &list : s.list) execute(list.Get());
      for (auto *list : run) execute(list);
      s.last = ++serial;
      timed("Signal", [&] { OK(queue->Signal(fence.Get(), serial)); });
      f.submitted = now();
      submitted = serial;
      if (ask) finish("wait-for-queries");
      frames.push_back(f);
      { std::lock_guard lock(pool.output); print("main", UINT(frames.size() - 1)); }
    }
    wait(serial);
    while (!done[serial]) Sleep(1);
    stop = true;
    watch.join();
    OK(device->GetDeviceRemovedReason());
    for (size_t i = 0; i < frames.size(); ++i)
      std::printf("FRAME12 %zu %.1f %.1f %.1f %.1f %.1f\n", i, frames[i].begin, frames[i].ready, frames[i].recorded, frames[i].submitted, done[i + 1]);
    std::printf("FIGHT12 end %zu\n", frames.size());
  }
};

int main(int argc, char **argv) {
  if (argc < 8) fail("expected rounds, seed, statements, existing buffers, quiet frames, busy threads and events");
  static char output[1 << 20];
  std::setvbuf(stdout, output, _IOFBF, sizeof(output));
  CloseHandle(CreateThread(nullptr, 0, watchdog, nullptr, 0, nullptr));
  const std::vector<std::string> names(argv + 7, argv + argc);
  UINT cold = 8;
  for (auto &n : names) cold += n == "back_cold" ? 50 : n == "draw_cold" || n == "wait_cold";
  {
    Fight fight;
    fight.rounds = std::strtoul(argv[1], nullptr, 10);
    fight.printed = true;
    fight.prepare(cold, std::strtoul(argv[2], nullptr, 10), std::strtoul(argv[3], nullptr, 10), std::strtoul(argv[4], nullptr, 10));
    Load load(std::strtoul(argv[6], nullptr, 10));
    fight.play(names, std::strtoul(argv[5], nullptr, 10));
  }
  std::fflush(stdout);
  return 0;
}
