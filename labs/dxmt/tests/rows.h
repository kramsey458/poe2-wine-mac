// CPU reference for rows.hlsl, shared by the Metal and D3D12 checks. The
// callback returns one word of a record, or zero past the end of its view.
#pragma once
#include <array>
#include <cstdint>
#include <cstring>
constexpr uint32_t rowWords[] = {9, 16, 35, 512};
template <class Read> static std::array<uint32_t, 4>
rowValue(uint32_t x, uint32_t y, uint32_t count, Read at) {
  auto index = [&](uint32_t px, uint32_t py) { return (px + 17 * py + 8) % (count + 4); };
  auto value = [&](uint32_t px, uint32_t py) { return float(at(1, index(px, py), 9) & 1023); };
  const uint32_t i = index(x, y);
  std::array<uint32_t, 4> v{};
  switch (y % 12) {
  case 0: return {at(0, i, 4), at(0, i, 5), at(0, i, 6), at(0, i, 7)};
  case 1: return {at(0, i, 8), at(0, i, 0), at(0, i, 7), at(0, i, 3)};
  case 2: return {at(1, i, 4), at(1, i, 5), at(1, i, 6), at(1, i, 7)};
  case 3: return {at(1, i, 0), at(1, i, 5), at(1, i, 10), at(1, i, 15)};
  case 4: return {at(2, i, 32), at(2, i, 33), at(2, i, 34), at(2, i, 31)};
  case 5: return {at(2, i, 11), at(2, i, 10), at(2, i, 9), at(2, i, 8)};
  case 6: return {at(3, i, 0), at(3, i, 511), at(3, i, 257), at(3, i, 126)};
  case 7:
    for (uint32_t k = 0; k < 4; k++)
      v[k] = at(3, i, 4 * (x & 127) + k);
    return v;
  case 8: {
    const float f[] = {value(x | 1, y) - value(x & ~1u, y), value(x, y | 1) - value(x, y & ~1u), value(x, y), 0};
    std::memcpy(v.data(), f, sizeof f);
    return v;
  }
  case 9: return {at(0, ~0u, 8), at(1, ~0u, 12), at(2, ~0u, 34), at(3, ~0u, 511)}; // All past the end.
  case 10:
    for (uint32_t k = 0; k <= (x & 3); k++) {
      v[0] ^= at(2, i + k, 4 * k) + at(0, i + k, 0);
      v[1] ^= at(2, i + k, 4 * k + 1) + at(0, i + k, 1);
      v[2] ^= at(2, i + k, 4 * k + 2) + at(0, i + k, 2);
      v[3] ^= at(2, i + k, 4 * k + 3) + at(1, i + k, 13);
    }
    return v;
  default: return {at(0, count - 1, 8), at(1, count - 1, 15), at(2, count - 1, 34), at(3, count - 1, 511)};
  }
}
