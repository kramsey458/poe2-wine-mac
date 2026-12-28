// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include "airconv_public.h"
#include <array>
#include <atomic>
#include <cstring>
#include <functional>
#include <iterator>
#include <memory>
#include <mutex>
#include <new>
#include <shared_mutex>
#include <string_view>
#include <utility>

namespace dxmt {

// Device-local. Never reuse the final pipeline, its attachments or its bindings.
// One slot represents exactly one successful VS or PS translation. Input views
// are borrowed for one call only. Published entries own all of their data.
class GraphicsShaderCache {
  using Function = WMT::Reference<WMT::Function>;
  using Reflection = MTL_SHADER_REFLECTION;
  using Reads = SM50_SHADER_VERTEX_READS_DATA;
  using Accesses = SM50_SHADER_ACCESSES_DATA;
  using Bitcode = SM50_COMPILED_BITCODE;
  using IA = SM50_SHADER_IA_INPUT_LAYOUT_DATA;
  using PS = SM50_SHADER_PSO_PIXEL_SHADER_DATA;
  using Signature = SM50_SHADER_ROOT_SIGNATURE_DATA;
  using Common = SM50_SHADER_COMMON_DATA;
  static constexpr auto relaxed = std::memory_order_relaxed;
  static constexpr size_t max_entry = 512 * 1024, max_bytes = 8 * 1024 * 1024;

  static bool sameReflection(bool vertex, const Reflection &a, const Reflection &b) {
    // All fields used by the graphics PSO and draw path. Never compare padding.
    if (vertex)
      return a.VertexInputs.OutputsOnly == b.VertexInputs.OutputsOnly &&
             a.VertexInputs.BuffersOnly == b.VertexInputs.BuffersOnly &&
             a.VertexInputs.NoInputs == b.VertexInputs.NoInputs;
    return a.PixelShader.OutputsOnly == b.PixelShader.OutputsOnly &&
           a.PixelShader.ValidRenderTargets == b.PixelShader.ValidRenderTargets &&
           a.PixelShader.HasCoverageOutput == b.PixelShader.HasCoverageOutput;
  }

  struct Key {
    // Scalar fields only. The entry name is fixed by stage and shader bytes.
    uint32_t fields[16 + 32 * 6];
    size_t used = 0;
    std::string_view code, root;
    size_t code_hash = 0;
    bool vertex = false;

    bool shader(const D3D12_SHADER_BYTECODE &src, bool vs) {
      if (!src.pShaderBytecode || !src.BytecodeLength || src.BytecodeLength > max_entry)
        return false;
      code = {static_cast<const char *>(src.pShaderBytecode), src.BytecodeLength};
      code_hash = std::hash<std::string_view>{}(code);
      vertex = vs;
      return true;
    }

    bool complete(const Signature &sig, const Common &common, const IA *ia, const Reads *reads, const PS *ps,
                  const Accesses *accesses) {
      if (code.empty() || sig.type != SM50_SHADER_ROOT_SIGNATURE || common.type != SM50_SHADER_COMMON ||
          common.next || !sig.bytecode || !sig.bytecode_length || sig.bytecode_length > max_entry ||
          vertex != bool(ia) || vertex == bool(ps))
        return false;
      // Reject any new compile arguments until the key also covers them.
      const void *first = sig.next;
      if (accesses) {
        if (first != accesses || accesses->type != SM50_SHADER_ACCESSES || accesses->complete || accesses->count)
          return false;
        first = accesses->next;
      }
      if (ia) {
        if (ia->type != SM50_SHADER_IA_INPUT_LAYOUT || ia->next != &common || ia->num_elements > 32 ||
            (ia->num_elements && !ia->elements))
          return false;
        if (reads) {
          if (first != reads || reads->type != SM50_SHADER_VERTEX_READS || reads->next != ia || reads->count)
            return false;
        } else if (first != ia) {
          return false;
        }
      } else if (reads || first != ps || ps->type != SM50_SHADER_PSO_PIXEL_SHADER || ps->next != &common) {
        return false;
      }
      // An embedded signature is already part of the shader key.
      if (sig.bytecode != code.data() || sig.bytecode_length != code.size())
        root = {static_cast<const char *>(sig.bytecode), sig.bytecode_length};
      auto put = [&](uint32_t n) { fields[used++] = n; };
      put(AIRCONV_VERSION);
      put(common.metal_version);
      put(common.flags);
      // max_entry leaves the top bit free. Keys without accesses are unchanged.
      put(uint32_t(root.size()) | uint32_t(accesses != nullptr) << 31);
      if (ia) {
        put(reads != nullptr);
        put(ia->index_buffer_format);
        put(ia->slot_mask);
        put(ia->num_elements);
        for (uint32_t i = 0; i < ia->num_elements; ++i) {
          const auto &e = ia->elements[i];
          put(e.reg); put(e.slot); put(e.aligned_byte_offset);
          put(e.format); put(e.step_function); put(e.step_rate);
        }
      } else {
        put(ps->sample_mask);
        put(ps->dual_source_blending);
        put(ps->disable_depth_output);
        put(ps->unorm_output_reg_mask);
        for (auto fmt : ps->pixel_formats)
          put(fmt);
      }
      return size() <= max_entry;
    }

