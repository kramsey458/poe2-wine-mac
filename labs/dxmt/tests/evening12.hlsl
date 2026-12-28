// Shaders of evening12.cpp. check_evening.py compiles them with DXC, because patch 57 changes shader model 6 only.
cbuffer C : register(b0) { uint seed, frame; uint2 size; float4 tint; };
struct R36 { uint4 p, q; uint r; };
struct R140 { uint4 m[8]; uint3 t; };
struct R2048 { uint4 a[128]; };
StructuredBuffer<uint2> A : register(t0);
StructuredBuffer<uint4> B : register(t1);
StructuredBuffer<R36> C36 : register(t2);
StructuredBuffer<R140> D : register(t3);
StructuredBuffer<R2048> E : register(t4);
ByteAddressBuffer Raw : register(t5);
Buffer<uint4> Typed : register(t6);
Texture2D<float3> Cur : register(t8);
Texture2D<float3> Aux : register(t9);
Texture2D<float3> Old : register(t10);
Texture2D<float3> Cpu : register(t11);
Texture2D<float3> Half : register(t12);
Texture2D<uint> Words : register(t13);
Texture2D<float3> Flat : register(t14);
StructuredBuffer<uint4> Root : register(t15); // a root descriptor
RWStructuredBuffer<uint> Out : register(u0);
RWByteAddressBuffer OutRaw : register(u1);
RWTexture2D<float3> Fx : register(u2);
SamplerState Linear : register(s0);

uint hash(uint n) { n ^= n >> 16; n *= 0x7feb352du; n ^= n >> 15; n *= 0x846ca68bu; return n ^ n >> 16; }
// Half of the indexes are valid. The rest lie just behind the view, near 2^32 or where a product with the stride wraps.
uint pick(uint n, uint stride, uint h) {
  const uint m = h & 15, r = hash(h);
  if (m < 8) return n ? r % n : r & 15;
  if (m < 12) return n + (r & 31);
  if (m == 12) return ~(r & 255);
  if (m == 13) return 0x80000000u + (r & 255);
  return 0xffffffffu / stride * (1 + (r & 1)) + (r >> 2 & 7);
}
// NaN and infinity would spread over the history and hide later differences.
float3 finite(float3 v) {
  const uint3 e = asuint(v) >> 23 & 255;
  return float3(e.x == 255 ? .5 : v.x, e.y == 255 ? .25 : v.y, e.z == 255 ? .125 : v.z);
}
float3 colorOf(uint v) { return float3(v & 255, v >> 8 & 255, v >> 16 & 255) * (1 / 128.0); }

struct V { float4 p : SV_Position; };
V vs_full(uint id : SV_VertexID) { V v; v.p = float4((id & 1) * 4.0 - 1, 1 - (id & 2) * 2.0, .5, 1); return v; }

uint4 ps_read(V v) : SV_Target0 {
  const uint x = uint(v.p.x), y = uint(v.p.y), h = hash(x + y * 8191 + seed);
  uint n[5], s;
  A.GetDimensions(n[0], s); B.GetDimensions(n[1], s); C36.GetDimensions(n[2], s); D.GetDimensions(n[3], s); E.GetDimensions(n[4], s);
  const uint a = pick(n[0], 8, h), b = pick(n[1], 16, h), c = pick(n[2], 36, h), d = pick(n[3], 140, h), e = pick(n[4], 2048, h);
  switch (y & 15) {
  case 0: return uint4(A[a], A[a + 1]);
  case 1: return B[b];
  case 2: return C36[c].p;
  case 3: return C36[c].q ^ C36[c].r;
  case 4: return D[d].m[x & 7];
  case 5: return uint4(D[d].t, D[d].m[3].y);
  case 6: return E[e].a[0] ^ E[e].a[127].wzyx;
  case 7: return E[e].a[(x * 7 + y) & 127];
  case 8: return Raw.Load4((h & 0x3ff) * 4);
  case 9: return Typed[h & 0x1ff];
  case 10: return Root[h & 63];
  case 11: { // Helper lanes read other records, some of them invalid.
    const float f = float(B[b].y & 1023);
    return asuint(float4(ddx_fine(f), ddy_fine(f), ddx_coarse(f), f));
  }
  case 12: { // A chain through the data
    uint i = a, sum = 0, k;
    [loop] for (k = 0; k < 5; ++k) { const uint2 w = A[i]; sum = sum * 31 + w.x; i = w.y % (n[0] + 3); }
    return uint4(sum, i, a, k);
  }
  case 13: { // Neighbours use different views
    [branch] switch (h >> 8 & 3) {
    case 0: return A[a].xyxy;
    case 1: return C36[c].q;
    case 2: return D[d].m[h >> 12 & 7];
    default: return E[e].a[h >> 12 & 127];
    }
  }
  case 14: { // Both in one expression, with an index into the record that comes from another view
    const uint k = A[a].x & 127;
    return uint4(E[e].a[k].x, D[d].m[k & 7].y, C36[c].r, B[b].w);
  }
  default: return uint4(n[0], n[1], n[2], n[3] << 16 | n[4]);
  }
}

