// Use a triangle that covers every quad first, then rasterize a grid of
// slanted triangles clipped to an odd scissor. Check all surviving gradients
// independently of the reference shader, including the outermost pixels.
static id<MTLFunction> slanted() {
  NSError *err = nil;
  auto lib = [gpu newLibraryWithSource:
      @"#include <metal_stdlib>\nusing namespace metal;\n"
       "vertex float4 raster(uint i [[vertex_id]], constant float4 &args [[buffer(0)]]) {"
       "if (args.z==0.f) return float4(i==1?3.f:-1.f,i==2?3.f:-1.f,.5f,1.f);"
       "uint tile=i/3;"
       "float2 p = float2(tile%17,tile/17)*float2(32,16);"
       "p += i%3==0 ? float2(.25,.75) : i%3==1 ? float2(31.75,4.25) : float2(5.25,15.75);"
       "return float4(p/args.xy*float2(2,-2)+float2(-1,1),.5,1);}"
      options:nil error:&err];
  check(lib != nil, "edge shader", err);
  auto fn = [lib newFunctionWithName:@"raster"];
  check(fn != nil, "edge vertex");
  return fn;
}
static int verifyEdges(NSString *name) {
  constexpr unsigned width = 521, height = 77;
  vertex = slanted();
  NSData *orig = nil, *trial = nil;
  id<MTLRenderPipelineState> p[] = {pipeline(name, true, true, false, &orig),
                                    pipeline(name, true, true, false, &trial, true)};
  if (![name isEqualToString:@"edges"]) {
    check([orig isEqualToData:trial], "excluded shader changed");
    return 0;
  }
  NSData *plain = nil, *ungrouped = nil;
  pipeline(name, false, true, false, &plain);
  pipeline(name, false, true, false, &ungrouped, true);
  check([plain isEqualToData:ungrouped], "quad exit enabled without grouped reads");
  auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Uint
                                                             width:width height:height mipmapped:NO];
  d.usage = MTLTextureUsageRenderTarget;
  d.storageMode = MTLStorageModeShared;
  auto target = [gpu newTextureWithDescriptor:d];
  check(target != nil, "edge target");
  auto pass = [MTLRenderPassDescriptor renderPassDescriptor];
  pass.colorAttachments[0].texture = target;
  pass.colorAttachments[0].loadAction = MTLLoadActionClear;
  pass.colorAttachments[0].storeAction = MTLStoreActionStore;
  pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0);
  std::vector<V4> pixels[2];
  unsigned checked = 0;
  for (unsigned mode : {0, 1}) {
    for (unsigned phase : {0, 5, 10, 15}) {
      Root root{{}, {}, srvs[0].gpuAddress, samps.gpuAddress, params.gpuAddress};
      memcpy(root.grid, &phase, sizeof(phase));
      float args[4] = {width, height, float(mode), 0};
      id<MTLResource> inputs[] = {srvs[0], samps, params, samples[0]};
      for (int k : {0, 1}) {
        auto cb = [q commandBuffer];
        auto enc = [cb renderCommandEncoderWithDescriptor:pass];
        [enc setRenderPipelineState:p[k]];
        [enc useResources:inputs count:4 usage:MTLResourceUsageRead stages:MTLRenderStageFragment];
        [enc setVertexBytes:args length:sizeof(args) atIndex:0];
        [enc setFragmentBytes:&root length:sizeof(root) atIndex:0];
        if (mode)
          [enc setScissorRect:MTLScissorRect{1, 3, width - 4, height - 6}];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:mode ? 17 * 5 * 3 : 3];
        [enc endEncoding];
        [cb commit];
        [cb waitUntilCompleted];
        check(cb.status == MTLCommandBufferStatusCompleted, "edge draw", cb.error);
        pixels[k].resize(width * height);
        [target getBytes:pixels[k].data() bytesPerRow:width * sizeof(V4)
              fromRegion:MTLRegionMake2D(0, 0, width, height) mipmapLevel:0];
      }
      check(pixels[0] == pixels[1], "edge output changed");
      unsigned active = 0;
      for (unsigned y = 0; y < height; ++y) {
        for (unsigned x = 0; x < width; ++x) {
          auto &v = pixels[1][y * width + x];
          unsigned lane = 1u << ((x & 1u) | ((y & 1u) << 1));
          bool killed = (((x >> 1) ^ phase) | ((y >> 1) ^ phase) | ((x >> 5) ^ phase)) & lane;
          if (killed)
            check(v == V4{}, "discarded pixel survived");
          else if (!mode || v != V4{}) {
            check(v[0] == (y & 31) && v[1] == (x & 31) && v[2] == 1, "derivative mismatch");
            active++;
          }
          checked++;
        }
      }
      check(active > 100, "insufficient coverage");
    }
  }
  printf("edge pixels=%u\n", checked);
  return 0;
}
