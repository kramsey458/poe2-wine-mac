"""Exercise Wine's full-screen retry callbacks without a display or a game."""
from pathlib import Path
import subprocess
import sys
import tempfile


STUBS = r"""
#import <Foundation/Foundation.h>
#include <assert.h>

static BOOL game_space_requested;
static unsigned transitions;
static void (^timer)(void);
#define dispatch_after(time, queue, block) timer = [(block) copy]
static void tick(void) {
    assert(timer);
    void (^fire)(void) = timer;
    timer = nil;
    fire();
}

@class WineMetalView;
@interface WineMetalLayer : NSObject { @public uint64_t _spaceSample; }
@property uint64_t poeID;
@property (weak) WineMetalView *delegate;
- (void) requestGameSpace;
@end

static WineMetalLayer *layer;
static WineMetalLayer *macdrv_game_layer(uint64_t token) {
    return layer.poeID == token ? layer : nil;
}

@interface WineContentView : NSObject { @public void *d3dmetal_hwnd; }
@property (weak) WineContentView *superview;
@property WineMetalView *owner;
@end
@implementation WineContentView
- (BOOL) ownsMetalView:(WineMetalView*)view { return view == self.owner; }
@end

@interface WineWindow : NSObject
@property BOOL closing, parentWindow, latentParentWindow, isVisible, canStartGameSpace;
@property uint64_t presentingLayer;
@property void *hwnd;
@property WineContentView *contentView;
@end
@implementation WineWindow
- (void) toggleFullScreen:(id)sender { ++transitions; }
- (BOOL) isKeyWindow { return NO; }
- (BOOL) isOnActiveSpace { return YES; }
- (BOOL) inLiveResize { return NO; }
- (BOOL) isActive { return NO; }
@end
#define NSApp ((WineWindow*)nil)

@interface WineMetalView : NSObject
@property WineMetalLayer *layer;
@property (weak) WineWindow *window;
@property (weak) WineContentView *superview;
@property NSRect bounds;
@property BOOL isHiddenOrHasHiddenAncestor;
@end
@implementation WineMetalView
@end
"""

CASES = r"""
@end
static WineWindow *start(void) {
    assert(!timer);
    game_space_requested = NO;
    transitions = 0;
    WineWindow *window = [WineWindow new];
    window.isVisible = YES;
    window.contentView = [WineContentView new];
    layer = [WineMetalLayer new];
    layer.poeID = 22;
    WineMetalView *view = [WineMetalView new];
    view.layer = layer;
    view.window = window;
    view.superview = window.contentView;
    view.bounds = NSMakeRect(0, 0, 1508, 851);
    window.contentView.owner = view;
    layer.delegate = view;
    [layer requestGameSpace];
    return window;
}

int main(void) {
    @autoreleasepool {
        __attribute__((objc_precise_lifetime)) WineWindow *window = start();
        tick();
        tick();
        assert(!game_space_requested);
        window.canStartGameSpace = YES;
        tick();
        assert(macdrv_request_game_space(layer, SPACE_DISPLAYED));
        assert(transitions == 1);

        window = start();
        tick();
        tick();
        tick();
        assert(!transitions && game_space_requested);

        window = start();
        window.isVisible = NO;
        for (unsigned i = 0; i < 8; ++i) tick();
        assert(!game_space_requested && !transitions);

        window = start();
        layer.poeID++;
        tick();
        assert(!transitions && !game_space_requested);

        window = start();
        window.canStartGameSpace = YES;
        assert(macdrv_request_game_space(layer, SPACE_DISPLAYED));
        tick();
        assert(transitions == 1);

        window = start();
        window.canStartGameSpace = YES;
        tick();
        assert(transitions == 1);

        window = start();
        window.canStartGameSpace = YES;
        window.contentView->d3dmetal_hwnd = (void*)12;
        tick();
        assert(!transitions && !game_space_requested);
        window.contentView->d3dmetal_hwnd = NULL;
        tick();
        assert(!timer && transitions == 1);
        puts("7 Game Space cases passed");
    }
}
"""


def check(src):
    driver = Path(src) / "dlls/winemac.drv"
    header = (driver / "d3dmetal_objc.h").read_text()
    layer = (driver / "d3dmetal_objc.m").read_text()
    window = (driver / "cocoa_window.m").read_text()
    enum = header.index("enum space_attempt {")
    request = window.index("BOOL macdrv_request_game_space(")
    timer = layer.index("- (void) checkGameSpaceAfterDelay:")
    source = (STUBS + header[enum:header.index("};", enum) + 2] + "\n"
              + window[request:window.index("\n}", request) + 2]
              + "\n@implementation WineMetalLayer\n@synthesize poeID=_poeID;\n"
              + layer[timer:layer.index("- (void) registerGameLayer:", timer)] + CASES)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "game-space"
        subprocess.run(["/usr/bin/xcrun", "clang", "-arch", "x86_64", "-fobjc-arc",
                        "-Wall", "-Werror", "-O2", "-x", "objective-c", "-",
                        "-framework", "Foundation", "-o", str(exe)], input=source, text=True, check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    check(sys.argv[1])
