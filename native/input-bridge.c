// OS bringup: keyboard/mouse/touch for Googlebook-on-Waydroid.
//
// Waydroid's hwcomposer feeds host Wayland input into Android by writing struct input_event streams to
// /dev/input/wl_{keyboard,pointer,touch,tablet}_events. Googlebook's stock EventHub can't read those
// (evdev ioctl -> ENOTTY -> skipped). Swapping in ATV's libinputflinger is ruled out (A16/A17 ABI).
// This daemon copies those streams into real kernel uinput devices (which stock EventHub reads) so
// keyboard/mouse/touch work, without any framework patch. Logs to logcat (tag "input-bridge") AND
// stderr so a normal boot's logcat shows exactly what it forwards.
#include <linux/uinput.h>
#include <linux/input.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <dirent.h>
#include <android/log.h>
#include <sys/system_properties.h>
#include <time.h>
#include <stdlib.h>

#define LOGI(...) do { __android_log_print(ANDROID_LOG_INFO, "input-bridge", __VA_ARGS__); \
                       fprintf(stderr, "input-bridge: " __VA_ARGS__); fprintf(stderr, "\n"); } while (0)

#define ABSMAX 32767
// Absolute-pointer coordinate space = the Android display's logical size. hwcomposer writes the host
// cursor position in these pixels, so the uinput device advertises the same range and the cursor tracks
// 1:1. 1920x1080 covers the fullscreen case (the windowed logicalFrame is 1920x1045, and the pointer is
// clamped to this range).
// The size follows the live display: Waydroid's hwcomposer publishes it as waydroid.display_width/height on
// every hotplug (window resize, fullscreen, dock, rotation), and those equal `wm size`. When it changes the
// pointer and touch devices are rebuilt with the new range (checked about twice a second). Precedence:
// waydroid.display_width/height > persist.gbos.display ("WxH", manual fallback) > 1920x1080. MEASURED
// 2026-12-07 on a 1920x1080 convertible at scale 1.25 with a side dock: the display was 1836x1040 while the
// bridge used 1920x1080, so every touch landed short of the finger, more so toward the right and bottom.
static int g_ptr_w = 1920, g_ptr_h = 1080;
// Pointer model. 1 (opt-in, `setprop persist.gbos.pointer rel`): a standard RELATIVE mouse, what Android gets from any real USB/Bluetooth mouse, so Android's own cursor mapper does
// motion, buttons, hover, right-click and the scroll wheel. hwcomposer reports absolute positions, so the bridge turns them into deltas; with
// pointer acceleration off (gb-firstboot.sh) Android's cursor then follows the host cursor 1:1, and it is re-aligned by a corner warp whenever the
// pointer enters the window or jumps. EXPERIMENTAL: measured to drift on the first device it was tried on (Android scales deltas in ways the bridge
// cannot see). 0 (default): the original model, an absolute pen-like device that a touch mapper in POINTER mode drives; Android does not process the
// wheel on such a device, so the wheel is turned into a gliding one-finger swipe on the touchscreen device (see wheel_*). Select with
// setprop persist.gbos.pointer abs|rel  and restart input-bridge.
static int g_rel = 0;
static int g_px = -1, g_py = -1;                    // last absolute position seen (relative model)
static int g_ptr_x = 0, g_ptr_y = 0;                 // last absolute pointer position (absolute model)
static int g_rel_pending = 0;                       // an ABS_X/ABS_Y arrived since the last flush
static long long g_last_move_ms = 0;
#define PTR_W g_ptr_w
#define PTR_H g_ptr_h

// BEGIN parse_display (unit-tested on the host: see tools/test-input-bridge-parse.sh)
static int parse_display(const char *s, int *w, int *h) {
    int a = 0, b = 0, n = 0;
    if (!s || sscanf(s, "%dx%d%n", &a, &b, &n) != 2 || s[n] != '\0') return 0;
    if (a < 320 || a > 8192 || b < 320 || b > 8192) return 0;
    *w = a; *h = b;
    return 1;
}
// END parse_display

// Wanted pointer/touch range; returns a short name of where it came from (for the log).
static const char *want_display_size(int *w, int *h) {
    char a[PROP_VALUE_MAX] = {0}, b[PROP_VALUE_MAX] = {0}, v[2 * PROP_VALUE_MAX + 2];
    if (__system_property_get("waydroid.display_width", a) > 0 &&
        __system_property_get("waydroid.display_height", b) > 0) {
        snprintf(v, sizeof v, "%sx%s", a, b);
        if (parse_display(v, w, h)) return "waydroid.display_width/height";
    }
    static char warned[PROP_VALUE_MAX];
    if (__system_property_get("persist.gbos.display", v) > 0) {
        if (parse_display(v, w, h)) return "persist.gbos.display";
        if (strcmp(warned, v) != 0) {
            snprintf(warned, sizeof warned, "%s", v);
            LOGI("ignoring persist.gbos.display=%s (want WxH, 320..8192)", v);
        }
    }
    *w = 1920; *h = 1080;
    return "default";
}

