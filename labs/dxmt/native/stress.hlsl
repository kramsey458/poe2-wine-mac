// Synthetic DXMT compiler stress pixel shader (100% original).
// Drop-in compatible with layer.hlsl's fixed Wine-free RootSignature harness
// (8-dword RootConstants b0, 5 SRVs t0..t4, 1 Sampler s0, Root CBV b1, 2 RTVs).
// Exercises:
//  - Dynamic [loop] with loop-invariant descriptors, CBVs, and read-only SRV load
//  - Mixed float/uint fields in the same 16B row of both b0 and b1 (cross-type CSE)
//  - Zero-offset SampleLevel + implicit-LOD Sample + 3 discards + ddx_fine/ddy_fine
//  - Dense dot3/dot4 (normalize, mul(float4(p,1), M), mul(float4(n,0), M))
//  - 1.0f / sqrt(x) SFU chains + abs(saturate(x)) + saturate(saturate(x))
//  - Early structured-buffer loads (t3/t4) + constant-scaled r*const reused across shade(y)
#define STRESS_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                  "DescriptorTable(SRV(t0,numDescriptors=5),visibility=SHADER_VISIBILITY_PIXEL)," \
                  "DescriptorTable(Sampler(s0),visibility=SHADER_VISIBILITY_PIXEL)," \
                  "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"

struct MixRow {
    float2 bias;
    uint   tag;
    float  gain;
};

cbuffer Control : register(b0) {
    float2 scale;     // b0[0].xy (f32)
    float  cutoff;    // b0[0].z  (f32)
    uint   salt;      // b0[0].w  (u32) -- mixed f32/u32 in b0[0]
    uint   iters;     // b0[1].x  (u32)
    uint   seedB;     // b0[1].y  (u32)
    float  dThresh0;  // b0[1].z  (f32) -- mixed u32/f32 in b0[1]
    float  dThresh1;  // b0[1].w  (f32)
};

cbuffer Params : register(b1) {
    float4 rows[96];
    MixRow mixed[32]; // mixed f32/u32 in every 16B b1 row [96..127]
};

Texture2D<float4> texA : register(t0);
Texture2D<float4> texB : register(t1);
Texture2D<float4> texC : register(t2);
StructuredBuffer<float4> coeff : register(t3);
struct Row { float3 v; };
StructuredBuffer<Row> tableB : register(t4);
SamplerState linearRepeat : register(s0);

struct Output {
    float4 hdr  : SV_Target0;
    float4 gbuf : SV_Target1;
};

float clampUnit(float v) {
    return saturate(v);
}

float4 shade(float4 x, float4 y, float4 z, float4 w) {
    float3 raw  = y.xyz * 1.5f - z.yzw * 0.5f + 0.25f;
    float3 nrm  = normalize(raw);
    float  g0   = clampUnit(dot(nrm, w.xyz * 0.8f) - 0.1f);
    float  gain = saturate(abs(g0));
    float4 t    = mad(x, float4(0.61f, 0.40f, 0.59f, 0.41f), w.wxyz * 0.18f);
    float4 m    = mad(z, x * 0.12f, t);
    float  invD = 1.0f / sqrt(abs(y.w) * 0.23f + gain * 0.25f + 0.5f);
    float4 d    = m * (invD * invD);
    return mad(saturate(d), 0.52f, y * 0.19f + z * 0.11f + w * 0.18f);
}

