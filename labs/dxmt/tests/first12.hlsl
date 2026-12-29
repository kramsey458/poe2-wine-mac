// An invented effect with its own depth, for first12.cpp. A game moves such a surface toward the eye like this.
cbuffer Draw : register(b0) { row_major float4x4 view; float4 eye; float turned; float at; float share; uint seed; };
Texture2D<float4> noise : register(t0);
struct V { float4 at : SV_Position; float3 world : WORLD; };

V vs(uint v : SV_VertexID, uint i : SV_InstanceID) { // The world is far from its origin and leans away from the eye.
  float2 uv = float2(v == 1 ? 2 : 0, v == 2 ? 2 : 0);
  V o;
  o.at = float4(uv.x * 2 - 1, 1 - uv.y * 2, 0.5, 1);
  o.world = eye.xyz + float3(400 + 1700 * uv.x + 60 * (i & 7), 900 * uv.y - 300, 300 * uv.x * uv.y - 80);
  return o;
}
float own(float3 world) {
  float3 d = eye.xyz - world;
  world += d * 10 / (length(d) + 1e-4);
  float4 p = mul(view, float4(world, 1));
  float z = p.z / p.w;
  return turned ? 1 - z : z;
}
struct O { float4 a : SV_Target0; float4 b : SV_Target1; float depth : SV_Depth; };
O ps(V v) {
  uint2 p = uint2(v.at.xy);
  float4 f = noise.Load(int3(p & 63, 0));
  float4 sum = f.yzwx + 0.1;
  [unroll] for (uint k = 0; k < 40; ++k)
    sum = 0.75 * sum + sqrt(abs(noise.Load(int3((p + k * 5) & 63, 0)))) * sin(sum.yzwx + k);
  if (f.x < share) discard;
  O o;
  o.a = float4(abs(sum.xyz) + abs(ddx(sum.x)), 0.5 + 0.5 * f.y);
  o.b = float4(abs(sum.zxy) + abs(ddy(sum.y)), 0.5 + 0.5 * f.z);
  o.depth = own(v.world);
  return o;
}
// Everything a depth buffer can hold there: the same depth, its next neighbors, a bit more or less, nothing and a wall in front.
float fill(V v) : SV_Depth {
  float4 f = noise.Load(int3((uint2(v.at.xy) + seed) & 63, 0));
  float z = own(v.world), step = pow(2, -6 - 10 * f.y);
  int near = int(f.z * 9) - 4;
  if (share == 2) return at;
  uint kind = uint(f.w * 8);
  return saturate(kind < 1 ? turned : kind < 2 ? 1 - turned : kind < 4 ? z : kind < 6 ? asfloat(asint(z) + near) : kind < 7 ? z * (1 + step) : z * (1 - step));
}
// Shows what is left in the depth buffer or in the stencil.
O reveal(V v) {
  O o;
  o.a = float4(0.25, 0.5, 1, 1);
  o.b = float4(4, 2, 1, 1);
  o.depth = at;
  return o;
}
