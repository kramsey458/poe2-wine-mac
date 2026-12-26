"""Drive the real Metal event and both Win32u callbacks through deterministic handoffs."""
from pathlib import Path
import subprocess
import sys
import tempfile

# Substitute only window-system and win32u entry points. A swap during the
# unlocked section is injected at the same boundary for both driver versions.
HEAD = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <CoreFoundation/CoreFoundation.h>
typedef void *HWND, *HDC;
typedef int RECT;
typedef struct { HWND hwnd; uint64_t presentingLayer; } WineWindow;
typedef struct { uint64_t d3dmetal_layer; bool hidden; bool attached; } WineContentView;
struct client_surface { HWND hwnd, toplevel; bool layered, offscreen; RECT monitor_rect; };
struct macdrv_client_surface {
    struct client_surface client;
    WineContentView *cocoa_view;
    void *metal_swapchain;
    HWND remote_toplevel;
};
struct macdrv_win_data { HWND hwnd; WineWindow *cocoa_window; WineContentView *client_view;
                         CFMutableArrayRef d3dmetal_client_surfaces; };
typedef struct {
    int type;
    WineWindow *window;
    struct { void *client_surface, *client_hwnd; uint64_t geometry_ticket, metal_layer; } client_surface_presented;
} macdrv_event;
struct macdrv_thread_data { const macdrv_event *current_event; };
#define TRUE 1
#define FALSE 0
#define TRACE(...) do {} while (0)
#define CLIENT_SURFACE_PRESENTED 1
#define GA_ROOT 2
#define cgrect_from_rect(rect) (rect)
static WineWindow mainWindow, parentWindow;
static WineContentView oldView, newView, parentView;
static struct macdrv_win_data owner, parent;
static struct macdrv_client_surface first, second;
static struct macdrv_thread_data thread_info;
static int lock_depth, pins, pin_calls, frames, attachments, hides, scenarios, errors;
static bool alive;
static HWND root;
static uint64_t accepted;
static macdrv_event event;
enum { NORMAL, BEFORE_UPDATE, BEFORE_SHOW, RETIRE, LOST_CHILD };
static int interrupt;
static struct macdrv_thread_data *macdrv_thread_data(void) { return &thread_info; }
static HWND macdrv_get_window_hwnd(WineWindow *w) { return w->hwnd; }
static struct macdrv_client_surface *impl_from_client_surface(struct client_surface *c)
{
    assert(c == &first.client || c == &second.client);
    return (void *)c;
}
static struct macdrv_win_data *get_win_data(HWND h)
{
    if (h != &parent && (h != &owner || !alive)) return NULL;
    ++lock_depth;
    return h;
}
static void release_win_data(struct macdrv_win_data *p) { if (p) { assert(lock_depth); --lock_depth; } }
static void client_surface_add_ref(struct client_surface *c) { assert(lock_depth); ++pins; ++pin_calls; }
static void client_surface_release(struct client_surface *c) { assert(!lock_depth && pins); --pins; }
static void macdrv_metal_invalidate_geometry(void) { accepted = 0; }
static void macdrv_metal_accept_geometry(uint64_t ticket) { accepted = ticket; }
static bool macdrv_metal_layer_active(WineWindow *w, uint64_t id) { return id && w->presentingLayer == id; }
static bool get_hosted_rects(HWND a, HWND b, RECT *c, RECT *d) { abort(); }
static void macdrv_swapchain_set_frame(void *s, RECT c, RECT r) { abort(); }
static void macdrv_set_view_frame(WineContentView *v, RECT r) { assert(lock_depth); ++frames; }
static void macdrv_set_view_superview(WineContentView *v, WineContentView *front, WineWindow *w, void *a, void *b)
{
    assert(lock_depth);
    if (w == &parentWindow) assert(front == &parentView);
    v->attached = true;
    ++attachments;
}
static void macdrv_set_view_hidden(WineContentView *v, bool h)
{
    assert(lock_depth);
    ++hides; v->hidden = h;
}
static HWND NtUserGetDesktopWindow(void) { return NULL; }
static HWND NtUserGetAncestor(HWND h, int mode) { assert(h == &owner && mode == GA_ROOT); return root; }
static void destroy_cocoa_window(struct macdrv_win_data *d)
{
    d->cocoa_window = NULL;
    oldView.attached = newView.attached = false;
}
static void create_cocoa_window(struct macdrv_win_data *d) { d->cocoa_window = &mainWindow; }
static void client_surface_present(struct client_surface *c);
"""

CASES = r"""
static void replacement(void)
{
    owner.client_view = &newView;
    newView.hidden = false;
    oldView.hidden = true;
    mainWindow.presentingLayer = 2;
}
static void client_surface_present(struct client_surface *c)
{
    assert(!lock_depth && pins == (event.client_surface_presented.geometry_ticket != 0));
    if (interrupt == BEFORE_UPDATE) replacement();
    if (interrupt == RETIRE)
    {
        oldView.d3dmetal_layer = UINT64_MAX;
        mainWindow.presentingLayer = 0;
    }
    if (interrupt == LOST_CHILD) alive = false;
    c->toplevel = root;
    macdrv_client_surface_update(c);
    if (interrupt == BEFORE_SHOW) replacement();
    macdrv_client_surface_present(c, NULL);
}
static void reset(void)
{
    assert(!lock_depth && !pins);
    if (owner.d3dmetal_client_surfaces) CFRelease(owner.d3dmetal_client_surfaces);
    mainWindow = (WineWindow){ &owner, 1 };
    parentWindow = (WineWindow){ &parent, 7 };
    oldView = (WineContentView){ 1, false, true };
    newView = (WineContentView){ 2, true, true };
    parentView = (WineContentView){ 7, false, true };
    owner = (struct macdrv_win_data){ &owner, &mainWindow, &oldView, CFArrayCreateMutable(NULL, 0, NULL) };
    parent = (struct macdrv_win_data){ &parent, &parentWindow, &parentView };
    first = (struct macdrv_client_surface){ { &owner, &owner }, &oldView };
    second = (struct macdrv_client_surface){ { &owner, &owner }, &newView };
    CFArrayAppendValue(owner.d3dmetal_client_surfaces, &first);
    CFArrayAppendValue(owner.d3dmetal_client_surfaces, &second);
    event = (macdrv_event){ CLIENT_SURFACE_PRESENTED, &mainWindow, { &first, &owner, 123, 1 } };
    thread_info.current_event = &event;
    root = &owner;
    alive = true;
    interrupt = NORMAL;
    pin_calls = accepted = frames = attachments = hides = 0;
}
static void test(const char *name, bool ok)
{
    assert(!lock_depth && !pins);
    ++scenarios;
    if (!ok) { fprintf(stderr,"FAIL %s (frames=%d, attachments=%d, hides=%d, ack=%llu)\n",
                       name, frames, attachments, hides, (unsigned long long)accepted); ++errors; }
}
static void deliver(void) { macdrv_client_surface_presented(&event); }
static void child(void)
{
    root = &parent;
    macdrv_SetParent(owner.hwnd, parent.hwnd, NULL);
    event.window = &parentWindow;
}
int main(void)
{
    reset(); deliver();
    test("live renewal", pin_calls == 1 && frames == 1 && attachments == 1 && !hides && accepted == 123);
    reset(); interrupt = BEFORE_UPDATE; deliver();
    test("replacement between pin and update", owner.client_view == &newView && !frames && !attachments && !hides && !accepted);
    reset(); interrupt = BEFORE_SHOW; deliver();
    test("replacement between update and show", owner.client_view == &newView && frames == 1 && !hides && !accepted);
    reset(); interrupt = RETIRE; deliver();
    test("retirement after pin", !frames && !attachments && !hides && !accepted);
    reset(); oldView.d3dmetal_layer = 3; deliver();
    test("same view, new layer token", !pin_calls && !frames && !accepted);
    reset(); replacement(); newView.d3dmetal_layer = UINT64_MAX; mainWindow.presentingLayer = 0; deliver();
    test("retired front yields", owner.client_view == &oldView && !oldView.hidden && newView.hidden && frames == 1 && !accepted);
    reset(); owner.client_view = NULL; mainWindow.presentingLayer = 0; oldView.hidden = true; deliver();
    test("empty front yields", owner.client_view == &oldView && !oldView.hidden && frames == 1 && !accepted);
    reset(); replacement(); newView.d3dmetal_layer = 0; mainWindow.presentingLayer = 0; deliver();
    test("unregistered replacement is protected", owner.client_view == &newView && newView.hidden == false && !hides && !frames && !accepted);
    reset(); child();
    test("SetParent reattaches views", oldView.attached && newView.attached && attachments == 2);
    deliver();
    test("child presentation uses child pin", pin_calls == 1 && frames == 1 && parent.client_view == &parentView &&
         !parentView.hidden && !accepted && parentWindow.presentingLayer == 7);
    root = &owner;
    macdrv_SetParent(owner.hwnd, NULL, parent.hwnd);
    test("return to top level", owner.cocoa_window == &mainWindow && attachments == 5);
    reset(); child(); event.window = &mainWindow; owner.client_view = NULL; oldView.hidden = true; deliver();
    test("event queued before reparent cannot restore visibility", !frames && !hides && oldView.hidden && !accepted);
    reset(); child(); interrupt = LOST_CHILD; deliver();
    test("child destroyed after pin", pin_calls == 1 && !frames && !hides && !accepted);
    reset(); alive = false; deliver(); test("destroyed before delivery", !pin_calls && !frames && !accepted);
    reset(); event.client_surface_presented.client_surface = (void *)1; deliver();
    test("unknown pointer rejected before dereference", !pin_calls && !frames && !accepted);
    reset(); event.client_surface_presented.geometry_ticket = 0; deliver();
    test("unticketed renderer unaffected", !pin_calls && frames == 1 && !accepted);
    reset(); CFRelease(owner.d3dmetal_client_surfaces);
    printf("%d / %d surface ownership checks passed\n", scenarios-errors, scenarios);
    return errors ? 1 : 0;
}
"""

def method(path, signature):
    text = path.read_text()
    start = text.index(signature)
    return text[start:text.index('\n}', start) + 2] + '\n'


def run(src):
    d = Path(src).resolve() / 'dlls/winemac.drv'
    window, d3d, cocoa = d / 'window.c', d / 'd3dmetal.c', d / 'cocoa_window.m'
    source = HEAD
    if 'bool macdrv_metal_view_current(' in cocoa.read_text():
        source += method(cocoa, 'bool macdrv_metal_view_current(')
        source += method(d3d, 'bool macdrv_metal_surface_current(')
        source += method(window, 'static bool current_client_presentation(')
    source += method(window, 'static void macdrv_client_surface_update(')
    source += method(window, 'static void macdrv_client_surface_present(')
    source += method(window, 'void macdrv_SetParent(')
    source += method(d3d, 'void macdrv_client_surface_presented(') + CASES
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / 'test.c'
        f.write_text(source)
        binary = f.with_suffix('')
        subprocess.run(['/usr/bin/xcrun', 'clang', '-arch', 'x86_64', '-std=gnu23', '-Wall', '-Werror',
                        '-Wno-unused-function', '-O2', str(f), '-framework', 'CoreFoundation', '-o', str(binary)], check=True)
        return subprocess.run([str(binary)]).returncode


if __name__ == '__main__':
    sys.exit(run(sys.argv[1]))
