#!/usr/bin/env python3
"""Exercise the real prequeue decision with Foundation stand-ins, no AppKit window."""
from pathlib import Path
import subprocess
import sys
import tempfile

HEAD = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
typedef struct {
    struct { void *client_surface, *client_hwnd; uint64_t geometry_ticket, metal_layer; } client_surface_presented;
} macdrv_event;
enum { NSWindowStyleMaskFullScreen = 1, CLIENT_SURFACE_PRESENTED = 2 };
static macdrv_event sent;
static int posted, drawn, errors, cases;
static uint64_t accepted_serial, geometry_serial;
@interface TestQueue : NSObject
- (void)postEvent:(macdrv_event *)event;
@end
@implementation TestQueue
- (void)postEvent:(macdrv_event *)event { assert(event == &sent); posted++; }
@end
@class NSView;
@interface WineWindow : NSObject
@property (assign) NSView *contentView;
@property (assign) void *hwnd;
@property (assign) uint64_t presentingLayer;
@property (assign) BOOL closing;
@property (retain) TestQueue *queue;
@end
@implementation WineWindow
- (BOOL)isVisible { return YES; }
- (BOOL)isMiniaturized { return NO; }
- (BOOL)isKeyWindow { return YES; }
- (uint64_t)styleMask { return NSWindowStyleMaskFullScreen; }
- (BOOL)inLiveResize { return NO; }
- (void)windowDidDrawContent { drawn++; }
@end
@interface NSView : NSObject
@property (assign) BOOL hidden;
@property (assign) WineWindow *window;
@property (assign) NSView *superview;
@property (assign) id layer;
@end
@implementation NSView
- (BOOL)isHiddenOrHasHiddenAncestor { return self.hidden || [self.superview isHiddenOrHasHiddenAncestor]; }
@end
@interface WineContentView : NSView {
    @public void *d3dmetal_client_surface, *d3dmetal_hwnd;
}
@end
@implementation WineContentView
@end
@interface WineMetalView : NSView
@end
@implementation WineMetalView
@end
typedef WineContentView *macdrv_view;
static void *macdrv_get_window_hwnd(WineWindow *window) { return window.hwnd; }
static macdrv_event *macdrv_create_event(int type, WineWindow *window)
{
    assert(type == CLIENT_SURFACE_PRESENTED);
    sent = (macdrv_event){0};
    return &sent;
}
static void macdrv_release_event(macdrv_event *event) { assert(event == &sent); }
static void macdrv_metal_invalidate_geometry(void) { ++geometry_serial; }
static uint64_t geometry_period(unsigned int *p, uint64_t a, uint64_t b, bool c, bool d, uint64_t e, uint64_t f)
{
    return 100;
}
@interface ProbeLayer : NSObject {
    @public uint64_t _poeID, _ticket, _retryAfter, _deadline;
    BOOL _poeClient, _poeGeometry;
    unsigned int _stableRenewals;
}
@property (assign) id delegate;
@end
@implementation ProbeLayer
- (BOOL)opaque { return YES; }
"""
TAIL = r"""
@end
static void test(const char *name, bool ok)
{
    if (!ok) { fprintf(stderr,"FAIL %s\n", name); errors++; }
    cases++;
    posted = drawn = 0;
    sent = (macdrv_event){0};
}
int main(void) {
    @autoreleasepool {
        WineWindow *w = [WineWindow new];
        w.hwnd = w; w.queue = [TestQueue new];
        WineContentView *host = [WineContentView new];
        WineContentView *content = [WineContentView new];
        WineMetalView *v = [WineMetalView new];
        ProbeLayer *a = [ProbeLayer new];
        a->_poeID = 3; a->_poeClient = a->_poeGeometry = YES;
        v.layer = a; a.delegate = v; v.window = w;
        w.contentView = host; content.superview = host; v.superview = content;
        content->d3dmetal_hwnd = w; content->d3dmetal_client_surface = content;
        [a postClientPresentation:1];
        test("active owner", posted == 1 && drawn == 1 && w.presentingLayer == 3 &&
             sent.client_surface_presented.metal_layer == 3 && sent.client_surface_presented.geometry_ticket);
        w.presentingLayer = 5; content.hidden = YES;
        [a postClientPresentation:2];
        test("retiring layer cannot claim replacement", !posted && !drawn && w.presentingLayer == 5);
        w.presentingLayer = 0;
        [a postClientPresentation:3];
        test("hidden survivor posts without claiming window", posted == 1 && !drawn && !w.presentingLayer &&
             sent.client_surface_presented.client_surface == content && sent.client_surface_presented.client_hwnd == w);
        content.hidden = NO;
        [a postClientPresentation:4];
        test("renewed front claims next frame", posted == 1 && drawn == 1 && w.presentingLayer == 3);
        content->d3dmetal_hwnd = v; w.presentingLayer = 9;
        [a postClientPresentation:5];
        test("child carries owner without displacing parent", posted == 1 && !drawn && w.presentingLayer == 9 &&
             sent.client_surface_presented.client_hwnd == v && sent.client_surface_presented.geometry_ticket);
        w.presentingLayer = 0;
        [a postClientPresentation:6];
        test("child cannot claim empty parent", posted == 1 && !drawn && !w.presentingLayer);
        content->d3dmetal_hwnd = w; w.closing = YES;
        [a postClientPresentation:7];
        test("closing host", !posted && !drawn);
        w.closing = NO; v.layer = nil;
        [a postClientPresentation:8];
        test("retired delegate", !posted && !drawn);
    }
    printf("%d / %d presentation decisions passed\n", cases - errors, cases);
    return errors ? 1 : 0;
}
"""

def run(src):
    d = Path(src).resolve() / 'dlls/winemac.drv'
    cocoa = (d / 'cocoa_window.m').read_text()
    objc = (d / 'd3dmetal_objc.m').read_text()
    start = cocoa.index("void *macdrv_get_view_d3dmetal_client_surface(")
    getter = cocoa[start:cocoa.index("\n}", start) + 2]
    start = objc.index("    - (void) postClientPresentation:")
    post = objc[start:objc.index("\n    }", start) + 6]
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "test.m"
        f.write_text(HEAD + getter + "\n" + post + "\n" + TAIL)
        binary = f.with_suffix("")
        subprocess.run(['/usr/bin/xcrun', 'clang', '-arch', 'x86_64', '-Wall', '-Werror', '-Wno-unused-function',
                        '-O2', str(f), '-framework', 'Foundation', '-o', str(binary)], check=True)
        return subprocess.run([str(binary)]).returncode

if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
