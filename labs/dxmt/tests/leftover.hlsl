// Shaders of an ordinary size for leftover12.cpp. WORK sets how much code they hold.
struct Light { float4 at, color; float4x4 to; };
cbuffer Frame : register(b0) { float4x4 view; float4 tint[8]; uint lights; };
StructuredBuffer<Light> all : register(t0);
struct V { float4 at : SV_Position; float4 world : W; float3 normal : N; };
V vs(float4 at : POSITION) {
  V v; float4 w = at;
  [unroll] for (uint i = 0; i < WORK; ++i) w += sin(w.yzwx * tint[i % 8] + float(i)) * all[i].color;
  v.at = mul(view, w); v.world = w; v.normal = normalize(w.xyz + tint[0].xyz); return v;
}
float4 ps(V v) : SV_Target {
  float4 sum = 0;
  [unroll] for (uint i = 0; i < WORK * 3; ++i) {
    float4 p = mul(all[i].to, v.world); float3 d = all[i].at.xyz - v.world.xyz; float n = saturate(dot(v.normal, normalize(d)));
    sum += all[i].color * n * exp2(-dot(p, p)) + pow(abs(p), float4(i, 2, 3, 4) * .5) * tint[i % 8];
  }
  return sum;
}
