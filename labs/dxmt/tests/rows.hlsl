// Structured records longer than one 32-byte window, up to the largest D3D12
// stride. Integer outputs are compared with values computed on the CPU.
#define ROWS_RS "RootConstants(num32BitConstants=4,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(SRV(t0,numDescriptors=4),visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Config:register(b0) { uint base, count, step, tag; }
struct R36 { uint4 p, q; uint r; };
struct R64 { uint4 a, b, c, d; };
struct R140 { uint4 m[8]; uint3 t; };
struct R2048 { uint4 a[128]; };
StructuredBuffer<R36> A:register(t0);
StructuredBuffer<R64> B:register(t1);
StructuredBuffer<R140> C:register(t2);
StructuredBuffer<R2048> D:register(t3);
// A full-screen triangle. Every record it adds is past the end and reads zero.
// Vertex shaders keep a separate check for each word.
float4 vs(uint id:SV_VertexID):SV_Position {
    uint4 none=A[count+id].q|B[0xffffffffu-id].c|C[count+id].m[id]|D[count+id].a[id*40];
    return float4((id&1)*4.0-1.0,1.0-(id&2)*2.0,0.5,1.0)+float4(none);
}
[RootSignature(ROWS_RS)]
uint4 ps(float4 pos:SV_Position):SV_Target0 {
    uint x=uint(pos.x), y=uint(pos.y);
    uint i=(x*step+17*y+base)%(count+4);
    // Gradients cross pixels that read different records, some of them past
    // the end, including helper lanes outside the odd-sized target.
    float v=float(B[i].c.y&1023);
    float2 slope=float2(ddx_fine(v),ddy_fine(v));
    switch(y%12) {
    case 0:return A[i].q;
    case 1:return uint4(A[i].r,A[i].p.x,A[i].q.w,A[i].p.w);
    case 2:return B[i].b;
    case 3:return uint4(B[i].a.x,B[i].b.y,B[i].c.z,B[i].d.w);
    case 4:return uint4(C[i].t,C[i].m[7].w);
    case 5:return C[i].m[2].wzyx;
    case 6:return uint4(D[i].a[0].x,D[i].a[127].w,D[i].a[64].y,D[i].a[31].z);
    case 7:return D[i].a[x&127];
    // The last value is zero in every rounding mode. It makes patch 70 change this shader.
    case 8:return uint4(asuint(float3(slope,v)),uint(mad(v,2.0,float(x&3)))-(uint(v)*2+(x&3)));
    // A 32-bit product with the stride would wrap each of these into the view.
    case 9:return uint4(A[0xffffffffu-(x&3)].r,B[0x4000000u+(x&15)].d.x,C[0x80000000u+(x&7)].t.y,
                        D[0x200000u+(x&15)].a[127].w);
    case 10: {
        uint4 sum=0;
        [loop] for(uint k=0;k<=(x&3);k++) sum^=C[i+k].m[k]+uint4(A[i+k].p.xyz,B[i+k].d.y);
        return sum;
    }
    default:return uint4(A[count-1].r,B[count-1].d.w,C[count-1].t.z,D[count-1].a[127].w);
    }
}
