// Invented shaders for patch 84. Each vertex shader builds quads from the vertex number, and only some may use a corner twice.
cbuffer Scene : register(b0) { uint quads; float gain; uint2 unused; };
RWStructuredBuffer<uint> marks : register(u0);

struct Out { float4 p : SV_Position; nointerpolation uint3 id : ID; float4 f : F; nointerpolation float4 g : G; };

// A cell of 4 x 4 pixels, in rows of 32. Later quads cover earlier ones, so the order shows too.
Out quad(uint q, float2 side, uint i, float extra) {
  Out r;
  const uint cell = q + i * quads, place = cell % 1024;
  r.p = float4((float2(place % 32, place / 32) + 0.05 + side * float2(0.87, 0.93)) / 16 - 1, 0.2 + 0.6 * frac(cell * 0.618034), 1);
  r.id = uint3(q, i, asuint(side.x + 2 * side.y));
  r.f = float4(sin(q + side.x * 0.3 + side.y * 0.7) * gain + extra, side, 1 / (1.3 + q + side.x));
  r.g = float4(cos(cell * 0.37 + extra + side.x), q * 0.001 + side.y, extra, sqrt(2 + side.x + side.y));
  return r;
}
float2 bits(uint c) { const uint t = c / 3, k = c % 3; return float2((k & 1) ^ t, (k >> 1) ^ t); }

// Corners 4 and 5 repeat 2 and 1.
Out vs_trail(uint v : SV_VertexID, uint i : SV_InstanceID) { return quad(v / 6, bits(v % 6), i, 0); }
Out vs_late(uint v : SV_VertexID, uint i : SV_InstanceID) {
  uint c = v % 6;
  if (c == 4) c = 2;
  if (c == 5) c = 1;
  return quad(v / 6, float2(c == 1 || c == 3, c > 1), i, sin(c * 1.7));
}
Out vs_instance(uint v : SV_VertexID, uint i : SV_InstanceID, float2 o : OFFSET) { return quad(v / 6, bits(v % 6) * (1 - 0.1 * o.x), i, o.y); }

// They do not, or nobody can tell.
Out vs_turned(uint v : SV_VertexID, uint i : SV_InstanceID) { // 0 1 2, 2 1 3
  const uint c = v % 6, n = c < 3 ? c : c == 3 ? 2 : c == 4 ? 1 : 3;
  return quad(v / 6, float2(n & 1, n >> 1), i, 0);
}
Out vs_fifth(uint v : SV_VertexID, uint i : SV_InstanceID) { return quad(v / 6, bits(v % 6), i, v % 6 == 5 ? 0.5 : 0); }
Out vs_number(uint v : SV_VertexID, uint i : SV_InstanceID) { return quad(v / 6, bits(v % 6), i, v * 0.01); }
Out vs_buffer(uint v : SV_VertexID, uint i : SV_InstanceID, float2 o : OFFSET) { return quad(v / 6, bits(v % 6), i, o.y); }
Out vs_write(uint v : SV_VertexID, uint i : SV_InstanceID) { marks[v / 6 % 64] = i; return quad(v / 6, bits(v % 6), i, 0); }
Out vs_round(uint v : SV_VertexID, uint i : SV_InstanceID) { // The same picture, but only if fractions are multiplied exactly.
  const float c = v % 6;
  return quad(v / 6, bits(v % 6), i, (c - 2) * (c - 4) * (c - 1) * (c - 5) * 0.1);
}

struct Pixel { uint4 a : SV_Target0; float4 b : SV_Target1; };
Pixel ps_all(Out v, uint n : SV_PrimitiveID) {
  Pixel r;
  r.a = uint4(v.id, n + 1);
  r.b = float4(v.f.x, v.f.w + v.f.y, v.g.x, v.g.z + v.g.w);
  return r;
}
