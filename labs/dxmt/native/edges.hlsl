// Each 512 x 32 rectangle exercises every combination of three 4-bit
// coverage masks. Derivatives need helper lanes across the discard sites.
#define EDGE_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(SRV(t0,numDescriptors=5),visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(Sampler(s0),visibility=SHADER_VISIBILITY_PIXEL)," \
                "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer State : register(b0) { uint phase; }
Texture2D<float4> tex : register(t0);
SamplerState samp : register(s0);

[RootSignature(EDGE_RS)]
#if EARLY
[earlydepthstencil]
#endif
uint4 ps(
#if DEPTH
    centroid noperspective float4 pos : SV_Position, out float depth : SV_DepthGreaterEqual
#else
    float4 pos : SV_Position
#endif
) : SV_Target0 {
    uint2 p = uint2(pos.xy);
#if DEPTH
    depth = pos.z;
#endif
    uint lane = 1u << ((p.x & 1) | ((p.y & 1) << 1));
    uint first = (p.x >> 1) ^ phase;
    uint second = (p.y >> 1) ^ phase;
    uint third = (p.x >> 5) ^ phase;
    if (first & lane) discard;
    float2 uv = pos.xy / 1024.f;
    float s = tex.SampleLevel(samp, uv, 0.f).x;
    if ((second ^ (uint)(s > 2.f)) & lane) discard;
    s += tex.SampleLevel(samp, uv.yx, 0.f).x;
    if ((third ^ (uint)(s > 3.f)) & lane) discard;
    [unroll] for (int i = 1; i <= 5; ++i)
        s += tex.Sample(samp, uv + .02f * i).y;
    float v = float((p.x & 31u) * (p.y & 31u));
#if WAVE
    uint tag = WaveActiveSum(1u);
#else
    uint tag = 1u;
#endif
    return uint4(uint(ddx_fine(v)), uint(ddy_fine(v)), tag, asuint(s));
}
