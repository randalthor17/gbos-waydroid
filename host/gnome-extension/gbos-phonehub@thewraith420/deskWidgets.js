/*
 * Phone home-screen widgets on the GNOME desktop.
 *
 * GBOS Cast hosts the chosen widgets on the phone and sends a picture of each one whenever it changes; gb-phone-bridge
 * keeps the latest as <state>/desk-widgets/<id>.png and the phone's answers in state.json there. This module draws the
 * pictures on the desktop: just above the desktop-icons window when there is one, below every other window. A click
 * becomes a tap on the phone's widget, the mouse wheel or touchpad scrolls its lists, a drag moves it, a drag on its
 * corner handle resizes it, and a right-click (or a long press) offers resizing, zoom and removal. Resizing happens on
 * the phone, in home-screen cells, so the widget lays itself out again and a bigger one can show more; zoom only
 * scales the picture on this PC. A tap that opens an app, and a new widget that asks for its settings, open a phone
 * window (gb-phone-bridge, "dwopen"). While the phone is not linked, each widget keeps its last picture, dimmed, with
 * "Phone not linked since" the time the link went down.
 * Requests go to the phone through the bridge's local socket as {"t":"dwctl","op":...} lines.
 *
 * Where each widget sits and its zoom: ~/.config/gbos/desk-widgets.json (one entry per widget id; every PC keeps its
 * own, while the set of widgets and their sizes in cells live on the phone and show on each linked PC). A widget keeps
 * a place per screen layout ("places", keyed by the screen's size), so turning a tablet to portrait and back puts it
 * where it was in landscape instead of where it was squeezed to.
 */

import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import GdkPixbuf from 'gi://GdkPixbuf';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import St from 'gi://St';

import * as BoxPointer from 'resource:///org/gnome/shell/ui/boxpointer.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as ModalDialog from 'resource:///org/gnome/shell/ui/modalDialog.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

// The phone draws widgets at its own density (about 2.2 px per dp on a Pixel): this shows them at about their dp size.
const DEFAULT_ZOOM = 0.45;
const MIN_ZOOM = 0.2;
const MAX_ZOOM = 1.2;
const ZOOM_STEP = 1.2;
const MARGIN = 24;              // from the screen edge, for widgets placed automatically
const GAP = 16;                 // between widgets placed automatically
const DRAG_PX = 8;              // a press that moves less than this is a tap
const LONG_PRESS_MS = 600;      // touch: hold this long without moving for the menu
const PROVIDERS_WAIT_S = 8;     // how long the picker waits for the phone's widget list
const SCROLL_BATCH_MS = 80;     // wheel and touchpad scrolling go to the phone in batches this far apart
const GRIP_PX = 28;             // a press this close to the bottom-right corner resizes instead of moving
const UNLINKED_AFTER_MS = 5000; // a link that is back within this (an app update, a Wi-Fi blip) shows no change
const VERTICAL_BOX_PROPS = Clutter.Orientation?.VERTICAL !== undefined
    ? {orientation: Clutter.Orientation.VERTICAL}
    : {vertical: true};

function _readJson(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        return ok ? JSON.parse(new TextDecoder().decode(bytes)) : null;
    } catch (_e) {
        return null;
    }
}

function _coglContext() {
    try {
        return global.stage.context.get_backend().get_cogl_context();
    } catch (_e) {
        return Clutter.get_default_backend?.()?.get_cogl_context?.() ?? null;
    }
}

/* St.ImageContent for a PNG on disk, or null. */
function _loadImage(path) {
    let pb;
    try {
        pb = GdkPixbuf.Pixbuf.new_from_file(path);
    } catch (_e) {
        return null;
    }
    const content = St.ImageContent.new_with_preferred_size(pb.width, pb.height);
    const format = pb.has_alpha ? Cogl.PixelFormat.RGBA_8888 : Cogl.PixelFormat.RGB_888;
    const bytes = pb.read_pixel_bytes();
    try {
        try {
            content.set_bytes(_coglContext(), bytes, format, pb.width, pb.height, pb.rowstride);
        } catch (_e) {
            // GNOME 45, before the Cogl context argument
            content.set_bytes(bytes, format, pb.width, pb.height, pb.rowstride);
        }
    } catch (e) {
        logError(e, 'gbos-phonehub: could not show a phone widget picture');
        return null;
    }
    return {content, width: pb.width, height: pb.height};
}

/* A desktop-icons window (Desktop Icons NG and the like): our widgets go just above it. */
function _isDesktopWindow(win) {
    if (win.get_window_type() === Meta.WindowType.DESKTOP)
        return true;
    const t = win.get_title() ?? '';
    return t.startsWith('Desktop Icons ') || /@!-?\d+,-?\d+;[A-Z]*B/.test(t);
}

