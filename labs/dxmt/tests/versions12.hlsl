// Invented shaders for versions12.cpp. Patches 75, 77 and 79 each change the first pair, and only 79 the second. None changes the third.
// ps_deep is ps_fade with its own depth, for patch 78.
cbuffer Draw : register(b0) { float limit; float gain; uint base; float unused; };
StructuredBuffer<float4> lights : register(t0);
Texture2D<float4> fades : register(t1);
struct V { float4 pos : SV_Position; float2 at : UV; nointerpolation uint id : ID; float4 extra[3] : EXTRA; };
float4 sprite(uint v, uint i, out float2 at) {
  float4 r = lights[(i + base) & 63];
  at = float2(v == 1 || v == 2 || v == 4, v > 1 && v < 5) * 2 - 1;
  return float4(r.xy * 2 - 1 + at * (.1 + .3 * r.z), .05 + .3 * r.w, 1);
}
V vs_fade(uint v : SV_VertexID, uint i : SV_InstanceID) {
  V o; o.pos = sprite(v, i, o.at); o.id = i;
  [unroll] for (uint k = 0; k < 3; ++k) o.extra[k] = lights[(i * 7 + v * 3 + k) & 63] * 1.7 - .4;
  return o;
}
// Alpha is often exactly zero. With a limit of zero the shader keeps such pixels, although they change nothing.
float4 fade(V v) {
  float fade = saturate(fades.Load(int3((uint2(v.pos.xy) / 8 + v.id) & 15, 0)).x * 2 - gain);
  float4 sum = v.extra[1].y + lights[v.id & 63];
  [unroll] for (uint k = 0; k < 24; ++k) sum = .75 * sum + sqrt(abs(lights[(k + v.id) & 63])) * sin(sum.yzwx + k + v.at.x);
  float alpha = saturate(abs(sum.w) * 4 + v.extra[2].z) * fade;
  if (alpha < limit) discard;
  return float4(abs(sum.xyz), alpha);
}
float4 ps_fade(V v) : SV_Target { return fade(v); }
struct D { float4 color : SV_Target; float depth : SV_Depth; };
D ps_deep(V v) { D o; o.color = fade(v); o.depth = saturate(.5 + .3 * v.at.x + .1 * v.at.y); return o; }
float4 ps_wide(V v) : SV_Target { return float4(v.at * .5 + .5, v.extra[0].x, 1); }
struct S { float4 pos : SV_Position; };
S vs_plain(uint v : SV_VertexID, uint i : SV_InstanceID) { S o; float2 at; o.pos = sprite(v, i, at); return o; }
float4 ps_plain(S v) : SV_Target { return float4(frac(v.pos.xy * .013), .25, 1); }