static void ev(int fd, int req, int val) { ioctl(fd, req, val); }

static int read_majmin(const char *sysdev, unsigned *maj, unsigned *min) {
    FILE *f = fopen(sysdev, "r"); if (!f) return -1;
    int ok = (fscanf(f, "%u:%u", maj, min) == 2); fclose(f); return ok ? 0 : -1;
}
static void ensure_uinput(void) {
    if (access("/dev/uinput", F_OK) == 0) return;
    unsigned maj = 10, min = 223;
    read_majmin("/sys/class/misc/uinput/dev", &maj, &min);
    mknod("/dev/uinput", S_IFCHR | 0666, makedev(maj, min));
    chmod("/dev/uinput", 0666);
    LOGI("created /dev/uinput %u:%u", maj, min);
}
// Node made for each device type (0..3), so a rebuilt device can remove its old node.
static char g_node[4][80];
static void mknod_evnode(int ufd, int type) {
    char sysname[64] = {0};
    if (ioctl(ufd, UI_GET_SYSNAME(sizeof sysname), sysname) < 0) return;
    char dir[128]; snprintf(dir, sizeof dir, "/sys/devices/virtual/input/%s", sysname);
    DIR *d = opendir(dir); if (!d) return;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5) != 0) continue;
        char dp[256]; snprintf(dp, sizeof dp, "%s/%s/dev", dir, e->d_name);
        unsigned maj, min;
        if (read_majmin(dp, &maj, &min) == 0) {
            char node[80]; snprintf(node, sizeof node, "/dev/input/%s", e->d_name);
            // Create the node world-rw (0666) ATOMICALLY. system_server's EventHub watches /dev/input
            // with inotify and opens each new node O_RDWR the instant IN_CREATE fires (at mknod time).
            // If the node is created root:root 0660 (system_server is uid system, not root), that open
            // gets EACCES and EventHub gives up with no retry -> the device is never registered and
            // InputReader shows only the Virtual device (no cursor, no keys). It must already be
            // world-rw at creation; a chmod/chown after mknod loses the race. (main() sets umask(0) so
            // the 0666 isn't masked.) We also chown root:input as belt-and-suspenders.
            // A previous instance of this daemon (service restart) leaves its event nodes behind in /dev, and the new
            // uinput devices usually get the same numbers. mknod() then fails with EEXIST, no IN_CREATE reaches
            // EventHub, and the devices never register (InputReader shows only "Virtual"). Remove the stale node first.
            unlink(node);
            mknod(node, S_IFCHR | 0666, makedev(maj, min));
            chmod(node, 0666);
            chown(node, 0, 1004 /* AID_INPUT */);
            if (type >= 0 && type < 4) snprintf(g_node[type], sizeof g_node[type], "%s", node);
            LOGI("mknod %s %u:%u (0666)", node, maj, min);
        }
        break;
    }
    closedir(d);
}

