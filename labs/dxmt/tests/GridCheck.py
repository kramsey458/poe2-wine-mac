"""Run the production geometry and pointer arithmetic without changing a display."""

from pathlib import Path
import subprocess
import sys
import tempfile


def between(text, start, stop):
    left = text.index(start)
    return text[left:text.index(stop, left)]


def program(driver):
    header = (driver / "macdrv_cocoa.h").read_text()
    main = (driver / "macdrv_main.c").read_text()
    rect = (driver / "macdrv.h").read_text()
    app = (driver / "cocoa_app.m").read_text()
    return r"""
#include <CoreGraphics/CoreGraphics.h>
#include <math.h>
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
typedef struct { int left, top, right, bottom; } RECT;
static bool retina_on;
static unsigned macdrv_grid_numerator;
static double macdrv_retina_scale;
""" + between(header, "static inline double macdrv_point_units", "extern bool macdrv_start_cocoa_app") + \
        between(rect, "static inline RECT rect_from_cgrect", "static inline const char *wine_dbgstr_cgrect") + r"""
static void select_grid(const char *value, bool retina_enabled)
{
    if (value) setenv("POE_WINE_PIXEL_GRID", value, 1);
    else unsetenv("POE_WINE_PIXEL_GRID");
    macdrv_grid_numerator = 0;
    macdrv_retina_scale = 2;
""" + between(main, '    if (retina_enabled)\n    {\n        const char *density', '\n    }\n') + r"""
    }
}

static void relative_motion(double step, int count, int distance)
{
    double mouseMoveDeltaX = 0, mouseMoveDeltaY = 0;
    int totalX = 0, totalY = 0;
    for (int i=0; i<count; ++i)
    {
        int x, y;
""" + between(app, "mouseMoveDeltaX += [anEvent deltaX] * macdrv_grid_numerator;",
              "\n            }").replace("[anEvent deltaX]", "step").replace("[anEvent deltaY]", "(-step)") + r"""
        totalX += x;
        totalY += y;
    }
    assert(totalX == distance && totalY == -distance);
}

int main(void)
{
    const char *bad[] = {NULL, "", "6", "76", "67/47", "91/47", "76/4", "76/47 ", "+76/47", "76/48"};
    retina_on = true;
    for (unsigned i=0; i<sizeof(bad)/sizeof(*bad); ++i)
    {
        select_grid(bad[i], true);
        assert(!macdrv_grid_numerator && macdrv_guest_units(3) == 6 && macdrv_point_units(3) == 1.5);
    }
    select_grid("76/47", false);
    assert(!macdrv_grid_numerator);
    for (unsigned n=68; n<=90; ++n)
    {
        char env[8];
        snprintf(env, sizeof(env), "%u/47", n);
        select_grid(env, true);
        assert(macdrv_grid_numerator == n);
        CGRect client = CGRectMake(0, 0, n * 32, n * 18);
        CGRect screen = CGRectMake(0, 0, 1512, 982);
        CGRect points = cgrect_mac_from_win(client);
        assert(points.size.width == 1504 && points.size.height == 846);
        assert(CGRectEqualToRect(cgrect_win_from_mac(points), client));
        assert(!CGRectContainsRect(macdrv_screen_test_rect(points), screen));
        RECT desktop = rect_from_cgrect(cgrect_win_from_mac(screen));
        assert(desktop.right == macdrv_retina_pixels(1512));
        assert(desktop.bottom == macdrv_retina_pixels(982));
        if (n == 76) assert(desktop.right == 2445 && desktop.bottom == 1588);
        for (int i=0; i<desktop.right; ++i)
        {
            CGPoint p = cgpoint_mac_from_win(CGPointMake(i + .5, i + .5));
            p.x = round(p.x * 2) * .5;
            p = cgpoint_win_from_mac(p);
            assert(floor(p.x) == i && floor(p.y) == i);
        }
        for (int d=1; d<=8; d*=2) relative_motion(1.0 / d, 47 * d, n);
    }
    retina_on = false;
    assert(cgpoint_mac_from_win(CGPointMake(1,2)).x == 1);
    puts("Display grid and pointer checks passed");
}
"""


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        source = path / "grid.c"
        source.write_text(program(Path(sys.argv[1]) / "dlls/winemac.drv"))
        subprocess.run(["/usr/bin/clang", "-std=gnu11", "-framework", "CoreGraphics", source,
                        "-o", path / "check"], check=True)
        subprocess.run([path / "check"], check=True, cwd=path)


if __name__ == "__main__":
    main()
