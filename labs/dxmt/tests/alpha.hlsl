// Sprites whose alpha is often exactly zero, for alpha12.cpp. The test lets zero through, and the light comes after it.
cbuffer Draw : register(b0) { float ref; uint base; uint turns; float gain; };
StructuredBuffer<float4> lights : register(t0);
struct V { float4 pos : SV_Position; float2 at : UV; nointerpolation uint id : ID; };
V vs(uint v : SV_VertexID, uint i : SV_InstanceID) {
  float4 r = lights[(i + base) & 63];
  float2 c = float2(v == 1 || v == 2 || v == 4, v > 1 && v < 5) * 2 - 1;
  V o; o.pos = float4(r.xy * 2 - 1 + c * (.05 + .2 * r.z), .05 + .3 * r.w, 1); o.at = c; o.id = i; return o;
}
struct P {
  float4 a : SV_Target0, b : SV_Target1;
#ifdef DEEP
  float depth : SV_Depth;
#endif
};
P ps(V v) {
  float wave = 0;
  [loop] for (uint n = 0; n < turns; ++n) wave += .1 * sin(v.at.x * (n + 3) + v.at.y * 5 + v.id);
  float alpha = saturate((.6 - dot(v.at, v.at) + wave) * gain);
  clip(alpha + .001 - ref);
  float3 lit = 0;
  [loop] for (uint k = 0; k < 24; ++k) {
    float4 l = lights[(k + v.id) & 63];
    float3 d = float3(v.at - l.xy, l.z);
    lit += l.wzy * exp2(-2 * dot(d, d)) + .01 * sqrt(abs(d));
  }
  P o; o.a = float4(lit, alpha); o.b = float4(lit.zxy * .5, alpha);
#ifdef DEEP
  o.depth = v.pos.z * 1.1;
#endif
  return o;
}