// type: 0=keyboard, 1=mouse (relative), 2=touchscreen (abs MT), 3=lid switch (EV_SW/SW_LID=0)
static int make_dev(const char *name, int type) {
    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) { LOGI("open /dev/uinput: %s", strerror(errno)); return -1; }
    ev(fd, UI_SET_EVBIT, EV_SYN);
    if (type != 3) ev(fd, UI_SET_EVBIT, EV_KEY);
    if (type == 0) {
        for (int k = 1; k < 256; k++) ev(fd, UI_SET_KEYBIT, k);
    } else if (type == 1 && g_rel) {       // standard relative mouse (see g_rel)
        ev(fd, UI_SET_EVBIT, EV_REL);
        ev(fd, UI_SET_RELBIT, REL_X); ev(fd, UI_SET_RELBIT, REL_Y);
        ev(fd, UI_SET_RELBIT, REL_WHEEL); ev(fd, UI_SET_RELBIT, REL_HWHEEL);
        ev(fd, UI_SET_KEYBIT, BTN_LEFT); ev(fd, UI_SET_KEYBIT, BTN_RIGHT); ev(fd, UI_SET_KEYBIT, BTN_MIDDLE);
        ev(fd, UI_SET_KEYBIT, BTN_SIDE); ev(fd, UI_SET_KEYBIT, BTN_EXTRA);
    } else if (type == 1) {                // absolute pointer, modelled as an indirect stylus/tablet so
        // Android draws a cursor at the EXACT absolute position (a relative mouse drifts out of
        // calibration under pointer acceleration; a plain ABS+POINTER device is treated as a relative
        // touchpad). ABS_X/ABS_Y place the cursor; BTN_TOOL_PEN keeps it "in range" (visible); the mouse
        // buttons are mapped to pen contact / stylus buttons in the forward loop.
        ev(fd, UI_SET_EVBIT, EV_ABS);
        ev(fd, UI_SET_ABSBIT, ABS_X); ev(fd, UI_SET_ABSBIT, ABS_Y);
        ev(fd, UI_SET_KEYBIT, BTN_TOOL_PEN);   // tool present -> cursor shown
        ev(fd, UI_SET_KEYBIT, BTN_TOUCH);      // pen contact  -> left click/tap
        ev(fd, UI_SET_KEYBIT, BTN_STYLUS);     // stylus button -> right click (stylus-aware apps)
        ev(fd, UI_SET_KEYBIT, BTN_STYLUS2);    // stylus button2 -> middle click
        ev(fd, UI_SET_KEYBIT, BTN_RIGHT);      // mouse secondary -> right click (desktop launcher)
        ev(fd, UI_SET_KEYBIT, BTN_MIDDLE);     // mouse tertiary -> middle click
        ev(fd, UI_SET_EVBIT, EV_REL);
        ev(fd, UI_SET_RELBIT, REL_WHEEL); ev(fd, UI_SET_RELBIT, REL_HWHEEL);  // scroll wheel
        ev(fd, UI_SET_PROPBIT, INPUT_PROP_POINTER);  // indirect -> cursor (not direct touchscreen)
    } else if (type == 2) {                // multitouch touchscreen (also carries hwcomposer two-finger scroll)
        ev(fd, UI_SET_EVBIT, EV_ABS);
        ev(fd, UI_SET_ABSBIT, ABS_MT_SLOT); ev(fd, UI_SET_ABSBIT, ABS_MT_TRACKING_ID);
        ev(fd, UI_SET_ABSBIT, ABS_MT_POSITION_X); ev(fd, UI_SET_ABSBIT, ABS_MT_POSITION_Y);
        ev(fd, UI_SET_ABSBIT, ABS_MT_PRESSURE);
        ev(fd, UI_SET_ABSBIT, ABS_X); ev(fd, UI_SET_ABSBIT, ABS_Y);
        ev(fd, UI_SET_KEYBIT, BTN_TOUCH);
        ev(fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT);
    } else if (type == 3) {                // virtual lid switch: SW_LID=0 (OPEN) so InputManagerService sees lid open
        ev(fd, UI_SET_EVBIT, EV_SW);
        ev(fd, UI_SET_SWBIT, SW_LID);
    }
    struct uinput_user_dev u;
    memset(&u, 0, sizeof u);
    snprintf(u.name, sizeof u.name, "%s", name);
    // UNIQUE product id per device. Android InputReader groups EventHub devices into InputDevices by a
    // descriptor that, when vendor+product are set, is hash(vendor,product,version) and IGNORES the name.
    // With an identical product all three devices collide into one merged InputDevice (keyboard absorbs
    // the mouse -> no cursor). A distinct product per device keeps them separate.
    u.id.bustype = BUS_VIRTUAL; u.id.vendor = 0x1209; u.id.product = 0xab00 + type; u.id.version = 1;
    if (type == 1 && !g_rel) {             // absolute pointer range = Android display size
        u.absmin[ABS_X] = 0; u.absmax[ABS_X] = PTR_W - 1;
        u.absmin[ABS_Y] = 0; u.absmax[ABS_Y] = PTR_H - 1;
    }
    if (type == 2) {
        // hwcomposer writes display pixel coordinates (0..PTR_W-1, 0..PTR_H-1) and ABS_MT_PRESSURE=50
        // to /dev/input/wl_touch_events (including for two-finger touchpad scroll). Using 32767 scaled
        // all touch/scroll coordinates into a tiny 112x61 box in the top-left corner over the clock.
        u.absmin[ABS_MT_SLOT] = 0;         u.absmax[ABS_MT_SLOT] = 9;
        u.absmin[ABS_MT_TRACKING_ID] = 0;  u.absmax[ABS_MT_TRACKING_ID] = 65535;
        u.absmin[ABS_MT_POSITION_X] = 0;   u.absmax[ABS_MT_POSITION_X] = PTR_W - 1;
        u.absmin[ABS_MT_POSITION_Y] = 0;   u.absmax[ABS_MT_POSITION_Y] = PTR_H - 1;
        u.absmin[ABS_MT_PRESSURE] = 0;     u.absmax[ABS_MT_PRESSURE] = 255;
        u.absmin[ABS_X] = 0;               u.absmax[ABS_X] = PTR_W - 1;
        u.absmin[ABS_Y] = 0;               u.absmax[ABS_Y] = PTR_H - 1;
    }
    if (write(fd, &u, sizeof u) != (ssize_t)sizeof u) { LOGI("write dev '%s': %s", name, strerror(errno)); close(fd); return -1; }
    if (ioctl(fd, UI_DEV_CREATE) < 0)              { LOGI("UI_DEV_CREATE '%s': %s", name, strerror(errno)); close(fd); return -1; }
    mknod_evnode(fd, type);
    if (type == 3) {
        struct input_event sw[2] = {
            { .type = EV_SW,  .code = SW_LID,     .value = 0 },
            { .type = EV_SYN, .code = SYN_REPORT, .value = 0 },
        };
        if (write(fd, sw, sizeof sw) != (ssize_t)sizeof sw)
            LOGI("emit initial SW_LID '%s': %s", name, strerror(errno));
    }
    LOGI("created uinput device '%s'", name);
    return fd;
}

