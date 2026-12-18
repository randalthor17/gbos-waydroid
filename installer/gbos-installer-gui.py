#!/usr/bin/env python3
"""gbos-installer-gui: a graphical front-end for installing GBOS, step by step.

    installer/gbos-installer-gui.py          (run it from a checkout of the repository, as your normal user)

It runs exactly the commands docs/INSTALL.md lists, in the same order, and shows their output. Nothing is hidden: every
command it runs is printed in the output pane first. Steps that need root ask for your password through polkit (pkexec),
once per step. The one destructive step (resetting Waydroid) asks you to type "reset" first, as gbos-image.sh itself does.

Needs GTK 4 and libadwaita 1.5 or newer with their Python bindings:
    Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
    Fedora:        sudo dnf install python3-gobject gtk4 libadwaita
    Arch:          sudo pacman -S python-gobject gtk4 libadwaita
Settings (folders, choices, finished steps) are kept in ~/.config/gbos/installer.json.
"""
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
except (ImportError, ValueError) as e:
    sys.exit("gbos-installer-gui needs GTK 4 and libadwaita with Python bindings (%s).\n"
             "Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" % e)

if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 5):
    sys.exit("gbos-installer-gui needs libadwaita 1.5 or newer (found %d.%d). The command-line steps in docs/INSTALL.md "
             "work without it." % (Adw.get_major_version(), Adw.get_minor_version()))

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "installer" / "gbos-install.py"
NEED_PHONE = 5                  # gbos_update.NEED_PHONE: the phone step could not reach the phone
DOCTOR = REPO / "installer" / "gbos-doctor.py"
VERSION = (REPO / "VERSION").read_text().strip() if (REPO / "VERSION").exists() else "unknown"
RELEASE_URL = "https://github.com/thewraith420/gbos-waydroid/releases/download/v%s" % VERSION
CONFIG = Path.home() / ".config" / "gbos" / "installer.json"
HOME = Path.home()
PHONEHUB = HOME / ".local" / "share" / "gbos" / "phonehub"
WAYDROID_DATA = HOME / ".local" / "share" / "waydroid" / "data"
SESSION_LOG = HOME / ".cache" / "gbos" / "waydroid-session.log"

# Non-interactive install commands: the GUI has no terminal for a [Y/n] question.
PKG_RUN = {"apt": ["apt-get", "install", "-y"], "dnf": ["dnf", "install", "-y"],
           "pacman": ["pacman", "-S", "--needed", "--noconfirm"], "zypper": ["zypper", "--non-interactive", "install"]}

STATUS_ICON = {"ok": ("object-select-symbolic", "success"), "warn": ("dialog-warning-symbolic", "warning"),
               "fail": ("dialog-error-symbolic", "error"), "info": ("dialog-information-symbolic", "dim-label")}

DEFAULTS = {"downloads": str(HOME / "gbos" / "dl"), "work": str(HOME / "gbos" / "work"),
            "backups": str(HOME / "gbos" / "backups"), "source": "prebuilt", "phone_hub": True, "bluetooth": False,
            "multi_windows": False, "gnome_extension": True, "firewall": True, "shared_folder": True, "phone_addr": "", "addons": str(HOME / "gbos" / "addons"),
            "kernel_tree": "", "mode": "full", "done": {}}

# The steps a GNOME Integration install goes through (the phone link without GBOS); the others are GBOS's own.
GNOME_STEPS = {"mode", "check", "download", "prepare", "host", "phonesetup", "phone", "update", "uninstall"}
# Steps whose work differs between the two: done for one install type, they still have to run for the other (a GNOME
# Integration prepare builds no GBOS image, its host step installs no App Cast). The phone steps carry over.
PER_MODE_STEPS = {"check", "download", "prepare", "host"}


def load_config():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except (OSError, ValueError):
        pass
    return cfg


SETTINGS_GONE = False           # set after an uninstall removed ~/.config/gbos: nothing may write it back


def save_config(cfg):
    if SETTINGS_GONE:
        return
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(cfg, indent=2))
    except OSError:
        pass


class Cmd:
    """One command of a step. root=True runs `script` (bash) through pkexec with the caller's identity passed on as
    SUDO_USER/SUDO_UID/SUDO_GID, which is what the recipe scripts expect from sudo. capture=True collects stdout
    (for --json) instead of printing it, and hands it to on_done(stdout, exit_status)."""

    def __init__(self, argv=None, script=None, root=False, args=(), capture=False, ok=(0,), on_done=None, title=None):
        self.argv, self.script, self.root, self.args = argv, script, root, list(args)
        self.capture, self.ok, self.on_done, self.title = capture, ok, on_done, title

    def real_argv(self):
        if not self.root:
            return self.argv if self.argv else ["bash", "-c", self.script, "gbos"] + self.args
        env = ["SUDO_USER=%s" % pwd.getpwuid(os.getuid()).pw_name, "SUDO_UID=%d" % os.getuid(), "SUDO_GID=%d" % os.getgid(),
               "GBOS_YES=1", "PYTHONUNBUFFERED=1", "XDG_RUNTIME_DIR=/run/user/%d" % os.getuid(),
               "WAYLAND_DISPLAY=%s" % os.environ.get("WAYLAND_DISPLAY", "wayland-0"),
               "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"]
        body = self.script if self.script else " ".join(shlex.quote(a) for a in self.argv)
        return ["pkexec", "env"] + env + ["bash", "-c", "set -e\n" + body, "gbos"] + self.args

    def shown(self):
        if self.title:
            return self.title
        if self.argv:
            return ("sudo " if self.root else "") + " ".join(shlex.quote(a) for a in self.argv)
        lines = [l.strip() for l in self.script.strip().splitlines() if l.strip() and not l.strip().startswith("#")]
        return ("sudo: " if self.root else "") + " ; ".join(lines)


class LogView(Gtk.ScrolledWindow):
    """A read-only output pane that understands carriage returns (progress lines overwrite themselves)."""

    def __init__(self):
        super().__init__(min_content_height=240, vexpand=True)
        self.view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 top_margin=8, bottom_margin=8, left_margin=10, right_margin=10)
        self.view.add_css_class("gbos-log")
        self.set_child(self.view)
        self.buf = self.view.get_buffer()
        self.buf.create_tag("cmd", weight=Pango.Weight.BOLD)
        self.buf.create_tag("note", style=Pango.Style.ITALIC)
        self.buf.create_tag("bad", foreground="#c01c28", weight=Pango.Weight.BOLD)
        self.line_start = self.buf.create_mark(None, self.buf.get_end_iter(), True)
        self.pending_cr = False
        self.last_line = ""                     # the newest output text, for the progress line
        self.last_out = time.monotonic()

    def clear(self):
        self.buf.set_text("")
        self.buf.move_mark(self.line_start, self.buf.get_end_iter())
        self.pending_cr = False
        self.last_line = ""
        self.last_out = time.monotonic()

    def _insert(self, text, tag=None):
        end = self.buf.get_end_iter()
        if tag:
            self.buf.insert_with_tags_by_name(end, text, tag)
        else:
            self.buf.insert(end, text)

    def write(self, text, tag=None):
        for part in re.split(r"(\r\n|\n|\r)", text):
            if part in ("\n", "\r\n"):
                self.pending_cr = False
                self._insert("\n")
                self.buf.move_mark(self.line_start, self.buf.get_end_iter())
            elif part == "\r":
                self.pending_cr = True
            elif part:
                if part.strip():
                    self.last_line = part.strip()
                    self.last_out = time.monotonic()
                if self.pending_cr:            # a progress update: replace the current line
                    self.buf.delete(self.buf.get_iter_at_mark(self.line_start), self.buf.get_end_iter())
                    self.pending_cr = False
                self._insert(part, tag)
        GLib.idle_add(self._scroll)

    def line(self, text, tag=None):
        if self.buf.get_iter_at_mark(self.line_start).get_offset() != self.buf.get_end_iter().get_offset():
            self.write("\n")
        self.write(text + "\n", tag)

    def _scroll(self):
        adj = self.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False


class Page:
    """One install step: a description, its options, a run button, a results area and the output pane."""

    def __init__(self, win, key, title, blurb, run_label=None, destructive=False):
        self.win, self.key, self.title = win, key, title
        self.on_mode = []            # callables run when the install type changes (GNOME Integration or full GBOS)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                           margin_start=16, margin_end=16)
        self.head = head = Gtk.Label(label=title, xalign=0, wrap=True)
        head.add_css_class("title-1")
        self.box.append(head)
        self.blurb = Gtk.Label(xalign=0, wrap=True, use_markup=True)
        self.blurb.set_markup(blurb)
        self.blurb.connect("activate-link", lambda _l, uri: (Gtk.UriLauncher.new(uri).launch(self.win, None, None, None), True)[1])
        self.box.append(self.blurb)
        self.options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.append(self.options)
        self.buttons = Gtk.Box(spacing=8, halign=Gtk.Align.START)
        self.run_button = None
        if run_label:
            self.run_button = Gtk.Button(label=run_label)
            self.run_button.add_css_class("destructive-action" if destructive else "suggested-action")
            self.run_button.add_css_class("pill")
            self.buttons.append(self.run_button)
        self.box.append(self.buttons)
        self.results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.append(self.results)
        # progress of a run: which command of how many, how long, and the latest output line
        self.progress = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        self.bar = Gtk.ProgressBar(show_text=True)
        self.bar.set_pulse_step(0.08)
        self.progress.append(self.bar)
        self.progress_line = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.progress_line.add_css_class("dim-label")
        self.progress_line.add_css_class("caption")
        self.progress.append(self.progress_line)
        self.box.append(self.progress)
        self.log = LogView()
        frame = Gtk.Frame(child=self.log)
        self.expander = Gtk.Expander(label="Output", child=frame)
        self.box.append(self.expander)
        clamp = Adw.Clamp(maximum_size=860, child=self.box)
        self.widget = Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    def clear_results(self):
        while (c := self.results.get_first_child()) is not None:
            self.results.remove(c)


def status_icon(status):
    icon_name, css = STATUS_ICON.get(status, STATUS_ICON["info"])
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.add_css_class(css)
    return icon


def status_row(title, subtitle, status):
    row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle or ""))
    row.set_subtitle_selectable(True)
    row.add_prefix(status_icon(status))
    return row


def folder_row(win, title, key):
    row = Adw.ActionRow(title=title, subtitle=win.cfg[key])
    row.set_subtitle_selectable(True)
    btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Choose a folder")
    btn.add_css_class("flat")

    def chosen(dlg, res):
        try:
            f = dlg.select_folder_finish(res)
        except GLib.Error:
            return
        win.cfg[key] = f.get_path()
        row.set_subtitle(f.get_path())
        save_config(win.cfg)

    def pick(_b):
        dlg = Gtk.FileDialog(title=title)
        p = Path(win.cfg[key])
        while not p.exists() and p != p.parent:
            p = p.parent
        dlg.set_initial_folder(Gio.File.new_for_path(str(p)))
        dlg.select_folder(win, None, chosen)

    btn.connect("clicked", pick)
    row.add_suffix(btn)
    row.set_activatable_widget(btn)
    return row


APP_ID = "io.github.thewraith420.GbosInstaller"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
LAUNCHER = DATA_HOME / "applications" / (APP_ID + ".desktop")
LAUNCHER_ICON = DATA_HOME / "icons" / "hicolor" / "scalable" / "apps" / (APP_ID + ".svg")


def _refresh_icon_cache():
    """A user icon folder with its own icon-theme.cache hides any icon added after it was built (GNOME trusts the
    cache), so rebuild it. FOUND 2026-12-07: the launcher showed the generic icon until the cache was rebuilt."""
    theme = LAUNCHER_ICON.parents[2]
    if (theme / "icon-theme.cache").exists():
        for tool in ("gtk4-update-icon-cache", "gtk-update-icon-cache"):
            if shutil.which(tool):
                subprocess.run([tool, "-f", "-t", "-q", str(theme)], capture_output=True)
                break


