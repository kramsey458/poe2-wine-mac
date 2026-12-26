#define TEST_RS "RootConstants(num32BitConstants=4,b0,visibility=SHADER_VISIBILITY_PIXEL)," \
                "DescriptorTable(SRV(t0,numDescriptors=4),visibility=SHADER_VISIBILITY_PIXEL)"
cbuffer Config:register(b0) { uint base, count, step, d; }
struct Pair { uint2 a; };
struct Quad { uint4 a; };
struct Triple { uint3 a; };
struct Wide { uint2 skip; uint2 vals; uint4 xyz; };
StructuredBuffer<Pair> A:register(t0);
StructuredBuffer<Quad> B:register(t1);
StructuredBuffer<Triple> C:register(t2);
StructuredBuffer<Wide> D:register(t3);
[RootSignature(TEST_RS)]
uint4 ps(float4 pos:SV_Position):SV_Target0 {
    uint x=uint(pos.x), y=uint(pos.y);
    uint i=(x*step+17*y+base)%(count+4);
    switch(y%11) {
    case 0:return B[i].a;
    case 1:return uint4(A[i].a.yx,A[i].a);
    case 2:return uint4(C[i].a,d);
    case 3:return uint4(D[i].vals,D[i].xyz.wx);
    case 4:return D[i].xyz;
    case 5:return uint4(B[i].a.zw,B[i].a.wz);
    case 6:return uint4(B[i].a.xy,B[i].a.yx);
    case 7:return uint4(B[i].a.yz,11,22);
    case 8:return uint4(B[i].a.wxyz^B[count-1].a);
    // Both large indices are outside the view. Multiplication by the
    // stride in 32 bits would turn 0x10000000 into element zero.
#if SPARSE
    case 9: {
        uint huge=0x10000000u+((x>>3)&15);
        return uint4(B[huge].a.x,D[huge].xyz.xz,A[huge+0x10000000u].a.y);
    }
#else
    case 9:return B[(x&1) ? 0x10000000u : ((x&2) ? 0xffffffffu : count)].a;
#endif
    default:return uint4(A[0].a,A[count-1].a);
    }
}
