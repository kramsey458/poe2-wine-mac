// Original synthetic effect. Its alpha is a product, and one factor is known
// long before the rest. The variants below must keep their compiled bytes.
#define FACTOR_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(SRV(t0,numDescriptors=5),UAV(u1),visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(Sampler(s0),visibility=SHADER_VISIBILITY_PIXEL)," \
                "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Draw : register(b0) { float limit, bias, gain; uint steps; };
cbuffer Rows : register(b1) { float4 row[128]; };
Texture2D<float4> fades : register(t0); // x the factor, y and z go into the others
Texture2D<float4> tex : register(t1);
RWByteAddressBuffer hits : register(u1);
SamplerState samp : register(s0);

[RootSignature(FACTOR_RS)]
#if EARLY
[earlydepthstencil]
#endif
uint4 ps(float4 pos : SV_Position
#if DEPTH
    , out float depth : SV_Depth
#endif
) : SV_Target0 {
    float2 uv = pos.xy / 512.f;
    float4 f = fades.Load(int3(uint2(pos.xy) & 255u, 0));
    float fade = f.x * gain;
#if LATE // The factor needs a loop.
    [loop] for (uint k = 0; k < steps; ++k)
        fade *= fades.Load(int3((uint2(pos.xy) + k) & 255u, 0)).w;
#elif FLAT // The factor is the same for every pixel.
    fade = row[7].x * gain;
#endif
#if DEPTH
    depth = f.x < .5f ? .25f : .75f;
#endif
    float4 sum = 0;
    [unroll] for (int i = 0; i < 24; ++i) {
        float4 t = tex.Sample(samp, uv * (1 + .1f * i) + row[i].xy + sum.xy * .01f);
        sum = sum * .75f + sqrt(t * row[i + 24]) * sin(sum.yzwx + row[i + 48]);
    }
#if WIDE // This factor can exceed 1.
    float cover = abs(sum.w) + f.y;
#else
    float cover = saturate(abs(sum.w) * 4.f + f.y);
#endif
    float alpha = cover * fade * (1 - saturate(f.z));
#if WRITE
    hits.Store(0, asuint(alpha));
#elif QUAD
    sum += QuadReadAcrossX(sum);
#endif
#if EITHER
    if (any(bool2(alpha < limit, frac(sum.x * 7.f) > .9f))) discard;
#elif ZERO
    if (any(bool2(alpha + bias - limit < 0, alpha == 0))) discard;
#elif INVERTED // A NaN is discarded here.
    if (!(alpha >= limit)) discard;
#else
    if (alpha + bias - limit < 0) discard;
#endif
    // The neighbors of a surviving pixel must still have their values.
    sum += tex.Sample(samp, sum.xy);
    return asuint(float4(alpha, sum.x, ddx_fine(sum.y), ddy_fine(sum.z)));
}
