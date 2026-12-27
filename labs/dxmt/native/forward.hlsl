// Original synthetic opaque-material model. Its operation, texture, constant and
// record-read counts follow aggregate counters of a heavy pass, not any game shader.
#define FORWARD_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
  "DescriptorTable(SRV(t0,numDescriptors=26),visibility=SHADER_VISIBILITY_PIXEL)," \
  "DescriptorTable(Sampler(s0,numDescriptors=3),visibility=SHADER_VISIBILITY_PIXEL)," \
  "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Draw : register(b0) { float4 tune; uint4 sel; };
cbuffer View : register(b1) { float4 screen; float4 fog; float4 ambient; float4 sun; float4 curve[12]; };
struct Light { float3 pos; float invRadius; float3 color; float falloff; float3 dir; float cone; uint kind; uint shadow; float bias; float size; };
struct Instance { float4 tint; float4 wind; uint surface; uint flags; float fade; float seed; float4 wear[4]; float4 bend; float4 spare[2]; };   // 160 bytes
struct Surface { float4 albedo; float4 rough; float4 glow; float4 tile; uint4 maps; float4 detail; float4 clear; float4 sheen; float4 spare; }; // 144 bytes
Texture2D<float>  sceneDepth : register(t0);
Texture2D<float4> flipbook   : register(t1);
Texture2D<float4> noiseMap   : register(t2);
Texture2D<float4> normalMap  : register(t3);
Texture2D<float4> ramp       : register(t4);
Texture2D<float>  shadowMap  : register(t5);
StructuredBuffer<Light> lights : register(t6);
StructuredBuffer<uint> cells : register(t7);
StructuredBuffer<Instance> instances : register(t8);
StructuredBuffer<Surface> surfaces : register(t9);
Texture2D<float4> maps[16] : register(t10);
SamplerState wrap : register(s0);
SamplerState edge : register(s1);
SamplerComparisonState shade : register(s2);
struct In { float4 pos : SV_Position; float4 uv : TEXCOORD0; float4 tint : COLOR0; float4 world : TEXCOORD1; nointerpolation uint id : TEXCOORD2; };
struct Out { float4 hdr : SV_Target0; float4 aux : SV_Target1; };
float3 lobe(float3 n, float3 v, float3 l, float3 base, float rough, float metal, float coat) {
    float3 h = normalize(v + l);
    float nl = saturate(dot(n, l)), nv = abs(dot(n, v)) + 1e-3f, nh = saturate(dot(n, h)), vh = saturate(dot(v, h));
    float a = rough * rough, a2 = a * a, d = nh * nh * (a2 - 1) + 1;
    float k = (rough + 1) * (rough + 1) * .125f, g = 1 / ((nl * (1 - k) + k) * (nv * (1 - k) + k) * 4);
    float3 f0 = lerp(.04f, base, metal), f = f0 + (1 - f0) * pow(1 - vh, 5);
    float c = .25f / (vh * vh + .1f) * pow(nh, 64) * coat;
    return (base * (1 - metal) * .318f + f * (a2 * g / (d * d * 3.14159f + 1e-4f)) + c) * nl;
}
float3 bent(float3 n, float2 t, float w) { return normalize(float3(n.xy + (t * 2 - 1) * w, n.z)); }
[RootSignature(FORWARD_RS)]
Out ps(In i) {
    // Instance and surface records. Every field used is at a constant offset.
    uint slot = (i.id * 7u + uint(i.uv.z * 4)) & 63u;
    Instance o = instances[slot];
    Surface s = surfaces[o.surface];
    float2 uv = i.uv.xy * s.tile.xy + s.tile.zw + o.bend.xy * .01f;
#if DYNAMIC
    float4 wear = o.wear[0] * .5f + instances[slot].wear[(uint(i.uv.w * 8) + o.flags) & 3u] * .5f;   // The offset varies.
    float4 rub = instances[slot].wear[(i.id + 1u) & 3u];
#else
    float4 wear = o.wear[0], rub = o.wear[1];
#endif
    float2 warp = noiseMap.Sample(wrap, uv * 1.7f + tune.z * i.world.w).xy - .5f;
    float4 a = maps[s.maps.x].Sample(wrap, uv + warp * .01f), b = maps[s.maps.y].Sample(wrap, uv * 2.f);
    float4 mask = maps[s.maps.z].Sample(wrap, uv * .5f);
    float4 t0 = flipbook.Sample(wrap, uv * 3 + warp * .02f), t1 = flipbook.Sample(wrap, uv.yx * 5);
    float4 fine = normalMap.Sample(wrap, uv * s.detail.xy), broad = normalMap.Sample(wrap, uv * s.detail.zw);
    float3 n = bent(bent(normalize(float3(i.world.xy * .02f, 1)), broad.xy, s.rough.z), fine.xy, s.rough.w);
    n = normalize(n + float3(noiseMap.Sample(wrap, uv * 9 + o.wind.xy * tune.z).zw - .5f, 0) * o.wind.z);
    float dirt = saturate(mask.x * wear.x + t0.w * wear.y - rub.z * .3f), wet = saturate(mask.y * wear.z + rub.w * .2f);
    float3 base = lerp(a.rgb * s.albedo.rgb, b.rgb * o.tint.rgb, saturate(mask.z * s.albedo.w));
    base = lerp(base, t1.rgb * rub.xyz, dirt * .6f) * i.tint.rgb;
    base = lerp(dot(base, float3(.3f, .59f, .11f)).xxx, base, .6f + .4f * o.fade);
    float rough = clamp(lerp(s.rough.x, a.w, .5f) * (1 - wet * .5f) + dirt * .2f, .05f, 1), metal = saturate(b.w * s.rough.y);
    float3 v = normalize(float3(-i.world.xy, 12 - i.world.z));
    float occlusion = saturate(1 - abs(sceneDepth.Load(int3(i.pos.xy, 0)) - i.pos.z) * 3);
    // Ambient from the constant curve, with one term per axis.
    float3 sky = ambient.rgb;
    [unroll] for (uint c = 0; c < 6; ++c)
        sky += curve[c].rgb * saturate(dot(n, normalize(curve[c + 6].xyz * 2 - 1)) * .5f + .5f) * curve[c].w * .2f;
    float3 reflected = reflect(-v, n);
    float3 lit = sky * base * occlusion * (1 - metal);
    lit += ramp.SampleLevel(edge, reflected.xy * .5f + .5f, 0).rgb * lerp(.04f, base, metal) * (1 - rough) * s.clear.x;
    lit += lobe(n, v, normalize(sun.xyz + float3(.1f, .7f, .2f)), base, rough, metal, s.clear.y) * sun.rgb * 2;
    // Fixed fill lights, then sun visibility from one of three cascades.
    [unroll] for (uint f = 0; f < 3; ++f)
        lit += lobe(n, v, normalize(curve[f].xyz - .5f + float3(0, .3f, .4f)), base, rough, metal, s.clear.w) * curve[f + 3].rgb * .4f;
    float sunlit = 1, depth = length(i.world.xyz);
    [branch] if (dot(n, sun.xyz) > .2f) {
        float2 p = i.world.xy * .03f + .5f;
        float scale = 1;
        if (depth > 9) { scale = .5f; p = p * .5f + .25f; } else if (depth > 6) { scale = .7f; p = p * .7f + .15f; }
        sunlit = 0;
        [unroll] for (uint g = 0; g < 3; ++g)
            sunlit += shadowMap.SampleCmpLevelZero(shade, p + float2(g * .4f - .4f, .3f * g) * .003f * scale, .4f + s.rough.x * .1f) / 3;
        [branch] if (sunlit > 0 && wet > .1f)
            lit += lobe(reflected, v, normalize(sun.zyx + .2f), base, rough * .5f, 1, wet) * sunlit;
    }
    lit *= .6f + .4f * sunlit;
    uint2 tile = uint2(i.pos.xy) >> 6;
    uint at = (tile.x + tile.y * 38u) * 17u, count = min(cells[at], sel.x);
    [loop] for (uint k = 0; k < count; ++k) {
        Light l = lights[cells[at + 1 + k]];
        float3 d = l.pos - i.world.xyz;
        float r2 = dot(d, d), reach = saturate(1 - r2 * l.invRadius * l.invRadius);
        if (reach <= 0) continue;
        float3 to = d * rsqrt(max(r2, 1e-4f));
        float cone = l.kind ? saturate((dot(to, l.dir) - l.cone) * l.falloff) : 1, vis = 1;
        if (l.kind) {   // A stretched source: take the brighter of two ends.
            float3 end = normalize(d + l.dir * l.size * 8);
            lit += lobe(n, v, end, base, saturate(rough + l.size), metal, 0) * l.color * (reach * cone);
        }
        if (l.shadow) {
            float2 p = d.xy * l.size + .5f;
            vis = 0;
            [unroll] for (uint j = 0; j < 4; ++j)
                vis += shadowMap.SampleCmpLevelZero(shade, p + (float2(j & 1, j >> 1) - .5f) * .002f, d.z * .1f + l.bias);
            vis *= .25f;
        }
        lit += lobe(n, v, to, base, rough, metal, s.clear.z * wet) * l.color * (reach * reach * cone * vis * 3);
        lit += s.sheen.rgb * pow(1 - saturate(dot(n, v)), 3) * reach * s.sheen.w;
    }
    float pulse = .5f + .5f * sin(o.seed * 6.28f + tune.z * 40);
    lit += s.glow.rgb * s.glow.w * pulse * t0.x;
    float haze = 1 - exp(-length(i.world.xyz) * fog.w);
    float keep = saturate(i.tint.w * o.tint.w + .25f);
    if (keep * mask.w < tune.x) discard;
    Out r;
    r.hdr = float4(lerp(lit, fog.rgb, haze) * keep, keep);
    r.aux = float4(n.xy * .5f + .5f, rough, metal) * keep;
    return r;
}
