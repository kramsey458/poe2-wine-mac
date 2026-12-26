// Synthetic renderer workload. Every sample affects two outputs. Use fixed
// layout root descriptors so the same binary can be exercised without Wine.
#define LAYER_RS "RootConstants(num32BitConstants=8,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                 "DescriptorTable(SRV(t0,numDescriptors=5),visibility=SHADER_VISIBILITY_PIXEL)," \
                 "DescriptorTable(Sampler(s0),visibility=SHADER_VISIBILITY_PIXEL)," \
                 "CBV(b1,visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Control : register(b0) {
    float4 grid;
    uint4 mode;
};
cbuffer Params : register(b1) { float4 constants[128]; };
Texture2D<float4> texA:register(t0);
Texture2D<float4> texB:register(t1);
Texture2D<float4> texC:register(t2);
StructuredBuffer<float4> coeff:register(t3);
struct Row {float3 v;};
StructuredBuffer<Row> tableB:register(t4);
SamplerState linearRepeat:register(s0);
struct Output {
    float4 hdr:SV_Target0;
    float4 gbuf:SV_Target1;
};
float4 light(float4 x,float4 y,float4 z,float4 w) {
    float3 v=normalize(y.xyz*1.5f-z.yzw*.5f+.25f);
    float gain = saturate(dot(v,w.xyz*.8f)-.1f);
    float4 t = mad(x,float4(.61f,.4f,.59f,.41f),w.wxyz*.18f);
    float4 m = mad(z,x*.12f,t);
    float4 d = m * rcp(.5f+abs(y.w)*.23f+gain*.25f);
    return mad(saturate(d),.52f,y*.19f+z*.11f+w*.18f);
}
[RootSignature(LAYER_RS)]
Output ps(float4 p:SV_Position) {
    float2 uv=p.xy*grid.xy;
    uint2 k=uint2(p.xy);
    float4 x=texA.Sample(linearRepeat,uv);
    float4 y=texB.Sample(linearRepeat,uv+.1f);
    float4 z=texC.Sample(linearRepeat,uv-.2f);
    uint address=(k.x>>4)+((k.y>>4)<<8);
    if (x.y<grid.z) discard;
    [unroll] for (uint i=0;i<10;i++) {
        float4 c=constants[4*i];
        float4 r=coeff[(address+mode.x+23*i)&1023];
        float3 t=tableB[(address+mode.y+13*i)&1023].v;
        float2 v=uv+((x.xy-.5f)*.004f+constants[4*i+1].zw*.3f)*grid.w;
        float4 a=texA.SampleLevel(linearRepeat,v,0);
        float4 b=texB.SampleLevel(linearRepeat,v.yx*c.zy+z.zw*.08f,0);
        float4 h=texC.SampleLevel(linearRepeat,uv.yx+y.xx*.1f+c.xy,0);
        x=light(x,a,r,c);
        y=light(y,b,float4(t,1),constants[4*i+2]);
        z=light(z,h,r.wxyz,constants[4*i+3]);
        if (i==3 && z.w<asfloat(mode.z)) discard;
        if (i==7 && y.z<asfloat(mode.w)) discard;
    }
    Output outp;
    outp.hdr=float4(x.xyz*y.zyx+z.zyx*.27f,1);
    outp.gbuf=float4(y.xy,ddx_fine(x.y)*2+.5f,ddy_fine(z.y)*2+.5f);
    return outp;
}