// O_RDWR, not O_RDONLY: these are FIFOs and Waydroid's hwcomposer is only a writer while the host is
// actually producing input. A FIFO read end with no connected writer makes poll() return POLLHUP forever;
// since we only act on POLLIN, that spun a whole CPU core and read nothing. Opening O_RDWR makes us a
// writer too (we never write to the source), so the pipe always has >=1 writer and poll() blocks on
// POLLIN as intended. (Recreation of the node is handled separately by the inode recheck in the loop,
// since O_RDWR means we never see the POLLHUP that would otherwise hint the node was replaced.)
static long long now_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void wr(int fd, int type, int code, int val) {
    struct input_event e; memset(&e, 0, sizeof e); e.type = type; e.code = code; e.value = val; write(fd, &e, sizeof e);
}
// Relative model: turn the absolute position hwcomposer reported into a delta. When there is no baseline (first event, pointer re-entered the
// window after a pause, or a jump) the Android cursor is first driven into the top-left corner, which clamps it, and then moved to the target,
// so both cursors agree again. Moves are split into chunks so Android's velocity control, if it still scales large steps, cannot overshoot.
static void rel_move(int fd, int dx, int dy) {
    while (dx || dy) {
        int sx = dx > 60 ? 60 : dx < -60 ? -60 : dx, sy = dy > 60 ? 60 : dy < -60 ? -60 : dy;
        if (sx) wr(fd, EV_REL, REL_X, sx);
        if (sy) wr(fd, EV_REL, REL_Y, sy);
        wr(fd, EV_SYN, SYN_REPORT, 0);
        dx -= sx; dy -= sy;
        if (dx || dy) usleep(1500);
    }
}
static void rel_flush(int fd, long long now) {
    if (!g_rel_pending) return;
    g_rel_pending = 0;
    static int lx = -1, ly = -1;
    int x = g_px, y = g_py;
    int jump = lx < 0 || now - g_last_move_ms > 1500 || abs(x - lx) > 300 || abs(y - ly) > 300;
    if (jump) { rel_move(fd, -(PTR_W + 200), -(PTR_H + 200)); rel_move(fd, x, y); }
    else if (x != lx || y != ly) rel_move(fd, x - lx, y - ly);
    lx = x; ly = y; g_last_move_ms = now;
}

// ---- wheel -> gliding swipe (absolute model) --------------------------------------------------------------------------------------------------
// One virtual finger goes down at the pointer when a wheel notch arrives, glides toward a target that every further notch moves by WHEEL_PX, and
// lifts once it has been still for WHEEL_HOLD_MS. A pointer that is silent for more than 40 ms counts as stopped in Android's VelocityTracker, so
// the pause before the lift ends the scroll without a fling. Like touchpad scrolling (which hwcomposer sends the same way), nothing here blocks.
#define WHEEL_PX 90            // display pixels per notch
#define WHEEL_HOLD_MS 55
static int vs_on = 0, vs_tfd = -1, vs_id = 40000;
static double vs_x = 0, vs_cur = 0, vs_target = 0, vs_lo = 0, vs_hi = 0;
static long long vs_still_since = 0;

