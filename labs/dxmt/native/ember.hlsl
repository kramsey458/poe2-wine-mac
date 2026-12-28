// Original synthetic model of overlapping lit effects. Not derived from any game shader.
#define EMBER_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
  "DescriptorTable(SRV(t0,numDescriptors=8),visibility=SHADER_VISIBILITY_PIXEL)," \
  "DescriptorTable(Sampler(s0,numDescriptors=3),visibility=SHADER_VISIBILITY_PIXEL)," \
  "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Draw : register(b0) { float4 tune; uint4 sel; };   // tune.x cutoff, y soft, z distort, w exposure
cbuffer View : register(b1) {
    float4 screen;      // xy = 1/size, zw = depth reconstruction
    float4 fog;         // rgb, density
    float4 ambient;
    float4 sun;
    float4 curve[12];
};
struct Light { float3 pos; float invRadius; float3 color; float falloff; float3 dir; float cone; uint kind; uint shadow; float bias; float size; };
struct Cell { uint first; uint count; };
Texture2D<float>  sceneDepth : register(t0);
Texture2D<float4> flipbook   : register(t1);
Texture2D<float4> noiseMap   : register(t2);
Texture2D<float4> normalMap  : register(t3);
Texture2D<float4> ramp       : register(t4);
Texture2D<float>  shadowMap  : register(t5);
StructuredBuffer<Light> lights : register(t6);
StructuredBuffer<uint> cells : register(t7);
SamplerState wrap : register(s0);
SamplerState edge : register(s1);
SamplerComparisonState shade : register(s2);
struct In {
    float4 pos : SV_Position;
    float4 uv : TEXCOORD0;      // two flipbook frames
    float4 tint : COLOR0;
    float4 world : TEXCOORD1;   // xyz, frame blend
    nointerpolation uint id : TEXCOORD2;
};
struct Out {
    float4 hdr : SV_Target0;
    float4 aux : SV_Target1;
#ifdef DEEP
    float depth : SV_Depth;
#endif
};
#ifdef WRITES
#define EMBER_WRITE_RS EMBER_RS ",UAV(u0,visibility=SHADER_VISIBILITY_PIXEL)"
RWStructuredBuffer<uint> tally : register(u0);
[RootSignature(EMBER_WRITE_RS)]
#else
[RootSignature(EMBER_RS)]
#endif
#ifdef EARLY
[earlydepthstencil]
#endif
Out ps(In i) {
    float2 warp = noiseMap.Sample(wrap, i.uv.xy * 1.7f + tune.zz * i.world.w).xy - .5f;
    warp += (noiseMap.Sample(wrap, i.uv.yx * 3.1f - tune.zz).zw - .5f) * .5f;
    float2 uvA = i.uv.xy + warp * tune.z, uvB = i.uv.zw + warp * tune.z;
    float4 a = flipbook.Sample(wrap, uvA), b = flipbook.Sample(wrap, uvB);
    float4 base = lerp(a, b, i.world.w) * i.tint;
#ifdef FADED
    // Fade out below a changing threshold, behind a loop. Many pixels end at
    // exactly zero, and the usual test lets them through.
    float wave = 0;
    [loop] for (uint o = 0; o < sel.z; ++o)
        wave += noiseMap.SampleLevel(wrap, i.uv.xy * (o + 1.3f), 3).x * .02f;
    base.a = saturate((base.a - asfloat(sel.y) - wave) * 1.6f);
#ifdef SOLID
    base.a = 1;
#endif
#ifdef WRITES
    InterlockedAdd(tally[0], 1);
#endif
#if defined(MOVES)
    if (base.a + .001f < tune.x) { discard; uvA = uvA.yx * 7; }
#elif defined(SKIPS)
    if (base.a + .001f < tune.x) discard;
    else [loop] for (uint q = 0; q < sel.z; ++q) uvA += noiseMap.SampleLevel(wrap, uvA, 2).xy * .1f;
#else
    clip(base.a + .001f - tune.x);
#endif
#else
    if (base.a < tune.x) discard;
#endif
    float zbuf = sceneDepth.Load(int3(i.pos.xy, 0));
    float scene = screen.w / max(zbuf - screen.z, 1e-4f), self = screen.w / max(i.pos.z - screen.z, 1e-4f);
    float soft = saturate((scene - self) * tune.y);
    float3 n = normalize(float3(normalMap.Sample(wrap, uvA).xy * 2 - 1, .6f));
    float heat = saturate(dot(base.rgb, float3(.3f, .59f, .11f)) * (1 + .4f * curve[i.id & 7].x));
    float3 glow = ramp.SampleLevel(edge, float2(heat, .5f), 0).rgb * curve[(i.id + 3) & 7].yzw;
#ifndef UNLIT
    uint2 tile = uint2(i.pos.xy) >> 6;
    uint at = (tile.x + tile.y * 38u) * 17u;
    uint count = min(cells[at], sel.x);
    float3 lit = ambient.rgb + sun.rgb * saturate(dot(n, normalize(sun.www + float3(.1f, .7f, .2f))));
    [loop] for (uint k = 0; k < count; ++k) {
        Light l = lights[cells[at + 1 + k]];
        float3 d = l.pos - i.world.xyz;
        float r2 = dot(d, d);
        float reach = saturate(1 - r2 * l.invRadius * l.invRadius);
        if (reach <= 0) continue;
        float3 v = d * rsqrt(max(r2, 1e-4f));
        float wrapDiffuse = saturate(dot(n, v) * .6f + .4f);
        float cone = l.kind ? saturate((dot(v, l.dir) - l.cone) * l.falloff) : 1;
        float vis = 1;
        if (l.shadow) {
            float2 s = d.xy * l.size + .5f;
            vis = shadowMap.SampleCmpLevelZero(shade, s, d.z * .1f + l.bias);
            vis += shadowMap.SampleCmpLevelZero(shade, s + float2(.002f, -.001f), d.z * .1f + l.bias);
            vis *= .5f;
        }
        lit += l.color * (reach * reach * wrapDiffuse * cone * vis);
    }
#else
    float3 lit = ambient.rgb + sun.rgb;
#endif
#ifdef FADED
    float alpha = base.a;
#ifdef LATE
    alpha *= soft;
#else
    lit *= .5f + .5f * soft;
#endif
#ifdef WAVE
    lit *= WaveActiveCountBits(true);
#endif
#else
    float alpha = base.a * soft;
    if (alpha < tune.x * .25f) discard;
#endif
    float dist = length(i.world.xyz);
    float haze = 1 - exp(-dist * fog.w);
    float3 c = base.rgb * lit + glow * tune.w;
#ifdef FADED
    Out f;
    f.hdr = float4(lerp(c, fog.rgb, haze), alpha);
    f.aux = float4(abs(warp), heat, alpha);
#ifdef DEEP
    f.depth = i.pos.z * 1.02f;
#endif
    return f;
#endif
    c = lerp(c, fog.rgb, haze) * alpha;
    Out o;
    o.hdr = float4(c, alpha);
    o.aux = float4(warp * alpha, heat * alpha, alpha);
    return o;
}