def write_launcher():
    """Put the installer in the app drawer: a .desktop file named after the application id (so the open window
    matches it) that runs this copy, and its icon. Both in your own folders, nothing needs root."""
    LAUNCHER.parent.mkdir(parents=True, exist_ok=True)
    LAUNCHER_ICON.parent.mkdir(parents=True, exist_ok=True)
    icon = REPO / "installer" / (APP_ID + ".svg")
    if not LAUNCHER_ICON.exists() or LAUNCHER_ICON.read_bytes() != icon.read_bytes():
        shutil.copyfile(icon, LAUNCHER_ICON)
        _refresh_icon_cache()
    exe = REPO / "installer" / "gbos-installer-gui.py"
    text = ("[Desktop Entry]\nType=Application\nName=GBOS Experience\nGenericName=GBOS Installer\n"
            "Comment=Install, update and check GBOS and the phone link\n"
            "Exec=/usr/bin/env python3 %s\nIcon=%s\nTerminal=false\nCategories=System;\n"
            "Keywords=GBOS;Googlebook;Waydroid;phone;installer;update;\nStartupNotify=true\n" % (shlex.quote(str(exe)), APP_ID))
    if not LAUNCHER.exists() or LAUNCHER.read_text() != text:
        LAUNCHER.write_text(text)
    subprocess.run(["update-desktop-database", str(LAUNCHER.parent)], capture_output=True)


