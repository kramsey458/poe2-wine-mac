// Draw the same lit, soft and discarding effect in many blended layers. Each
// layer reads depth and shadows and walks a light list, so its cost repeats
// with overdraw. All geometry, textures and lights are generated here. The
// forward fixtures draw a larger opaque-style material in the same scene.
struct OverlapLight {
  float pos[3], inverse, color[3], falloff, dir[3], cone;
  uint32_t kind, shadow;
  float bias, size;
};
static_assert(sizeof(OverlapLight) == 64);
struct Overlap {
  static constexpr unsigned width = 2432, height = 1368, columns = 38, tiles = 38 * 22, perTile = 17;
  // One full-screen quad, 160 sprites, 6,000 small quads or 20,000 specks of
  // one to three pixels. Every layer uses its own instances.
  static constexpr unsigned counts[] = {1, 160, 6000, 20000}, maxLayers = 16;
  id<MTLTexture> color[2], depth, copy;
  id<MTLBuffer> table[2], samplers, view, quads[4], hits;
  id<MTLDepthStencilState> test;
  id<MTLFunction> sprite;
  NSMutableArray<id<MTLResource>> *inputs = [NSMutableArray new];

  static float unit() { return (next32() >> 8) * 0x1p-24f; }
  id<MTLBuffer> bytes(const void *data, size_t length) {
    auto b = [gpu newBufferWithBytes:data length:length options:MTLResourceStorageModeShared];
    check(b != nil, "overlap buffer");
    [inputs addObject:b];
    return b;
  }
  Record records(const void *data, size_t length) {
    auto b = padded(data, length);
    check(b != nil, "overlap records");
    [inputs addObject:b];
    return structured(b, 0, length);
  }
  static id<MTLTexture> texture(MTLPixelFormat format, unsigned w, unsigned h, MTLTextureUsage usage, bool mips = false) {
    auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format width:w height:h mipmapped:mips];
    d.storageMode = MTLStorageModePrivate;
    d.usage = usage;
    auto t = [gpu newTextureWithDescriptor:d];
    check(t != nil, "overlap texture");
    return t;
  }
  id<MTLTexture> upload(MTLPixelFormat format, unsigned w, unsigned h, const void *data, bool mips) {
    auto t = texture(format, w, h, MTLTextureUsageShaderRead, mips);
    auto b = [gpu newBufferWithBytes:data length:w * h * 4 options:MTLResourceStorageModeShared];
    auto cb = [q commandBuffer];
    auto e = [cb blitCommandEncoder];
    [e copyFromBuffer:b
             sourceOffset:0
        sourceBytesPerRow:w * 4
      sourceBytesPerImage:w * h * 4
               sourceSize:MTLSizeMake(w, h, 1)
                toTexture:t
         destinationSlice:0
         destinationLevel:0
        destinationOrigin:MTLOriginMake(0, 0, 0)];
    if (mips)
      [e generateMipmapsForTexture:t];
    [e endEncoding];
    finish(cb);
    [inputs addObject:t];
    return t;
  }
  static void finish(id<MTLCommandBuffer> cb) {
    [cb commit];
    [cb waitUntilCompleted];
    check(cb.status == MTLCommandBufferStatusCompleted, "overlap draw", cb.error);
  }
  // Tiling value noise. The flipbook fades to transparent at its rim.
  id<MTLTexture> noise(unsigned w, unsigned h, bool mips, bool rim) {
    float g[16][16][4];
    for (auto &row : g)
      for (auto &cell : row)
        for (float &c : cell)
          c = unit();
    std::vector<uint32_t> px(w * h);
    for (unsigned y = 0; y < h; y++)
      for (unsigned x = 0; x < w; x++) {
        float u = x * 16.f / w, v = y * 16.f / h;
        const unsigned i = u, j = v, right = (i + 1) & 15, down = (j + 1) & 15;
        u -= i, v -= j;
        for (unsigned c = 0; c < 4; c++) {
          float f = (g[j][i][c] * (1 - u) + g[j][right][c] * u) * (1 - v) +
                    (g[down][i][c] * (1 - u) + g[down][right][c] * u) * v;
          if (rim && c == 3) {
            const float a = 2.f * x / w - 1, b = 2.f * y / h - 1;
            f = std::max(0.f, 1 - (a * a + b * b)) * (.5f + .5f * f);
          }
          px[y * w + x] |= uint32_t(std::clamp(f, 0.f, 1.f) * 255 + .5f) << (8 * c);
        }
      }
    return upload(MTLPixelFormatRGBA8Unorm, w, h, px.data(), mips);
  }

  Overlap() {
    NSError *err = nil;
    auto lib = [gpu newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct Quad { packed_float4 rect; float z, blend, a, pad; };\n"
         "struct V { float4 pos [[position]]; float4 uv [[user(TEXCOORD0)]]; float4 tint [[user(COLOR0)]];"
         " float4 world [[user(TEXCOORD1)]]; uint4 id [[user(TEXCOORD2), flat]]; };\n"
         "vertex V sprite(uint v [[vertex_id]], uint i [[instance_id]], const device Quad *q [[buffer(0)]]) {"
         " Quad k=q[i]; float2 c=float2(v&1,v>>1); V o;"
         " o.pos=float4(k.rect[0]+c.x*k.rect[2],k.rect[1]+c.y*k.rect[3],k.z,1); o.uv=float4(c,c*.5f+.25f);"
         " o.tint=float4(.9f,.7f+.2f*k.blend,.6f,k.a); o.world=float4(o.pos.x*12,o.pos.y*7,4+k.z*40,k.blend);"
         " o.id=uint4(i&7,0,0,0); return o; }\n"
         "vertex float4 full(uint i [[vertex_id]]) { return float4(i==1?3.f:-1.f,i==2?3.f:-1.f,.5f,1.f); }\n"
         "struct D { float c [[color(0)]]; float d [[depth(any)]]; };\n"
         "fragment D ground(float4 p [[position]]) { float2 u=p.xy/float2(2432,1368);"
         " float z=.012f+.02f*u.y+.008f*sin(u.x*21.f)*cos(u.y*17.f);"
         " if (fract(u.x*7.f)<.12f && u.y>.3f) z=.045f; return {z,z}; }"
                                 options:nil
                                   error:&err];
    check(lib != nil, "overlap library", err);
    sprite = [lib newFunctionWithName:@"sprite"];
    const auto drawn = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    for (int i = 0; i < 2; i++)
      color[i] = texture(formats[i], width, height, drawn);
    depth = texture(MTLPixelFormatDepth32Float_Stencil8, width, height, drawn);
    copy = texture(MTLPixelFormatR32Float, width, height, drawn);

    auto p = [MTLRenderPipelineDescriptor new];
    p.vertexFunction = [lib newFunctionWithName:@"full"];
    p.fragmentFunction = [lib newFunctionWithName:@"ground"];
    p.colorAttachments[0].pixelFormat = MTLPixelFormatR32Float;
    p.depthAttachmentPixelFormat = p.stencilAttachmentPixelFormat = MTLPixelFormatDepth32Float_Stencil8;
    auto fill = [gpu newRenderPipelineStateWithDescriptor:p error:&err];
    check(fill != nil, "depth pipeline", err);
    auto s = [MTLDepthStencilDescriptor new];
    s.depthWriteEnabled = YES;
    auto write = [gpu newDepthStencilStateWithDescriptor:s];
    s.depthWriteEnabled = NO;
    s.depthCompareFunction = MTLCompareFunctionGreaterEqual;
    test = [gpu newDepthStencilStateWithDescriptor:s];
    auto pass = [MTLRenderPassDescriptor new];
    pass.colorAttachments[0].texture = copy;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    pass.depthAttachment.texture = pass.stencilAttachment.texture = depth;
    pass.depthAttachment.loadAction = pass.stencilAttachment.loadAction = MTLLoadActionClear;
    pass.depthAttachment.storeAction = pass.stencilAttachment.storeAction = MTLStoreActionStore;
    auto cb = [q commandBuffer];
    auto e = [cb renderCommandEncoderWithDescriptor:pass];
    [e setRenderPipelineState:fill];
    [e setDepthStencilState:write];
    [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [e endEncoding];
    finish(cb);
    [inputs addObject:copy];

    id<MTLTexture> images[6] = {copy, noise(1024, 1024, true, true), noise(256, 256, true, false),
                                noise(512, 512, true, false), noise(256, 4, false, false)};
    std::vector<float> shadow(1 << 20);
    for (unsigned y = 0; y < 1024; y++)
      for (unsigned x = 0; x < 1024; x++)
        shadow[y * 1024 + x] = .5f + .4f * sinf(x * .04f) * cosf(y * .03f);
    images[5] = upload(MTLPixelFormatDepth32Float, 1024, 1024, shadow.data(), false);

    std::vector<OverlapLight> lights(256);
    for (auto &l : lights) {
      l = {{unit() * 24 - 12, unit() * 14 - 7, unit() * 6 + 2}, 1 / (4 + unit() * 6),
           {unit() * 2, unit() * 1.5f, unit()}, 4, {0, 0, 1}, .3f, 0, 0, .2f, .08f};
      l.kind = next32() % 3 == 0;
      l.shadow = next32() % 5 == 0;
    }
    std::vector<uint32_t> cells(tiles * perTile);
    for (unsigned c = 0; c < tiles; c++) {
      cells[c * perTile] = 6 + next32() % 7;
      for (unsigned i = 1; i < perTile; i++)
        cells[c * perTile + i] = next32() % 64 ? next32() & 255 : 256 + next32() % 4096; // Some name no light.
    }
    float constants[64] = {1.f / width, 1.f / height, .001f, .1f, .3f, .35f, .4f, .01f,
                           .15f, .15f, .2f, 0, .6f, .5f, .4f, .5f};
    for (int i = 16; i < 64; i++)
      constants[i] = unit();
    view = bytes(constants, sizeof constants);

    Record sampler[3]{};
    static NSMutableArray *states = [NSMutableArray new];
    for (int i = 0; i < 3; i++) {
      auto d = [MTLSamplerDescriptor new];
      d.supportArgumentBuffers = YES;
      d.minFilter = d.magFilter = MTLSamplerMinMagFilterLinear;
      d.mipFilter = i ? MTLSamplerMipFilterNotMipmapped : MTLSamplerMipFilterLinear;
      d.sAddressMode = d.tAddressMode = i ? MTLSamplerAddressModeClampToEdge : MTLSamplerAddressModeRepeat;
      if (i == 2)
        d.compareFunction = MTLCompareFunctionLessEqual;
      auto state = [gpu newSamplerStateWithDescriptor:d];
      check(state != nil, "overlap sampler");
      [states addObject:state];
      sampler[i].ptr = sampler[i].len = state.gpuResourceID._impl;
    }
    samplers = bytes(sampler, sizeof sampler);
    Record views[26]{};
    for (int i = 0; i < 6; i++)
      views[i].ptr = images[i].gpuResourceID._impl;
    views[6] = records(lights.data(), lights.size() * sizeof(OverlapLight));
    views[7] = records(cells.data(), cells.size() * 4);
    for (int m = 0; m < 4; m++) {
      constexpr float low[] = {2.4f, .08f, .004f, .0008f}, extra[] = {0, .12f, .012f, .0016f};
      std::vector<std::array<float, 8>> list(counts[m] * maxLayers);
      for (auto &k : list) {
        const float wide = low[m] + unit() * extra[m], tall = wide * (m ? 1.78f : 1.f);
        const float x = m ? unit() * 2 - 1 : 0, y = m ? unit() * 2 - 1 : 0;
        k = {x - wide / 2, y - tall / 2, wide, tall, .02f + unit() * .05f, unit(), .5f + .5f * unit(), 0};
      }
      quads[m] = [gpu newBufferWithBytes:list.data() length:list.size() * 32 options:MTLResourceStorageModeShared];
    }
    // Records of 160 and 144 bytes, and sixteen maps chosen by the second.
    std::vector<uint32_t> instances(64 * 40), surfaces(32 * 36);
    for (auto *list : {&instances, &surfaces})
      for (auto &word : *list) {
        const float f = unit();
        memcpy(&word, &f, 4);
      }
    for (unsigned i = 0; i < 64; i++) {
      const uint32_t surface = next32() % 33;
      instances[i * 40 + 8] = surface < 32 ? surface : 5000 + i; // Some name no surface.
      instances[i * 40 + 9] = next32();
    }
    for (unsigned i = 0; i < 32; i++)
      for (unsigned c = 0; c < 4; c++)
        surfaces[i * 36 + 16 + c] = next32() % 16;
    views[8] = records(instances.data(), instances.size() * 4);
    views[9] = records(surfaces.data(), surfaces.size() * 4);
    for (int i = 0; i < 16; i++)
      views[10 + i].ptr = images[1 + i % 3].gpuResourceID._impl;
    for (int i = 0; i < 2; i++) {
      table[i] = makeTable(views, i);
      check(table[i] != nil, "overlap table");
      [inputs addObject:table[i]];
    }
    hits = [gpu newBufferWithLength:8 options:MTLResourceStorageModeShared];
  }

  // For the faded fixture: alpha below this becomes zero, and so many loop
  // turns come before the test.
  float fade = 0;
  uint32_t octaves = 0;

  // The source color is multiplied by its alpha here or in the shader. It can
  // add to the target or cover it.
  id<MTLRenderPipelineState> state(id<MTLFunction> fn, bool straight = false, bool adds = false) {
    auto d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = sprite;
    d.fragmentFunction = fn;
    d.supportIndirectCommandBuffers = YES;
    d.inputPrimitiveTopology = MTLPrimitiveTopologyClassTriangle;
    d.depthAttachmentPixelFormat = d.stencilAttachmentPixelFormat = MTLPixelFormatDepth32Float_Stencil8;
    for (int i = 0; i < 2; i++) {
      auto c = d.colorAttachments[i];
      c.pixelFormat = formats[i];
      c.blendingEnabled = YES;
      c.sourceAlphaBlendFactor = MTLBlendFactorOne;
      c.sourceRGBBlendFactor = straight ? MTLBlendFactorSourceAlpha : MTLBlendFactorOne;
      c.destinationRGBBlendFactor = c.destinationAlphaBlendFactor =
          adds ? MTLBlendFactorOne : MTLBlendFactorOneMinusSourceAlpha;
    }
    NSError *e = nil;
    auto p = [gpu newRenderPipelineStateWithDescriptor:d error:&e];
    check(p != nil, "overlap pipeline", e);
    return p;
  }

  // Milliseconds of one command buffer. Optionally count surviving samples.
  double draw(id<MTLRenderPipelineState> p, int mode, int layers, float cutoff, uint64_t *kept = nullptr, bool near = false,
              bool load = false) {
    @autoreleasepool {
      auto pass = [MTLRenderPassDescriptor new];
      for (int i = 0; i < 2; i++) {
        auto c = pass.colorAttachments[i];
        c.texture = color[i];
        c.loadAction = load ? MTLLoadActionLoad : MTLLoadActionClear;
        c.storeAction = MTLStoreActionStore;
        c.clearColor = MTLClearColorMake(.1, .12, .15, 0);
      }
      pass.depthAttachment.texture = pass.stencilAttachment.texture = depth;
      pass.depthAttachment.loadAction = pass.stencilAttachment.loadAction = MTLLoadActionLoad;
      pass.depthAttachment.storeAction = pass.stencilAttachment.storeAction = MTLStoreActionStore;
      if (kept)
        pass.visibilityResultBuffer = hits;
      auto cb = [q commandBuffer];
      auto e = [cb renderCommandEncoderWithDescriptor:pass];
      if (kept)
        [e setVisibilityResultMode:MTLVisibilityResultModeCounting offset:0];
      [e setRenderPipelineState:p];
      [e setDepthStencilState:test];
      std::vector<id<MTLResource>> all;
      for (id<MTLResource> r in inputs)
        all.push_back(r);
      [e useResources:all.data() count:all.size() usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
      uint32_t bits;
      memcpy(&bits, &fade, 4);
      const Root root{{cutoff, 2.f, .02f, 1.5f}, {16, bits, octaves, 0}, table[near].gpuAddress, samplers.gpuAddress, view.gpuAddress};
      [e setFragmentBytes:&root length:sizeof root atIndex:0];
      [e setVertexBuffer:quads[mode] offset:0 atIndex:0];
      for (int l = 0; l < layers; l++)
        [e drawPrimitives:MTLPrimitiveTypeTriangleStrip
              vertexStart:0
              vertexCount:4
            instanceCount:counts[mode]
             baseInstance:l * counts[mode]];
      [e endEncoding];
      finish(cb);
      if (kept)
        *kept = *(uint64_t *)hits.contents;
      return (cb.GPUEndTime - cb.GPUStartTime) * 1e3;
    }
  }

  std::vector<uint32_t> pixels() {
    std::vector<uint32_t> out(2 * width * height);
    auto b = [gpu newBufferWithLength:out.size() * 4 options:MTLResourceStorageModeShared];
    auto cb = [q commandBuffer];
    auto e = [cb blitCommandEncoder];
    for (int i = 0; i < 2; i++)
      [e copyFromTexture:color[i]
                       sourceSlice:0
                       sourceLevel:0
                      sourceOrigin:MTLOriginMake(0, 0, 0)
                        sourceSize:MTLSizeMake(width, height, 1)
                          toBuffer:b
                 destinationOffset:i * 4ull * width * height
            destinationBytesPerRow:4 * width
          destinationBytesPerImage:4 * width * height];
    [e endEncoding];
    finish(cb);
    memcpy(out.data(), b.contents, out.size() * 4);
    return out;
  }
};

static int verifyOverlap(NSString *name, bool timed) {
  Overlap scene;
  // Every arm uses the other options from the renderer. Only record reads differ.
  constexpr uint32_t common =
      SM50_SHADER_FLAG_SRV_ZERO_ROW | SM50_SHADER_FLAG_PIXEL_LOOPS | SM50_SHADER_FLAG_QUAD_EXIT;
  constexpr int arms = 3;
  constexpr const char *labels[] = {"groups", "records", "near"};
  NSData *groups = nil, *records = nil, *near = nil;
  const id<MTLRenderPipelineState> p[arms] = {
      scene.state(translate(name, common, false, &groups)),
      scene.state(translate(name, common | SM50_SHADER_FLAG_SRV_RECORD_ROW, false, &records)),
      scene.state(translate(name, common | SM50_SHADER_FLAG_SRV_NEAR_ZERO, false, &near))};
  // Shader model 6.2 reads records with raw loads, which must stay as they are.
  const bool same = [groups isEqualToData:records] && [groups isEqualToData:near];
  check(same == [name hasSuffix:@"-raw"], "record reads changed in the wrong shader model");
  constexpr const char *shapes[] = {"full", "sprites", "small", "specks"};
  const bool forward = [name hasPrefix:@"forward"];
  uint64_t checked = 0, bad = 0;
  for (int mode = 0; mode < 4; mode++)
    for (float cutoff : {.03f, .3f, .6f})
      for (int layers : {1, 6}) {
        uint64_t all = 0, kept = 0, differs[arms]{};
        scene.draw(p[0], mode, layers, -1, &all);
        scene.draw(p[0], mode, layers, cutoff, &kept);
        auto a = scene.pixels();
        for (int k = 1; k < arms; k++) {
          scene.draw(p[k], mode, layers, cutoff, nullptr, k == 2);
          auto b = scene.pixels();
          for (size_t i = 0; i < a.size(); i++)
            differs[k] += a[i] != b[i];
          checked += a.size();
          bad += differs[k];
        }
        printf("shape=%s layers=%d cutoff=%.2f fragments=%llu kept=%.1f%% records=%llu near=%llu\n", shapes[mode], layers,
               cutoff, (unsigned long long)all, all ? 100. * kept / all : 0, (unsigned long long)differs[1],
               (unsigned long long)differs[2]);
        // One layer can lose every fragment at the highest cutoff.
        check(all && (kept || layers == 1), "empty overlap image");
      }
  printf("overlap words=%llu errors=%llu\n", (unsigned long long)checked, (unsigned long long)bad);
  check(!bad, "image mismatch");
  if (!timed)
    return 0;
  // Every arm, then the reference again, then the reverse. The second
  // reference exposes noise. Report the median of twenty paired blocks and
  // its quartiles.
  auto time = [&](int mode, int layers, float cutoff) {
    std::vector<double> base, saved[arms], noise;
    for (int block = -2; block < 20; block++) {
      double t[arms + 1]{};
      for (int i = 0; i < 2 * (arms + 1); i++) {
        const int k = i <= arms ? i : 2 * arms + 1 - i;
        t[k] += .5 * scene.draw(p[k % arms], mode, layers, cutoff, nullptr, k == 2);
      }
      if (block < 0)
        continue;
      base.push_back(t[0]);
      for (int k = 1; k < arms; k++)
        saved[k].push_back(.5 * (t[0] + t[arms]) - t[k]);
      noise.push_back(t[0] - t[arms]);
    }
    const double b = median(base), n = median(noise);
    for (int k = 1; k < arms; k++) {
      const double s = median(saved[k]);
      printf("time arm=%s shape=%s layers=%d cutoff=%.2f baseline=%.3f saved=%.3f [%.3f,%.3f] percent=%.1f control=%.3f ms\n",
             labels[k], shapes[mode], layers, cutoff, b, s, saved[k][5], saved[k][14], 100 * s / b, n);
    }
  };
  for (int mode = 0; mode < 3; mode++)
    for (int layers : {1, 4, 16})
      if (layers < 16 || !forward)
        time(mode, layers, .03f);
  for (int mode = 0; mode < 2; mode++)
    for (float cutoff : {.3f, .6f})
      time(mode, 4, cutoff);
  return 0;
}