static void vs_touch(int tfd, int down, int x, int y) {
    if (down) {
        wr(tfd, EV_ABS, ABS_MT_SLOT, 0);
        wr(tfd, EV_ABS, ABS_MT_TRACKING_ID, vs_id); vs_id = vs_id >= 60000 ? 40000 : vs_id + 1;
        wr(tfd, EV_ABS, ABS_MT_POSITION_X, x); wr(tfd, EV_ABS, ABS_MT_POSITION_Y, y);
        wr(tfd, EV_ABS, ABS_MT_PRESSURE, 50); wr(tfd, EV_ABS, ABS_X, x); wr(tfd, EV_ABS, ABS_Y, y);
        wr(tfd, EV_KEY, BTN_TOUCH, 1);
    } else if (down == 0) {
        wr(tfd, EV_ABS, ABS_MT_POSITION_X, x); wr(tfd, EV_ABS, ABS_MT_POSITION_Y, y);
        wr(tfd, EV_ABS, ABS_X, x); wr(tfd, EV_ABS, ABS_Y, y);
    }
    wr(tfd, EV_SYN, SYN_REPORT, 0);
}
static void vs_end(void) {
    if (!vs_on) return;
    wr(vs_tfd, EV_ABS, ABS_MT_SLOT, 0); wr(vs_tfd, EV_ABS, ABS_MT_TRACKING_ID, -1);
    wr(vs_tfd, EV_KEY, BTN_TOUCH, 0); wr(vs_tfd, EV_SYN, SYN_REPORT, 0);
    vs_on = 0;
}
// One animation tick (called about every 8 ms while a swipe is active).
static void vs_step(long long now) {
    if (!vs_on) return;
    double d = vs_target - vs_cur;
    if (d > 0.5 || d < -0.5) {
        double st = d * 0.4; if (st > -2 && st < 2) st = d > 0 ? 2 : -2; if ((d > 0 && st > d) || (d < 0 && st < d)) st = d;
        vs_cur += st; vs_still_since = 0;
        vs_touch(vs_tfd, 0, (int)vs_x, (int)vs_cur);
    } else {
        if (!vs_still_since) vs_still_since = now;
        if (now - vs_still_since >= WHEEL_HOLD_MS) vs_end();
    }
}
// A wheel notch (positive = wheel up = content moves down = finger moves down). The pen must leave range before a touch starts, as in the real touch path.
static void vs_wheel(int tfd, int px_dy, int pen_ufd, int *pen_haveprev, long long now) {
    if (!vs_on) {
        if (*pen_haveprev) { wr(pen_ufd, EV_KEY, BTN_TOOL_PEN, 0); wr(pen_ufd, EV_SYN, SYN_REPORT, 0); *pen_haveprev = 0; usleep(5000); }
        vs_tfd = tfd; vs_x = g_ptr_x; vs_cur = vs_target = g_ptr_y;
        vs_lo = 8; vs_hi = PTR_H - 9;
        vs_touch(tfd, 1, (int)vs_x, (int)vs_cur);
        vs_on = 1;
    }
    vs_target += px_dy;
    if (vs_target < vs_lo) vs_target = vs_lo;
    if (vs_target > vs_hi) vs_target = vs_hi;
    vs_still_since = 0; (void)now;
}

// Lift every touchscreen contact (all MT slots) and commit, so Android ends whatever gesture it holds.
static void release_touch(int ufd) {
    if (ufd < 0) return;
    struct input_event e;
    for (int s = 0; s <= 9; s++) {
        memset(&e, 0, sizeof e); e.type = EV_ABS; e.code = ABS_MT_SLOT; e.value = s; write(ufd, &e, sizeof e);
        memset(&e, 0, sizeof e); e.type = EV_ABS; e.code = ABS_MT_TRACKING_ID; e.value = -1; write(ufd, &e, sizeof e);
    }
    memset(&e, 0, sizeof e); e.type = EV_ABS; e.code = ABS_MT_SLOT; e.value = 0; write(ufd, &e, sizeof e);
    memset(&e, 0, sizeof e); e.type = EV_KEY; e.code = BTN_TOUCH; e.value = 0; write(ufd, &e, sizeof e);
    memset(&e, 0, sizeof e); e.type = EV_SYN; e.code = SYN_REPORT; e.value = 0; write(ufd, &e, sizeof e);
}

static int open_once(const char *path) { return open(path, O_RDWR | O_NONBLOCK); }

static long cur_ino(const char *path) {
    struct stat st;
    return stat(path, &st) == 0 ? (long)st.st_ino : -1;
}

static int open_src(const char *path) {               // initial open: wait up to 600s for the node
    for (int i = 0; i < 600; i++) {
        int fd = open_once(path);
        if (fd >= 0) { LOGI("opened %s", path); return fd; }
        sleep(1);
    }
    LOGI("giving up on %s: %s", path, strerror(errno));
    return -1;
}

// Tear down a pointer/touch uinput device and remove its event node (EventHub sees IN_DELETE and drops it).
static void destroy_dev(int fd, int type) {
    if (fd < 0) return;
    ioctl(fd, UI_DEV_DESTROY);
    close(fd);
    if (type >= 0 && type < 4 && g_node[type][0]) { unlink(g_node[type]); g_node[type][0] = 0; }
}