def remove_launcher():
    for f in (LAUNCHER, LAUNCHER_ICON):
        f.unlink(missing_ok=True)
    _refresh_icon_cache()
    subprocess.run(["update-desktop-database", str(LAUNCHER.parent)], capture_output=True)


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def switch_row(win, title, subtitle, key):
    row = Adw.SwitchRow(title=title, subtitle=subtitle, active=bool(win.cfg[key]))
    row.connect("notify::active", lambda r, _p: (win.cfg.__setitem__(key, r.get_active()), save_config(win.cfg)))
    return row


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="GBOS Experience", default_width=1100, default_height=800)
        self.cfg = load_config()
        self.running = None          # the Gio.Subprocess of the command in progress
        self.queue = []
        self.current_page = None
        self.pages = []
        self.after_run = []          # callables run whenever a run ends, finished or not
        self.upgrade_state = "none"

        self.toasts = Adw.ToastOverlay()
        split = Adw.NavigationSplitView(min_sidebar_width=230, max_sidebar_width=280)
        self.toasts.set_child(split)
        self.set_content(self.toasts)

        # sidebar: the steps
        self.steps = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.steps.add_css_class("navigation-sidebar")
        side_tb = Adw.ToolbarView()
        side_head = Adw.HeaderBar()
        side_head.set_title_widget(Adw.WindowTitle(title="GBOS Experience", subtitle="version %s" % VERSION))
        side_tb.add_top_bar(side_head)
        side_tb.set_content(Gtk.ScrolledWindow(child=self.steps, hscrollbar_policy=Gtk.PolicyType.NEVER))
        split.set_sidebar(Adw.NavigationPage(title="Steps", child=side_tb))

        # content
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        content_tb = Adw.ToolbarView()
        self.content_head = Adw.HeaderBar()
        self.spinner = Gtk.Spinner()
        self.stop_button = Gtk.Button(label="Stop", sensitive=False, tooltip_text="Stop the command that is running")
        self.stop_button.connect("clicked", self.stop)
        self.content_head.pack_end(self.stop_button)
        self.content_head.pack_end(self.spinner)
        content_tb.add_top_bar(self.content_head)
        content_tb.set_content(self.stack)
        self.content_page = Adw.NavigationPage(title="Install", child=content_tb)
        split.set_content(self.content_page)

        css = Gtk.CssProvider()
        css.load_from_string(".gbos-log { font-size: 9pt; } .success { color: @success_color; } "
                             ".warning { color: @warning_color; } .error { color: @error_color; }")
        add = getattr(Gtk, "style_context_add_provider_for_display", None) or Gtk.StyleContext.add_provider_for_display
        add(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        for build in (self.page_mode, self.page_check, self.page_download, self.page_prepare, self.page_backup, self.page_build,
                      self.page_bake, self.page_host, self.page_mainuser, self.page_signin, self.page_phonesetup, self.page_phone,
                      self.page_window_mode, self.page_doctor, self.page_update, self.page_uninstall):
            self.add_page(build())

        self.steps.connect("row-selected", self.on_select)
        self.apply_mode()
        first = next((i for i, p in enumerate(self.pages) if self.in_mode(p) and not self.done_state(p)), 0)
        if self.upgrade_state != "none":                 # a GBOS upgrade to start, finish or decide on: open there
            first = next(i for i, p in enumerate(self.pages) if p.key == "update")
        self.steps.select_row(self.steps.get_row_at_index(first))
        self.connect("close-request", self.on_close)

    # ---- plumbing ------------------------------------------------------------------------------------------------

    def add_page(self, page):
        n = len(self.pages) + 1
        self.pages.append(page)
        self.stack.add_named(page.widget, page.key)
        box = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6)
        page.side_icon = Gtk.Image()
        page.side_icon.set_size_request(16, 16)
        page.num_label = Gtk.Label(label="%d." % n, width_chars=3, xalign=1)
        box.append(page.num_label)
        box.append(Gtk.Label(label=page.title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        box.append(page.side_icon)
        row = Gtk.ListBoxRow(child=box)
        page.row = row
        self.steps.append(row)
        self.mark(page, self.done_state(page))

    def done_state(self, page):
        """The step's saved state, if it still holds for the chosen install type."""
        state = self.cfg["done"].get(page.key)
        if not state or page.key not in PER_MODE_STEPS:
            return state
        done_in = self.cfg.get("done_in", {}).get(page.key) or self._legacy_mode()
        return state if done_in == self.cfg.get("mode", "full") else None

    @staticmethod
    def _legacy_mode():
        """Install type of a step saved before the installer recorded it: a GNOME Integration host install leaves
        GB_INTEGRATION_ONLY=1 in gbos.env."""
        env = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "gbos" / "gbos.env"
        try:
            gnome = any(l.strip() == "GB_INTEGRATION_ONLY=1" for l in env.read_text().splitlines())
        except OSError:
            gnome = False
        return "gnome" if gnome else "full"

    def mark(self, page, state):
        """state: True/'done' finished, 'failed', 'running', or None."""
        icons = {True: ("object-select-symbolic", "success"), "done": ("object-select-symbolic", "success"),
                 "skipped": ("go-next-symbolic", "dim-label"), "failed": ("dialog-error-symbolic", "error"),
                 "running": ("content-loading-symbolic", "accent")}
        for c in ("success", "error", "accent", "dim-label"):
            page.side_icon.remove_css_class(c)
        if state in icons:
            page.side_icon.set_from_icon_name(icons[state][0])
            page.side_icon.add_css_class(icons[state][1])
        else:
            page.side_icon.clear()
        if state in (True, "done", "skipped"):
            self.cfg["done"][page.key] = state if state != True else "done"
            self.cfg.setdefault("done_in", {})[page.key] = self.cfg.get("mode", "full")
        elif state == "failed":
            self.cfg["done"].pop(page.key, None)
        save_config(self.cfg)

    def on_select(self, _lb, row):
        if row is None:
            return
        page = self.pages[row.get_index()]
        self.current_page = page
        self.stack.set_visible_child_name(page.key)
        self.content_page.set_title(page.title)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4))

    def next_step(self, page):
        i = self.pages.index(page)
        for j in range(i + 1, len(self.pages)):
            if self.in_mode(self.pages[j]):
                self.steps.select_row(self.steps.get_row_at_index(j))
                return

    @property
    def gnome(self):
        """True for a GNOME Integration install: the phone link and its windows, without GBOS."""
        return self.cfg.get("mode") == "gnome"

    def in_mode(self, page):
        return not self.gnome or page.key in GNOME_STEPS

    def apply_mode(self):
        """Show the steps of the chosen install type, renumber them, and let each page adjust its text."""
        n = 0
        for page in self.pages:
            shown = self.in_mode(page)
            page.row.set_visible(shown)
            if shown:
                n += 1
                page.num_label.set_label("%d." % n)
            for hook in page.on_mode:
                hook(self.gnome)
            if page.side_icon is not None and self.running is None:
                self.mark(page, self.done_state(page))

    def set_busy(self, busy):
        self.spinner.set_spinning(busy)
        for p in self.pages:
            if p.run_button:
                p.run_button.set_sensitive(not busy)

    def run(self, page, cmds, then=None, mark=True):
        """Run the commands one after another, printing each first. Stops at the first failure."""
        if self.running is not None:
            self.toast("Another step is still running")
            return
        page.log.clear()
        page.expander.set_expanded(True)
        self.set_busy(True)
        self.mark(page, "running")
        self.queue = list(cmds)
        self.job_page, self.job_then, self.job_mark = page, then, mark
        self.job_index, self.job_t0, self.cmd_t0, self.cmd_title = 0, time.monotonic(), time.monotonic(), ""
        page.progress.set_visible(True)
        page.bar.set_fraction(0)
        if getattr(self, "progress_timer", 0):
            GLib.source_remove(self.progress_timer)
        self.progress_timer = GLib.timeout_add(250, self._tick)
        self._next()

    @staticmethod
    def _clock(sec):
        sec = int(sec)
        return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)

    def _tick(self):
        """Refresh the running step's progress: a real fraction when the command prints a percentage (downloads),
        otherwise a pulse, so a slow step still shows that it is alive."""
        page = self.job_page
        if page is None or self.running is None and not self.queue:
            return True                         # between commands: keep the timer, _finish removes it
        total = self.job_index + len(self.queue)
        now = time.monotonic()
        head = ("Step %d of %d: " % (self.job_index, total) if total > 1 else "") + self.cmd_title
        text = "%s  ·  %s" % (head, self._clock(now - self.cmd_t0))
        if total > 1:
            text += "  (all: %s)" % self._clock(now - self.job_t0)
        page.bar.set_text(text)
        m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", page.log.last_line)
        if m and float(m.group(1)) <= 100:
            page.bar.set_fraction((self.job_index - 1 + float(m.group(1)) / 100) / max(total, 1))
        else:
            page.bar.pulse()
        quiet = now - page.log.last_out
        line = page.log.last_line
        if quiet > 30:
            line = "no output for %s%s" % (self._clock(quiet), ("  ·  last: " + line) if line else "")
        page.progress_line.set_label(line)
        return True

    def _next(self):
        page = self.job_page
        if not self.queue:
            self._finish(True)
            return
        cmd = self.queue.pop(0)
        self.job_cmd = cmd
        self.job_index += 1
        self.cmd_t0 = time.monotonic()
        title = cmd.shown()
        self.cmd_title = title if len(title) <= 70 else title[:67] + "…"
        page.log.last_line = ""
        page.log.line("$ " + cmd.shown(), "cmd")
        if cmd.root:
            page.log.line("(asking for your password: this part runs as root)", "note")
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE |
                                              (Gio.SubprocessFlags.STDERR_PIPE if cmd.capture else Gio.SubprocessFlags.STDERR_MERGE))
        launcher.setenv("PYTHONUNBUFFERED", "1", True)
        try:
            proc = launcher.spawnv(cmd.real_argv())
        except GLib.Error as e:
            page.log.line("could not start: %s" % e.message, "bad")
            self._finish(False)
            return
        self.running = proc
        self.stop_button.set_sensitive(not cmd.root)    # a root process cannot be signalled from here
        if cmd.capture:
            proc.communicate_utf8_async(None, None, self._captured, cmd)
        else:
            proc.get_stdout_pipe().read_bytes_async(16384, GLib.PRIORITY_DEFAULT, None, self._read, cmd)

    def _read(self, stream, res, cmd):
        try:
            data = stream.read_bytes_finish(res).get_data()
        except GLib.Error:
            data = b""
        if data:
            self.job_page.log.write(data.decode("utf-8", "replace"))
            stream.read_bytes_async(16384, GLib.PRIORITY_DEFAULT, None, self._read, cmd)
        else:
            self.running.wait_async(None, self._exited, cmd)

    def _captured(self, proc, res, cmd):
        try:
            _ok, out, err = proc.communicate_utf8_finish(res)
        except GLib.Error as e:
            out, err = "", e.message
        if err:
            self.job_page.log.write(err)
        self._done(proc, cmd, out or "")

    def _exited(self, proc, res, cmd):
        try:
            proc.wait_finish(res)
        except GLib.Error:
            pass
        self._done(proc, cmd, None)

    def _done(self, proc, cmd, out):
        page = self.job_page
        self.running = None
        self.stop_button.set_sensitive(False)
        rc = proc.get_exit_status() if proc.get_if_exited() else -1
        if cmd.on_done:
            try:
                cmd.on_done(out, rc)
            except Exception as e:                          # a display problem must not wedge the runner
                page.log.line("could not show the result: %s" % e, "bad")
        if rc in cmd.ok:
            self._next()
            return
        if cmd.root and rc in (126, 127):
            page.log.line("not authorised (password dialog closed or refused): nothing was run", "bad")
        else:
            page.log.line("failed (exit status %d). The output above says why; docs/TROUBLESHOOTING.md has the usual causes." % rc, "bad")
        self._finish(False)

    def _finish(self, ok):
        page, then = self.job_page, self.job_then
        if getattr(self, "progress_timer", 0):
            GLib.source_remove(self.progress_timer)
            self.progress_timer = 0
        took = self._clock(time.monotonic() - self.job_t0)
        page.bar.set_fraction(1 if ok else page.bar.get_fraction())
        page.bar.set_text(("Finished in %s" % took) if ok else
                          ("Stopped at step %d of %d after %s" % (self.job_index, self.job_index + len(self.queue), took)
                           if self.job_index + len(self.queue) > 1 else "Stopped after %s" % took))
        page.progress_line.set_label("")
        self.queue = []
        self.set_busy(False)
        if ok:
            page.log.line("done.", "note")
            if self.job_mark:
                self.mark(page, True)
            elif page.side_icon.has_css_class("accent"):     # still showing "running": back to its saved state
                self.mark(page, self.done_state(page))
            if then:
                then()
        elif self.job_mark:
            self.mark(page, "failed")
        else:                                   # a check-only run must not change the step's state
            self.mark(page, self.done_state(page))
        for hook in self.after_run:
            hook()

    def stop(self, _b):
        if self.running is not None and not self.job_cmd.root:
            self.queue = []
            self.running.send_signal(15)

    def on_close(self, _w):
        if self.running is None:
            return False
        d = Adw.AlertDialog(heading="A step is still running",
                            body="This part runs as root and carries on if you close the window, but you won't see how it "
                                 "ends. Best to leave it open until it's done." if self.job_cmd.root else
                                 "Closing the installer stops it. Downloads resume where they stopped; other steps can be run again.")
        d.add_response("cancel", "Keep running")
        d.add_response("quit", "Quit anyway")
        d.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)

        def answered(dlg, res):
            if dlg.choose_finish(res) == "quit":
                if self.running is not None and not self.job_cmd.root:
                    self.running.send_signal(15)
                self.running = None
                self.destroy()
        d.choose(self, None, answered)
        return True

    # ---- shared command pieces -----------------------------------------------------------------------------------

    @property
    def W(self):
        return self.cfg["work"]

    @property
    def D(self):
        return self.cfg["downloads"]

    def session_stop(self):
        return Cmd(script="waydroid session stop >/dev/null 2>&1 || true", title="waydroid session stop")

    def session_start(self):
        return Cmd(script='mkdir -p "$(dirname "$1")"; setsid -f waydroid session start >"$1" 2>&1 </dev/null; '
                          'echo "Waydroid is starting (its log: $1). The first boot after a change is slow."',
                   args=[str(SESSION_LOG)], title="waydroid session start")

    def record_installed(self):
        """Remember which version of this copy is installed, so Update knows what changed since (installed.json)."""
        return Cmd(argv=[sys.executable, str(INSTALLER), "update", "record"])

    def need_work(self, page, *files):
        missing = [f for f in files if not (Path(self.W) / f).exists()]
        if missing:
            page.log.clear()
            page.expander.set_expanded(True)
            page.log.line("The work folder %s has no %s. Run the Prepare step first (or choose the right work folder "
                          "on the Check page)." % (self.W, ", ".join(missing)), "bad")
            return False
        return True

    def copy(self, text):
        self.get_clipboard().set_content(Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8",
                                                                           GLib.Bytes.new(text.encode())))
        self.toast("Copied")

    # ---- the steps -----------------------------------------------------------------------------------------------

    def page_mode(self):
        p = Page(self, "mode", "What to install",
                 "<b>Full GBOS</b> runs the GBOS desktop (Android) in Waydroid, linked to your phone. It needs a recent "
                 "CPU, about 8 GB of RAM, kernel support and a 10 GB download.\n\n"
                 "<b>GNOME Integration</b> is for machines that cannot run full GBOS. It installs only the phone link "
                 "and the GNOME top-bar extension: phone apps, Mirror and the phone's Desktop in their own windows, "
                 "phone notifications with reply, the phone's files in Files, its sound on the PC, battery and Do Not "
                 "Disturb. Android runs only on the phone, so there is no Waydroid, no Googlebook image and no kernel "
                 "add-on: a 200 MB download builds the phone app and helper. What it leaves out needs GBOS itself: App "
                 "Cast through Google's Cross-Device services, Continue On and the GBOS desktop. You can switch to Full "
                 "GBOS later.",
                 "Continue")
        g = Adw.PreferencesGroup(title="Install type")
        full = Adw.ActionRow(title="Full GBOS", subtitle="the GBOS desktop, linked to your phone")
        gnome = Adw.ActionRow(title="GNOME Integration", subtitle="only the phone link, for less powerful machines")
        r1 = Gtk.CheckButton(active=not self.gnome)
        r2 = Gtk.CheckButton(group=r1, active=self.gnome)

        def choose(b, v):
            if b.get_active() and self.cfg.get("mode") != v:
                self.cfg["mode"] = v
                save_config(self.cfg)
                self.apply_mode()
        for row, radio, val in ((full, r1, "full"), (gnome, r2, "gnome")):
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            radio.connect("toggled", choose, val)
            g.add(row)
        p.options.append(g)
        g2 = Adw.PreferencesGroup(title="This installer")
        drawer = Adw.SwitchRow(title="Show in the app drawer",
                               subtitle="Open GBOS Experience later like any app, for Update and the health check",
                               active=LAUNCHER.exists())

        def toggled(r, _p):
            try:
                write_launcher() if r.get_active() else remove_launcher()
                self.toast("Added to the app drawer" if r.get_active() else "Removed from the app drawer")
            except OSError as e:
                self.toast("Could not change the launcher: %s" % e)
        drawer.connect("notify::active", toggled)
        g2.add(drawer)
        p.options.append(g2)
        p.run_button.connect("clicked", lambda _b: (self.mark(p, True), self.next_step(p)))
        return p

    def page_check(self):
        p = Page(self, "check", "Check this machine",
                 "Looks for the tools, kernel options, CPU features, disk space and session type GBOS needs, and "
                 "tells you exactly what to install. It changes nothing.\n\n"
                 "<b>Waydroid must already be installed and working</b> (binder included): GBOS builds on it and does "
                 "not install it. The two folders below need about 25 GB between them, on disk (not in RAM).",
                 "Run the check")
        g = Adw.PreferencesGroup(title="Folders")
        g.add(folder_row(self, "Download folder", "downloads"))
        g.add(folder_row(self, "Work folder", "work"))
        p.options.append(g)
        full_blurb = p.blurb.get_label()
        p.on_mode.append(lambda gn: p.blurb.set_markup(
            "Looks for the tools and libraries the phone link and its windows need, and tells you exactly what to "
            "install. It changes nothing. GNOME Integration needs no Waydroid and no kernel add-ons. The two folders "
            "below need about 1 GB between them." if gn else full_blurb))

        def show(out, rc):
            p.clear_results()
            try:
                d = json.loads(out)
            except ValueError:
                p.log.line("the check printed no result (exit status %d)" % rc, "bad")
                return
            ready = d.get("result") == "ready"
            banner = Adw.PreferencesGroup()
            addons = bool(d.get("addons_needed"))
            banner.add(status_row(("Ready, once the kernel add-ons below are in" if addons else "Ready to install") if ready
                                  else "%d problem(s) to fix first" % d.get("problems", 0),
                                  "kernel %s, package manager %s" % (d.get("kernel"), d.get("package_manager") or "unknown"),
                                  ("warn" if addons else "ok") if ready else "fail"))
            p.results.append(banner)
            pkgs = d["missing_packages"]["build"] + d["missing_packages"]["phonehub"]
            if pkgs:
                g = Adw.PreferencesGroup(title="Missing packages",
                                         description="Waydroid itself is never in this list: it is a prerequisite.")
                row = Adw.ActionRow(title=GLib.markup_escape_text(d.get("install_command") or " ".join(pkgs)))
                row.set_title_selectable(True)
                cp = Gtk.Button(label="Copy", valign=Gtk.Align.CENTER)
                cp.connect("clicked", lambda _b: self.copy(d.get("install_command") or " ".join(pkgs)))
                row.add_suffix(cp)
                pm = d.get("package_manager")
                if pm in PKG_RUN:
                    inst = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
                    inst.add_css_class("suggested-action")
                    inst.connect("clicked", lambda _b: self.run(p, [Cmd(argv=PKG_RUN[pm] + pkgs, root=True)],
                                                               then=lambda: p.run_button.emit("clicked")))
                    row.add_suffix(inst)
                g.add(row)
                p.results.append(g)
            if d.get("addons_needed"):
                p.results.append(self.addons_group(p, d))
            sections = {}
            for c in d["checks"]:
                sections.setdefault(c["section"], []).append(c)
            g = Adw.PreferencesGroup(title="Details")
            for sec, items in sections.items():
                bad = [c for c in items if c["status"] in ("fail", "warn")]
                ex = Adw.ExpanderRow(title=sec.capitalize(),
                                     subtitle=("%d to look at" % len(bad)) if bad else "%d fine" % len(items),
                                     expanded=bool(bad))
                for c in items:
                    ex.add_row(status_row(c["name"], c.get("detail", ""), c["status"]))
                g.add(ex)
            p.results.append(g)
            self.mark(p, True if ready and not addons else "failed")
            p.expander.set_expanded(not ready and not pkgs)

        def go(_b):
            self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "check", "--json", "--downloads", self.D,
                                   "--work", self.W] + (["--gnome"] if self.gnome else []),
                             capture=True, ok=(0, 1, 2), on_done=show)],
                     mark=False)
        p.run_button.connect("clicked", go)
        return p

    def addons_group(self, p, d):
        """Kernel add-ons, shown on the Check page only when this machine needs some: install the running kernel's
        headers if they are missing, then build each add-on as you and install it as root. Re-runs the check after."""
        kb = d.get("kernel_build") or {}
        pm = d.get("package_manager")
        needed = d["addons_needed"]
        g = Adw.PreferencesGroup(title="Kernel add-ons needed",
                                 description="Small loadable modules that add what this kernel lacks, with no kernel rebuild. "
                                             "They are built here against your running kernel's build files.")
        for a in needed:
            g.add(status_row(a["key"], a["why"] + (" (cannot be added as a module: %s)" % a["cannot_build"] if a.get("cannot_build") else ""),
                             "fail"))
        if kb.get("load_blocker"):
            g.add(status_row("This kernel would refuse them",
                             "%s. The add-ons are unsigned modules. kernel/README.md, \"Secure Boot\", explains the choices."
                             % (kb["load_blocker"][0].upper() + kb["load_blocker"][1:]), "fail"))
            return g
        own = self.cfg.get("kernel_tree") or ""
        tree = own or kb.get("tree")
        if not tree:
            if kb.get("headers_packages") and pm in PKG_RUN:
                row = Adw.ActionRow(title="Your kernel's build files (headers) are not installed",
                                    subtitle=GLib.markup_escape_text("Installs " + " ".join(kb["headers_packages"]) +
                                                                     ". The second keeps them up to date with kernel updates."
                                                                     if len(kb["headers_packages"]) > 1 else
                                                                     "Installs " + kb["headers_packages"][0] + "."))
                row.add_prefix(status_icon("warn"))
                inst = Gtk.Button(label="Install headers", valign=Gtk.Align.CENTER)
                inst.add_css_class("suggested-action")
                inst.connect("clicked", lambda _b: self.run(p, [Cmd(argv=PKG_RUN[pm] + kb["headers_packages"], root=True)],
                                                           then=lambda: p.run_button.emit("clicked"), mark=False))
                row.add_suffix(inst)
                g.add(row)
                if kb.get("headers_note"):
                    g.add(status_row("Note", kb["headers_note"], "warn"))
                return g
            if kb.get("distro_kernel"):
                g.add(status_row("Your kernel's build files are not installed",
                                 kb.get("headers_note") or "No headers package was found for it.", "fail"))
                return g
            g.add(status_row("No package owns this kernel (self-built?)",
                             "Choose the folder it was built in: it has .config and Module.symvers.", "warn"))
        g.add(self.tree_row(kb.get("tree")))
        if not tree:
            return g
        todo = [a for a in needed if not a.get("cannot_build")]
        if any(a["key"] == "netfilter" for a in todo) and not (kb.get("tree_full") or own):
            g.add(status_row("netfilter needs the full source tree",
                             "It rebuilds x_tables from source, which headers do not include. Choose the folder the kernel "
                             "was built in to add it.", "warn"))
            todo = [a for a in todo if a["key"] != "netfilter"]
        if not todo:
            return g
        out = Path(self.cfg.get("addons") or HOME / "gbos" / "addons")
        names = ", ".join(a["key"] for a in todo)
        row = Adw.ActionRow(title=GLib.markup_escape_text("Build and install " + names),
                            subtitle=GLib.markup_escape_text("Builds as you into %s, checks each module against the running "
                                                             "kernel, then installs it and loads it at every boot (asks for "
                                                             "your password)%s." % (out, "; netfilter needs a reboot afterwards"
                                                             if any(a["key"] == "netfilter" for a in todo) else "")))
        btn = Gtk.Button(label="Build and install", valign=Gtk.Align.CENTER)
        btn.add_css_class("suggested-action")

        def go(_b):
            cmds = [Cmd(argv=[sys.executable, str(REPO / a["script"]), "build", "--tree", tree, "--out", str(out / a["key"])])
                    for a in todo]
            cmds.append(Cmd(root=True, script="\n".join("%s install --out %s" % (shlex.quote(str(REPO / a["script"])),
                                                                                    shlex.quote(str(out / a["key"]))) for a in todo)))
            reboot = any(a["key"] == "netfilter" for a in todo)

            def after():
                if reboot:
                    self.toast("Installed. Reboot before starting Waydroid: netfilter replaces modules in use")
                p.run_button.emit("clicked")
            self.run(p, cmds, then=after, mark=False)
        btn.connect("clicked", go)
        row.add_suffix(btn)
        g.add(row)
        return g

    def tree_row(self, found):
        """The kernel build folder: found automatically (/lib/modules/RELEASE/build), or chosen for a self-built kernel."""
        row = Adw.ActionRow(title="Kernel build folder",
                            subtitle=GLib.markup_escape_text(self.cfg.get("kernel_tree") or
                                                             ("%s (found automatically)" % found if found else "not found")))
        btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Choose the folder your kernel was built in")
        btn.add_css_class("flat")

        def chosen(dlg, res):
            try:
                f = dlg.select_folder_finish(res)
            except GLib.Error:
                return
            self.cfg["kernel_tree"] = f.get_path()
            save_config(self.cfg)
            self.pages[0].run_button.emit("clicked")

        btn.connect("clicked", lambda _b: Gtk.FileDialog(title="Kernel build folder").select_folder(self, None, chosen))
        row.add_suffix(btn)
        if self.cfg.get("kernel_tree"):
            reset = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Find it automatically again")
            reset.add_css_class("flat")
            reset.connect("clicked", lambda _b: (self.cfg.pop("kernel_tree", None), save_config(self.cfg),
                                                 self.pages[0].run_button.emit("clicked")))
            row.add_suffix(reset)
        return row

    def page_download(self):
        p = Page(self, "download", "Download",
                 "Downloads about 10 GB from the original publishers: the Googlebook recovery image from Google, the "
                 "Android 16 donor and vendor images from the WayDroid-ATV project, an upstream Chromium WebView and the "
                 "Android build toolchain. Every file is checked against <tt>sources.lock</tt>; a file that does not match "
                 "is deleted. You can stop and start again: downloads resume.",
                 "Download")
        g = Adw.PreferencesGroup(title="Small Android programs",
                                 description="Five small files run inside Android: input-bridge and vpd-stub, "
                                             "libgb-sf-waydroid.so and libgb-hwc-waydroid.so for multi-window mode, "
                                             "and libnative_bridge_vdso.so for ARM apps. "
                                             "Either way it is the same bytes: the NDK build is reproducible and the "
                                             "downloads are checked against prebuilt.sha256.")
        pre = Adw.ActionRow(title="Download the prebuilt ones from the release", subtitle="small, recommended")
        ndk = Adw.ActionRow(title="Build them yourself with the Android NDK", subtitle="adds a 660 MB download")
        r1 = Gtk.CheckButton(active=self.cfg["source"] == "prebuilt")
        r2 = Gtk.CheckButton(group=r1, active=self.cfg["source"] == "ndk")
        for row, radio, val in ((pre, r1, "prebuilt"), (ndk, r2, "ndk")):
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            radio.connect("toggled", lambda b, v=val: b.get_active() and (self.cfg.__setitem__("source", v), save_config(self.cfg)))
            g.add(row)
        p.options.append(g)
        full_blurb = p.blurb.get_label()

        def on_mode(gn):
            g.set_visible(not gn)
            p.blurb.set_markup("Downloads about 200 MB: the Android build tools that build the GBOS Cast phone app and "
                               "the phone helper. Every file is checked against <tt>sources.lock</tt>. No Googlebook "
                               "image is needed." if gn else full_blurb)
        p.on_mode.append(on_mode)

        def go(_b):
            if self.gnome:
                self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "fetch", "--gnome", "--downloads", self.D])],
                         then=lambda: self.next_step(p))
                return
            cmds = [Cmd(argv=[sys.executable, str(INSTALLER), "fetch", "--downloads", self.D] +
                    (["--with-ndk"] if self.cfg["source"] == "ndk" else []))]
            if self.cfg["source"] == "prebuilt":
                cmds.append(Cmd(argv=[sys.executable, str(INSTALLER), "fetch-prebuilt", "--url", RELEASE_URL,
                                      "--dest", str(Path(self.D) / "prebuilt")]))
            self.run(p, cmds, then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_prepare(self):
        p = Page(self, "prepare", "Prepare",
                 "Extracts the Googlebook partitions, derives the patched libraries, builds the native helpers and the "
                 "Android apps, and assembles the work folder (about a minute once the files are local). Safe to run "
                 "again: finished stages are skipped. It changes nothing outside the two folders.\n\n"
                 "It creates the signing key <tt>svc_stub_apk/stub.p12</tt> in the work folder: <b>keep it</b>, apps you "
                 "rebuild later must be signed with the same key.",
                 "Prepare")
        g = Adw.PreferencesGroup()
        g.add(switch_row(self, "Phone Hub", "Link GBOS to your Android phone: notifications, App Cast, files, and the "
                                            "desktop widget", "phone_hub"))
        p.options.append(g)
        full_blurb = p.blurb.get_label()

        def on_mode(gn):
            g.set_visible(not gn)
            p.blurb.set_markup("Builds the GBOS Cast phone app and the phone helper into the work folder (a few "
                               "seconds). It changes nothing outside the two folders.\n\nIt creates the signing key "
                               "<tt>svc_stub_apk/stub.p12</tt> in the work folder: <b>keep it</b>, the phone only "
                               "accepts updates of GBOS Cast signed with the same key." if gn else full_blurb)
        p.on_mode.append(on_mode)

        def go(_b):
            if self.gnome:
                self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "prepare", "--gnome", "--downloads", self.D,
                                       "--work", self.W])], then=lambda: self.next_step(p))
                return
            argv = [sys.executable, str(INSTALLER), "prepare", "--downloads", self.D, "--work", self.W]
            argv += ["--prebuilt", str(Path(self.D) / "prebuilt")] if self.cfg["source"] == "prebuilt" else ["--ndk", "auto"]
            if self.cfg["phone_hub"]:
                argv.append("--phone-hub")
            self.run(p, [Cmd(argv=argv)], then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_backup(self):
        p = Page(self, "backup", "Back up (optional)",
                 "The next step <b>resets Waydroid</b>. If Waydroid holds anything you want to keep (accounts, apps, "
                 "your own Android data), save it here first. This stops Waydroid, saves its overlay and data, and then "
                 "verifies the backup. Restore later with <tt>gbos-backup.py restore FOLDER</tt> (Waydroid stopped).\n\n"
                 "The small part (container config, properties, host rules) is saved by the next step automatically, "
                 "and the old Android data is moved aside rather than deleted.",
                 "Back up")
        g = Adw.PreferencesGroup()
        g.add(folder_row(self, "Backup folder (on disk, with room for your Waydroid data)", "backups"))
        p.options.append(g)
        skip = Gtk.Button(label="Nothing to keep: skip")
        skip.add_css_class("pill")
        skip.connect("clicked", lambda _b: (self.mark(p, "skipped"), self.next_step(p)))
        p.buttons.append(skip)

        def go(_b):
            if not self.need_work(p, "gbos-backup.py"):
                return
            self.run(p, [self.session_stop(), Cmd(root=True, args=[self.W, self.cfg["backups"]], script=
                         'waydroid container stop >/dev/null 2>&1 || true\n'
                         'mkdir -p "$2"\n'
                         '"$1/gbos-backup.py" backup --out "$2" --with overlay,data --user "$SUDO_USER"\n'
                         'last=$(ls -dt "$2"/gbos-backup-* | head -1)\n'
                         '"$1/gbos-backup.py" verify "$last"\n'
                         'chown -R "$SUDO_UID:$SUDO_GID" "$2" 2>/dev/null || true',
                         title="sudo gbos-backup.py backup --out %s --with overlay,data, then verify" % self.cfg["backups"])],
                     then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_build(self):
        p = Page(self, "build", "Build and reset Waydroid",
                 "<b>This is the destructive step.</b> It builds <tt>system.img</tt> from the Googlebook partitions, "
                 "patches a copy of the vendor image and copies both to <tt>/etc/waydroid-extra/images/</tt>, then runs "
                 "<tt>waydroid init -f</tt>, which deletes Waydroid's writable overlay. Your existing Android data is "
                 "<b>moved aside</b> (renamed to <tt>data.before-gbos-TIME</tt>), not deleted.\n\n"
                 "It also edits the container config and properties in <tt>/var/lib/waydroid</tt>, installs a udev rule "
                 "and a modules-load file for the legacy iptables modules, then starts GBOS and waits for it to come up, "
                 "usually a minute or two.",
                 "Build and reset Waydroid…", destructive=True)

        def go(_b):
            if not self.need_work(p, "gbos-image.sh", "system_a.img"):
                return
            entry = Gtk.Entry(placeholder_text='type "reset"')
            d = Adw.AlertDialog(heading="Reset Waydroid?",
                                body="Waydroid's overlay is deleted and its Android data is moved aside. Accounts and apps "
                                     "in the current Waydroid will be gone from it. Type reset to go on.")
            d.set_extra_child(entry)
            d.add_response("cancel", "Cancel")
            d.add_response("reset", "Reset and build")
            d.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
            d.set_response_enabled("reset", False)
            d.set_close_response("cancel")
            entry.connect("changed", lambda e: d.set_response_enabled("reset", e.get_text().strip() == "reset"))

            def answered(dlg, res):
                if dlg.choose_finish(res) != "reset":
                    return
                self.run(p, [self.session_stop(),
                             Cmd(root=True, args=[self.W], script='cd "$1"\n./gbos-image.sh', title="sudo ./gbos-image.sh  (in %s)" % self.W)],
                         then=lambda: self.next_step(p))
            d.choose(self, None, answered)
        p.run_button.connect("clicked", go)
        return p

    def page_bake(self):
        p = Page(self, "bake", "Bake the overlay",
                 "Writes everything that stays (the WebView, the stub services, the boot scripts, the apps, the patched "
                 "libraries and the Phone Hub widget) into Waydroid's lower overlay. It never touches your data, and it "
                 "is also how updates are applied later. Waydroid is stopped for it and started again afterwards.\n\n"
                 "<b>The first boot afterwards is slow</b> (it scans a large WebView); give it several minutes. "
                 "Undo with <tt>sudo ./gbos-overlay.sh --remove</tt>.",
                 "Bake")

        def go(_b):
            if not self.need_work(p, "gbos-overlay.sh"):
                return
            self.run(p, [self.session_stop(),
                         Cmd(root=True, args=[self.W], script='waydroid container stop >/dev/null 2>&1 || true\n'
                             'cd "$1"\n./gbos-overlay.sh', title="sudo ./gbos-overlay.sh  (in %s)" % self.W),
                         self.session_start()],
                     then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        self.add_free_space(p)
        return p

    def add_free_space(self, p):
        """A "Free up space" button: deletes the downloads Prepare has extracted and the built system.img once Waydroid
        has its own copy. Updates keep working (they use the extracted copies); it lists everything first."""
        btn = Gtk.Button(label="Free up space")
        btn.add_css_class("pill")
        btn.set_tooltip_text("Delete what was only needed to build GBOS (updates keep working)")
        p.buttons.append(btn)

        def trim():
            return [sys.executable, str(INSTALLER), "trim", "--downloads", self.D, "--work", self.W]

        def confirm(out, rc):
            try:
                r = json.loads(out)
            except ValueError:
                p.log.line("could not work out what to free (exit status %d)" % rc, "bad")
                return
            for x in r["skipped"]:
                p.log.line("keeps %s: %s" % (x["path"], x["why"]), "note")
            if not r["items"]:
                self.toast("Nothing to free: the output lists what is kept, and why")
                return
            lines = ["• %s  (%s)" % (x["what"], human_size(x["bytes"])) for x in r["items"]]
            d = Adw.AlertDialog(heading="Free up %s?" % human_size(r["bytes"]),
                                body="These were only needed to build GBOS. Updates keep working: they use the copies "
                                     "Prepare extracted. If one is ever needed again, the Download step fetches it."
                                     "\n\n" + "\n".join(lines))
            d.add_response("cancel", "Cancel")
            d.add_response("go", "Free up space")
            d.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
            d.set_default_response("cancel")
            d.set_close_response("cancel")
            d.choose(self, None, lambda dlg, res: dlg.choose_finish(res) == "go" and self.run(
                p, [Cmd(argv=trim(), title="Free up space")], mark=False))

        btn.connect("clicked", lambda _b: self.run(p, [Cmd(argv=trim() + ["--dry-run", "--json"], capture=True,
                                                           on_done=confirm, title="Work out what can go")], mark=False))

    def page_host(self):
        p = Page(self, "host", "Host services",
                 "The Wi-Fi and LAN services make Android believe it is on your network (Phone Hub needs both). With "
                 "Phone Hub on, its user services are installed too, from the work folder. Waydroid is restarted "
                 "afterwards. Details, ports and the trust model: <tt>host/README.md</tt>.",
                 "Install host services")
        g = Adw.PreferencesGroup()
        bt = switch_row(self, "Share the Bluetooth adapter", "Gives Android the host's Bluetooth (real devices, "
                                                             "and Phone Hub's nearby discovery)", "bluetooth")
        g.add(bt)
        share = switch_row(self, "Shared folder", "\u201cGBOS Shared\u201d in your home folder, also in the sidebar of GBOS's "
                           "Files app and in Android's file picker: the same files on both sides, no copying. Inside GBOS "
                           "only the file picker reaches it. Your files stay in the folder if you turn this off.",
                           "shared_folder")
        g.add(share)
        gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        ext = switch_row(self, "Phone Hub in the GNOME top bar",
                         "A GNOME Shell extension: shows whether your phone is linked, opens the phone's Mirror or "
                         "Desktop, and launches phone apps in their own windows on the workspace you are on. Needs "
                         "Phone Hub. On Wayland it appears after you log out and in."
                         if gnome else "Only for the GNOME desktop, which this session is not running.",
                         "gnome_extension")
        g.add(ext)
        nm = shutil.which("nmcli") is not None
        fw = switch_row(self, "Open the phone link only on networks you trust",
                        "A firewall rule for the phone-link ports. The network you are on while installing is trusted, "
                        "so do this at home; you are asked about each new one." if nm else
                        "Needs NetworkManager, which this system does not have.", "firewall")
        g.add(fw)
        p.options.append(g)
        p.widget.connect("map", lambda *_a: fw.set_sensitive(nm and (self.gnome or bool(self.cfg["phone_hub"]))))
        p.widget.connect("map", lambda *_a: ext.set_sensitive(gnome and (self.gnome or bool(self.cfg["phone_hub"]))))
        full_blurb = p.blurb.get_label()

        def on_mode(gn):
            bt.set_visible(not gn)
            share.set_visible(not gn)
            p.blurb.set_markup("Installs the phone-link services for your user from the work folder: phone windows, "
                               "notifications, files, sound, and the re-arm server the phone app talks to. Nothing "
                               "for Waydroid. Details, ports and the trust model: <tt>host/README.md</tt>."
                               if gn else full_blurb)
        p.on_mode.append(on_mode)

        def go_gnome():
            cmds = []
            if self.cfg["firewall"] and shutil.which("nmcli"):
                cmds.append(Cmd(root=True, args=[str(REPO / "host" / "install-host.sh"), "system", "firewall"],
                                script='"$1" "${@:2}"', title="sudo host/install-host.sh system firewall"))
            cmds.append(Cmd(argv=[str(REPO / "host" / "install-host.sh"), "integration", "--work", self.W]))
            if gnome and self.cfg["gnome_extension"]:
                cmds.append(Cmd(argv=[str(REPO / "host" / "install-host.sh"), "gnome-extension"]))
            cmds.append(self.record_installed())
            self.run(p, cmds, then=lambda: self.next_step(p))

        def go(_b):
            if self.gnome:
                return go_gnome()
            parts = ["system", "lan", "wifi"] + (["bt"] if self.cfg["bluetooth"] else [])
            parts += ["share"] if self.cfg["shared_folder"] else []
            if self.cfg["phone_hub"] and self.cfg["firewall"] and shutil.which("nmcli"):
                parts.append("firewall")
            host = str(REPO / "host" / "install-host.sh")
            script, title = '"$1" "${@:2}"', "sudo host/install-host.sh %s" % " ".join(parts)
            # switched off after an earlier install: take it out again (the folder and its files stay)
            if not self.cfg["shared_folder"] and os.path.exists("/etc/systemd/system/gb-share.service"):
                script += '\n"$1" system share --remove'
                title += " ; sudo host/install-host.sh system share --remove"
            cmds = [self.session_stop(),
                    Cmd(root=True, args=[host] + parts, script=script + "\nwaydroid container restart",
                        title=title + " ; sudo waydroid container restart")]
            if self.cfg["phone_hub"]:
                cmds.append(Cmd(argv=[str(REPO / "host" / "install-host.sh"), "phonehub", "--work", self.W]))
                if gnome and self.cfg["gnome_extension"]:
                    cmds.append(Cmd(argv=[str(REPO / "host" / "install-host.sh"), "gnome-extension"]))
            cmds.append(self.session_start())
            cmds.append(self.record_installed())
            self.run(p, cmds, then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_mainuser(self):
        p = Page(self, "mainuser", "Main user",
                 "Android creates the real user (user 10) on the first boot after baking. Google services expect that "
                 "user to be the device's <b>main user</b>, and the flag can only be set while Waydroid is stopped. This "
                 "stops Waydroid, sets it (keeping a backup of the file), and starts Waydroid again.\n\n"
                 "Afterwards GBOS shows a <b>user picker with one user, \"Owner\"</b>: click it to log in.",
                 "Set the main user")
        users_xml = WAYDROID_DATA / "system" / "users" / "10.xml"
        state = Gtk.Label(xalign=0, wrap=True)
        state.add_css_class("dim-label")
        p.options.append(state)

        def refresh(*_a):
            state.set_label(("User 10 exists: ready." if users_xml.exists() else
                             "User 10 does not exist yet. Let GBOS finish its first boot after the Bake step "
                             "(the desktop appears), then come back.") + "  (%s)" % users_xml)
        refresh()
        p.widget.connect("map", refresh)

        def go(_b):
            tool = str(REPO / "host" / "phonehub" / "set-main-user.py")
            self.run(p, [self.session_stop(),
                         Cmd(root=True, args=[tool, str(users_xml)], script=
                             'waydroid container stop >/dev/null 2>&1 || true\n'
                             '[ -f "$2" ] || { echo "no $2 yet: let GBOS finish its first boot after baking"; exit 1; }\n'
                             'python3 "$1" "$2"\n'
                             'python3 "$1" "$2" --apply\n'
                             '[ -f "$2.bak-before-main" ] && chown --reference="$2" "$2.bak-before-main" || true\n'
                             'waydroid container start >/dev/null 2>&1 || true',
                             title="sudo set-main-user.py %s --apply" % users_xml),
                         self.session_start()],
                     then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_signin(self):
        p = Page(self, "signin", "Sign in",
                 "In GBOS, sign in with the Google account <b>you use on your phone</b> (Phone Hub only links a phone "
                 "signed in to the same account). Either sign in in the \"Android Setup\" window that may open, or use "
                 "the <b>\"Finish Googlebook setup\"</b> notification; Settings → Add account works too. Only the sign-in "
                 "part of the setup wizard runs here; the rest is disabled on purpose (it needs a security chip this "
                 "machine does not have).\n\n"
                 "Sign-in pages can be slow: allow up to a minute per page.\n\n"
                 "With Phone Hub on, apply its settings once you are signed in: location for the system user (so apps "
                 "can see the Wi-Fi name), the cross-device app's local-network permission, Play services flags, App "
                 "Cast and Quick Access, memory-killer tuning, and it switches off Android's system updater (it can only fail "
                 "here). It backs up what it changes to "
                 "<tt>~/.cache/gbos/userfixes/</tt> and can be run again any time.",
                 "Apply Phone Hub settings")
        done = Gtk.Button(label="I've signed in (no Phone Hub)")
        done.add_css_class("pill")
        done.connect("clicked", lambda _b: (self.mark(p, True), self.next_step(p)))
        p.buttons.append(done)

        def go(_b):
            tool = PHONEHUB / "gb-userfixes.sh"
            if not tool.exists():
                p.log.clear()
                p.expander.set_expanded(True)
                p.log.line("%s is not installed: run the Host services step with Phone Hub on first." % tool, "bad")
                return
            self.run(p, [Cmd(argv=[str(tool)])], then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_phonesetup(self):
        p = Page(self, "phonesetup", "Set up your phone",
                 "Installs the <b>GBOS Cast</b> companion app on your Android phone (Android 14 or newer) and sets it "
                 "up over <b>wireless debugging</b>, in one go.\n\n"
                 "<b>First, on the phone:</b> Settings → About phone → tap <i>Build number</i> seven times to unlock "
                 "Developer options, then Developer options → <b>Wireless debugging</b> on (phone and PC on the same "
                 "Wi-Fi). Leave that screen open.\n\n"
                 "<b>Then press Set up phone.</b> It finds the phone by itself. The first time, it shows a QR code: on "
                 "the phone tap <i>Pair device with QR code</i> and scan it. Nothing to type.\n\n"
                 "<b>Set up phone</b> then installs the app (built by Prepare, signed with your own key), grants the "
                 "permissions it needs (changing developer settings for the Re-arm button, recording the phone's "
                 "sound, notifications), allows its notification access so a phone notification tapped on GBOS opens on "
                 "the phone, and opens it. Picture, sound and touch all go through the app's agent, which you start "
                 "with <b>Re-arm</b> in the next step; it needs no screen-recording prompt and shows no red recording "
                 "pill. It also pairs the app with this PC, so that everything between them is encrypted. Every "
                 "change is read back. Nothing else on the phone is touched; uninstalling GBOS Cast undoes all of it. "
                 "<b>Check phone</b> only reports.",
                 "Set up phone")
        g = Adw.PreferencesGroup(title="Only if finding the phone does not work",
                                 description="Type what the phone's Wireless debugging screen shows instead. The "
                                             "pairing fields: tap Pair device with pairing code there.")
        addr = Adw.EntryRow(title="Wireless debugging IP address &amp; Port (e.g. 192.168.1.20:41234)")
        addr.set_text(self.cfg.get("phone_addr", ""))
        addr.connect("changed", lambda r: (self.cfg.__setitem__("phone_addr", r.get_text().strip()), save_config(self.cfg)))
        g.add(addr)
        pair_addr = Adw.EntryRow(title="First time only: pairing IP address &amp; Port")
        pair_code = Adw.EntryRow(title="First time only: 6-digit pairing code")
        g.add(pair_addr)
        g.add(pair_code)
        p.options.append(g)
        tool = REPO / "host" / "phonehub" / "gb-phone-setup.sh"

        qr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.START)
        p.results.append(qr_box)

        def show_qr(payload):
            """The pairing QR code, drawn from the matrix (no image libraries needed), on a white quiet zone."""
            while (c := qr_box.get_first_child()) is not None:
                qr_box.remove(c)
            try:
                import qrcode
            except ImportError:
                qr_box.append(Gtk.Label(xalign=0, wrap=True, label="The QR code needs python3-qrcode (the Check step "
                                        "lists it). Without it, fill in the fields above instead."))
                return
            q = qrcode.QRCode(border=4)
            q.add_data(payload)
            q.make(fit=True)
            m = q.get_matrix()
            cell = 7
            # A plain RGB image, shown at its own size: drawing it with cairo would need python3-gi-cairo, which
            # Ubuntu does not install by default (the QR code then simply did not appear).
            n = len(m) * cell
            row_bytes = []
            for row in m:
                line = b"".join((b"\x00\x00\x00" if on else b"\xff\xff\xff") * cell for on in row)
                row_bytes.append(line * cell)
            tex = Gdk.MemoryTexture.new(n, n, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(b"".join(row_bytes)), n * 3)
            area = Gtk.Picture.new_for_paintable(tex)
            area.set_can_shrink(False)
            area.set_size_request(n, n)
            head = Gtk.Label(xalign=0, wrap=True, use_markup=True,
                             label="<b>Scan this from Wireless debugging, not with the camera app</b>: Settings → "
                                   "Developer options → tap the words <i>Wireless debugging</i> → <i>Pair device with "
                                   "QR code</i>. (The camera app reads it as a Wi-Fi network and cannot use it.) Not "
                                   "needed if this PC is already paired with the phone; the output below says which.")
            qr_box.append(head)
            qr_box.append(area)

        def argv(check):
            if not self.cfg.get("phone_addr"):
                # no address typed: find the phone, pairing by QR code if this PC is not paired with it yet
                sys.path.insert(0, str(REPO / "host" / "phonehub" / "lib"))
                import gbos_adb_pair
                name, password = gbos_adb_pair.new_qr_secret()
                show_qr(gbos_adb_pair.qr_payload(name, password))
                a = [str(REPO / "host" / "phonehub" / "gb-phone-pair.py"), "--name", name, "--password", password]
                return a + (["--check"] if check else ["--work", self.W])
            a = [str(tool)]
            if self.cfg.get("phone_addr"):
                a += ["--connect", self.cfg["phone_addr"]]
            pa, pc = pair_addr.get_text().strip(), pair_code.get_text().strip()
            if pa and pc:
                a += ["--pair", pa, "--code", pc]
            if check:
                return a + ["--check"]
            a += ["--work", self.W]
            return a
        chk = Gtk.Button(label="Check phone")
        chk.add_css_class("pill")
        chk.connect("clicked", lambda _b: self.run(p, [Cmd(argv=argv(True))], mark=False))
        p.buttons.append(chk)

        def go(_b):
            if not self.need_work(p, "gbcast_app/build/gbcast.apk"):
                return
            self.run(p, [Cmd(argv=argv(False))], then=lambda: self.next_step(p))
        p.run_button.connect("clicked", go)
        return p

    def page_phone(self):
        p = Page(self, "phone", "Pair your phone",
                 "With the phone set up (previous step), finish at the phone and in GBOS:\n\n"
                 "1. In <b>GBOS Cast</b> on the phone, press <b>Re-arm touch forwarding</b> once (it starts the agent "
                 "that sends the picture, sound and touch; needed again only after the phone reboots). Wireless "
                 "debugging can be switched off "
                 "afterwards: Re-arm turns it on by itself for a few seconds when it needs it.\n"
                 "2. On the phone, turn on <b>Cross-device services</b> for the account GBOS is signed in with.\n"
                 "3. In GBOS, open the Cross-device services popup and scan its QR code with the phone.\n"
                 "4. Start casting from the phone app (it finds your PC on its own), or from its <b>GBOS Cast</b> "
                 "Quick Settings tile (long-press the tile to open the app). Then open App Cast in GBOS, or Mirror, "
                 "Desktop or a phone app from the GNOME top bar. The phone's sound plays on the PC while a phone "
                 "window is open, and on the phone otherwise. Apps open on the phone also show up in GBOS's taskbar as "
                 "<b>Continue On</b>.\n"
                 "5. Optional: put the <b>Phone Hub widget</b> on the GBOS desktop (right-click the desktop, Widgets, "
                 "\"Phone Hub\"). It shows whether the link is up and has a Reconnect button.\n\n"
                 "The button below shows the state of the Phone Hub services.",
                 "Show Phone Hub status")
        done = Gtk.Button(label="Paired")
        done.add_css_class("pill")
        done.connect("clicked", lambda _b: (self.mark(p, True), self.next_step(p)))
        p.buttons.append(done)
        full_blurb = p.blurb.get_label()
        p.on_mode.append(lambda gn: p.blurb.set_markup(
            "With the phone set up (previous step), finish at the phone:\n\n"
            "1. In <b>GBOS Cast</b> on the phone, press <b>Re-arm touch forwarding</b> once. It starts the agent "
            "that sends the picture, sound and touch, and is needed again only after the phone reboots. Leave "
            "<b>USB debugging</b> on: turning it off stops the agent. Wireless debugging can be switched off; Re-arm "
            "turns it on by itself for a few seconds when it needs it.\n"
            "2. Open the phone's Mirror, its Desktop or a phone app from the GNOME top bar. Phone notifications "
            "show up on this PC, and clicking one opens it in a window. The phone's sound plays on the PC while a "
            "phone window is open.\n\n"
            "The button below shows the state of the phone-link services." if gn else full_blurb))

        def go(_b):
            if self.gnome:
                units = ["gb-link-daemon", "gb-phone-bridge", "gb-audio", "gb-discover", "gb-phone-files"]
                self.run(p, [Cmd(argv=["systemctl", "--user", "--no-pager", "status"] + units,
                                 ok=tuple(range(256)))], mark=False)
                return
            tool = PHONEHUB / "appcast_up.sh"
            if not tool.exists():
                p.log.clear()
                p.expander.set_expanded(True)
                p.log.line("%s is not installed: run the Host services step with Phone Hub on first." % tool, "bad")
                return
            self.run(p, [Cmd(argv=[str(tool), "status"], ok=tuple(range(256)))], mark=False)
        p.run_button.connect("clicked", go)
        return p

    def page_window_mode(self):
        p = Page(self, "window_mode", "Window mode",
                 "Choose how GBOS windows appear on your Linux desktop:\n\n"
                 "<b>Single-window mode (default):</b> Android runs inside one full GBOS desktop window with its own "
                 "taskbar and desktop layout.\n"
                 "<b>Multi-window mode:</b> Android apps appear in your Linux application launcher and open as "
                 "standalone Wayland windows alongside your native Linux apps, each with its own titlebar and close "
                 "button. You can still open the full GBOS desktop (for Phone Hub or Android settings) any time with "
                 "<tt>waydroid show-full-ui</tt> and close it when finished.\n\n"
                 "Switching back and forth never touches your apps or data and needs no re-baking: it sets "
                 "<tt>persist.waydroid.multi_windows</tt> and restarts Waydroid.",
                 "Apply and restart Waydroid")
        g = Adw.PreferencesGroup(title="Display mode")
        sw = Adw.SwitchRow(
            title="Multi-window mode",
            subtitle="Launch Android apps from your host app drawer in standalone Wayland windows "
                     "(sets persist.waydroid.multi_windows)",
            active=bool(self.cfg["multi_windows"]),
        )
        g.add(sw)
        p.options.append(g)

        state = Gtk.Label(label="Live status: checking...", xalign=0, wrap=True)
        state.add_css_class("dim-label")
        p.options.append(state)

        flags = {"syncing": False, "user_changed": False}

        def on_active(row, _param):
            if flags["syncing"]:
                return
            flags["user_changed"] = True
            self.cfg["multi_windows"] = row.get_active()
            save_config(self.cfg)

        sw.connect("notify::active", on_active)

        def refresh(*_a):
            try:
                proc = Gio.Subprocess.new(
                    ["waydroid", "prop", "get", "persist.waydroid.multi_windows"],
                    Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
                )
            except GLib.Error:
                state.set_label("Live status: could not run waydroid to check the current mode.")
                return

            def done(pr, res):
                try:
                    _ok, out, err = pr.communicate_utf8_finish(res)
                except GLib.Error:
                    state.set_label("Live status: could not read waydroid status.")
                    return
                combined = ((out or "") + "\n" + (err or "")).strip()
                low = combined.lower()
                if "session is stopped" in low:
                    state.set_label("Live status: Waydroid session is stopped. Applying will start it briefly "
                                    "to save the setting, then restart.")
                    return
                if "failed to access iplatform" in low or "failed to access" in low:
                    state.set_label("Live status: Waydroid is still booting or the overlay is not baked yet.")
                    return
                lines = [ln.strip() for ln in (out or combined).splitlines() if ln.strip()]
                val = lines[-1].lower() if lines else ""
                live_on = val in ("true", "1")
                if live_on:
                    state.set_label("Live status: Multi-window mode is currently ON (persist.waydroid.multi_windows=true).")
                else:
                    state.set_label("Live status: Single-window mode is currently ON (persist.waydroid.multi_windows=false).")
                if not flags["user_changed"]:
                    flags["syncing"] = True
                    try:
                        sw.set_active(live_on)
                        self.cfg["multi_windows"] = live_on
                        save_config(self.cfg)
                    finally:
                        flags["syncing"] = False

            proc.communicate_utf8_async(None, None, done)

        p.widget.connect("map", refresh)

        skip = Gtk.Button(label="Keep current setting")
        skip.add_css_class("pill")
        skip.connect("clicked", lambda _b: (self.mark(p, "skipped"), self.next_step(p)))
        p.buttons.append(skip)

        apply_script = (
            'if ! waydroid status 2>/dev/null | grep -Eq \'Session:[[:space:]]*RUNNING\'; then\n'
            '  echo "Starting Waydroid session to apply property..."\n'
            '  mkdir -p "$(dirname "$2")"\n'
            '  setsid -f waydroid session start >"$2" 2>&1 </dev/null\n'
            '  ready=0\n'
            '  for i in $(seq 1 30); do\n'
            '    rel=$(waydroid prop get ro.build.version.release 2>&1 || true)\n'
            '    last=$(printf \'%s\\n\' "$rel" | tail -n 1 | tr -d \'\\r\\n\')\n'
            '    if [ -n "$last" ] && ! printf \'%s\' "$rel" | grep -qiE \'session is stopped|failed to access\'; then\n'
            '      ready=1\n'
            '      break\n'
            '    fi\n'
            '    sleep 1\n'
            '  done\n'
            '  if [ "$ready" -ne 1 ]; then\n'
            '    echo "Timed out waiting for Waydroid IPlatform service (is the overlay baked?)."\n'
            '    exit 1\n'
            '  fi\n'
            'fi\n'
            'waydroid prop set persist.waydroid.multi_windows "$1"\n'
            'out=$(waydroid prop get persist.waydroid.multi_windows 2>&1 || true)\n'
            'got=$(printf \'%s\\n\' "$out" | tail -n 1 | tr -d \'\\r\\n\')\n'
            'if [ "$got" != "$1" ]; then\n'
            '  echo "Could not verify persist.waydroid.multi_windows=$1 (got: $out)."\n'
            '  echo "Waydroid may still be booting or the Bake step has not been run yet."\n'
            '  exit 1\n'
            'fi\n'
            'echo "Saved persist.waydroid.multi_windows=$got. Restarting Waydroid..."\n'
            'waydroid session stop >/dev/null 2>&1 || true\n'
            'mkdir -p "$(dirname "$2")"\n'
            'setsid -f waydroid session start >"$2" 2>&1 </dev/null\n'
            'echo "Waydroid is restarting with persist.waydroid.multi_windows=$got."\n'
        )

        def go(_b):
            enabled = bool(self.cfg["multi_windows"])
            val = "true" if enabled else "false"

            def after():
                flags["user_changed"] = False
                msg = ("Multi-window mode enabled; Waydroid is restarting" if enabled
                       else "Single-window mode enabled; Waydroid is restarting")
                self.toast(msg)
                state.set_label("Live status: Waydroid is restarting with persist.waydroid.multi_windows=%s." % val)
                GLib.timeout_add_seconds(8, lambda: (refresh(), False)[1])

            self.run(
                p,
                [Cmd(script=apply_script, args=[val, str(SESSION_LOG)],
                     title="waydroid prop set persist.waydroid.multi_windows %s && restart waydroid" % val)],
                then=after,
            )

        p.run_button.connect("clicked", go)
        return p

    def page_update(self):
        p = Page(self, "update", "Update", "", "Update features")
        p.blurb.set_visible(False)
        features = Adw.PreferencesGroup(
            title="Features and fixes",
            description="New features and bug fixes for what we build around GBOS: the phone link, the GNOME extension, "
                        "the services on this PC and this installer. It doesn't move you to a new Googlebook system.\n\n"
                        "It only redoes what changed. If your phone needs the new version too it may ask for "
                        "<b>Wireless debugging</b>, and if the GNOME extension changed it offers to log you out at the end.")
        p.box.insert_child_after(features, p.options)
        check = Gtk.Button(label="Check for updates")
        check.add_css_class("pill")
        p.buttons.append(check)

        def show_status(out, rc):
            p.clear_results()
            try:
                st = json.loads(out)
            except ValueError:
                p.log.line("the update check printed no result (exit status %d)" % rc, "bad")
                return
            g = Adw.PreferencesGroup()
            if not st.get("git"):
                g.add(status_row("Cannot update this copy", st.get("message", ""), "warn"))
                p.results.append(g)
                return
            plan = st["plan"]
            if plan.get("not_installed"):
                g.add(status_row("GBOS is not installed here",
                                 "%s; install it with the install steps"
                                 % ("%d new change(s) to pull" % st["behind"] if st["behind"] else "this copy is current"),
                                 "info"))
                p.results.append(g)
                return
            if st["behind"]:
                head = "%d new change(s)" % st["behind"]
                sub = "on %s%s" % (st["upstream"], "" if st["fetched"] else " (offline: as last fetched)")
            elif st["pending"]:
                head, sub = "This copy is newer than what is installed", "Update installs it"
            else:
                head, sub = "Up to date", "Nothing to install"
            g.add(status_row(head, sub, "warn" if (st["behind"] or st["pending"]) else "ok"))
            p.results.append(g)
            if st["commits"]:
                ex = Adw.ExpanderRow(title="What's new", subtitle="%d change(s)" % len(st["commits"]))
                for c in st["commits"][:40]:
                    ex.add_row(Adw.ActionRow(title=GLib.markup_escape_text(c)))
                g2 = Adw.PreferencesGroup()
                g2.add(ex)
                p.results.append(g2)
            if st["behind"] or st["pending"]:
                g3 = Adw.PreferencesGroup(title="Updating will")
                if plan["everything"]:
                    g3.add(status_row("Run every step once", "No record of the installed version yet (installed "
                                      "before the updater existed)", "info"))
                    mark_row = Adw.ActionRow(
                        title="Or mark this install as up to date",
                        subtitle="If GBOS itself (the overlay and the root services) is current. The phone services, "
                                 "the extension and the phone builds are still checked against this copy directly.")
                    mark_btn = Gtk.Button(label="Mark as up to date", valign=Gtk.Align.CENTER)
                    mark_btn.connect("clicked", lambda _b: self.run(
                        p, [self.record_installed(),
                            Cmd(argv=[sys.executable, str(INSTALLER), "update", "status", "--json"], capture=True,
                                on_done=show_status)], mark=False))
                    mark_row.add_suffix(mark_btn)
                    g3.add(mark_row)
                for step in plan["steps"]:
                    g3.add(status_row(step["title"], "asks for your password" if step.get("root") else "", "info"))
                for m in plan["manual"]:
                    g3.add(status_row("By hand afterwards", m, "warn"))
                p.results.append(g3)
            p.expander.set_expanded(False)

        self.upgrade_card(p)
        if not self.gnome:
            self.add_free_space(p)
        check.connect("clicked", lambda _b: self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "update", "status",
                                                                    "--json"], capture=True, on_done=show_status)],
                                                     mark=False))

        def steps_from_plan(out, rc):
            plan = json.loads(out)
            cmds = []
            for step in plan["steps"]:
                if step.get("kind") == "session_stop":
                    cmds.append(self.session_stop())
                elif step.get("kind") == "session_start":
                    cmds.append(self.session_start())
                elif step.get("kind") == "phone":
                    cmds.append(phone_cmd(step["argv"], step["title"]))
                else:
                    cmds.append(Cmd(argv=step["argv"], root=bool(step.get("root")), title=step["title"]))
            if any(step["id"] == "extension" for step in plan["steps"]):
                state["relogin"] = True
            cmds.append(self.record_installed())
            tail = ["To do by hand: " + m for m in plan["manual"]] + ["Note: " + n for n in plan["notes"]]
            if not plan["steps"]:
                tail.insert(0, "Nothing to rebuild or reinstall.")
            if tail:
                cmds.append(Cmd(script='printf "%s\n" "$@"', args=tail, title="what is left"))
            self.queue.extend(cmds)

        state = {"relogin": False, "phone": None}     # what to ask once the update finished

        def phone_cmd(argv, title):
            def done(_out, rc):
                state["phone"] = argv if rc == NEED_PHONE else None
            return Cmd(argv=argv, title=title, ok=(0, NEED_PHONE), on_done=done)

        def after_update():
            if state["phone"]:
                d = Adw.AlertDialog(
                    heading="Turn on Wireless debugging on the phone",
                    body="This update has a newer GBOS Cast or phone helper for the phone, and the phone was not "
                         "found. On the phone: Settings → Developer options → Wireless debugging on (same Wi-Fi as "
                         "this PC), then Try again.\n\nSkipping is safe: everything else is updated, and the next "
                         "Update (or Set up your phone) does the phone part.")
                d.add_response("skip", "Skip for now")
                d.add_response("retry", "Try again")
                d.set_response_appearance("retry", Adw.ResponseAppearance.SUGGESTED)
                d.set_default_response("retry")
                argv = state["phone"]

                def answered(dlg, res):
                    if dlg.choose_finish(res) == "retry":
                        self.run(p, [phone_cmd(argv, "Update the phone (only what is older)")], then=after_update,
                                 mark=False)
                    else:
                        state["phone"] = None
                        p.log.line("phone part skipped: the next Update does it", "note")
                        after_update()
                d.choose(self, None, answered)
                return
            if state["relogin"]:
                state["relogin"] = False
                d = Adw.AlertDialog(
                    heading="Log out to load the new GNOME extension",
                    body="GNOME on Wayland loads an extension only when you log in, so the phone panel keeps the old "
                         "version until then. Logging out closes your open apps (and GBOS, if it runs): save your "
                         "work first.")
                d.add_response("later", "Later")
                d.add_response("logout", "Log out now")
                d.set_response_appearance("logout", Adw.ResponseAppearance.SUGGESTED)
                d.set_default_response("later")
                d.set_close_response("later")

                def answered(dlg, res):
                    if dlg.choose_finish(res) != "logout":
                        p.log.line("log out and back in when convenient to load the new extension", "note")
                        return
                    try:
                        subprocess.Popen(["gnome-session-quit", "--logout", "--no-prompt"])
                    except OSError:
                        Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
                            "org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager",
                            "Logout", GLib.Variant("(u)", (1,)), None, Gio.DBusCallFlags.NONE, -1, None)
                d.choose(self, None, answered)

        def go(_b):
            # with no record every step runs (downloads, bake, a GBOS restart): ask first, mark-as-current the default
            try:
                r = subprocess.run([sys.executable, str(INSTALLER), "update", "plan", "--json"], capture_output=True,
                                   text=True, timeout=60)
                pre = json.loads(r.stdout)
                everything = pre.get("everything")
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pre, everything = {}, False
            if pre.get("not_installed"):
                # nothing to update: get the new version (harmless) and say so, never run install steps from here
                self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "update", "pull"])], mark=False,
                         then=lambda: (p.log.line(pre["notes"][0], "note"),
                                       self.toast("GBOS is not installed here: the new version was pulled")))
                return
            if not everything:
                start()
                return
            d = Adw.AlertDialog(
                heading="No record of the installed version",
                body="This install is from before the updater, so Update would run every step: downloads, Prepare, "
                     "the root services, baking the overlay (GBOS restarts) and the rest.\n\nIf GBOS itself is "
                     "current, mark it as up to date first: the phone services, the extension and the phone builds "
                     "are still checked against this copy, and only what differs is updated.")
            d.add_response("cancel", "Cancel")
            d.add_response("all", "Run every step")
            d.add_response("mark", "Mark as up to date")
            d.set_response_appearance("mark", Adw.ResponseAppearance.SUGGESTED)
            d.set_default_response("mark")
            d.set_close_response("cancel")

            def answered(dlg, res):
                choice = dlg.choose_finish(res)
                if choice == "all":
                    start()
                elif choice == "mark":
                    self.run(p, [self.record_installed(),
                                 Cmd(argv=[sys.executable, str(INSTALLER), "update", "status", "--json"],
                                     capture=True, on_done=show_status)], mark=False)
            d.choose(self, None, answered)

        def start():
            state.update(relogin=False, phone=None)
            self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "update", "pull"]),
                         Cmd(argv=[sys.executable, str(INSTALLER), "update", "plan", "--json"], capture=True,
                             on_done=steps_from_plan)], then=after_update, mark=False)
        p.run_button.connect("clicked", go)
        return p

    def upgrade_card(self, p):
        """The top of the Update page when GBOS has a new base image to move to: Upgrade GBOS, then Keep it or Go back.
        What it shows comes from the PC's actual state (update upgrade-info), so it is right after a reopen, a reboot or
        an upgrade that was cut off."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        p.box.insert_child_after(card, p.head)
        st = {"checks": None, "inhibit": 0}
        cli = [sys.executable, str(INSTALLER), "update"]

        def ask_json(what):
            try:
                r = subprocess.run(cli + [what], capture_output=True, text=True, timeout=30)
                return json.loads(r.stdout)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return None

        def confirm(heading, body, yes, go, appearance=Adw.ResponseAppearance.SUGGESTED):
            d = Adw.AlertDialog(heading=heading, body=body)
            d.add_response("cancel", "Cancel")
            d.add_response("yes", yes)
            d.set_response_appearance("yes", appearance)
            d.set_close_response("cancel")
            d.choose(self, None, lambda dlg, res: dlg.choose_finish(res) == "yes" and go())

        def checked(out, rc):
            try:
                st["checks"] = json.loads(out)["checks"]
            except (ValueError, KeyError):
                st["checks"] = [{"name": "Check", "status": "warn", "detail": "GBOS could not be checked (exit status %d)" % rc}]

        def health_cmd(wait):
            return Cmd(argv=cli + ["health", "--wait", str(wait)], capture=True, on_done=checked,
                       title="Check that GBOS, its network, Bluetooth and your phone are working")

        def ensure_session():
            return Cmd(script='waydroid status 2>/dev/null | grep -q "^Session:.*RUNNING" && exit 0\n'
                              'mkdir -p "$(dirname "$1")"; setsid -f waydroid session start >"$1" 2>&1 </dev/null',
                       args=[str(SESSION_LOG)], title="Open GBOS")

        def upgrade():
            res = ask_json("upgrade-steps")
            if not res:
                self.toast("Could not work out the upgrade steps: see Health check")
                return
            cmds = []
            for step in res["steps"]:
                ok = tuple(step.get("ok", [0])) + ((NEED_PHONE,) if step.get("kind") == "phone" else ())
                cmds.append(Cmd(argv=step["argv"], root=bool(step.get("root")), title=step["title"], ok=ok))
                if step["id"] == "upgrade":
                    cmds.append(ensure_session())
            cmds.append(health_cmd(240))
            st["checks"] = None
            st["inhibit"] = self.get_application().inhibit(
                self, Gtk.ApplicationInhibitFlags.SUSPEND | Gtk.ApplicationInhibitFlags.IDLE, "GBOS is being upgraded")
            self.run(p, cmds, mark=False)
            refresh(running=True)

        def image_cmd(verb, title):
            return Cmd(argv=["bash", "-c", 'cd "$1" && ./gbos-image.sh "$2"', "gbos", self.W, verb], root=True, title=title)

        def go_back():
            confirm("Go back to the previous GBOS?",
                    "GBOS will close and return to exactly how it was before the upgrade. What you did in GBOS since "
                    "then is set aside.", "Go back",
                    lambda: self.run(p, [self.session_stop(), image_cmd("rollback", "Put the previous GBOS back"),
                                         ensure_session()], mark=False),
                    Adw.ResponseAppearance.DESTRUCTIVE)

        def keep():
            confirm("Keep the new GBOS?",
                    "This deletes the saved copy of your previous GBOS and frees its space. You won't be able to go back.",
                    "Keep it", lambda: self.run(p, [image_cmd("keep", "Delete the saved previous GBOS")], mark=False))

        def button(box, label, fn, css=None):
            b = Gtk.Button(label=label)
            b.add_css_class("pill")
            if css:
                b.add_css_class(css)
            b.connect("clicked", lambda _b: fn())
            box.append(b)

        def refresh(running=False):
            while (c := card.get_first_child()) is not None:
                card.remove(c)
            info = None if self.gnome else ask_json("upgrade-info")
            state = (info or {}).get("state", "none")
            self.upgrade_state = state
            card.set_visible(state != "none")
            if state == "none":
                return
            g = Adw.PreferencesGroup()
            row = Gtk.Box(spacing=8, halign=Gtk.Align.START)
            if running or state == "running":
                g.set_title("Upgrading GBOS")
                g.set_description("Leave this window open and the PC plugged in. If it gets cut off anyway, this page "
                                  "will offer to finish it.")
                if not running:
                    button(row, "Check again", refresh)
            elif state == "available":
                g.set_title("GBOS System Update")
                g.set_description("A newer GBOS system is ready for this PC. Your accounts, apps and data stay, and if you "
                                  "don't like it you can go back.")
                g.add(status_row("Download", "about %s, less if you already have it" % human_size(info["download"]), "info"))
                if info["free"] < 30e9:
                    g.add(status_row("Disk space may be tight", "%s free. Your current GBOS is saved until you decide to "
                                     "keep the new one, so this needs room for both." % human_size(info["free"]), "warn"))
                button(row, "Upgrade GBOS", lambda: confirm(
                    "Upgrade GBOS?",
                    "GBOS closes for a few minutes while it's replaced, and you'll be asked for your password once the "
                    "download is done. Keep the PC plugged in.", "Upgrade", upgrade), "suggested-action")
            elif state == "interrupted":
                g.set_title("The upgrade didn't finish")
                g.set_description("Your previous GBOS is still saved. You can finish the upgrade, or go back to how it was.")
                button(row, "Finish the upgrade", upgrade, "suggested-action")
                button(row, "Go back", go_back)
            elif state == "going-back":
                g.set_title("Going back didn't finish")
                g.set_description("Your previous GBOS is still saved. Press Go back and it picks up from there.")
                button(row, "Go back", go_back, "suggested-action")
            elif state == "decide":
                g.set_title("GBOS was upgraded")
                g.set_description("Try it for a while. Keep it once you're happy with it, or go back to exactly how it was.")
                for c in st["checks"] or []:
                    g.add(status_row(c["name"], c["detail"], c["status"]))
                button(row, "Keep it", keep, "suggested-action")
                button(row, "Go back", go_back)
                button(row, "Check again" if st["checks"] else "Check that it works",
                       lambda: self.run(p, [ensure_session(), health_cmd(60)], mark=False))
            card.append(g)
            card.append(row)
            row.set_sensitive(self.running is None)

        def ended():
            if st["inhibit"]:
                self.get_application().uninhibit(st["inhibit"])
                st["inhibit"] = 0
            refresh()

        self.after_run.append(ended)
        p.on_mode.append(lambda _gn: refresh())
        p.widget.connect("map", lambda _w: self.running is None and refresh())
        refresh()

    def page_uninstall(self):
        p = Page(self, "uninstall", "Uninstall",
                 "Takes GBOS off this PC in stages; each stage includes the ones above it. You choose the stage, see "
                 "everything it will remove, and confirm. The parts that need root ask for your password once.\n\n"
                 "Your phone is only touched if you tick the box for it, and Android's data (your signed-in Google "
                 "account, installed apps) is never deleted without you choosing it.",
                 "Uninstall…", destructive=True)
        stage_g = Adw.PreferencesGroup(title="How far")
        stages = [(1, "Back to the phone link", "remove the GBOS desktop; keep the phone link and the GNOME extension, "
                                                "as a GNOME Integration install"),
                  (2, "Remove the phone link too", "nothing of GBOS left on this PC (settings and pairing included)"),
                  (3, "Also delete the downloads and builds",
                   "what the Download step fetched and Prepare built (many GB): " + ", ".join(
                       GLib.markup_escape_text(self.cfg[k].replace(str(HOME), "~"))
                       for k in ("downloads", "work", "backups", "addons") if self.cfg.get(k)))]
        chosen = {"stage": 1, "waydroid": "restore"}
        first = None
        for n, title, sub in stages:
            row = Adw.ActionRow(title=title, subtitle=sub)
            radio = Gtk.CheckButton(active=(n == 1))
            if first:
                radio.set_group(first)
            first = first or radio
            radio.connect("toggled", lambda b, n=n: b.get_active() and (chosen.__setitem__("stage", n), sync()))
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            stage_g.add(row)
        p.options.append(stage_g)

        wd_g = Adw.PreferencesGroup(title="Waydroid afterwards",
                                    description="A full install replaced Waydroid's Android with GBOS. Only used on a "
                                                "full install.")
        first = None
        for key, title, sub in (("restore", "Restore", "stock Android, with the data you had before installing GBOS "
                                                       "(downloads about 1 GB)"),
                                ("fresh", "Fresh Android", "stock Android, starting empty (downloads about 1 GB)"),
                                ("remove", "Remove Waydroid", "uninstall the Waydroid package and its system folders")):
            row = Adw.ActionRow(title=title, subtitle=sub)
            radio = Gtk.CheckButton(active=(key == "restore"))
            if first:
                radio.set_group(first)
            first = first or radio
            radio.connect("toggled", lambda b, k=key: b.get_active() and chosen.__setitem__("waydroid", k))
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            wd_g.add(row)
        p.options.append(wd_g)

        ph_g = Adw.PreferencesGroup()
        phone = Adw.SwitchRow(title="Also remove GBOS Cast from the phone",
                              subtitle="uninstalls the app and stops the helper, over Wireless debugging (turn it on "
                                       "first). Leave off if another PC still uses the phone.", active=False)
        ph_g.add(phone)
        p.options.append(ph_g)

        def sync():
            ph_g.set_visible(chosen["stage"] >= 2)
        sync()

        def opts(data):
            return ["--stage", str(chosen["stage"]), "--waydroid", chosen["waydroid"], "--data", data] + \
                (["--phone"] if phone.get_active() and chosen["stage"] >= 2 else [])

        def confirm(out, rc):
            try:
                pl = json.loads(out)
            except ValueError:
                p.log.line("could not work out what to remove (exit status %d)" % rc, "bad")
                return
            st = pl["status"]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            data_choice = {"v": "keep"}
            word = None
            needs_word = {"v": chosen["stage"] >= 3}
            if st["full"] and st["data"]["exists"]:
                size = st["data"]["bytes"]
                box.append(Gtk.Label(xalign=0, wrap=True, use_markup=True,
                                     label="<b>GBOS's Android data</b>%s: your Google account, installed apps and "
                                           "their data." % ((" (%s)" % human_size(size)) if size is not None else "")))
                keep = Gtk.CheckButton(label="Keep it (set aside, renamed; delete it later if you want)", active=True)
                drop = Gtk.CheckButton(label="Delete it", group=keep)
                box.append(keep)
                box.append(drop)
            folders = st["folders"] if chosen["stage"] >= 3 else []
            if folders or (st["full"] and st["data"]["exists"]):
                word = Gtk.Entry(placeholder_text="type delete to confirm")
                word.set_visible(bool(folders))
                box.append(word)
            what = {1: "back to the phone link", 2: "remove the phone link too",
                    3: "also delete downloads and builds"}[pl["stage"]]
            d = Adw.AlertDialog(heading="Uninstall: %s?" % what,
                                body="\n".join("• " + x for x in pl["summary"]))
            d.set_extra_child(box)
            d.add_response("cancel", "Cancel")
            d.add_response("go", "Uninstall")
            d.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
            d.set_default_response("cancel")
            d.set_close_response("cancel")

            def ready(*_a):
                need = bool(folders) or data_choice["v"] == "delete"
                if word is not None:
                    word.set_visible(need)
                d.set_response_enabled("go", not need or (word is not None and word.get_text().strip() == "delete"))
            if st["full"] and st["data"]["exists"]:
                drop.connect("toggled", lambda b: (data_choice.__setitem__("v", "delete" if b.get_active() else "keep"),
                                                   ready()))
            if word is not None:
                word.connect("changed", ready)
            ready()

            def answered(dlg, res):
                if dlg.choose_finish(res) != "go":
                    return
                o = opts(data_choice["v"])
                cmds = []
                if st["full"]:
                    cmds.append(self.session_stop())
                cmds.append(Cmd(argv=[sys.executable, str(INSTALLER), "uninstall", "root"] + o, root=True,
                                title="Remove the system parts"))
                def user_done(_out, rc):
                    # the user part deleted the settings: from here on this window must not write them back (it
                    # records the step's state as the run finishes, before after() runs; FOUND 2026-12-07)
                    if rc == 0 and pl["stage"] >= 2:
                        global SETTINGS_GONE
                        SETTINGS_GONE = True
                cmds.append(Cmd(argv=[sys.executable, str(INSTALLER), "uninstall", "user"] + o,
                                title="Remove your own parts", on_done=user_done))
                self.run(p, cmds, then=lambda: after(pl["stage"]), mark=False)
            d.choose(self, None, answered)

        def after(stage):
            if stage == 1:
                self.cfg["mode"] = "gnome"          # the user part saved it too: keep the window's copy in step
                self.apply_mode()
                self.toast("GBOS desktop removed: this is now a phone-link install")
                return
            global SETTINGS_GONE
            SETTINGS_GONE = True                    # its settings are gone: do not write them back
            d = Adw.AlertDialog(heading="GBOS is removed",
                                body="Nothing of GBOS is left on this PC%s. This window closes now; the copy of the "
                                     "repository you ran it from is still there, delete it if you like."
                                % ("" if stage < 3 else ", and its downloads and builds are deleted"))
            d.add_response("close", "Close")
            d.choose(self, None, lambda dlg, res: (dlg.choose_finish(res), self.destroy()))

        def go(_b):
            if chosen["stage"] == 1 and self.gnome:
                self.toast("This is already a phone-link install: choose stage 2 or 3")
                return
            self.run(p, [Cmd(argv=[sys.executable, str(INSTALLER), "uninstall", "plan", "--json"] + opts("keep"),
                             capture=True, on_done=confirm, title="Work out what to remove")], mark=False)
        p.run_button.connect("clicked", go)
        return p

    def page_doctor(self):
        p = Page(self, "doctor", "Health check",
                 "A read-only look at the whole install: the host, Waydroid, the baked overlay, the host services and, "
                 "if it is running, Android itself. Everything it flags comes with the command that fixes it. Run it "
                 "any time something seems off, and after updates.",
                 "Run the health check")
        start = Gtk.Button(label="Start GBOS")
        start.add_css_class("pill")
        start.connect("clicked", lambda _b: self.run(p, [self.session_start(), Cmd(
            script="setsid -f waydroid show-full-ui >/dev/null 2>&1 </dev/null", title="waydroid show-full-ui")], mark=False))
        p.buttons.append(start)
        level_map = {"ok": "ok", "warn": "warn", "fail": "fail"}

        def show(out, rc):
            p.clear_results()
            try:
                items = json.loads(out)
            except ValueError:
                p.log.line("the health check printed no result (exit status %d)" % rc, "bad")
                return
            broken = [i for i in items if i["level"] == "fail"]
            warns = [i for i in items if i["level"] == "warn"]
            g = Adw.PreferencesGroup()
            g.add(status_row("Nothing broken" if not broken else "%d broken" % len(broken),
                             "%d warning(s), %d fine" % (len(warns), len(items) - len(broken) - len(warns)),
                             "fail" if broken else "warn" if warns else "ok"))
            p.results.append(g)
            areas = {}
            for i in items:
                areas.setdefault(i["area"], []).append(i)
            g = Adw.PreferencesGroup(title="Details")
            for area, its in areas.items():
                bad = [i for i in its if i["level"] in ("fail", "warn")]
                ex = Adw.ExpanderRow(title=area.capitalize(),
                                     subtitle=("%d to look at" % len(bad)) if bad else "%d fine" % len(its),
                                     expanded=bool(bad))
                for i in its:
                    ex.add_row(status_row(i["text"], i.get("hint", ""), level_map.get(i["level"], "info")))
                g.add(ex)
            p.results.append(g)
            p.expander.set_expanded(False)

        def go(_b):
            self.run(p, [Cmd(argv=[sys.executable, str(DOCTOR), "--json"], capture=True, ok=(0, 1, 2), on_done=show)])
        p.run_button.connect("clicked", go)
        return p


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        if LAUNCHER.exists():               # keep the launcher pointing at this copy (it may have moved)
            try:
                write_launcher()
            except OSError:
                pass
        if LAUNCHER_ICON.exists():
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(DATA_HOME / "icons"))
            Gtk.Window.set_default_icon_name(APP_ID)
        win = self.props.active_window or Window(self)
        win.present()


if __name__ == "__main__":
    if os.geteuid() == 0:
        sys.exit("run the installer as your normal user; it asks for your password for the steps that need root")
    sys.exit(App().run([sys.argv[0]]))