struct Two { float3 a : SV_Target0; float3 b : SV_Target1; };
Two ps_scene(V v) {
  const uint2 p = uint2(v.p.xy);
  uint n, s;
  C36.GetDimensions(n, s);
  const uint i = pick(n, 36, hash((p.x >> 3) + (p.y >> 3) * 977 + seed));
  const float2 uv = v.p.xy / float2(size);
  Two o;
  o.a = finite(Old.SampleLevel(Linear, uv + float2(.0013, .0007), 0)) * .5 + colorOf(C36[i].q.x) * .4 + tint.rgb;
  o.b = colorOf(C36[i].r) * .3 + finite(Old.SampleLevel(Linear, uv.yx, 0)) * .3;
  return o;
}

struct S { float4 p : SV_Position; float2 u : UV; nointerpolation uint id : ID; };
S vs_sprite(uint v : SV_VertexID, uint i : SV_InstanceID) {
  const uint4 w = B[i % 37]; // Some of them are behind the view.
  const float2 c = float2(v == 1 || v == 4 || v == 5, v == 2 || v == 3 || v == 5);
  const uint h = hash(i + seed);
  S s;
  s.p = float4((float2(h & 1023, h >> 10 & 1023) / 1024 - .5) * 1.4 + (c - .5) * (.1 + (w.x & 255) / 700.0), (h >> 20 & 255) / 255.0, 1);
  s.u = c;
  s.id = i;
  return s;
}
struct Two4 { float4 a : SV_Target0; float4 b : SV_Target1; };
Two4 ps_sprite(S s) {
  uint n, t;
  D.GetDimensions(n, t);
  const uint i = pick(n, 140, hash(s.id * 131 + uint(s.u.x * 9) + seed));
  const uint4 w = D[i].m[uint(s.u.y * 8) & 7];
  const float edge = saturate(4 * min(min(s.u.x, 1 - s.u.x), min(s.u.y, 1 - s.u.y)));
  if (edge < .1) discard;
  Two4 o;
  o.a = float4(colorOf(w.x) * edge * .1 + colorOf(A[i].y) * .05, edge * .2);
  o.b = float4(colorOf(w.y) * edge * .1, edge * .1);
  return o;
}

// Every value here has to be zero. x and y read null views, z and w records behind live views. x and z use constant
// fields, y and w fields that the shader computes. The scale of the sprites comes from a null view, too.
uint4 ps_none(S s) : SV_Target0 {
  const uint r = hash(s.id * 131 + uint(s.p.x) + uint(s.p.y) * 77 + seed), i = r & 1023, k = r >> 10 & 127;
  uint n[5], t;
  A.GetDimensions(n[0], t); B.GetDimensions(n[1], t); C36.GetDimensions(n[2], t); D.GetDimensions(n[3], t); E.GetDimensions(n[4], t);
  uint2 v = 0;
  v.x = A[n[0] + i].x | A[n[0] + i].y | B[n[1] + i].x | B[n[1] + i].w | C36[n[2] + i].p.y | C36[n[2] + i].r | D[n[3] + i].m[2].z | D[n[3] + i].t.x | E[n[4] + i].a[0].x | E[n[4] + i].a[100].w;
  v.y = D[n[3] + i].m[k & 7].x | E[n[4] + i].a[k].y;
  return n[0] ? uint4(0, 0, v) : uint4(v, 0, 0);
}

