# SPDX-License-Identifier: LGPL-2.1-or-later
"""CPU contract for a trusted, prepared DXMT source tree. No Wine or Metal."""
from pathlib import Path
import subprocess
import sys
import tempfile


def cut(source, begin, end):
    if source.count(begin) != 1:
        raise ValueError(f"Expected one source block starting at {begin!r}")
    pos = source.index(begin)
    return source[pos:source.index(end, pos)]


def program(src):
    swap = (src / "d3d12/d3d12_swapchain.cpp").read_text()
    queue = (src / "d3d12/d3d12_command_queue.cpp").read_text()
    pe = (src / "winemetal/winemetal_thunks.c").read_text()
    unix = (src / "winemetal/unix/winemetal_unix.c").read_text()
    for table in ("__wine_unix_call_funcs", "__wine_unix_call_wow64_funcs"):
        entries = cut(unix, table + "[] = {", "};").split(",")
        if entries[130].strip() != "&_MTLCommandBuffer_property":
            raise ValueError(f"Changed {table} dispatch slot 130")
    # Retain the native guards and ack, replacing only Objective-C operations.
    handler = cut(unix, "_MTLCommandBuffer_property(void *obj)", "\n}")
    native = cut(handler, "  switch (params->arg)", "  case WMTCommandBufferPropertyKernel")
    native += handler[handler.index("  default:"):]
    # The stall recorder shares this call. Nothing here uses it.
    stalls = cut(native, "  case WMT_STALL_OPEN_V1:", "  case WMT_TRY_PRESENT_DIRECT_V1:")
    native = native.replace(stalls, "")
    for before, after in (
        ("id<CAMetalDrawable> drawable = (id<CAMetalDrawable>)handle;", "assert(handle == 22);"),
        ("[cmdbuf respondsToSelector:@selector(presentDrawable:atTime:)]", "(reply != NoTime)"),
        ("[drawable respondsToSelector:@selector(layer)]", "(reply != NoLayerAPI)"),
        ("[drawable respondsToSelector:@selector(texture)]", "(reply != NoTextureAPI)"),
        ("layer.", "layer->"), ("trace_drawable(cmdbuf, drawable);", "++traced;"),
        ("[cmdbuf presentDrawable:drawable atTime:CACurrentMediaTime()];", "++timed;"),
    ):
        if before not in native:
            raise ValueError(f"Native bridge changed near {before}")
        native = native.replace(before, after)
    # Use the very same fake clock and warmed FramePacing as the standalone clock suite.
    clock = Path(__file__).with_name("present_lead.cpp").read_text().split("int main() {")[0]
    return clock.replace("../present_lead.hpp", "present_lead.hpp") + r'''
#include "winemetal_thunks.h"
#include <array>
#include <string_view>
constexpr int STATUS_SUCCESS = 0;
using PresentLead = Lead;
using Packet = unixcall_generic_obj_uint64_uint64_ret;
static_assert(sizeof(Packet) == 24 && WMT_TRY_PRESENT_DIRECT_V1 == UINT64_C(0x44584d5444495201));
enum Reply { OK, Old, Untouched, Error, Malformed, NoTime, NoLayerAPI, NoTextureAPI,
             NilLayer, Slots, Sync, Transaction, NilTexture };
static Reply reply;
static int calls, plain, traced, timed, duration, logged, resolved, said;
static std::string_view bridge;
static int WINE_UNIX_CALL(unsigned slot, Packet *params) {
  ++calls;
  assert(slot == 130 && params->handle == 11 && params->arg == WMT_TRY_PRESENT_DIRECT_V1);
  assert(params->ret == 22);
  if (reply == Old) params->arg = UINT64_MAX; // Exercise the unknown-property default.
  if (reply == Untouched) return 0;
  if (reply == Error) { params->ret = 1; return -1; } // Failed before native dispatch.
  if (reply == Malformed) { params->ret = 2; return 0; }
  struct CAMetalLayer { int maximumDrawableCount; bool displaySyncEnabled, presentsWithTransaction; };
  CAMetalLayer real{reply == Slots ? 3 : 2, reply == Sync, reply == Transaction};
  struct { CAMetalLayer *layer; bool texture; } drawable{reply == NilLayer ? nullptr : &real, reply != NilTexture};
''' + native + r'''
}
''' + cut(pe, "enum { WMTCommandBufferPropertyCall", "WINEMETAL_API uint64_t") + \
        cut(pe, "WINEMETAL_API uint32_t\nMTLCommandBuffer_tryPresentDirectV1", "WINEMETAL_API obj_handle_t") + r'''
static bool GetModuleHandleW(std::wstring_view name) {
  assert(name == L"winemetal.dll");
  ++resolved;
  return bridge != "no-module";
}
static auto GetProcAddress(bool module, std::string_view name) {
  assert(module && name == "MTLCommandBuffer_tryPresentDirectV1");
  return bridge == "old-pe" ? nullptr : &MTLCommandBuffer_tryPresentDirectV1;
}
struct Draw { obj_handle_t handle = 22; };
struct Commands {
  obj_handle_t handle = 11;
  void presentDrawable(Draw) { ++plain; }
  void presentDrawableAfterMinimumDuration(Draw, double after) { assert(after > 0); ++duration; }
};
struct Queue {
  int Present(int, int, bool, double after, const Lead::Sample *sample) {
    Commands cmdbuf;
    Draw drawable;
''' + cut(queue, "    using DirectCall =", "    auto scope = StartCommitting();") + \
        cut(queue, "    if (after > 0)", "    scope.inflight.signal = signal;") + r'''
    if (sample) assert(sample->direct_used == (timed == 1));
    return 0;
  }
};
namespace env {
std::string_view pacing, mode, fresh;
std::string_view getEnvVar(std::string_view name) {
  if (name == "DXMT_LAB_INPUT_PACING") return pacing;
  if (name == "DXMT_LAB_FRESH_PACING") return fresh;
  if (name == "DXMT_LAB_FRESH_RESERVE") return "";
  assert(name == "DXMT_LAB_DIRECT_PRESENT");
  return mode;
}
}
namespace str { template<class... T> std::string_view format(T...) { return ""; } }
struct Logger { static void info(std::string_view text) { text.empty() ? ++said : ++logged; } }; // str::format is empty here.
using HRESULT = int;
using UINT = unsigned;
enum { S_OK = 0, DXGI_STATUS_OCCLUDED = 1, DXGI_PRESENT_TEST = 1, DXGI_PRESENT_ALLOW_TEARING = 512,
       DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING = 2048, DXGI_FORMAT_B8G8R8A8_UNORM = 87,
       DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709 = 0 };
struct DXGI_PRESENT_PARAMETERS { unsigned DirtyRectsCount = 0; bool pScrollRect = false, pScrollOffset = false; };
struct View { int ptr() { return 0; } };
enum Result { Standard, Responsive, Smooth, Delayed, NoSubmit };
struct Case {
  unsigned grid_ = 76, presentation_count_ = 349, flags = 0, interval = 0;
  bool signal_ = false, scaled_ = true, parameters = false;
''' + cut(swap, "  bool smooth_ =", "  WMT::Object native_view_") + r'''
  std::shared_ptr<Lead> lead_;
  struct { unsigned drawables = 2; void getProps(WMTLayerProps &props) { props.drawables = drawables; } } layer_weak_;
  double init_refresh_rate_ = 120;
  int preferred_max_frame_rate = 0;
  unsigned colorspace_ = DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709;
  struct {
    unsigned Width = 2432, Height = 1368, Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING;
    unsigned Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    struct { unsigned Count = 1; } SampleDesc;
  } desc_;
  struct { bool Windowed = true; } fullscreen_desc_;
  DXGI_PRESENT_PARAMETERS params;
  View presenter;
  std::array<View, 1> backbuffers_;
  Queue queue, *queue_ = &queue;
  struct StallScope { StallScope(int) {} }; // The recorder is off here.
''' + cut(swap, "  bool FreshReady(", "  HRESULT\n  PresentBase(") + r'''
  HRESULT
''' + cut(swap, "  PresentBase(UINT SyncInterval,", "\n  };") + r'''
  }
  void run(Result expect, Reply response = OK) {
    Test t(11000);
    calls = plain = traced = timed = duration = logged = 0;
    reply = response;
''' + cut(swap, "    const auto fresh = env::", "    if (desc_.Width == 0") + r'''
''' + cut(swap, "    const bool scaled = grid_", "    const auto dimension =") + r'''
    if (lead_) lead_ = t.lead;
    t.time = Test::host + 5000;
    PresentBase(interval, flags, parameters ? &params : nullptr);
    assert(timed + plain + duration == (expect != NoSubmit));
    assert(timed == (expect == Smooth) && traced == timed && logged == timed);
    assert(duration == (expect == Delayed));
    assert(calls == (bridge == "new" && (expect == Smooth || response != OK)));
    assert(!t.pads && !t.held && t.waits == (expect == Responsive || expect == Smooth));
    assert(t.limit == (expect == Smooth ? 7u : expect == Responsive ? 5u : 0u));
  }
};
int main(int argc, char **argv) {
  assert(argc == 2);
  bridge = argv[1];
  for (unsigned n : {0, 1}) {
    assert(!MTLCommandBuffer_tryPresentDirectV1(n, 22));
    assert(!MTLCommandBuffer_tryPresentDirectV1(11, n));
  }
  assert(!calls);
  Case{}.run(Standard);
  env::mode = "adaptive";
  Case{}.run(Standard);
  env::pacing = "01";
  Case{}.run(Standard);
  env::pacing = "1";
  for (auto mode : {"", "1", "now", "ADAPTIVE", "adaptive ", "adaptive,now"}) {
    env::mode = mode;
    Case{}.run(Responsive);
  }
  env::mode = "adaptive";
  env::fresh = "1"; // Never together with timed presents.
  Case{}.run(Responsive);
  env::pacing = "";
#define CASE(change, expected) do { Case c; change; c.run(expected); } while (false)
  said = 0;
  Case{}.run(Responsive);
  CASE(c.layer_weak_.drawables = 3, Standard);
  CASE(c.layer_weak_.drawables = 0, Standard); // An older native library does not say.
  CASE(c.grid_ = 0, Standard);
  CASE(c.signal_ = true, Standard);
  CASE(c.interval = 1, Delayed);
  assert(said == 6); // One line each, on or why not.
  env::fresh = "";
  env::pacing = "1";
  env::mode = "";
  CASE(c.layer_weak_.drawables = 3, Responsive); // The older pacing does not ask.
  assert(said == 6);
  env::mode = "adaptive";
  CASE(c.grid_ = 0, Standard);
  CASE(c.grid_ = 75; c.desc_.Width = 2400; c.desc_.Height = 1350, Responsive);
  CASE(c.signal_ = true, Standard);
  CASE(--c.desc_.Width, Standard);
  CASE(--c.desc_.Height, Standard);
  CASE(c.desc_.Format = 10, Standard);
  CASE(c.desc_.SampleDesc.Count = 4, Standard);
  CASE(c.colorspace_ = 1, Standard);
  CASE(c.flags = 4, Standard);
  CASE(c.flags = 512 | 4, Standard);
  CASE(c.flags = 512; c.desc_.Flags = 0, Responsive);
  CASE(c.flags = 512; c.fullscreen_desc_.Windowed = false, Responsive);
  CASE(c.parameters = true; c.params.DirtyRectsCount = 1, Responsive);
  CASE(c.parameters = true; c.params.pScrollRect = true, Responsive);
  CASE(c.parameters = true; c.params.pScrollOffset = true, Responsive);
  CASE(c.preferred_max_frame_rate = 60, Delayed);
  CASE(c.interval = 1, Delayed);
  CASE(c.desc_.Width = 0, NoSubmit);
  CASE(c.flags = DXGI_PRESENT_TEST, NoSubmit);
  assert(!resolved);
  const auto accepted = bridge == "new" ? Smooth : Responsive;
  Case{}.run(accepted);
  CASE(c.flags = 512, accepted);
  CASE(c.desc_.Format = DXGI_FORMAT_R8G8B8A8_UNORM, accepted);
  CASE(c.parameters = true, accepted);
  if (bridge == "new")
    for (Reply r : {Old, Untouched, Error, Malformed, NoTime, NoLayerAPI, NoTextureAPI,
                    NilLayer, Slots, Sync, Transaction, NilTexture}) Case{}.run(Responsive, r);
  if (bridge == "new") {
    Case c;
    c.run(Smooth);
    for (auto next : {Sync, OK}) {
      reply = next;
      calls = timed = plain = traced = 0;
      c.PresentBase(0, 0, nullptr);
      assert(calls == 1 && timed == (next == OK) && traced == timed && plain + timed == 1 && logged == 1);
    }
  }
  assert(resolved == 1);
  std::printf("PASS %s direct presentation contracts\n", argv[1]);
}
'''


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 -ISB tests/DirectCheck.py /path/to/prepared/experiment")
    src = Path(sys.argv[1]).resolve(strict=True) / "src"
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "direct"
        subprocess.run(["/usr/bin/clang++", "-x", "c++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", str(src / "winemetal"),
                        "-I", str(src / "d3d12"), "-", "-o", exe], cwd=tmp,
                       input=program(src), text=True, check=True, timeout=60)
        # Each version needs a fresh process because the DLL lookup is cached.
        for version in ("no-module", "old-pe", "new"):
            subprocess.run([exe, version], cwd=tmp, check=True, timeout=5)