export class DeskWidgets {
    /*
     * stateDir: GBOS state folder (the bridge writes <stateDir>/desk-widgets); runDir: private runtime folder holding
     * gb-phone-bridge.sock; appLabel(pkg) and appIcon(pkg): a phone app's name and icon actor, for the picker.
     */
    constructor({stateDir, runDir, appLabel, appIcon}) {
        this._dir = GLib.build_filenamev([stateDir, 'desk-widgets']);
        this._sock = GLib.build_filenamev([runDir, 'gb-phone-bridge.sock']);
        this._confPath = GLib.build_filenamev([GLib.get_user_config_dir(), 'gbos', 'desk-widgets.json']);
        this._appLabel = appLabel;
        this._appIcon = appIcon;
        this._widgets = new Map();          // id -> {actor, grip, width, height, zoom}
        this._sizes = new Map();            // id -> the phone's {cw, ch, mincw, maxcw, minch, maxch} (from "dwlist")
        this._pending = new Set();          // ids whose picture changed, loaded on the next idle pass
        this._stateSeen = {};               // reply type -> "at" already acted on
        this._linked = true;                // the bridge says whether the phone is linked ("link" in state.json)
        this._unlinkedId = 0;
        this._unlinkedAt = 0;               // when the link went down (ms)
        this._conf = _readJson(this._confPath) ?? {};
        if (typeof this._conf.widgets !== 'object' || this._conf.widgets === null)
            this._conf.widgets = {};
        this._givePlaces();

        this._container = new Clutter.Actor({name: 'gbos-desk-widgets', reactive: false});
        global.window_group.add_child(this._container);
        this._restack();
        this._restackId = global.display.connect('restacked', () => this._restack());
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => this._placeAll());

        this._menu = new PopupMenu.PopupMenu(Main.layoutManager.dummyCursor, 0, St.Side.TOP);
        Main.layoutManager.uiGroup.add_child(this._menu.actor);
        this._menu.actor.hide();
        this._menuManager = new PopupMenu.PopupMenuManager(this._container);
        this._menuManager.addMenu(this._menu);