    size_t size() const { return code.size() + used * sizeof(uint32_t) + root.size(); }
    void store(unsigned char *dst) const {
      std::memcpy(dst, code.data(), code.size());
      std::memcpy(dst + code.size(), fields, used * sizeof(uint32_t));
      if (!root.empty())
        std::memcpy(dst + size() - root.size(), root.data(), root.size());
    }
  };

  struct Slot {
    std::atomic<unsigned> pins{0};
    bool vertex = false;
    std::atomic<bool> recent{false};
    size_t code_hash = 0, code_size = 0, key_size = 0, size = 0;
    std::unique_ptr<unsigned char[]> bytes;
    Reflection reflection{};
    Reads reads{};
    Accesses accesses{};
    Function function;

    bool matchesShader(const Key &key) const {
      return bytes && vertex == key.vertex && code_size == key.code.size() && code_hash == key.code_hash &&
             !std::memcmp(bytes.get(), key.code.data(), code_size);
    }

    bool matches(const Key &key) const {
      return key_size == key.size() && matchesShader(key) &&
             !std::memcmp(bytes.get() + code_size, key.fields, key.used * sizeof(uint32_t)) &&
             (key.root.empty() || !std::memcmp(bytes.get() + key_size - key.root.size(), key.root.data(), key.root.size()));
    }

    bool verify(const Bitcode &out, const Reads &actual, const Accesses &used) const {
      if (!out.Data || out.Size != size - key_size || std::memcmp(bytes.get() + key_size, out.Data, out.Size) ||
          reads.type != actual.type || reads.count != actual.count || accesses.complete != used.complete ||
          accesses.count != used.count || used.count > std::size(used.ranges) ||
          std::memcmp(accesses.ranges, used.ranges, used.count * sizeof(used.ranges[0])))
        return false;
      for (unsigned i = 0; i < 16; ++i) {
        const auto &a = reads.slots[i], &b = actual.slots[i];
        if (a.parameter != b.parameter || a.qword != b.qword || a.offset != b.offset)
          return false;
      }
      return true;
    }
  };

  // A hit is pinned until synchronous pipeline creation returns. A blocked
  // lock, exhausted budget or fully pinned ring always means a normal compile.
  // A ready entry can serve simultaneous readers. Only publication and
  // victim selection take the exclusive gate. No calls to Metal under it.
  shared_mutex gate;
  std::array<Slot, 128> slots{};
  size_t hand = 0;
  const bool verify_only;
  std::atomic<uint64_t> attempts{0}, vertex_hits{0}, pixel_hits{0}, reused{0}, verified{0};
  std::atomic<uint64_t> stored{0}, evicted{0}, bypass{0}, retained{0}, mismatches{0};

  Slot *victim(size_t need) {
    const size_t total = retained.load(relaxed);
    for (size_t n = 0; n < 2 * slots.size(); ++n) {
      Slot &slot = slots[hand++ % slots.size()];
      if (slot.pins.load(std::memory_order_acquire) || total - slot.size + need > max_bytes)
        continue;
      if (!slot.recent.exchange(false, relaxed))
        return &slot;
    }
    return nullptr;
  }

  bool publish(const Key &key, const Reflection &refl, const Reads &reads, const Accesses &used, const Bitcode &out,
               Function fn) {
    if (!out.Data || !out.Size || reads.count > 16 || used.count > std::size(used.ranges) || (!verify_only && !fn) ||
        (verify_only && out.Size > max_entry - key.size()))
      return false;
    size_t need = key.size() + (verify_only ? out.Size : 0);
    // Acquire the new reference and allocate outside the critical section.
    // Likewise, fn and bytes release the evicted objects *after* unlock.
    std::unique_ptr<unsigned char[]> bytes(new (std::nothrow) unsigned char[need]);
    if (!bytes)
      return false;
    key.store(bytes.get());
    if (verify_only)
      std::memcpy(bytes.get() + key.size(), out.Data, out.Size);

    std::unique_lock lock(gate, std::try_to_lock);
    if (!lock.owns_lock() || mismatches.load(relaxed))
      return false;
    // Another worker may have finished the same shader after our lookup.
    // Audit both its metadata and, for an exact verification hit, its output.
    for (const auto &s : slots) {
      if (!s.matchesShader(key))
        continue;
      const bool duplicate = s.matches(key);
      if (!sameReflection(key.vertex, s.reflection, refl) || (duplicate && verify_only && !s.verify(out, reads, used))) {
        lock.unlock();
        disable();
        return false;
      }
      if (duplicate)
        return false;
    }
    Slot *slot = victim(need);
    if (!slot)
      return false;
    if (slot->bytes)
      evicted.fetch_add(1, relaxed);
    retained.store(retained.load(relaxed) - slot->size + need, relaxed);
    slot->bytes.swap(bytes);
    std::swap(slot->function.handle, fn.handle);
    slot->vertex = key.vertex;
    slot->code_hash = key.code_hash;
    slot->code_size = key.code.size();
    slot->key_size = key.size();
    slot->size = need;
    slot->reflection = refl;
    slot->reads = reads;
    slot->reads.next = nullptr;
    slot->accesses = used;
    slot->accesses.next = nullptr;
    stored.fetch_add(1, relaxed);
    return true;
  }

