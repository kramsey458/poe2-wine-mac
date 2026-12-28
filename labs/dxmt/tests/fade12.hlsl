// An invented effect that fades out, for fade12.cpp. One factor of alpha is known after the first read.
cbuffer Draw : register(b0) { float limit; float gain; };
Texture2D<float4> fades : register(t0);
float4 vs(uint v : SV_VertexID) : SV_Position { return float4(v == 1 ? 3 : -1, v == 2 ? 3 : -1, 0.5, 1); }
struct O { float4 a : SV_Target0; float4 b : SV_Target1; };
O ps(float4 p : SV_Position) {
  float4 f = fades.Load(int3(uint2(p.xy) & 63, 0));
  float4 sum = f.yzwx + 0.1;
  [unroll] for (uint k = 0; k < 24; ++k)
    sum = 0.75 * sum + sqrt(abs(fades.Load(int3((uint2(p.xy) + k * 5) & 63, 0)))) * sin(sum.yzwx + k);
  float fade = f.x * gain;
  float alpha = saturate(abs(sum.w) * 4 + f.y) * fade;
  if (alpha < limit) discard;
  O o;
  o.a = float4(abs(sum.xyz) + abs(ddx(sum.x)), alpha);
  o.b = float4(abs(sum.zxy) + abs(ddy(sum.y)), alpha);
  return o;
}