// Null and empty views again, for every way they can get into a heap. All of it has to be zero. x: constant fields at the
// start of a record, y: at its end, up to the last word of the longest one. z: raw and typed buffers. w: textures and sizes.
uint4 ps_routes(V v) : SV_Target0 {
  uint4 sum = 0;
  uint n, s, w, h, levels;
  [loop] for (uint k = 0; k < 48; ++k) {
    const uint r = hash(uint(v.p.x) + uint(v.p.y) * 4096 + k * 77777 + seed), i = k & 1 ? r : r & 255;
    sum.x |= A[i].x | B[i].x | C36[i].p.x | D[i].m[0].x | E[i].a[0].x;
    sum.y |= A[i].y | B[i].w | C36[i].r | D[i].t.z | E[i].a[127].w | E[i].a[64].x;
    const uint4 raw = Raw.Load4(i & 1020), typed = Typed[i];
    sum.z |= raw.x | raw.y | raw.z | raw.w | typed.x | typed.y | typed.z | typed.w;
    const uint3 c = asuint(Cur.Load(int3(i & 63, i >> 8 & 63, 0)));
    sum.w |= c.x | c.y | c.z | Words.Load(int3(i & 63, 0, 0));
  }
  A.GetDimensions(n, s); sum.w |= n;
  E.GetDimensions(n, s); sum.w |= n;
  Cur.GetDimensions(0, w, h, levels); sum.w |= w | h;
  return sum;
}

float3 ps_mix(V v) : SV_Target0 { // the next history
  const float2 uv = v.p.xy / float2(size);
  const int3 p = int3(v.p.xy, 0);
  return finite(Old.SampleLevel(Linear, uv + tint.xy * .01, 0)) * .8 + finite(Cur[p.xy]) * .1 + finite(Aux[p.xy]) * .05 +
         clamp(finite(Cpu[p.xy]), 0, 4) * .01 + finite(Half.SampleLevel(Linear, uv, 0)) * .04 + finite(Flat[p.xy]) * .01;
}
float3 ps_half(V v) : SV_Target0 { return finite(Cur.SampleLevel(Linear, v.p.xy / float2(size), 0)) * .5 + colorOf(B[uint(v.p.y) & 63].x) * .1; }
float3 ps_edge(V v) : SV_Target0 { return colorOf(hash(uint(v.p.x) / 5 + uint(v.p.y) / 3 * 99 + seed)); }
float4 ps_edge4(V v) : SV_Target0 { const uint h = hash(uint(v.p.x) / 5 + uint(v.p.y) / 3 * 99 + seed); return float4(h & 255, h >> 8 & 255, h >> 16 & 255, h >> 24) / 255; }
struct Pair2 { float4 a : SV_Target0, b : SV_Target1; };
Pair2 ps_edge2(V v) { Pair2 o; o.a = ps_edge4(v); o.b = o.a.wzyx; return o; }
float ps_depth(V v) : SV_Depth { return (hash(uint(v.p.x) / 5 + uint(v.p.y) / 3 * 99 + seed) & 0xffff) / 65535.0; }

uint fold(uint h, float3 v) { const uint3 w = asuint(v); return hash(hash(hash(h ^ w.x) + w.y) ^ w.z); }
uint2 ps_sum(V v) : SV_Target0 { // One changed bit in any target changes this.
  const int2 p = int2(v.p.xy);
  return uint2(fold(fold(fold(1, Cur[p]), Aux[p]), Old[p]), fold(fold(fold(Words[p], Cpu[p]), Half[p / 2]), Flat[p]));
}
uint ps_look(V v) : SV_Target0 { return fold(1, Cur[int2(v.p.xy)]); }
float4 ps_show(V v) : SV_Target0 { return float4(Cur.SampleLevel(Linear, v.p.xy / float2(size), 0), 1); }

[numthreads(64, 1, 1)] void cs_make(uint id : SV_DispatchThreadID) {
  uint n, s, bytes, old;
  Out.GetDimensions(n, s);
  OutRaw.GetDimensions(bytes);
  if (id < n || tint.x > 0) Out[id] = hash(id + seed) | 1; // Behind the view only for "stray". The driver answers it with noise.
  if (id * 4 + 16 <= bytes) {
    if (id & 1) OutRaw.InterlockedAdd((id & ~15u) * 4, hash(id ^ seed), old);
    else OutRaw.InterlockedMax((id & ~15u) * 4 + 4, hash(id * 3 + seed), old);
    if (!(id & 3)) OutRaw.Store2(id * 4 + 8, uint2(id, seed));
  }
}
[numthreads(8, 8, 1)] void cs_fx(uint2 p : SV_DispatchThreadID) {
  if ((hash(p.x / 16 + p.y / 16 * 333 + seed) & 3) == 0) Fx[p] = colorOf(hash(p.x + p.y * 4099 + seed)) * .5;
}
[numthreads(8, 8, 1)] void cs_edge(uint2 p : SV_DispatchThreadID) {
  if (all(p < size)) Fx[p + uint2(tint.xy)] = colorOf(hash(p.x / 5 + p.y / 3 * 99 + seed));
}
[numthreads(64, 1, 1)] void cs_tally(uint id : SV_DispatchThreadID) { if (id < size.x) Out.IncrementCounter(); }
