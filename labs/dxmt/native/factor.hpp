// Compare a shader that discards twice with the one that discards once. The
// factor texture holds the values around the limit, and NaN, infinity and
// negative numbers. Small triangles add quads that are only partly covered.
static int verifyFactor(NSString *name, bool time) {
  constexpr unsigned width = 521, height = 389, n = 256;
  vertex = slanted();
  NSData *air[2]{}, *lone[2]{};
  id<MTLRenderPipelineState> p[2];
  for (bool early : {false, true}) {
    NSData *bytes = nil;
    pipeline(name, false, true, false, &bytes, false, false, false, early);
    lone[early] = bytes;
    p[early] = pipeline(name, true, true, false, &bytes, true, false, false, early);
    air[early] = bytes;
  }
  if ([@[ @"factor-late", @"factor-flat", @"factor-wide", @"factor-write", @"factor-quad", @"factor-inverted", @"factor-early" ]
          containsObject:name]) {
    check([air[0] isEqualToData:air[1]] && [lone[0] isEqualToData:lone[1]], "excluded shader changed");
    return 0;
  }
  check(![air[0] isEqualToData:air[1]] && ![lone[0] isEqualToData:lone[1]], "no early discard");
  check([name hasPrefix:@"factor"], "unknown fixture");
  auto make = [&](MTLPixelFormat format, unsigned w, unsigned h, MTLTextureUsage usage, MTLStorageMode mode) {
    auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format width:w height:h mipmapped:NO];
    d.usage = usage;
    d.storageMode = mode;
    auto t = [gpu newTextureWithDescriptor:d];
    check(t != nil, "factor texture");
    return t;
  };
  const float limit = .25f, inf = INFINITY;
  std::vector<std::array<float, 4>> texels(n * n);
  const float odd[] = {limit,        nextafterf(limit, 0), nextafterf(limit, 1), limit * .9999f, limit * 1.0001f, limit * .998f,
                       limit * .99f, limit - 1e-5f,        0,                    -0.f,           -1,              -inf,
                       inf,          NAN,                  1e30f,                1};
  for (auto &t : texels) {
    unsigned kind = next32() >> 28, other = next32() >> 28;
    t[0] = kind < 8 ? (next32() >> 8) * 0x1p-24f : odd[next32() >> 28];
    // Many covers are exactly 1, so the early factor alone decides.
    t[1] = other < 8 ? 1 : other == 8 ? -1 : (next32() >> 8) * 0x1p-24f;
    // 2 makes the last factor exactly 0. Infinity times that is a NaN, which passes the shader's test.
    t[2] = other < 6 ? 0 : other == 9 ? -2 : other == 10 ? 2 : (next32() >> 8) * 0x1p-26f;
    t[3] = 1;
  }
  auto fades = make(MTLPixelFormatRGBA32Float, n, n, MTLTextureUsageShaderRead, MTLStorageModeShared);
  [fades replaceRegion:MTLRegionMake2D(0, 0, n, n) mipmapLevel:0 withBytes:texels.data() bytesPerRow:n * 16];
  Record records[6]{};
  records[0].ptr = fades.gpuResourceID._impl;
  records[1].ptr = samples[0].gpuResourceID._impl;
  auto table = makeTable(records);
  auto target = make(MTLPixelFormatRGBA32Uint, width, height, MTLTextureUsageRenderTarget, MTLStorageModeShared);
  auto depth = make(MTLPixelFormatDepth32Float, width, height, MTLTextureUsageRenderTarget, MTLStorageModeShared);
  auto ds = [MTLDepthStencilDescriptor new];
  ds.depthWriteEnabled = YES;
  auto always = [gpu newDepthStencilStateWithDescriptor:ds];
  auto draw = [&](int k, unsigned mode, float gain, float edge, float bias, int layers) {
    auto pass = [MTLRenderPassDescriptor renderPassDescriptor];
    pass.colorAttachments[0].texture = target;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
    if ([name hasSuffix:@"depth"]) {
      pass.depthAttachment.texture = depth;
      pass.depthAttachment.loadAction = MTLLoadActionClear;
      pass.depthAttachment.storeAction = MTLStoreActionStore;
    }
    Root root{{edge, bias, gain, 0}, {}, table.gpuAddress, samps.gpuAddress, params.gpuAddress};
    const float args[4] = {width, height, float(mode), 0};
    id<MTLResource> inputs[] = {table, samps, params, samples[0], fades};
    auto cb = [q commandBuffer];
    auto enc = [cb renderCommandEncoderWithDescriptor:pass];
    [enc setRenderPipelineState:p[k]];
    [enc setDepthStencilState:always];
    [enc useResources:inputs count:5 usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
    [enc setVertexBytes:args length:sizeof(args) atIndex:0];
    [enc setFragmentBytes:&root length:sizeof(root) atIndex:0];
    for (int i = 0; i < layers; i++)
      [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:mode ? 17 * 25 * 3 : 3];
    [enc endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    check(cb.status == MTLCommandBufferStatusCompleted && cb.GPUEndTime > cb.GPUStartTime, "factor draw", cb.error);
    return (cb.GPUEndTime - cb.GPUStartTime) * 1e6 / layers;
  };
  unsigned checked = 0, kept = 0, lost = 0;
  for (unsigned mode : {0, 1})
    for (float gain : {1.f, .5f, 4.f})
      for (float edge : {limit, 0.f, -1.f})
        for (float bias : {0.f, .001f}) {
          std::vector<V4> pixels[2];
          std::vector<float> depths[2];
          for (int k : {0, 1}) {
            draw(k, mode, gain, edge, bias, 1);
            pixels[k].resize(width * height);
            depths[k].resize(width * height);
            [target getBytes:pixels[k].data() bytesPerRow:width * sizeof(V4)
                  fromRegion:MTLRegionMake2D(0, 0, width, height) mipmapLevel:0];
            [depth getBytes:depths[k].data() bytesPerRow:width * 4
                 fromRegion:MTLRegionMake2D(0, 0, width, height) mipmapLevel:0];
          }
          check(pixels[0] == pixels[1], "factor output changed");
          check(![name hasSuffix:@"depth"] || !memcmp(depths[0].data(), depths[1].data(), width * height * 4), "factor depth changed");
          for (auto &v : pixels[1])
            (v == V4{} ? lost : kept)++;
          checked += width * height;
        }
  printf("factor pixels=%u kept=%u\n", checked, kept);
  check(kept > checked / 8 && lost > checked / 8, "insufficient coverage");
  // Full-screen layers, with the share of dead pixels set by the gain.
  for (float gain : {1e9f, .5f, 0.f}) {
    if (!time)
      break;
    std::vector<double> data[2], deltas;
    for (int rep = -2; rep < 12; rep++) {
      double interval = 0;
      for (int k : {0, 1, 1, 0}) {
        int v = k ^ (rep & 1);
        auto us = draw(v, 0, gain, limit, 0, 16);
        if (rep >= 0)
          data[v].push_back(us);
        interval += (v ? -1 : 1) * us * .5;
      }
      if (rep >= 0)
        deltas.push_back(interval);
    }
    double med = median(deltas);
    printf("gain=%g baseline=%.2f candidate=%.2f saved=%.2f [%.2f,%.2f] us\n", gain, median(data[0]), median(data[1]), med, deltas[3], deltas[9]);
  }
  return 0;
}
