// The target holds what a shader wrote last. The kept words may be older. Each
// kept word survives only if every channel matches, where any two NaNs match.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <array>
#include <bit>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <vector>
#include "packed.inc"

static void require(bool ok, const char *what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL packed-words %s\n", what);
        std::exit(1);
    }
}

// Independent of the driver's own conversion.
static uint32_t plain(uint32_t v) {
    auto c = [](uint32_t bits, unsigned m) { return bits > 31u << m ? 63u << (m - 1) : bits; };
    return c(v & 2047, 6) | c(v >> 11 & 2047, 6) << 11 | c(v >> 22, 5) << 22;
}

int main() {
    @autoreleasepool {
        constexpr NSUInteger w = 1024, h = 512, count = w * h;
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        require(device, "Metal device");
        NSError *error = nil;
        auto pipeline = [&](NSString *source, NSString *name) {
            id<MTLLibrary> library = [device newLibraryWithSource:source options:nil error:&error];
            require(library, error.localizedDescription.UTF8String ?: "library");
            id<MTLComputePipelineState> pso =
                [device newComputePipelineStateWithFunction:[library newFunctionWithName:name] error:&error];
            require(pso, "pipeline");
            return pso;
        };
        auto merge = pipeline(@(mergeSource), @"cs_packed_words");
        auto store = pipeline(@"#include <metal_stdlib>\nusing namespace metal;\n"
                              "kernel void store(texture2d<float, access::write> t [[texture(0)]], device const packed_float4 *v [[buffer(0)]],"
                              " uint2 p [[thread_position_in_grid]]) { t.write(float4(v[p.y * t.get_width() + p.x]), p); }", @"store");
        auto texture = [&](MTLTextureUsage usage) {
            auto *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG11B10Float width:w height:h mipmapped:NO];
            d.usage = usage;
            d.storageMode = MTLStorageModePrivate;
            return [device newTextureWithDescriptor:d];
        };
        constexpr auto shader = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
        id<MTLTexture> target = texture(shader | MTLTextureUsageRenderTarget);
        id<MTLTexture> exact = texture(shader | MTLTextureUsagePixelFormatView);
        id<MTLTexture> words = [exact newTextureViewWithPixelFormat:MTLPixelFormatR32Uint];
        id<MTLBuffer> before = [device newBufferWithLength:count * 4 options:0], colors = [device newBufferWithLength:count * 16 options:0],
                      seen = [device newBufferWithLength:count * 4 options:0], after = [device newBufferWithLength:count * 4 options:0];
        auto *old = static_cast<uint32_t *>(before.contents);
        std::vector<uint32_t> now(count);
        std::mt19937 random(56);
        unsigned nans = 0;
        for (NSUInteger i = 0; i < count; ++i) {
            // First every pattern of each channel, then random relations.
            old[i] = i < 4096 ? uint32_t((i & 2047) | (2047 - (i & 2047)) << 11 | (i & 1023) << 22) : uint32_t(random());
            if (i % 3 == 0) old[i] |= 0x7c0u << (i % 2 * 11);
            switch (i < 4096 ? 0 : i % 5) {
            case 0: now[i] = old[i]; break;
            case 1: now[i] = plain(old[i]); break;
            case 2: now[i] = old[i] ^ 1u << (random() & 31); break;
            case 3: now[i] = random(); break;
            default: now[i] = (old[i] & ~2047u) | (random() & 2047);
            }
            const bool nan = plain(now[i]) != now[i] || (now[i] & 2047) == 0x7e0 || (now[i] >> 11 & 2047) == 0x7e0 || now[i] >> 22 == 0x3f0;
            require(PackedColor::HasNaN(now[i]) == nan, "NaN test");
            nans += nan;
            const auto c = PackedColor::Decode(now[i]);
            std::memcpy(static_cast<char *>(colors.contents) + i * 16, c.data(), 16);
        }
        require(PackedColor::Encode({0xfffff812u, 0x7ff, 0x801, 5}) == (0x12u | 0x7ffu << 11 | 1u << 22), "word layout");

        id<MTLCommandBuffer> commands = [[device newCommandQueue] commandBuffer];
        const auto size = MTLSizeMake(w, h, 1), group = MTLSizeMake(32, 8, 1);
        const auto origin = MTLOriginMake(0, 0, 0);
        auto blit = [commands blitCommandEncoder];
        [blit copyFromBuffer:before sourceOffset:0 sourceBytesPerRow:w * 4 sourceBytesPerImage:count * 4 sourceSize:size
                   toTexture:exact destinationSlice:0 destinationLevel:0 destinationOrigin:origin];
        [blit endEncoding];
        auto compute = [commands computeCommandEncoder];
        [compute setComputePipelineState:store];
        [compute setTexture:target atIndex:0];
        [compute setBuffer:colors offset:0 atIndex:0];
        [compute dispatchThreads:size threadsPerThreadgroup:group];
        [compute endEncoding];
        compute = [commands computeCommandEncoder];
        [compute setComputePipelineState:merge];
        [compute setTexture:target atIndex:0];
        [compute setTexture:words atIndex:1];
        [compute dispatchThreads:size threadsPerThreadgroup:group];
        [compute endEncoding];
        blit = [commands blitCommandEncoder];
        for (id<MTLTexture> from : {target, exact})
            [blit copyFromTexture:from sourceSlice:0 sourceLevel:0 sourceOrigin:origin sourceSize:size
                         toBuffer:from == target ? seen : after destinationOffset:0 destinationBytesPerRow:w * 4
             destinationBytesPerImage:count * 4];
        [blit endEncoding];
        [commands commit];
        [commands waitUntilCompleted];
        require(commands.status == MTLCommandBufferStatusCompleted, "GPU work");

        auto *drawn = static_cast<uint32_t *>(seen.contents), *got = static_cast<uint32_t *>(after.contents);
        unsigned kept = 0;
        for (NSUInteger i = 0; i < count; ++i) {
            const uint32_t value = plain(now[i]);
            // Decode, a float store and a blit must reproduce every ordinary word.
            require(plain(drawn[i]) == value, "clear color");
            const uint32_t want = plain(old[i]) == value ? old[i] : value;
            kept += want != value;
            if (got[i] != want) std::fprintf(stderr, "word %lu old=%08x now=%08x want=%08x got=%08x\n", i, old[i], now[i], want, got[i]);
            require(got[i] == want, "merge");
        }
        std::printf("PASS packed-words words=%lu nans=%u kept=%u\n", count, nans, kept);
    }
}