  void disable() {
    if (mismatches.fetch_add(1, relaxed) == 0)
      report();
  }

  void report() const {
    Logger::info(str::format("LABSTAGES ", verify_only ? "verify " : "reuse ", attempts.load(relaxed), " ",
        vertex_hits.load(relaxed), " ", pixel_hits.load(relaxed), " ", reused.load(relaxed), " ",
        verified.load(relaxed), " ", stored.load(relaxed), " ", evicted.load(relaxed), " ",
        bypass.load(relaxed), " ", retained.load(relaxed), " ", mismatches.load(relaxed)));
  }

public:
  explicit GraphicsShaderCache(bool verify) : verify_only(verify) {}
  ~GraphicsShaderCache() {
    auto n = attempts.load(relaxed);
    if (n && n != 16 && n % 256)
      report();
  }

  class Lookup {
    GraphicsShaderCache *cache;
    Slot *hit = nullptr;
    Key key;
    bool eligible = false, searched = false;

  public:
    explicit Lookup(GraphicsShaderCache *owner) : cache(owner) {}
    Lookup(const Lookup &) = delete;
    Lookup &operator=(const Lookup &) = delete;
    ~Lookup() {
      if (hit)
        hit->pins.fetch_sub(1, std::memory_order_release);
      if (cache && !key.code.empty()) {
        auto n = cache->attempts.fetch_add(1, relaxed) + 1;
        if (n == 16 || n % 256 == 0)
          cache->report();
      }
    }

    // SM50Initialize reflects bytecode alone. Only a previously validated,
    // byte-identical shader can supply the metadata used by InitializePSO.
    bool reflect(const D3D12_SHADER_BYTECODE &src, bool vertex, Reflection &out) {
      if (!cache || !key.code.empty() || cache->mismatches.load(relaxed) ||
          !key.shader(src, vertex) || cache->verify_only)
        return false;
      std::shared_lock lock(cache->gate, std::try_to_lock);
      if (lock.owns_lock()) {
        for (auto &slot : cache->slots) {
          if (slot.matchesShader(key)) {
            out = slot.reflection;
            return true;
          }
        }
      }
      return false;
    }

    // A metadata hit alone never authorizes function reuse. A different root,
    // layout, sample mask or any other compile argument requires a fresh compile.
    bool find(const Signature &sig, const Common &common, const IA *ia, Reads *reads, const PS *ps,
              const Reflection &refl, Accesses *accesses = nullptr) {
      if (!cache || key.code.empty() || std::exchange(searched, true))
        return false;
      eligible = key.complete(sig, common, ia, reads, ps, accesses);
      if (!eligible || cache->mismatches.load(relaxed))
        return false;
      {
        std::shared_lock lock(cache->gate, std::try_to_lock);
        if (!lock.owns_lock())
          return false;
        bool conflict = false;
        for (auto &slot : cache->slots) {
          if (cache->verify_only && slot.matchesShader(key) && !sameReflection(key.vertex, slot.reflection, refl)) {
            conflict = true;
            break;
          }
          if (!slot.matches(key))
            continue;
          slot.pins.fetch_add(1, relaxed);
          slot.recent.store(true, relaxed);
          hit = &slot;
          break;
        }
        if (conflict) {
          lock.unlock();
          disable();
          return false;
        }
      }
      if (!hit || !validate(hit->reflection, refl))
        return false;
      (key.vertex ? cache->vertex_hits : cache->pixel_hits).fetch_add(1, relaxed);
      if (cache->verify_only)
        return false;
      if (reads) {
        auto next = reads->next;
        *reads = hit->reads;
        reads->next = next;
      }
      if (accesses) {
        auto next = accesses->next;
        *accesses = hit->accesses;
        accesses->next = next;
      }
      cache->reused.fetch_add(1, relaxed);
      return true;
    }

    bool validate(const Reflection &previous, const Reflection &actual) {
      if (sameReflection(key.vertex, previous, actual))
        return true;
      disable();
      return false;
    }

    void disable() { cache->disable(); }

    auto handle() const { return hit->function.handle; }

    void compiled(const Bitcode &out, const Reads &reads, const Function &fn, const Reflection &refl,
                  const Accesses &used = {}) {
      if (!cache || key.code.empty() || cache->mismatches.load(relaxed))
        return;
      if (hit) {
        if (hit->verify(out, reads, used))
          cache->verified.fetch_add(1, relaxed);
        else
          disable();
        return;
      }
      if (!eligible || !fn || !cache->publish(key, refl, reads, used, out, cache->verify_only ? Function{} : fn))
        cache->bypass.fetch_add(1, relaxed);
    }
  };
};

} // namespace dxmt
