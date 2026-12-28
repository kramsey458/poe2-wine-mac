// A small click-through clock above the game, for session.py record --option overlay.
// The window settings are those of Kestrel's HUD. It cannot take focus, reads no input and
// captures nothing. Each second it asks macOS for the order of the windows on screen, without
// their names or contents, and counts how often it was above a window of the given Wine.
// It ends when its standard input closes, so also when session.py is killed.
#import <AppKit/AppKit.h>
#include <libproc.h>

@interface Clock : NSPanel
@end
@implementation Clock
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
- (NSRect)constrainFrameRect:(NSRect)frame toScreen:(NSScreen *)screen { return frame; }
@end

static bool belongs(NSDictionary *window, const char *wine) {
  char path[PROC_PIDPATHINFO_MAXSIZE] = "";
  proc_pidpath([window[(id)kCGWindowOwnerPID] intValue], path, sizeof(path));
  return !strncmp(path, wine, strlen(wine)) && path[strlen(wine)] == '/';
}

int main(int argc, char **argv) {
  if (argc != 2) return 2;
  signal(SIGINT, SIG_IGN); // Ctrl-C reaches session.py, which then closes the input.
  @autoreleasepool {
    const char *wine = argv[1];
    [NSApplication sharedApplication];
    NSApp.activationPolicy = NSApplicationActivationPolicyAccessory;
    const NSRect screen = NSScreen.screens.firstObject.frame;
    if (NSIsEmptyRect(screen)) return 3;
    // Left edge, above the middle: away from the game's own bars, map and chat.
    const NSRect frame = NSMakeRect(NSMinX(screen) + 16, NSMinY(screen) + round(NSHeight(screen) * .6), 84, 24);
    Clock *panel = [[Clock alloc] initWithContentRect:frame styleMask:NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
                                              backing:NSBackingStoreBuffered defer:NO];
    panel.releasedWhenClosed = NO;
    panel.opaque = NO;
    panel.backgroundColor = [NSColor colorWithWhite:0 alpha:.55];
    panel.hasShadow = NO;
    panel.animationBehavior = NSWindowAnimationBehaviorNone;
    panel.hidesOnDeactivate = NO;
    panel.ignoresMouseEvents = YES;
    panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary |
        NSWindowCollectionBehaviorIgnoresCycle | NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorCanJoinAllApplications;
    panel.level = NSStatusWindowLevel + 2;
    NSTextField *label = [NSTextField labelWithString:@"00:00:00"];
    label.font = [NSFont monospacedDigitSystemFontOfSize:13 weight:NSFontWeightMedium];
    label.textColor = NSColor.whiteColor;
    label.alignment = NSTextAlignmentCenter;
    label.frame = NSMakeRect(0, 3, 84, 18);
    [panel.contentView addSubview:label];

    __block int seconds = 0, game = 0, above = 0, focus = 0;
    NSDateFormatter *format = [NSDateFormatter new];
    format.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    format.dateFormat = @"HH:mm:ss";
    void (^tick)(void) = ^{
      label.stringValue = [format stringFromDate:NSDate.date];
      ++seconds;
      focus += NSApp.active || panel.keyWindow;
      NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(
          kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID)); // Front to back.
      CGRect own = CGRectNull, main = CGRectNull;
      bool under = false;
      for (NSDictionary *w in windows) {
        CGRect r = CGRectNull;
        CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)w[(id)kCGWindowBounds], &r);
        if ([w[(id)kCGWindowNumber] integerValue] == panel.windowNumber) own = r;
        else if (r.size.width >= 200 && r.size.height >= 100 && belongs(w, wine)) {
          if (CGRectIsNull(main) || r.size.width * r.size.height > main.size.width * main.size.height) main = r;
          under = under || (!CGRectIsNull(own) && CGRectIntersectsRect(own, r));
        }
      }
      game += !CGRectIsNull(main);
      above += under;
      if (!CGRectIsNull(main) && !CGRectIntersectsRect(own, main)) // The game is in a smaller window. Go there.
        [panel setFrameOrigin:NSMakePoint(main.origin.x + 16, NSMaxY(NSScreen.screens.firstObject.frame) - main.origin.y - round(main.size.height * .4) - 24)];
    };
    [panel orderFrontRegardless]; // Does not activate this program.
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    const double part = fmod(NSDate.date.timeIntervalSince1970, 1);
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)((1.02 - part) * NSEC_PER_SEC)), NSEC_PER_SEC, 20 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(timer, tick);
    dispatch_resume(timer);
    dispatch_source_t input = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, STDIN_FILENO, 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(input, ^{
      char byte[64];
      if (read(STDIN_FILENO, byte, sizeof(byte)) > 0) return;
      printf("LABOVERLAY seconds=%d game=%d above=%d focus=%d\n", seconds, game, above, focus);
      fflush(stdout);
      _exit(0);
    });
    dispatch_resume(input);
    puts("READY");
    fflush(stdout);
    [NSApp run];
  }
  return 1;
}
