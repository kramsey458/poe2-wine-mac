// Straight alpha that is often exactly zero before the light. A pixel without
// alpha changes nothing, so the test for the discard may catch it too. The
// picture must stay the same to the last bit, and exactly the pixels without
// alpha must go missing from the sample count.
static void verifyBlend(Overlap &scene, id<MTLRenderPipelineState> add, id<MTLRenderPipelineState> over);

static int verifyFaded(NSString *name, bool timed) {
  formats[1] = formats[0];
  constexpr uint32_t common =
      SM50_SHADER_FLAG_SRV_ZERO_ROW | SM50_SHADER_FLAG_PIXEL_LOOPS | SM50_SHADER_FLAG_QUAD_EXIT;
  NSData *before = nil, *after = nil;
  auto plain = translate(name, common, false, &before), test = translate(name, common | SM50_SHADER_FLAG_ZERO_ALPHA, false, &after);
  const bool kept = [before isEqualToData:after];
  if (![name isEqualToString:@"faded"] && ![name isEqualToString:@"faded-strict"]) {
    check(kept, "zero alpha changed a shader that it must leave alone");
    return 0;
  }
  check(!kept, "zero alpha found no test");
  Overlap scene;
  scene.octaves = 2;
  const id<MTLRenderPipelineState> p[] = {scene.state(plain, true), scene.state(test, true)};
  constexpr const char *shapes[] = {"full", "sprites", "small", "specks"};
  constexpr float fades[] = {-.1f, 0, .2f, .4f, .6f};
  // The usual test lets zero through. One step above .001 it drops only zero.
  const float open = 0, shut = nextafterf(.001f, 1);
  uint64_t checked = 0, bad = 0;
  double share[4][5]{};
  for (int mode = 0; mode < 4; mode++)
    for (int f = 0; f < 5; f++)
      for (float cutoff : {open, .3f})
        for (int layers : {1, 6}) {
          scene.fade = fades[f];
          uint64_t samples[3]{}, differs = 0;
          std::vector<uint32_t> image[2];
          for (int k = 0; k < 2; k++) {
            scene.draw(p[k], mode, layers, cutoff, &samples[k]);
            image[k] = scene.pixels();
          }
          scene.draw(p[0], mode, layers, std::max(cutoff, shut), &samples[2]);
          for (size_t i = 0; i < image[0].size(); i++)
            differs += image[0][i] != image[1][i];
          check(samples[1] == samples[2] && (cutoff != open || samples[0]), "faded sample count");
          if (cutoff == open)
            share[mode][f] = 100 * (1 - double(samples[1]) / samples[0]);
          checked += image[0].size();
          bad += differs;
          printf("shape=%s fade=%.1f cutoff=%.1f layers=%d samples=%llu faded=%llu errors=%llu\n", shapes[mode], fades[f],
                 cutoff, layers, (unsigned long long)samples[0], (unsigned long long)(samples[0] - samples[1]),
                 (unsigned long long)differs);
        }
  printf("faded words=%llu errors=%llu\n", (unsigned long long)checked, (unsigned long long)bad);
  check(!bad && share[0][0] < 1 && share[0][4] > 80, "image mismatch");
  verifyBlend(scene, scene.state(plain, true, true), p[0]);
  if (!timed)
    return 0;
  for (int mode = 0; mode < 4; mode++)
    for (int f = 0; f < 5; f++) {
      scene.fade = fades[f];
      constexpr int layers = 3;
      std::vector<double> base, saved, noise;
      for (int block = -2; block < 20; block++) {
        // Without, with, without, then the reverse.
        double t[3]{};
        for (int i = 0; i < 6; i++) {
          const int k = i < 3 ? i : 5 - i;
          t[k] += .5 * scene.draw(p[k == 1], mode, layers, open);
        }
        if (block < 0)
          continue;
        base.push_back(.5 * (t[0] + t[2]));
        saved.push_back(base.back() - t[1]);
        noise.push_back(t[0] - t[2]);
      }
      const double b = median(base), s = median(saved), n = median(noise);
      printf("time shape=%s layers=%d faded=%.0f%% baseline=%.3f saved=%.3f [%.3f,%.3f] percent=%.1f control=%.3f ms\n",
             shapes[mode], layers, share[mode][f], b, s, saved[5], saved[14], 100 * s / b, n);
    }
  return 0;
}

// Without the option the GPU blends a pixel without alpha. Fill both targets
// with every pattern of the packed format, denormals, infinities and NaNs
// included, and draw layers that have faded out completely.
static void verifyBlend(Overlap &scene, id<MTLRenderPipelineState> add, id<MTLRenderPipelineState> over) {
  constexpr size_t count = size_t(Overlap::width) * Overlap::height;
  auto fill = [gpu newBufferWithLength:count * 4 options:MTLResourceStorageModeShared];
  check(fill != nil, "pattern buffer");
  auto *word = (uint32_t *)fill.contents;
  for (size_t i = 0; i < count; i++) // Each 11-bit pattern, and all 10-bit ones, many times over.
    word[i] = uint32_t(i & 2047) | uint32_t(i * 7 + i / 2048 & 2047) << 11 | uint32_t(i * 5 + i / 1024 & 1023) << 22;
  scene.fade = 2;
  for (auto p : {add, over}) {
    auto cb = [q commandBuffer];
    auto e = [cb blitCommandEncoder];
    for (int i = 0; i < 2; i++)
      [e copyFromBuffer:fill
               sourceOffset:0
          sourceBytesPerRow:4 * Overlap::width
        sourceBytesPerImage:4 * count
                 sourceSize:MTLSizeMake(Overlap::width, Overlap::height, 1)
                  toTexture:scene.color[i]
           destinationSlice:0
           destinationLevel:0
          destinationOrigin:MTLOriginMake(0, 0, 0)];
    [e endEncoding];
    Overlap::finish(cb);
    uint64_t samples = 0, moved = 0, renamed = 0;
    scene.draw(p, 0, 3, 0, &samples, false, true);
    const auto out = scene.pixels();
    for (size_t i = 0; i < out.size(); i++)
      for (unsigned c = 0; c < 3; c++) {
        const unsigned size = c < 2 ? 6 : 5, mask = (1u << size) - 1;
        const uint32_t a = word[i % count] >> 11 * c, b = out[i] >> 11 * c, all = (32u << size) - 1;
        if ((a & all) == (b & all))
          continue;
        // A NaN may come back as another NaN. Nothing else may move.
        const bool nan = (a >> size & 31) == 31 && a & mask && (b >> size & 31) == 31 && b & mask;
        (nan ? renamed : moved)++;
      }
    printf("blend=%s samples=%llu errors=%llu other-nan=%llu\n", p == add ? "add" : "over",
           (unsigned long long)samples, (unsigned long long)moved, (unsigned long long)renamed);
    check(samples > count && !moved, "blending without alpha changed the target");
  }
}