[RootSignature(STRESS_RS)]
Output ps(float4 p : SV_Position) {
    float2 uv = p.xy * scale;
    uint2  k  = uint2(p.xy);
    uint   baseAddr = (k.x >> 4u) + ((k.y >> 4u) << 8u);

    // 3 implicit-LOD zero-offset samples before discard #1.
    float4 x = texA.Sample(linearRepeat, uv);
    float4 y = texB.Sample(linearRepeat, uv + 0.1f);
    float4 z = texC.Sample(linearRepeat, uv - 0.2f);
    if (x.y < cutoff) discard;

    // The default covers 4..11. Vary the upper bound to catch full unrolls.
#ifndef MIN_TRIPS
#define MIN_TRIPS 4u
#endif
#if FIXED_TRIPS
    uint count = 12u;
#elif EVEN_TRIPS
    uint count = (iters & 14u) + MIN_TRIPS;
#elif VARYING_TRIPS
    uint count = ((iters + k.x) & 7u) + MIN_TRIPS;
#else
    uint count = (iters & 7u) + MIN_TRIPS;
#endif

    [loop]
    for (uint i = 0u; i < count; ++i) {
        // Loop-invariant descriptors, CBVs (mixed f32/u32 + 4x4 matrix), and SRV load.
        float4x4 xf = float4x4(rows[0], rows[1], rows[2], rows[3]);
        MixRow   m0 = mixed[0];
        float4   baseCoeff = coeff[(baseAddr + salt) & 1023u];

        MixRow   mi   = mixed[(i + (m0.tag & 15u)) & 31u];
        uint     rIdx = (baseAddr + salt + 23u * i + m0.tag) & 1023u;
        uint     tIdx = (baseAddr + seedB + 13u * i + (mi.tag & 7u)) & 1023u;
        float4   r    = coeff[rIdx];
        float3   t    = tableB[tIdx].v;

        float4   c0   = rows[4u + 4u * i];
        float4   c1   = rows[5u + 4u * i];
        float4   c2   = rows[6u + 4u * i];
        float4   c3   = rows[7u + 4u * i];

        float2   v    = uv + ((x.xy - 0.5f) * 0.004f + c1.zw * 0.3f + (mi.bias + m0.bias) * 0.05f) * (cutoff + 0.5f);
        float4   a    = texA.SampleLevel(linearRepeat, v, 0.0f);
        float4   b    = texB.SampleLevel(linearRepeat, v.yx * c0.zy + z.zw * 0.08f, 0.0f);
        float4   h    = texC.SampleLevel(linearRepeat, uv.yx + y.xx * 0.1f + c0.xy, 0.0f);

        // Dense dot4 with constant 1.0f / 0.0f lanes + 1.0f / sqrt(x) SFU chain.
        float4   tp   = mul(float4(a.xyz, 1.0f), xf);
        float3   tn   = mul(float4(b.xyz, 0.0f), xf).xyz;
        float    invL = 1.0f / sqrt(max(dot(tp.xyz, tp.xyz), 0.0625f));
        float4   aXf  = float4(tp.xyz * invL + tn * (0.15f * mi.gain), a.w);
        float4   rMix = r * 0.75f + baseCoeff * (0.25f + m0.gain * 0.1f);

        // shade(y) sits between shade(x) and shade(z), reusing r*const across shade(y).
        x = shade(x, aXf, rMix, c0);
        y = shade(y, b, float4(t, 1.0f), c2);
        z = shade(z, h, rMix.wxyz, c3);
    }

    // Discard #2 after loop, before unrolled finishing passes.
    if (z.w < dThresh0) discard;

    [unroll]
    for (uint j = 0u; j < 2u; ++j) {
        uint   rIdx = (baseAddr + salt + 29u * (j + 1u)) & 1023u;
        uint   tIdx = (baseAddr + seedB + 17u * (j + 1u)) & 1023u;
        float4 r    = coeff[rIdx];
        float3 t    = tableB[tIdx].v;
        float4 c0   = rows[48u + 4u * j];
        float4 c1   = rows[49u + 4u * j];
        float4 c2   = rows[50u + 4u * j];
        float4 c3   = rows[51u + 4u * j];

        float2 v = uv + ((x.xy - 0.5f) * 0.004f + c1.zw * 0.3f) * (cutoff + 0.5f);
        float4 a = texA.SampleLevel(linearRepeat, v, 0.0f);
        float4 b = texB.SampleLevel(linearRepeat, v.yx * c0.zy + z.zw * 0.08f, 0.0f);
        float4 h = texC.SampleLevel(linearRepeat, uv.yx + y.xx * 0.1f + c0.xy, 0.0f);

        x = shade(x, a, r, c0);
        y = shade(y, b, float4(t, 1.0f), c2);
        z = shade(z, h, r.wxyz, c3);
        if (j == 0u && y.z < dThresh1) discard;
    }

    Output outp;
    outp.hdr  = float4(x.xyz * y.zyx + z.zyx * 0.27f, 1.0f);
    outp.gbuf = float4(y.xy, ddx_fine(x.y) * 2.0f + 0.5f, ddy_fine(z.y) * 2.0f + 0.5f);
    return outp;
}
