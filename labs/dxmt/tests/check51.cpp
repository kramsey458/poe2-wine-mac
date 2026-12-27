// SPDX-License-Identifier: LGPL-2.1-or-later
// Use the driver's own binding, flush and pass-end code with inert heap handles.
#include <array>
#include <cassert>
#include <cstdio>
#include <deque>
#include <string>
#include <utility>
#include <variant>
#include <vector>
#include "airconv_public.h"
#include "Metal.hpp"

namespace env {
std::string pair, eager, offsets;
std::string getEnvVar(std::string key) {
  if (key == "DXMT_LAB_BIND_PAIR") return pair;
  if (key == "DXMT_LAB_NO_LAZY_MESH") return eager;
  assert(key == "DXMT_LAB_DRAW_OFFSETS");
  return offsets;
}
}
namespace Logger {
std::vector<std::string> lines;
void info(std::string line) { lines.push_back(line); }
}

using Full = wmtcmd_render_setbuffer;
using Offset = wmtcmd_render_setbufferoffset;
enum class EncoderType { Null, Render };
enum class DrawSource { Direct, Indirect };
enum class DirtyState { VertexBuffer, GraphicsRootArguments, GraphicsRootSignature };
struct Heap {
  WMT::Buffer gpu_heap_buffer_;
  struct Encoder { EncoderType type = EncoderType::Render; } encoder, *encoder_current = &encoder;
  void InvalidateCurrentPass() { encoder_current = nullptr; }
  std::deque<std::variant<Full, Offset>> packets;
  template<class T> T &EncodeRenderCommand() {
    return std::get<T>(packets.emplace_back(std::in_place_type<T>));
  }
};

struct List {
  Heap heap, *allocator_ = &heap;
  EncoderType list_current_encoder_type_ = EncoderType::Render;
  struct Visibility { void endEncoder() {} } vro_state_;
  struct Pipeline { bool is_geometry, is_tess; } pipeline{}, *pso_graphics_ = &pipeline;
  struct Signature {
    operator bool() const { return true; }
    Signature *ptr() { return this; }
  } rootsig_graphics_;
  struct Dirty {
    unsigned bits = 0;
    bool test(DirtyState s) { return bits & (1u << unsigned(s)); }
    void clr(DirtyState s) { bits &= ~(1u << unsigned(s)); }
  } dirty_state_;
  uint64_t base = 0, rootarg_graphics_staging_ = 0;
  std::pair<uint64_t, unsigned> PopulateVertexBufferTable(unsigned) { return {base, 16}; }
  uint64_t EncodeRootArgument(Signature *, uint64_t) { return base + 64; }
  uint64_t EncodeStaticSamplers(Signature *) { return base + 128; }

#include "tables.inc"
#include "end.inc"
  void record(uint64_t at, unsigned dirty, DrawSource source = DrawSource::Direct, bool SkipResourceBinding = false) {
    base = at;
    dirty_state_.bits |= dirty;
#include "gate.inc"
#include "bind.inc"
  }
  void restart() {
    EndCommandListPass();
    assert(!heap.encoder_current);
    list_current_encoder_type_ = EncoderType::Render;
    heap.encoder_current = &heap.encoder;
  }
};

static void exercise(List &list, bool lazy, bool compact) {
  assert(list.lazy_mesh_ == lazy && list.draw_offsets_ == compact);
  // Same low 32 bits. A truncated object comparison would accept the wrong heap.
  constexpr uint64_t a = 0x100000007, b = 0x200000007;
  auto &handle = list.heap.gpu_heap_buffer_.handle;
  auto &stream = list.heap.packets;
  size_t cursor = 0;
  auto full = [&](WMTRenderCommandType stage, unsigned slot, uint64_t buffer, uint64_t offset) {
    const auto &p = std::get<Full>(stream.at(cursor++));
    assert(p.type == stage && p.index == slot && p.buffer == buffer && p.offset == offset);
  };
  auto mesh = [&](unsigned slot, uint64_t buffer, uint64_t at) {
    full(WMTRenderCommandSetObjectBuffer, slot, buffer, at);
    if (slot != 2) full(WMTRenderCommandSetMeshBuffer, slot, buffer, at);
  };
  auto direct = [&](unsigned slot, uint64_t at, bool repeat) {
    auto check = [&](bool fragment) {
      if (compact && repeat) {
        const auto &p = std::get<Offset>(stream.at(cursor++));
        assert(p.index == slot && p.offset == at);
        assert(p.type == (fragment ? WMTRenderCommandSetFragmentBufferOffset : WMTRenderCommandSetVertexBufferOffset));
      } else {
        full(fragment ? WMTRenderCommandSetFragmentBuffer : WMTRenderCommandSetVertexBuffer, slot, handle, at);
      }
    };
    check(false);
    if (slot != 2) check(true);
    if (!lazy) mesh(slot, handle, at);
  };
  auto all = [&](uint64_t at, bool repeat) {
    list.record(at, 7);
    direct(2, at, repeat);
    direct(0, at + 64, repeat);
    direct(1, at + 128, repeat);
  };
  auto exact = [&] { assert(cursor == stream.size()); };

  for (unsigned kind = 0; kind < 4; ++kind) {
    handle = a;
    all(0, false);
    all(256, true);
    list.record(512, 1);
    direct(2, 512, true);
    list.record(0, 0);
    exact();
    handle = b;
    list.record(768, 2);
    direct(0, 832, false);
    list.record(1024, 2);
    direct(0, 1088, true);

    // Geometry, tessellation, inherited indirect, then inline indirect.
    // Each requires the latest table per slot before any inline replacement.
    list.pipeline = {kind == 0, kind == 1};
    bool skip = kind == 3;
    list.record(0, skip ? 6 : 0, kind < 2 ? DrawSource::Direct : DrawSource::Indirect, skip);
    if (lazy) {
      mesh(2, a, 512);
      mesh(0, b, 1088);
      mesh(1, a, 384);
    }
    assert(list.dirty_state_.bits == (skip ? 6u : 0u));
    exact();
    list.pipeline = {};
    all(1280, false);
    all(1536, true);
    list.restart(); // Same heap, fresh encoder. Nothing may survive the cut.
    all(0, false);
    list.restart();
    exact();
  }
}

int main(int argc, char **argv) {
  assert(argc == 2);
  std::string mode = argv[1];
  if (mode == "offset-pair" || mode == "mesh-pair") {
    bool offsets = mode == "offset-pair";
    env::pair = offsets ? "offsets" : "1";
    env::eager = offsets ? "0" : "1";
    env::offsets = offsets ? "0" : "1";
    List first;
    env::eager = "0";
    env::offsets = "1";
    List second;
    exercise(first, offsets, false);
    exercise(second, true, offsets);
    assert(Logger::lines.size() == 2);
    assert(Logger::lines[0] == (offsets ? "LABOFFSETS full" : "LABMESH eager"));
    assert(Logger::lines[1] == (offsets ? "LABOFFSETS offset" : "LABMESH lazy"));
  } else {
    if (mode == "off") env::offsets = "0";
    if (mode == "eager") env::eager = "1";
    List first;
    env::offsets = mode == "off" ? "1" : "0";
    env::eager = "0";
    List second;
    for (List *l : {&first, &second}) exercise(*l, mode != "eager", mode == "default");
    assert(Logger::lines.empty());
  }
  std::printf("PASS draw offsets %s\n", argv[1]);
}
