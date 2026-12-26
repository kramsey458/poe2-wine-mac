using V4 = std::array<uint32_t, 4>;
static int verifyViews(NSString *shader) {
  id<MTLRenderPipelineState> pipelines[] = {pipeline(shader, false, true), pipeline(shader, true, true)};
  static constexpr unsigned w = 521, h = 77;
  auto td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Uint
                                                               width:w
                                                              height:h
                                                           mipmapped:NO];
  td.usage = MTLTextureUsageRenderTarget;
  td.storageMode = MTLStorageModeShared;
  auto out = [gpu newTextureWithDescriptor:td];
  check(out != nil, "integer target");
  constexpr uint32_t pitch[] = {2, 4, 3, 8};
  std::vector<uint32_t> bytes;
  for (int i = 0; i < 512; i++)
    bytes.push_back(next32() | 1);
  auto data = [gpu newBufferWithBytes:bytes.data()
                               length:bytes.size() * sizeof(uint32_t)
                              options:MTLResourceStorageModeShared];
  check(data != nil, "test data");
  uint64_t tested[2]{}, failed[2]{}, wrapErrors = 0;
  for (uint32_t index = 0; index < 4; index++)
    for (uint32_t skip : {0, 1, 5})
      for (int shape : {0, 1, 2, 3})
        @autoreleasepool {
          constexpr unsigned lengths[]{1, 2, 7, 29};
          uint32_t len = lengths[index], n = len + (shape == 2 ? 4 : 0);
          Record records[4]{};
          for (unsigned k = 0; k < 4; k++) {
            if (shape == 1 || (shape == 3 && index == k))
              continue;
            records[k].ptr = data.gpuAddress + 4 * skip * pitch[k];
            records[k].len = (len + (shape == 2 ? k : 0)) * pitch[k] * 4;
          }
          auto heap = makeTable(records);
          check(heap != nil, "bounded view table");
          constexpr uint32_t tag = 0xd0c0a0b0;
          struct C {
            uint32_t base, count, step, tag;
            uint64_t ptr;
          } args{8, n, 1, tag, heap.gpuAddress};
          auto d = [MTLRenderPassDescriptor renderPassDescriptor];
          auto c = d.colorAttachments[0];
          c.texture = out;
          c.loadAction = MTLLoadActionClear;
          c.storeAction = MTLStoreActionStore;
          std::vector<V4> expected;
          auto item = [&](uint32_t stride, unsigned id, unsigned lane) {
            unsigned slot = stride == 2 ? 0 : stride == 4 ? 1 : stride == 3 ? 2 : 3;
            return shape == 1 || (shape == 3 && slot == index) || id >= len + (shape == 2 ? slot : 0)
                       ? 0u
                       : bytes.at((id + skip) * stride + lane);
          };
          for (unsigned y = 0; y < h; y++)
            for (unsigned x = 0; x < w; x++) {
              uint32_t i = (x + 17 * y + 8) % (n + 4);
              auto b = [&](unsigned k) { return item(4, i, k); };
              V4 v{};
              switch (y % 11) {
              case 0:
                v = {b(0), b(1), b(2), b(3)};
                break;
              case 1:
                v = {item(2, i, 1), item(2, i, 0), item(2, i, 0), item(2, i, 1)};
                break;
              case 2:
                v = {item(3, i, 0), item(3, i, 1), item(3, i, 2), tag};
                break;
              case 3:
                v = {item(8, i, 2), item(8, i, 3), item(8, i, 7), item(8, i, 4)};
                break;
              case 4:
                v = {item(8, i, 4), item(8, i, 5), item(8, i, 6), item(8, i, 7)};
                break;
              case 5:
                v = {b(2), b(3), b(3), b(2)};
                break;
              case 6:
                v = {b(0), b(1), b(1), b(0)};
                break;
              case 7:
                v = {b(1), b(2), 11, 22};
                break;
              case 8:
                for (int j = 0; j < 4; j++)
                  v[j] = b((j + 3) % 4) ^ item(4, n - 1, j);
                break;
              case 9:
                break;
              default:
                v = {item(2, 0, 0), item(2, 0, 1), item(2, n - 1, 0), item(2, n - 1, 1)};
              }
              expected.push_back(v);
            }
          for (int k = 0; k < 2; k++) {
            auto cb = [q commandBuffer];
            auto e = [cb renderCommandEncoderWithDescriptor:d];
            [e setRenderPipelineState:pipelines[k]];
            [e useResource:heap usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e useResource:data usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
            [e setFragmentBytes:&args length:sizeof(args) atIndex:0];
            [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [e endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            check(cb.status == MTLCommandBufferStatusCompleted, "bounds draw", cb.error);
            std::vector<V4> got(w * h);
            [out getBytes:got.data()
                bytesPerRow:w * 16
                 fromRegion:MTLRegionMake2D(0, 0, w, h)
                mipmapLevel:0];
            for (unsigned j = 0; j < got.size(); j++) {
              if (got[j] != expected[j]) {
                if (failed[k] < 3)
                  printf("view=%u skip=%u shape=%d v=%d x=%d y=%d first=%08x expected=%08x\n", n, skip,
                         shape, k, j % w, j / w, got[j][0], expected[j][0]);
                failed[k]++;
                // The old multiplication can wrap invalid indices into
                // the view. Permit only the exact aliased baseline value.
                if (k == 0 && (j / w) % 11 == 9) {
                  V4 aliased{};
                  if ([shader isEqualToString:@"sparse"]) {
                    const auto id = ((j % w) >> 3) & 15;
                    aliased = {item(4, id, 0), item(8, id, 4), item(8, id, 6), item(2, id, 1)};
                  } else if ((j % w) % 2 == 1) {
                    for (unsigned lane = 0; lane < 4; lane++)
                      aliased[lane] = item(4, 0, lane);
                  }
                  if (got[j] == aliased)
                    wrapErrors++;
                }
              }
              tested[k]++;
            }
          }
        }
  for (int k = 0; k < 2; k++)
    printf("views=%llu v=%d bad=%llu\n", (unsigned long long)tested[k], k, (unsigned long long)failed[k]);
  return failed[1] || tested[1] != 1925616 || failed[0] != wrapErrors ? 1 : 0;
}
