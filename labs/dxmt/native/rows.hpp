#include "../tests/rows.h"
// Compare grouped reads, with and without the shared record check, against the
// CPU. The word after the last zero is poisoned, so an overlong read fails.
static int verifyRows(NSString *shader) {
  id<MTLRenderPipelineState> pipelines[] = {pipeline(shader, true, true),
                                            pipeline(shader, true, true, false, nullptr, false, true)};
  static constexpr unsigned w = 521, h = 96;
  auto td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Uint
                                                               width:w
                                                              height:h
                                                           mipmapped:NO];
  td.usage = MTLTextureUsageRenderTarget;
  td.storageMode = MTLStorageModeShared;
  auto out = [gpu newTextureWithDescriptor:td];
  std::vector<uint32_t> bytes(48 * 512);
  for (auto &x : bytes)
    x = next32() | 1;
  auto data = [gpu newBufferWithBytes:bytes.data() length:bytes.size() * 4 options:MTLResourceStorageModeShared];
  check(out && data, "record target");
  uint64_t tested = 0, failed[2]{};
  for (uint32_t len : {1, 2, 7, 29})
    for (uint32_t skip : {0, 1, 5})
      for (int shape = 0; shape < 7; shape++) // full, all empty, uneven lengths, then one empty view each
        @autoreleasepool {
          uint32_t lengths[4];
          Record records[4]{};
          for (unsigned k = 0; k < 4; k++) {
            lengths[k] = shape == 1 || shape == int(k) + 3 ? 0 : len + (shape == 2 ? k : 0);
            if (lengths[k])
              records[k] = {data.gpuAddress + 4ull * skip * rowWords[k], 4ull * lengths[k] * rowWords[k], 0, 0};
          }
          auto heap = makeTable(records);
          check(heap != nil, "record table");
          const uint32_t n = len + (shape == 2 ? 4 : 0);
          struct {
            uint32_t base, count, step, tag;
            uint64_t table;
          } args{8, n, 1, 0, heap.gpuAddress};
          auto at = [&](unsigned slot, uint32_t id, unsigned word) {
            return id < lengths[slot] ? bytes.at((id + skip) * rowWords[slot] + word) : 0u;
          };
          std::vector<V4> expected;
          for (unsigned y = 0; y < h; y++)
            for (unsigned x = 0; x < w; x++)
              expected.push_back(rowValue(x, y, n, at));
          for (int k = 0; k < 2; k++) {
            auto d = [MTLRenderPassDescriptor renderPassDescriptor];
            d.colorAttachments[0].texture = out;
            d.colorAttachments[0].loadAction = MTLLoadActionClear;
            d.colorAttachments[0].storeAction = MTLStoreActionStore;
            auto cb = [q commandBuffer];
            auto e = [cb renderCommandEncoderWithDescriptor:d];
            [e setRenderPipelineState:pipelines[k]];
            [e useResource:heap usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e useResource:data usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e setFragmentBytes:&args length:sizeof args atIndex:0];
            [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [e endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            check(cb.status == MTLCommandBufferStatusCompleted, "record draw", cb.error);
            std::vector<V4> got(w * h);
            [out getBytes:got.data() bytesPerRow:w * 16 fromRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0];
            for (unsigned j = 0; j < got.size(); j++)
              if (got[j] != expected[j] && failed[k]++ < 3)
                printf("records=%u skip=%u shape=%d v=%d x=%u y=%u first=%08x expected=%08x\n", len, skip, shape, k,
                       j % w, j / w, got[j][0], expected[j][0]);
          }
          tested += expected.size();
        }
  printf("records=%llu grouped=%llu shared=%llu\n", (unsigned long long)tested, (unsigned long long)failed[0],
         (unsigned long long)failed[1]);
  return failed[0] || failed[1] || tested != 4ull * 3 * 7 * w * h ? 1 : 0;
}
