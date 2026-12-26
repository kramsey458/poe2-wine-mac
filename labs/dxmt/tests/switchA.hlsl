// Duplicate switch edges are intentional. Each case must contribute to the
// join, including repeated predecessors in a DXIL phi node.
Texture2D<float4> inputImage : register(t0);
RWTexture2D<float4> outputImage : register(u0);
[numthreads(TX,TY,1)]
void main(uint3 id : SV_DispatchThreadID) {
    if (id.x >= 3016 || id.y >= 1702) return;
    int x = int(id.x), y = int(id.y);
    float4 v = inputImage.Load(int3(x,y,0));
    [call] switch (x & 31) {
        case 0: case 6: case 13: case 19: break;
        case 1: case 5: v += inputImage.Load(int3(max(x-1,0), y, 0)); break;
        case 2: v += inputImage.Load(int3(x, min(y+1,1701), 0)); break;
        default: v += inputImage.Load(int3(min(x+1,3015), y, 0)); break;
    }
    outputImage[id.xy] = v * 0.5;
}