        GLib.mkdir_with_parents(this._dir, 0o700);
        const dir = Gio.File.new_for_path(this._dir);
        try {
            this._monitor = dir.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._monitor.connect('changed', (_m, file, other, event) => this._onDirChanged(file, other, event));
        } catch (e) {
            logError(e, 'gbos-phonehub: cannot watch the phone widget folder');
        }
        this._readState(true);
        this._scanAll();
        this._send({op: 'list'});           // drops pictures of widgets the phone no longer has (see _readState)
    }

    destroy() {
        this._dismissGesture();
        for (const w of this._widgets.values()) {
            if (w.scrollId)
                GLib.Source.remove(w.scrollId);
            w.scrollId = 0;
        }
        if (this._idleId) {
            GLib.Source.remove(this._idleId);
            this._idleId = 0;
        }
        if (this._unlinkedId) {
            GLib.Source.remove(this._unlinkedId);
            this._unlinkedId = 0;
        }
        this._closePicker();
        this._monitor?.cancel();
        this._monitor = null;
        if (this._restackId)
            global.display.disconnect(this._restackId);
        if (this._monitorsId)
            Main.layoutManager.disconnect(this._monitorsId);
        this._restackId = this._monitorsId = 0;
        this._menu?.destroy();
        this._menu = null;
        this._container.destroy();
        this._widgets.clear();
    }

    // ---- stacking: above the desktop icons, below every window

    _restack() {
        const group = global.window_group;
        if (this._container.get_parent() !== group)
            return;
        // the topmost desktop-icons window, else the wallpaper (window actors are the group's children, bottom first)
        let below = null;
        for (const child of group.get_children()) {
            if (child === this._container)
                continue;
            const win = child.get_meta_window?.();
            if (win ? _isDesktopWindow(win) : child === Main.layoutManager._backgroundGroup)
                below = child;
        }
        if (!below) {
            if (group.get_first_child() !== this._container)
                group.set_child_below_sibling(this._container, null);     // at the very bottom
        } else if (this._container.get_previous_sibling() !== below) {
            group.set_child_above_sibling(this._container, below);
        }
    }

    // ---- pictures

    _onDirChanged(file, other, event) {
        const E = Gio.FileMonitorEvent;
        let name = null, gone = false;
        if (event === E.RENAMED || event === E.MOVED_IN) {
            name = (other ?? file)?.get_basename();
            if (event === E.RENAMED && file?.get_basename()?.match(/^\d+\.png$/) && file.get_basename() !== name)
                this._dropWidget(parseInt(file.get_basename()));     // renamed away
        } else if (event === E.CREATED || event === E.CHANGES_DONE_HINT) {
            name = file?.get_basename();
        } else if (event === E.DELETED || event === E.MOVED_OUT) {
            name = file?.get_basename();
            gone = true;
        }
        if (!name)
            return;
        if (name === 'state.json') {
            if (!gone)
                this._readState(false);
            return;
        }
        const m = name.match(/^(\d+)\.png$/);
        if (!m)
            return;
        const id = parseInt(m[1]);
        if (gone) {
            this._pending.delete(id);
            this._dropWidget(id);
            return;
        }
        this._pending.add(id);
        if (!this._idleId) {
            this._idleId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                this._idleId = 0;
                const ids = [...this._pending];
                this._pending.clear();
                ids.forEach(i => this._showPicture(i));
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _scanAll() {
        let names = [];
        try {
            const en = Gio.File.new_for_path(this._dir)
                .enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null);
            for (let info = en.next_file(null); info; info = en.next_file(null))
                names.push(info.get_name());
            en.close(null);
        } catch (_e) {
            names = [];
        }
        for (const n of names) {
            const m = n.match(/^(\d+)\.png$/);
            if (m)
                this._showPicture(parseInt(m[1]));
        }
    }

    _showPicture(id) {
        const img = _loadImage(GLib.build_filenamev([this._dir, `${id}.png`]));
        if (!img)
            return;
        let w = this._widgets.get(id);
        const fresh = !w;
        if (fresh) {
            const saved = this._conf.widgets[id] ?? {};
            const z = Number(saved.zoom);
            const zoom = z > 0 ? Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z)) : DEFAULT_ZOOM;
            const actor = new St.Widget({reactive: true, track_hover: true, accessible_name: 'Phone widget',
                layout_manager: new Clutter.BinLayout()});
            // the picture is a child of its own, so it alone can be faded while the phone is not linked
            const pic = new St.Widget({x_expand: true, y_expand: true});
            pic.set_content_scaling_filters(Clutter.ScalingFilter.TRILINEAR, Clutter.ScalingFilter.LINEAR);
            pic.add_effect_with_name('unlinked', new Clutter.DesaturateEffect({factor: 1.0, enabled: false}));
            actor.add_child(pic);
            const shade = new St.Widget({style_class: 'gbos-dw-unlinked', visible: false, x_expand: true,
                y_expand: true, layout_manager: new Clutter.BinLayout()});
            const note = new St.Label({style_class: 'gbos-dw-unlinked-label', x_expand: true, y_expand: true,
                x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER});
            note.clutter_text.line_wrap = true;
            note.clutter_text.set_line_alignment(Pango.Alignment.CENTER);
            shade.add_child(note);
            actor.add_child(shade);
            const grip = new St.Widget({style_class: 'gbos-dw-grip', visible: false, x_expand: true, y_expand: true,
                x_align: Clutter.ActorAlign.END, y_align: Clutter.ActorAlign.END});
            actor.add_child(grip);
            w = {id, actor, pic, grip, shade, note, zoom, width: 0, height: 0};
            actor.connect('event', (_a, ev) => this._onEvent(w, ev));
            actor.connect('notify::hover', () => this._showGrip(w));
            this._container.add_child(actor);
            this._widgets.set(id, w);
        }
        w.pic.set_content(img.content);
        this._showLinked(w);
        const resized = !fresh && (w.width !== img.width || w.height !== img.height);
        w.width = img.width;
        w.height = img.height;
        this._applySize(w);
        if (resized)
            this._keepOnScreen(w);          // it grows from its top-left corner, like on a home screen
        if (fresh) {
            const saved = this._savedPlace(id);
            if (saved)
                w.actor.set_position(saved.x, saved.y);
            else
                this._placeNew(w);
            this._keepOnScreen(w);
        }
    }

    _scale() {
        return St.ThemeContext.get_for_stage(global.stage).scale_factor;
    }

    _applySize(w) {
        const s = w.zoom * this._scale();
        w.actor.set_size(Math.round(w.width * s), Math.round(w.height * s));
    }

    /* A widget with no saved place: the right side of the main screen, under the ones already there. */
    _placeNew(w) {
        const wa = Main.layoutManager.getWorkAreaForMonitor(Main.layoutManager.primaryIndex);
        const x = wa.x + wa.width - w.actor.width - MARGIN;
        let y = wa.y + MARGIN;
        for (const o of this._widgets.values()) {
            if (o === w)
                continue;
            const overlapsColumn = o.actor.x < x + w.actor.width && o.actor.x + o.actor.width > x;
            if (overlapsColumn)
                y = Math.max(y, o.actor.y + o.actor.height + GAP);
        }
        w.actor.set_position(Math.round(x), Math.round(y));
        this._remember(w);
    }

    _keepOnScreen(w) {
        const maxX = Math.max(0, global.stage.width - w.actor.width);
        const maxY = Math.max(0, global.stage.height - w.actor.height);
        const x = Math.min(maxX, Math.max(0, w.actor.x));
        const y = Math.min(maxY, Math.max(0, w.actor.y));
        if (x !== w.actor.x || y !== w.actor.y)
            w.actor.set_position(Math.round(x), Math.round(y));
    }

    /* The screen layout a place belongs to: the size of the whole screen area (it swaps when a tablet turns). */
    _layout() {
        return `${global.stage.width}x${global.stage.height}`;
    }

    /* Entries saved before places existed have one x,y. File it under every orientation it fits, so a first drag in one
     * orientation can't replace the only copy of the other. One that can't be on the screen as it is now is from the
     * turned-around layout (x 1485 is a landscape place on a 1080-wide portrait screen). */
    _givePlaces() {
        const sw = global.stage.width, sh = global.stage.height;
        for (const e of Object.values(this._conf.widgets)) {
            if (!e || typeof e !== 'object' || (typeof e.places === 'object' && e.places !== null))
                continue;
            e.places = {};
            if (!Number.isFinite(e.x) || !Number.isFinite(e.y))
                continue;
            const here = e.x < sw && e.y < sh, turned = e.x < sh && e.y < sw;
            if (here || !turned)
                e.places[`${sw}x${sh}`] = {x: e.x, y: e.y};
            if (turned)
                e.places[`${sh}x${sw}`] = {x: e.x, y: e.y};
        }
    }

    /* Where a widget goes on the screen as it is now: its place for this layout, else its last place anywhere. */
    _savedPlace(id) {
        const e = this._conf.widgets[id];
        if (!e)
            return null;
        const p = e.places?.[this._layout()];
        if (p && Number.isFinite(p.x) && Number.isFinite(p.y))
            return p;
        return Number.isFinite(e.x) && Number.isFinite(e.y) ? {x: e.x, y: e.y} : null;
    }

    /* The screens changed (a tablet turned, a monitor came or went): each widget goes to its place for the new layout,
     * kept on screen. Squeezing it onto a smaller screen is not saved, so its place for the old layout stays. */
    _placeAll() {
        for (const w of this._widgets.values()) {
            this._applySize(w);
            if (this._gesture?.w !== w) {
                const p = this._savedPlace(w.id);
                if (p)
                    w.actor.set_position(p.x, p.y);
            }
            this._keepOnScreen(w);
        }
    }

    _dropWidget(id) {
        const w = this._widgets.get(id);
        if (!w)
            return;
        if (this._gesture?.w === w)
            this._dismissGesture();
        if (w.scrollId) {
            GLib.Source.remove(w.scrollId);
            w.scrollId = 0;
        }
        w.actor.destroy();
        this._widgets.delete(id);
    }

    _remember(w) {
        const x = Math.round(w.actor.x), y = Math.round(w.actor.y);
        const old = this._conf.widgets[w.id];
        const places = typeof old?.places === 'object' && old.places !== null ? old.places : {};
        places[this._layout()] = {x, y};
        this._conf.widgets[w.id] = {x, y, zoom: Number(w.zoom.toFixed(3)), places};
        this._saveConf();
    }

    _forget(id) {
        delete this._conf.widgets[id];
        this._saveConf();
    }

    _saveConf() {
        try {
            GLib.mkdir_with_parents(GLib.path_get_dirname(this._confPath), 0o700);
            GLib.file_set_contents(this._confPath, JSON.stringify(this._conf, null, 1));
        } catch (e) {
            logError(e, 'gbos-phonehub: could not save the phone widget places');
        }
    }

    // ---- the phone's answers (state.json)

    _readState(first) {
        const st = _readJson(GLib.build_filenamev([this._dir, 'state.json']));
        if (!st)
            return;
        this._takeSizes(st.dwlist);
        this._takeLink(st.link);
        const isNew = t => st[t] && Number(st[t].at) > 0 && st[t].at !== this._stateSeen[t];
        if (first) {
            for (const t of Object.keys(st))
                this._stateSeen[t] = st[t]?.at;
            return;
        }
        if (isNew('dwerror')) {
            this._stateSeen.dwerror = st.dwerror.at;
            const why = st.dwerror.why ? String(st.dwerror.why) : 'the phone refused it';
            if (st.dwerror.op === 'add')
                Main.notify('Could not add the phone widget', why);
            else if (st.dwerror.op === 'remove')
                Main.notify('Could not remove the phone widget', why);
            else if (st.dwerror.op === 'resize')
                Main.notify('Could not resize the phone widget', why);
        }
        if (isNew('dwlist')) {
            this._stateSeen.dwlist = st.dwlist.at;
            const keep = new Set((st.dwlist.widgets ?? []).map(o => Number(o?.id)));
            for (const id of [...this._widgets.keys()]) {
                if (!keep.has(id))
                    this._deletePicture(id);
            }
        }
        if (isNew('dwremoved')) {
            this._stateSeen.dwremoved = st.dwremoved.at;
            this._forget(Number(st.dwremoved.id));
        }
        if (isNew('dwproviders')) {
            this._stateSeen.dwproviders = st.dwproviders.at;
            this._picker?.fill(st.dwproviders.list, false);
        }
    }

    /* Each widget's size in cells and how far it may be resized (GBOS Cast 1.33 and newer; older ones send none). */
    _takeSizes(list) {
        this._sizes.clear();
        for (const o of list?.widgets ?? []) {
            const v = ['cw', 'ch', 'mincw', 'maxcw', 'minch', 'maxch'].map(k => Number(o?.[k]));
            if (v.every(n => Number.isInteger(n) && n > 0)) {
                const [cw, ch, mincw, maxcw, minch, maxch] = v;
                this._sizes.set(Number(o.id), {cw, ch, mincw, maxcw, minch, maxch});
            }
        }
        for (const w of this._widgets.values())
            this._showGrip(w);
    }

    /* The phone's link went down: after UNLINKED_AFTER_MS, every widget shows that its picture is old. */
    _takeLink(link) {
        const up = link?.up !== false;      // no word from the bridge yet: assume linked
        if (up) {
            if (this._unlinkedId) {
                GLib.Source.remove(this._unlinkedId);
                this._unlinkedId = 0;
            }
            if (!this._linked) {
                this._linked = true;
                this._widgets.forEach(w => this._showLinked(w));
            }
        } else if (this._linked && !this._unlinkedId) {
            this._unlinkedAt = Number(link.at) || Date.now();
            this._unlinkedId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, UNLINKED_AFTER_MS, () => {
                this._unlinkedId = 0;
                this._linked = false;
                this._widgets.forEach(w => this._showLinked(w));
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _showLinked(w) {
        w.shade.visible = !this._linked;
        w.pic.opacity = this._linked ? 255 : 110;
        w.pic.get_effect('unlinked').enabled = !this._linked;
        if (this._linked)
            return;
        let when = '';
        const t = GLib.DateTime.new_from_unix_local(Math.floor(this._unlinkedAt / 1000));
        if (t) {
            const today = GLib.DateTime.new_now_local().format('%F') === t.format('%F');
            when = `\nsince ${t.format(today ? '%-l:%M %p' : '%b %-d, %-l:%M %p').trim()}`;
        }
        w.note.text = `Phone not linked${when}`;
    }

    _resizable(id) {
        const z = this._sizes.get(id);
        return !!z && (z.mincw < z.maxcw || z.minch < z.maxch);
    }

    _showGrip(w) {
        const resizing = this._gesture?.resizing && this._gesture.w === w;
        w.grip.visible = this._resizable(w.id) && (w.actor.hover || !!resizing);
    }

    /* A widget the phone no longer hosts: its last picture goes (the folder watch then takes it off the desktop). */
    _deletePicture(id) {
        try {
            Gio.File.new_for_path(GLib.build_filenamev([this._dir, `${id}.png`])).delete(null);
        } catch (_e) {
            this._dropWidget(id);
        }
        this._forget(id);
    }

    // ---- requests to the phone

    /* One {"t":"dwctl",...} line to the bridge; done(ok) once the bridge has passed it on to the phone (or failed). */
    _send(req, done = null) {
        const finish = ok => {
            try {
                done?.(ok);
            } catch (e) {
                logError(e, 'gbos-phonehub: phone widget request');
            }
        };
        const client = new Gio.SocketClient();
        client.connect_async(new Gio.UnixSocketAddress({path: this._sock}), null, (c, res) => {
            let conn;
            try {
                conn = c.connect_finish(res);
            } catch (_e) {
                finish(false);
                return;
            }
            const line = new TextEncoder().encode(`${JSON.stringify({t: 'dwctl', ...req})}\n`);
            conn.get_output_stream().write_bytes_async(new GLib.Bytes(line), GLib.PRIORITY_DEFAULT, null, (o, r) => {
                try {
                    o.write_bytes_finish(r);
                } catch (_e) {
                    conn.close(null);
                    finish(false);
                    return;
                }
                const input = new Gio.DataInputStream({base_stream: conn.get_input_stream()});
                input.read_line_async(GLib.PRIORITY_DEFAULT, null, (s, r2) => {
                    let ok = false;
                    try {
                        const [reply] = s.read_line_finish_utf8(r2);
                        ok = !!reply && JSON.parse(reply).ok === true;
                    } catch (_e) {
                        ok = false;
                    }
                    conn.close(null);
                    finish(ok);
                });
            });
        });
    }

    // ---- pointer and touch: tap, drag, menu

    _onEvent(w, ev) {
        const T = Clutter.EventType;
        const type = ev.type();
        const g = this._gesture;
        switch (type) {
        case T.BUTTON_PRESS:
            if (g || ev.get_button() === Clutter.BUTTON_SECONDARY)
                return Clutter.EVENT_STOP;          // the menu opens on release, so the release cannot pick an item
            if (ev.get_button() !== Clutter.BUTTON_PRIMARY)
                return Clutter.EVENT_PROPAGATE;
            this._startGesture(w, ev, null);
            return Clutter.EVENT_STOP;
        case T.TOUCH_BEGIN:
            if (g)
                return Clutter.EVENT_STOP;
            this._startGesture(w, ev, ev.get_event_sequence()?.get_slot() ?? -1, 1.5);  // a finger needs a bigger corner
            return Clutter.EVENT_STOP;
        case T.MOTION:
        case T.TOUCH_UPDATE:
            if (g?.w === w && this._sameSource(g, ev))
                this._moveGesture(ev);
            return Clutter.EVENT_STOP;
        case T.BUTTON_RELEASE:
            if (!g && ev.get_button() === Clutter.BUTTON_SECONDARY) {
                const [x, y] = ev.get_coords();
                this._openMenu(w, x, y);
                return Clutter.EVENT_STOP;
            }
            // falls through
        case T.TOUCH_END:
            if (g?.w === w && this._sameSource(g, ev))
                this._endGesture(ev);
            return Clutter.EVENT_STOP;
        case T.TOUCH_CANCEL:
            if (g?.w === w && this._sameSource(g, ev))
                this._cancelGesture();
            return Clutter.EVENT_STOP;
        case T.SCROLL:
            this._onScroll(w, ev);
            return Clutter.EVENT_STOP;
        default:
            return Clutter.EVENT_PROPAGATE;
        }
    }

    /* Wheel clicks and touchpad scrolling, summed over SCROLL_BATCH_MS, as notches (positive: further down). */
    _onScroll(w, ev) {
        if (ev.is_pointer_emulated?.())
            return;                             // a wheel also sends smooth events: count each movement once
        let dy = 0;
        const dir = ev.get_scroll_direction();
        if (dir === Clutter.ScrollDirection.UP)
            dy = -1;
        else if (dir === Clutter.ScrollDirection.DOWN)
            dy = 1;
        else if (dir === Clutter.ScrollDirection.SMOOTH)
            dy = ev.get_scroll_delta()[1];
        if (!dy)
            return;
        const [x, y] = ev.get_coords();
        const [, lx, ly] = w.actor.transform_stage_point(x, y);
        w.scrollDy = (w.scrollDy ?? 0) + dy;
        w.scrollAt = [lx / Math.max(1, w.actor.width), ly / Math.max(1, w.actor.height)];
        if (w.scrollId)
            return;
        w.scrollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SCROLL_BATCH_MS, () => {
            w.scrollId = 0;
            const d = w.scrollDy;
            w.scrollDy = 0;
            const [fx, fy] = w.scrollAt.map(v => Math.min(1, Math.max(0, v)));
            if (Math.abs(d) >= 0.05 && this._widgets.get(w.id) === w)
                this._send({op: 'scroll', id: w.id, x: Number(fx.toFixed(4)), y: Number(fy.toFixed(4)),
                    dy: Number(d.toFixed(2))});
            return GLib.SOURCE_REMOVE;
        });
    }

    /* A finger is known by its touch slot: each get_event_sequence() call gives a new JS wrapper, so comparing those
     * never matched and a finger's moves and lift were ignored (GNOME's own keyboard compares slots too). */
    _sameSource(g, ev) {
        if (g.slot === null)
            return ev.type() === Clutter.EventType.MOTION || ev.type() === Clutter.EventType.BUTTON_RELEASE;
        return ev.get_event_sequence()?.get_slot() === g.slot;
    }

    _startGesture(w, ev, slot, gripScale = 1) {
        const [x, y] = ev.get_coords();
        const [, lx, ly] = w.actor.transform_stage_point(x, y);
        const grip = GRIP_PX * gripScale * this._scale();
        const resizing = this._resizable(w.id) && lx >= w.actor.width - grip && ly >= w.actor.height - grip;
        this._gesture = {w, slot, x0: x, y0: y, ax: w.actor.x, ay: w.actor.y, dragging: false, resizing,
            grab: global.stage.grab(w.actor), longId: 0, frame: null};
        if (resizing) {
            const z = this._sizes.get(w.id);
            Object.assign(this._gesture, {cw: z.cw, ch: z.ch, z,
                cellW: w.actor.width / z.cw, cellH: w.actor.height / z.ch});
        } else if (slot !== null) {
            this._gesture.longId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LONG_PRESS_MS, () => {
                const g = this._gesture;
                if (g?.w === w && !g.dragging) {
                    g.longId = 0;
                    this._dismissGesture();
                    this._openMenu(w, x, y);
                }
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _moveGesture(ev) {
        const g = this._gesture;
        const [x, y] = ev.get_coords();
        const dx = x - g.x0, dy = y - g.y0;
        if (g.resizing) {
            this._moveResize(g, dx, dy);
            return;
        }
        if (!g.dragging && Math.hypot(dx, dy) < DRAG_PX * this._scale())
            return;
        if (!g.dragging) {
            g.dragging = true;
            if (g.longId) {
                GLib.Source.remove(g.longId);
                g.longId = 0;
            }
            g.w.actor.opacity = 220;
        }
        g.w.actor.set_position(Math.round(g.ax + dx), Math.round(g.ay + dy));
        this._keepOnScreen(g.w);
    }

    _endGesture(ev) {
        const g = this._gesture;
        const w = g.w;
        const dragged = g.dragging;
        this._dismissGesture();
        if (g.resizing) {
            if (g.cw !== g.z.cw || g.ch !== g.z.ch)
                this._resize(w, g.cw, g.ch);
            return;
        }
        if (dragged) {
            w.actor.opacity = 255;
            this._remember(w);
            return;
        }
        const [, lx, ly] = w.actor.transform_stage_point(g.x0, g.y0);
        const fx = lx / Math.max(1, w.actor.width), fy = ly / Math.max(1, w.actor.height);
        if (!(fx >= 0 && fx <= 1 && fy >= 0 && fy <= 1))
            return;
        // a short dim, so the tap is seen even while the phone takes a moment to send the new picture
        w.actor.remove_all_transitions();
        w.actor.opacity = 170;
        w.actor.ease({opacity: 255, duration: 250, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
        this._send({op: 'tap', id: w.id, x: Number(fx.toFixed(4)), y: Number(fy.toFixed(4))}, ok => {
            if (!ok)
                Main.notify('Phone not linked', 'The widget will react once your phone is linked again.');
        });
    }

    _cancelGesture() {
        const g = this._gesture;
        if (g?.dragging) {
            g.w.actor.set_position(g.ax, g.ay);
            g.w.actor.opacity = 255;
        }
        this._dismissGesture();
    }

    _dismissGesture() {
        const g = this._gesture;
        if (!g)
            return;
        if (g.longId)
            GLib.Source.remove(g.longId);
        g.grab?.dismiss();
        g.frame?.destroy();
        this._gesture = null;
        if (this._widgets.get(g.w.id) === g.w)
            this._showGrip(g.w);
    }

    /* Corner drag: an outline shows the new size, snapped to whole cells within the widget's limits. */
    _moveResize(g, dx, dy) {
        const z = g.z;
        const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
        g.cw = clamp(Math.round((g.w.actor.width + dx) / g.cellW), z.mincw, z.maxcw);
        g.ch = clamp(Math.round((g.w.actor.height + dy) / g.cellH), z.minch, z.maxch);
        if (!g.frame) {
            g.frame = new St.Widget({style_class: 'gbos-dw-resize-frame'});
            this._container.add_child(g.frame);
        }
        g.frame.set_position(g.w.actor.x, g.w.actor.y);
        g.frame.set_size(Math.round(g.cw * g.cellW), Math.round(g.ch * g.cellH));
    }

    _resize(w, cw, ch) {
        const z = this._sizes.get(w.id);
        if (!z || !this._widgets.has(w.id))
            return;
        cw = Math.min(z.maxcw, Math.max(z.mincw, cw));
        ch = Math.min(z.maxch, Math.max(z.minch, ch));
        if (cw === z.cw && ch === z.ch)
            return;
        z.cw = cw;                          // the phone's "dwlist" confirms it
        z.ch = ch;
        this._send({op: 'resize', id: w.id, cw, ch}, ok => {
            if (!ok)
                Main.notify('Phone not linked', 'The widget can be resized once your phone is linked again.');
        });
    }

    _openMenu(w, x, y) {
        const menu = this._menu;
        menu.removeAll();
        const z = this._sizes.get(w.id);
        if (z) {
            // on the phone: the widget gets more (or less) room and lays itself out for it
            const step = (label, dcw, dch, ok) =>
                menu.addAction(label, () => this._resize(w, z.cw + dcw, z.ch + dch)).setSensitive(ok);
            step('Wider', 1, 0, z.cw < z.maxcw);
            step('Narrower', -1, 0, z.cw > z.mincw);
            step('Taller', 0, 1, z.ch < z.maxch);
            step('Shorter', 0, -1, z.ch > z.minch);
            menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        }
        // on this PC only: the same picture, bigger or smaller
        const larger = menu.addAction('Zoom in', () => this._zoom(w, ZOOM_STEP));
        const smaller = menu.addAction('Zoom out', () => this._zoom(w, 1 / ZOOM_STEP));
        larger.setSensitive(w.zoom * ZOOM_STEP <= MAX_ZOOM + 1e-6);
        smaller.setSensitive(w.zoom / ZOOM_STEP >= MIN_ZOOM - 1e-6);
        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        menu.addAction('Remove from desktop', () => this._remove(w.id));
        Main.layoutManager.setDummyCursorGeometry(x, y, 0, 0);
        menu.open(BoxPointer.PopupAnimation.FULL);
    }

    _zoom(w, factor) {
        if (!this._widgets.has(w.id))
            return;
        const cx = w.actor.x + w.actor.width / 2, cy = w.actor.y + w.actor.height / 2;
        w.zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, w.zoom * factor));
        this._applySize(w);
        w.actor.set_position(Math.round(cx - w.actor.width / 2), Math.round(cy - w.actor.height / 2));
        this._keepOnScreen(w);
        this._remember(w);
    }

    _remove(id) {
        this._send({op: 'remove', id}, ok => {
            if (!ok)
                Main.notify('Phone not linked', 'The widget can be removed once your phone is linked again.');
        });
    }

    // ---- "Add widget" picker

    openPicker() {
        if (this._picker)
            return;
        this._picker = new WidgetPicker({
            appLabel: this._appLabel,
            appIcon: this._appIcon,
            onPick: provider => {
                this._send({op: 'add', provider}, ok => {
                    if (!ok)
                        Main.notify('Phone not linked', 'Link your phone, then add the widget again.');
                });
            },
            onClosed: () => {
                this._picker = null;
            },
        });
        const st = _readJson(GLib.build_filenamev([this._dir, 'state.json']));
        if (Array.isArray(st?.dwproviders?.list))
            this._picker.fill(st.dwproviders.list, true);
        this._picker.open();
        this._send({op: 'providers'}, ok => {
            if (!ok)
                this._picker?.setStatus('Your phone is not linked right now.');
        });
    }

    _closePicker() {
        this._picker?.close();
        this._picker = null;
    }
}

/* The list of the phone's widgets to choose from, searchable. */
class WidgetPicker {
    constructor({appLabel, appIcon, onPick, onClosed}) {
        this._appLabel = appLabel;
        this._appIcon = appIcon;
        this._onPick = onPick;
        this._list = [];
        this._dialog = new ModalDialog.ModalDialog({styleClass: 'gbos-dw-dialog'});
        this._dialog.connect('closed', () => {
            if (this._waitId) {
                GLib.Source.remove(this._waitId);
                this._waitId = 0;
            }
            onClosed();
        });
        const box = new St.BoxLayout({style_class: 'gbos-dw-box', x_expand: true, ...VERTICAL_BOX_PROPS});
        box.add_child(new St.Label({text: 'Add a phone widget', style_class: 'gbos-dw-title'}));
        this._entry = new St.Entry({style_class: 'gbos-dw-search', hint_text: 'Search widgets', can_focus: true,
            x_expand: true});
        this._entry.clutter_text.connect('text-changed', () => this._render());
        box.add_child(this._entry);
        this._status = new St.Label({text: 'Asking your phone…', style_class: 'gbos-dw-status'});
        this._status.clutter_text.line_wrap = true;
        box.add_child(this._status);
        this._rows = new St.BoxLayout({style_class: 'gbos-dw-rows', x_expand: true, ...VERTICAL_BOX_PROPS});
        this._scroll = new St.ScrollView({style_class: 'gbos-dw-scroll', x_expand: true, y_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC});
        if (this._scroll.set_child)
            this._scroll.set_child(this._rows);
        else
            this._scroll.add_actor(this._rows);
        box.add_child(this._scroll);
        this._dialog.contentLayout.add_child(box);
        this._dialog.setButtons([{label: 'Cancel', action: () => this.close(), key: Clutter.KEY_Escape}]);
        this._dialog.setInitialKeyFocus(this._entry);
        // the phone answers within a second or two when it is linked
        this._waitId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, PROVIDERS_WAIT_S, () => {
            this._waitId = 0;
            if (!this._fresh)
                this.setStatus(this._list.length ? 'Your phone did not answer: this is the list it sent last time.'
                    : 'Your phone did not answer. Is it linked?');
            return GLib.SOURCE_REMOVE;
        });
    }

    open() {
        this._dialog.open();
    }

    close() {
        this._dialog?.close();
    }

    setStatus(text) {
        this._status.text = text;
        this._status.visible = !!text;
    }

    /* list: the phone's "dwproviders" entries; cached: from an earlier answer (a fresh one replaces it soon). */
    fill(list, cached) {
        if (!Array.isArray(list))
            return;
        this._fresh = this._fresh || !cached;
        this._list = list
            .filter(p => p && typeof p.provider === 'string')
            .map(p => {
                const pkg = p.provider.split('/')[0];
                return {...p, pkg, app: this._appLabel(pkg) || pkg, label: String(p.label || '')};
            })
            .sort((a, b) => a.app.localeCompare(b.app) || a.label.localeCompare(b.label));
        this.setStatus(cached ? 'Asking your phone…' : '');
        this._render();
    }

    _render() {
        this._rows.destroy_all_children();
        const q = this._entry.text.trim().toLowerCase();
        const shown = this._list.filter(p => !q || p.label.toLowerCase().includes(q) ||
            p.app.toLowerCase().includes(q));
        if (this._list.length && !shown.length) {
            this._rows.add_child(new St.Label({text: 'No widget matches.', style_class: 'gbos-dw-status'}));
            return;
        }
        for (const p of shown)
            this._rows.add_child(this._row(p));
    }

    _row(p) {
        const btn = new St.Button({style_class: 'gbos-dw-row', can_focus: true, reactive: true, x_expand: true,
            accessible_name: `${p.label}, ${p.app}`});
        const box = new St.BoxLayout({style_class: 'gbos-dw-row-box', x_expand: true});
        const icon = this._appIcon(p.pkg);
        icon.y_align = Clutter.ActorAlign.CENTER;
        box.add_child(icon);
        const text = new St.BoxLayout({y_align: Clutter.ActorAlign.CENTER, x_expand: true, ...VERTICAL_BOX_PROPS});
        const title = new St.Label({text: p.label || p.app, style_class: 'gbos-dw-row-title'});
        title.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        let sub = p.app;
        if (p.cw > 0 && p.ch > 0)
            sub += ` · ${p.cw} × ${p.ch}`;
        if (p.setup)
            sub += ' · asks for its settings in a phone window';
        const subLabel = new St.Label({text: sub, style_class: 'gbos-dw-row-sub'});
        subLabel.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        text.add_child(title);
        text.add_child(subLabel);
        box.add_child(text);
        btn.set_child(box);
        btn.connect('clicked', () => {
            this._onPick(p.provider);
            this.close();
        });
        return btn;
    }
}
