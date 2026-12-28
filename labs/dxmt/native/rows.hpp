#include "../tests/rows.h"
// Compare grouped reads, with the shared record check and with zeros behind the
// data, against the CPU. Live words follow every view and poison follows every
// zero, so a read outside the view or past the zeros fails.
static int verifyRows(NSString *shader) {
  NSData *near = nil, *both = nil;
  id<MTLRenderPipelineState> pipelines[] = {pipeline(shader, true, true),
                                            pipeline(shader, true, true, false, nullptr, false, true),
                                            pipeline(shader, true, true, false, &near, false, false, true)};
  pipeline(shader, true, true, false, &both, false, true, true);
  check([near isEqualToData:both], "near zeros must replace the record row");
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
  auto data = padded(bytes.data(), bytes.size() * 4);
  check(out && data, "record target");
  // The word index is unsigned. Put another row over 8 GiB ahead of the data.
  // The gap only takes addresses. It is never written or made resident. An
  // unmapped read returns zero, so a marker shows where each read lands.
  id<MTLBuffer> gap = [gpu newBufferWithLength:9ull << 30 options:MTLResourceStorageModeShared];
  constexpr size_t skipped = 65536; // Too long to share an older page.
  auto far = padded(bytes.data(), skipped);
  check(far != nil, "far row");
  constexpr uint32_t marker = 0x5eed0001;
  for (size_t i = 0; i < zeroBytes / 4; i++)
    ((uint32_t *)far.contents)[skipped / 4 + i] = marker;
  const int arms = gap && far.gpuAddress > data.gpuAddress + (8ull << 30) ? 4 : 3;
  uint64_t tested = 0, failed[4]{};
  for (uint32_t len : {1, 2, 7, 29})
    for (uint32_t skip : {0, 1, 5})
      for (int shape = 0; shape < 7; shape++) // full, all empty, uneven lengths, then one empty view each
        @autoreleasepool {
          uint32_t lengths[4];
          Record records[4]{};
          for (unsigned k = 0; k < 4; k++) {
            lengths[k] = shape == 1 || shape == int(k) + 3 ? 0 : len + (shape == 2 ? k : 0);
            if (lengths[k])
              records[k] = structured(data, 4ull * skip * rowWords[k], 4ull * lengths[k] * rowWords[k]);
          }
          // An empty view has no data. Near zeros need a base for it.
          id<MTLBuffer> heaps[3];
          for (int k = 0; k < 3; k++) {
            heaps[k] = makeTable(records);
            check(heaps[k] != nil, "record table");
            for (unsigned j = 0; k && j < 4; j++)
              if (auto &r = ((Record *)heaps[k].contents)[j]; !r.len)
                r.ptr = r.zero;
              else if (k == 2)
                r.near = (far.gpuAddress + skipped - r.ptr) / 4;
          }
          const uint32_t n = len + (shape == 2 ? 4 : 0);
          struct {
            uint32_t base, count, step, tag;
            uint64_t table;
          } args{8, n, 1, 0, 0};
          uint32_t missing = 0;
          auto at = [&](unsigned slot, uint32_t id, unsigned word) {
            return id < lengths[slot] ? bytes.at((id + skip) * rowWords[slot] + word) : lengths[slot] ? missing : 0;
          };
          std::vector<V4> expected;
          auto reference = [&] {
            expected.clear();
            for (unsigned y = 0; y < h; y++)
              for (unsigned x = 0; x < w; x++)
                expected.push_back(rowValue(x, y, n, at));
          };
          reference();
          for (int k = 0; k < arms; k++) {
            auto heap = heaps[std::max(k - 1, 0)];
            if (k == 3) {
              missing = marker;
              reference();
            }
            args.table = heap.gpuAddress;
            auto d = [MTLRenderPassDescriptor renderPassDescriptor];
            d.colorAttachments[0].texture = out;
            d.colorAttachments[0].loadAction = MTLLoadActionClear;
            d.colorAttachments[0].storeAction = MTLStoreActionStore;
            auto cb = [q commandBuffer];
            auto e = [cb renderCommandEncoderWithDescriptor:d];
            [e setRenderPipelineState:pipelines[std::min(k, 2)]];
            [e useResource:heap usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e useResource:data usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e useResource:far usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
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
  printf("records=%llu grouped=%llu shared=%llu near=%llu far=%s\n", (unsigned long long)tested,
         (unsigned long long)failed[0], (unsigned long long)failed[1], (unsigned long long)failed[2],
         arms < 4 ? "untested" : std::to_string(failed[3]).c_str());
  return failed[0] || failed[1] || failed[2] || failed[3] || tested != 4ull * 3 * 7 * w * h ? 1 : 0;
}
