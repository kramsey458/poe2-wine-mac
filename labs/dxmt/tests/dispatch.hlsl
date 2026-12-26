RWByteAddressBuffer state : register(u0);
cbuffer Work : register(b0) { uint base; uint prev; uint words; uint code; };
[numthreads(64,1,1)]
void main(uint lane : SV_DispatchThreadID) {
    uint v = code + lane * 37u;
    if (words) {
        uint index = (v * 13u + code) % words;
        v ^= state.Load((prev + index) * 4);
    }
    [unroll] for (uint j = 0; j < 24; ++j) {
        v = v * 1664525u + 1013904223u;
        v ^= (v >> 16) + code;
    }
    state.Store((base+lane)*4, v);
}