int main(void) {
    { char pv[PROP_VALUE_MAX] = ""; __system_property_get("persist.gbos.pointer", pv); if (!strcmp(pv, "rel")) g_rel = 1; }
    LOGI("pointer model: %s", g_rel ? "relative mouse" : "absolute pen (original)");
    const char *size_from = want_display_size(&g_ptr_w, &g_ptr_h);
    LOGI("pointer/touch range %dx%d (%s)", PTR_W, PTR_H, size_from);
    long long size_checked_ms = now_ms();
    // cx/cy = latest ABS position this frame; px/py = previous frame's; haveabs bitmask (1=X,2=Y);
    // haveprev set once we have a baseline to diff against (pointer derived-delta calibration).
    struct dev { const char *src, *name; int type, sfd, ufd, count; long ino;
                 int cx, cy, px, py, haveabs, haveprev; } m[] = {
        { "/dev/input/wl_keyboard_events", "waydroid_keyboard",    0, -1, -1, 0, -1, 0,0,0,0,0,0 },
        { "/dev/input/wl_pointer_events",  "waydroid_pointer",     1, -1, -1, 0, -1, 0,0,0,0,0,0 },
        { "/dev/input/wl_touch_events",    "waydroid_touchscreen", 2, -1, -1, 0, -1, 0,0,0,0,0,0 },
    };
    int n = sizeof(m) / sizeof(m[0]);
    int touch_active = 0;
    // Last touch event seen while a gesture is active (see the stale-gesture check in the loop).
    long long touch_last_ms = 0;
    umask(0);               // so mknod() below creates nodes 0666, not 0666 & ~umask (EventHub needs rw)
    ensure_uinput();
    int lid_fd = make_dev("waydroid_lid", 3);
    (void)lid_fd;
    for (int i = 0; i < n; i++) {
        m[i].ufd = make_dev(m[i].name, m[i].type);
        m[i].sfd = open_src(m[i].src);
        if (m[i].sfd >= 0) m[i].ino = cur_ino(m[i].src);
    }

    struct pollfd pfd[8];
    for (;;) {
        // Follow the live display size (see the comment at g_ptr_w). The touch range must equal the display
        // or Android scales every touch toward the top-left; the pointer the same for the cursor.
        if (now_ms() - size_checked_ms >= 500) {
            size_checked_ms = now_ms();
            int w, h;
            const char *from = want_display_size(&w, &h);
            if (w != g_ptr_w || h != g_ptr_h) {
                LOGI("display size %dx%d -> %dx%d (%s): rebuilding pointer and touch devices",
                     g_ptr_w, g_ptr_h, w, h, from);
                for (int i = 0; i < n; i++) if (m[i].type == 2) release_touch(m[i].ufd);
                touch_active = 0;
                g_ptr_w = w; g_ptr_h = h;
                for (int i = 0; i < n; i++) {
                    if (m[i].type != 1 && m[i].type != 2) continue;
                    destroy_dev(m[i].ufd, m[i].type);
                    m[i].ufd = make_dev(m[i].name, m[i].type);
                    m[i].haveprev = 0;      // pointer: assert BTN_TOOL_PEN again on the new device
                }
            }
        }
        // Waydroid's hwcomposer deletes and recreates /dev/input/wl_*_events (e.g. across a session
        // restart). Whoever opened the old node keeps writing to / reading from a now-orphaned pipe:
        // seen live as hwcomposer's fd pointing at "wl_pointer_events (deleted)" while real input went
        // nowhere. Detect it by comparing the path's current inode to the one we opened; if it changed,
        // the node was replaced, so close the stale fd and reopen the live node. Also (re)open any
        // source that isn't open yet.
        for (int i = 0; i < n; i++) {
            if (m[i].ufd < 0) continue;
            long now = cur_ino(m[i].src);
            if (m[i].sfd >= 0 && now >= 0 && now != m[i].ino) {
                LOGI("%s recreated (inode %ld -> %ld), reopening", m[i].src, m[i].ino, now);
                close(m[i].sfd); m[i].sfd = -1;
                // A gesture in flight on the old node will never get its lift: end it now.
                if (m[i].type == 2 && touch_active) {
                    release_touch(m[i].ufd);
                    touch_active = 0;
                    LOGI("ended the touch gesture that was in flight on the replaced node");
                }
            }
            if (m[i].sfd < 0) {
                int fd = open_once(m[i].src);
                if (fd >= 0) { m[i].sfd = fd; m[i].ino = cur_ino(m[i].src); LOGI("opened %s (inode %ld)", m[i].src, m[i].ino); }
            }
        }
        int np = 0, idx[8];
        for (int i = 0; i < n; i++) {
            if (m[i].sfd < 0 || m[i].ufd < 0) continue;
            pfd[np].fd = m[i].sfd; pfd[np].events = POLLIN; pfd[np].revents = 0; idx[np] = i; np++;
        }
        if (np == 0) { sleep(1); continue; }
        // 1s timeout (not -1) so the inode recheck above keeps running even when no input arrives.
        if (vs_on) vs_step(now_ms());
        if (poll(pfd, np, vs_on ? 8 : 1000) < 0) { if (errno == EINTR) continue; break; }
        // Belt and suspenders against a POLLHUP/POLLERR busy-spin: if poll woke us but nothing is
        // actually readable (e.g. a writer-less FIFO signalling POLLHUP), don't loop straight back into
        // poll() and peg a core. O_RDWR should keep this from happening; a timeout wake is also normal.
        int readable = 0;
        for (int p = 0; p < np; p++) if (pfd[p].revents & POLLIN) readable = 1;
        if (!readable) { continue; }
        for (int p = 0; p < np; p++) {
            if (!(pfd[p].revents & POLLIN)) continue;
            int i = idx[p];
            struct input_event e; ssize_t r;
            while ((r = read(m[i].sfd, &e, sizeof e)) == (ssize_t)sizeof e) {
                if (m[i].type == 1 && g_rel) {
                    // Relative mouse model: see g_rel.
                    if (e.type == EV_ABS && e.code == ABS_X) { g_px = e.value; g_rel_pending = 1; continue; }
                    if (e.type == EV_ABS && e.code == ABS_Y) { g_py = e.value; g_rel_pending = 1; continue; }
                    if (e.type == EV_REL && (e.code == REL_X || e.code == REL_Y)) continue;   // hwcomposer's own, down-scaled, deltas: unused
                    if (e.type == EV_KEY && e.code != BTN_LEFT && e.code != BTN_RIGHT && e.code != BTN_MIDDLE &&
                        e.code != BTN_SIDE && e.code != BTN_EXTRA) continue;
                    if (e.type == EV_KEY || e.type == EV_REL || e.type == EV_SYN) rel_flush(m[i].ufd, now_ms());   // position first, then the click/wheel
                    // buttons, REL_WHEEL/REL_HWHEEL and SYN_REPORT fall through to the write below
                } else if (m[i].type == 1) {
                    // Absolute stylus pointer: forward hwcomposer's accurate ABS position straight through
                    // (cursor sits exactly there); drop its down-scaled REL deltas; translate the mouse
                    // buttons to pen contact / stylus + mouse buttons.
                    // Do not assert BTN_TOOL_PEN while a touchscreen scroll/touch gesture is active, or
                    // InputState::trackMotion's stylus palm rejection will drop the touchscreen events.
                    // A touch gesture (two-finger scroll, touchscreen) withdraws BTN_TOOL_PEN and only gives it
                    // back on the gesture's lift (ABS_MT_TRACKING_ID -1). If that lift is lost the mouse is dead:
                    // ABS moves with no tool in range make no pointer at all. MEASURED 2026-11-28: the hwcomposer
                    // recreated the wl_* nodes at 20:22:36 (Cross-Device crashed under its window), a gesture's
                    // lift never came, and the whole GBOS UI ignored the mouse for 12 minutes (TouchInputMapper:
                    // "0 pointers") until a click happened to wake it. So: mouse input arriving while a gesture
                    // has been silent for 1.5 s means the lift is gone - end the gesture here. (Checked on mouse
                    // input, not on a timer, so a still finger holding a touchscreen long-press is never cut.)
                    if (touch_active && now_ms() - touch_last_ms > 1500) {
                        for (int j = 0; j < n; j++) if (m[j].type == 2) release_touch(m[j].ufd);
                        LOGI("touch gesture stale (no lift for %lld ms) and the mouse moved; ended it",
                             now_ms() - touch_last_ms);
                        touch_active = 0;
                    }
                    if (!m[i].haveprev && !touch_active && !vs_on) {      // not during a wheel glide either: a pen in range makes Android drop the touch
                        struct input_event te; memset(&te, 0, sizeof te);
                        te.type = EV_KEY; te.code = BTN_TOOL_PEN; te.value = 1;
                        write(m[i].ufd, &te, sizeof te);
                        m[i].haveprev = 1;
                    }
                    if (e.type == EV_REL && (e.code == REL_X || e.code == REL_Y)) continue;  // drop rel
                    if (e.type == EV_ABS && e.code == ABS_X) g_ptr_x = e.value;
                    if (e.type == EV_ABS && e.code == ABS_Y) g_ptr_y = e.value;
                    if (e.type == EV_REL && (e.code == REL_WHEEL || e.code == REL_HWHEEL)) {
                        // Android does not process the wheel on this device (touch mapper, POINTER mode): glide a finger instead
                        if (e.code == REL_WHEEL && !touch_active) {
                            int tfd = -1;
                            for (int j = 0; j < n; j++) if (m[j].type == 2 && m[j].ufd >= 0) tfd = m[j].ufd;
                            if (tfd >= 0) vs_wheel(tfd, e.value * WHEEL_PX, m[i].ufd, &m[i].haveprev, now_ms());
                        }
                        continue;
                    }
                    if (e.type == EV_KEY) {
                        if (e.code == BTN_LEFT) {
                            e.code = BTN_TOUCH;                 // left click = pen contact; fall through
                        } else if (e.code == BTN_RIGHT || e.code == BTN_MIDDLE) {
                            // Emit both BTN_RIGHT/BTN_MIDDLE (for TouchInputMapper's CursorButtonAccumulator ->
                            // BUTTON_SECONDARY/BUTTON_TERTIARY, which the desktop launcher checks) and
                            // BTN_STYLUS/BTN_STYLUS2 + BTN_TOUCH (for stylus-aware apps like Chrome).
                            int sbtn = (e.code == BTN_RIGHT) ? BTN_STYLUS : BTN_STYLUS2;
                            int mbtn = e.code;
                            struct input_event me, se, te;
                            memset(&me, 0, sizeof me); me.type = EV_KEY; me.code = mbtn;
                            memset(&se, 0, sizeof se); se.type = EV_KEY; se.code = sbtn;
                            memset(&te, 0, sizeof te); te.type = EV_KEY; te.code = BTN_TOUCH;
                            if (e.value) { me.value = 1; write(m[i].ufd, &me, sizeof me);
                                           se.value = 1; write(m[i].ufd, &se, sizeof se);
                                           te.value = 1; write(m[i].ufd, &te, sizeof te); }
                            else         { te.value = 0; write(m[i].ufd, &te, sizeof te);
                                           se.value = 0; write(m[i].ufd, &se, sizeof se);
                                           me.value = 0; write(m[i].ufd, &me, sizeof me); }
                            continue;                           // full sequence emitted; don't write orig
                        } else {
                            continue;                           // drop side/extra buttons
                        }
                    }
                    // ABS_X/ABS_Y, REL_WHEEL/HWHEEL, SYN fall through to the write below.
                } else if (m[i].type == 2) {
                    touch_last_ms = now_ms();
                    if (vs_on) vs_end();               // a real touch or touchpad scroll takes over from a wheel glide
                    // hwcomposer writes multitouch events (and two-finger touchpad scroll) to
                    // /dev/input/wl_touch_events without BTN_TOUCH.
                    // 1) Drop BTN_TOOL_PEN on waydroid_pointer before touch-down so Android's
                    //    InputState::trackMotion clears the hovering stylus MotionMemento (otherwise
                    //    stylus palm rejection drops all TOUCHSCREEN events as "inconsistent event").
                    // 2) Assert/release BTN_TOUCH alongside ABS_MT_TRACKING_ID.
                    // Positions pass through unchanged. Touchpad scroll arrives here as a one-finger swipe whose
                    // step size is hwcomposer's persist.waydroid.scroll_sensitivity (set in the rc); scaling every
                    // position here instead also multiplied real fingers on a touchscreen by 10.
                    if (e.type == EV_ABS && e.code == ABS_MT_TRACKING_ID) {
                        if (e.value >= 0) {
                            if (!touch_active) {
                                if (m[1].ufd >= 0 && m[1].haveprev) {
                                    struct input_event pe, ps;
                                    memset(&pe, 0, sizeof pe); pe.type = EV_KEY; pe.code = BTN_TOOL_PEN; pe.value = 0;
                                    memset(&ps, 0, sizeof ps); ps.type = EV_SYN; ps.code = SYN_REPORT;   ps.value = 0;
                                    write(m[1].ufd, &pe, sizeof pe);
                                    write(m[1].ufd, &ps, sizeof ps);
                                    m[1].haveprev = 0;
                                    usleep(5000); // let InputReader dispatch ACTION_HOVER_EXIT first
                                }
                                struct input_event te; memset(&te, 0, sizeof te);
                                te.type = EV_KEY; te.code = BTN_TOUCH; te.value = 1;
                                write(m[i].ufd, &te, sizeof te);
                                touch_active = 1;
                            }
                        } else {
                            struct input_event te; memset(&te, 0, sizeof te);
                            te.type = EV_KEY; te.code = BTN_TOUCH; te.value = 0;
                            write(m[i].ufd, &te, sizeof te);
                            touch_active = 0;
                        }
                    }
                }
                ssize_t w = write(m[i].ufd, &e, sizeof e);
                if (w != (ssize_t)sizeof e) LOGI("write %s failed: %s", m[i].name, strerror(errno));
                // hwcomposer writes keyboard key events with NO EV_SYN terminator (unlike pointer, which
                // it does sync). Android's EventHub only commits an input frame on SYN_REPORT, so bare key
                // events never get processed -> nothing types. Inject a SYN_REPORT after each key event so
                // the uinput keyboard frame is committed.
                if (m[i].type == 0 && e.type == EV_KEY) {
                    struct input_event syn; memset(&syn, 0, sizeof syn);
                    syn.type = EV_SYN; syn.code = SYN_REPORT; syn.value = 0;
                    write(m[i].ufd, &syn, sizeof syn);
                }
                if (m[i].count < 12) LOGI("%s fwd#%d type=%u code=%u val=%d", m[i].name, m[i].count, e.type, e.code, e.value);
                if (++m[i].count % 300 == 0) LOGI("%s forwarded %d events", m[i].name, m[i].count);
            }
        }
    }
    return 0;
}
