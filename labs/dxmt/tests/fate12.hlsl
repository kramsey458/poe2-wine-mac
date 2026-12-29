// Invented effects for fate12.cpp, which knows the fate of every pixel. All numbers are small multiples of 1/64.
cbuffer Draw : register(b0) { float z; float gain; float limit; };
Texture2D<float4> maps : register(t0); // depth of the scene, alpha, an offset of the effect's own depth, noise
float4 vs(uint v : SV_VertexID) : SV_Position { return float4(v == 1 ? 3 : -1, v == 2 ? 3 : -1, z, 1); }
float4 light(float4 p, float4 m) {
  float4 sum = m.wzyx + 0.1;
  [unroll] for (uint k = 0; k < 12; ++k)
    sum = 0.75 * sum + sqrt(abs(maps.Load(int3((uint2(p.xy) + k * 5) & 63, 0)))) * sin(sum.yzwx + k);
  return sum;
}
float4 color(float4 sum, float alpha) { return float4(abs(sum.xyz) + abs(ddx(sum.x)) + abs(ddy(sum.y)), alpha); }
struct Own { float4 color : SV_Target0; float depth : SV_Depth; };
Own own(float4 p : SV_Position) {
  float4 m = maps.Load(int3(uint2(p.xy) & 63, 0));
  float depth = z + m.z;
  if (depth - m.x < 0) discard; // near is 1: the scene is in front
  float4 sum = light(p, m);
  float alpha = saturate(1 + abs(sum.w)) * m.y * gain;
  if (alpha - limit < 0) discard;
  Own o;
  o.color = color(sum, alpha);
  o.depth = depth;
  return o;
}
float4 plain(float4 p : SV_Position) : SV_Target0 {
  float4 m = maps.Load(int3(uint2(p.xy) & 63, 0));
  if (limit > 1) discard; // for a whole draw
  float4 sum = light(p, m);
  float alpha = saturate(1 + abs(sum.w)) * m.y * gain;
  if (alpha - limit < 0) discard;
  return color(sum, alpha);
}
