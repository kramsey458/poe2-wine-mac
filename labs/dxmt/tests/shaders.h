/* HLSL source, compiled at run time by D3DCompile. Integer literals carry no 'u' suffix so that
 * older vkd3d-shader based d3dcompiler_47 builds accept them. */
#ifndef SHADERS_H
#define SHADERS_H

#include "pattern.h"

#define STRINGIFY_(expression) #expression
#define STRINGIFY(expression) STRINGIFY_(expression)

/* Vertices (-1,1) (3,1) (-1,-3): one triangle covers the whole viewport, with no diagonal seam. */
static const char VERTEX_SHADER[] =
    "float4 vs_main(uint id : SV_VertexID) : SV_Position\n"
    "{\n"
    "    return float4((float)(id & 1) * 4.0 - 1.0, 1.0 - (float)(id & 2) * 2.0, 0.5, 1.0);\n"
    "}\n";

static const char PIXEL_SHADER[] =
    "float4 ps_main(float4 position : SV_Position) : SV_Target0\n"
    "{\n"
    "    uint x = (uint)position.x;\n"
    "    uint y = (uint)position.y;\n"
    "    uint r = " STRINGIFY(PATTERN_R) ";\n"
    "    uint g = " STRINGIFY(PATTERN_G) ";\n"
    "    uint b = " STRINGIFY(PATTERN_B) ";\n"
    "    uint a = " STRINGIFY(PATTERN_A) ";\n"
    "    return float4((float)r, (float)g, (float)b, (float)a) / 255.0;\n"
    "}\n";

#endif
