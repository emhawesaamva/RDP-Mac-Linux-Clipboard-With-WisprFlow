#!/usr/bin/env python3
"""RDP Mac-Linux Clipboard: Wispr Flow dictation and Cmd+C / Cmd+V over xrdp.

The Mac RDP client's own clipboard sync is unreliable, so this bypasses it.
A small helper on the Mac (see mac/) connects over SSH to a socket this
watcher opens, and the two exchange clipboard text directly:

    Mac -> VM:  every change to the Mac clipboard
    VM -> Mac:  text you copy here with Cmd+C

Keys, read from every window with xinput:

    Cmd+C   (arrives as Super+c)   send the selected text to the Mac clipboard
    Cmd+V   (arrives as Super+v)   type the Mac clipboard text
    bare v  (Wispr Flow's Cmd+V: Wispr Flow's Cmd doesn't arrive)
            if the Mac clipboard changed within a second of it, that was a
            dictation: erase the "v" and type the dictated text

Without the Mac helper, dictation falls back to the RDP clipboard: after a bare
"v" the clipboard is read, then read again for 2 seconds; Wispr Flow puts the
old clipboard back about half a second after pasting, so a change marks the
first text as a dictation.

Keys typed by xdotool itself come from the XTEST device and are ignored.

Log: ~/.local/state/rdp-mac-linux-clipboard.log (never the clipboard text)
"""
import base64
import collections
import ctypes
import logging
import os
import re
import socket
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

KEY_C = 54
KEY_V = 55
# Keycodes as xrdp's keyboard sends them (xorgxrdp), plus the evdev ones.
CTRL_KEYS = {37, 109, 105}
ALT_KEYS = {64, 113, 108}
SUPER_KEYS = {115, 116, 133, 134}     # the Mac's Cmd key arrives as Super_L (115)
MOD_KEYS = CTRL_KEYS | ALT_KEYS | SUPER_KEYS
XTEST_KEYBOARD_NAME = "XTEST"
# Debug mode: RDP_CLIPBOARD_DEBUG=1 logs each "v" with the other keys held, and
# each clipboard change or check (lengths only, never the text).
DEBUG = os.environ.get("RDP_CLIPBOARD_DEBUG") == "1"

state_dir = os.path.expanduser("~/.local/state")
os.makedirs(state_dir, exist_ok=True)
SOCKET_PATH = os.path.join(state_dir, "rdp-mac-clipboard.sock")
logging.basicConfig(
    filename=os.path.join(state_dir, "rdp-mac-linux-clipboard.log"),
    level=logging.INFO,
    format="%(asctime)s %(message)s",
)
log = logging.getLogger()

# --- X11 helpers via ctypes ---------------------------------------------------
xlib = ctypes.CDLL("libX11.so.6")
xlib.XOpenDisplay.restype = ctypes.c_void_p
xlib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
xlib.XInternAtom.restype = ctypes.c_ulong
xlib.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
xlib.XGetSelectionOwner.restype = ctypes.c_ulong
dpy = xlib.XOpenDisplay(None)
CLIPBOARD_ATOM = xlib.XInternAtom(dpy, b"CLIPBOARD", 0)


def grab_cmd_keys():
    """Claim Super+c and Super+v (Cmd+C / Cmd+V) so no app types a stray letter.

    xinput's raw key events still reach the watcher during the grab. The grabbed
    events themselves arrive on this Xlib connection and are just discarded.
    """
    xlib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    xlib.XDefaultRootWindow.restype = ctypes.c_ulong
    xlib.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint,
                              ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int]
    xlib.XPending.argtypes = [ctypes.c_void_p]
    xlib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    xlib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    root = xlib.XDefaultRootWindow(dpy)
    mod4, lock, mod2 = 1 << 6, 1 << 1, 1 << 4     # Super, Caps Lock, Num Lock
    for code in (KEY_C, KEY_V):
        for extra in (0, lock, mod2, lock | mod2):
            xlib.XGrabKey(dpy, code, mod4 | extra, root, 0, 1, 1)  # async
    xlib.XSync(dpy, 0)
    event = ctypes.create_string_buffer(192)      # sizeof(XEvent)

    def drain():
        while xlib.XPending(dpy):
            xlib.XNextEvent(dpy, event)
        return True
    GLib.timeout_add(250, drain)


# Another program may already hold a key grab: report X errors in the log
# instead of letting Xlib's default handler exit the watcher.
X_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p,
                                   ctypes.c_void_p)(
    lambda _d, _e: log.error("X error (a key grab may be taken)") or 0)
xlib.XSetErrorHandler(X_ERROR_HANDLER)


def clipboard_is_remote():
    """True when xrdp-chansrv (the Mac side) owns the clipboard."""
    owner = xlib.XGetSelectionOwner(dpy, CLIPBOARD_ATOM)
    if not owner:
        return False
    try:
        out = subprocess.run(
            ["xprop", "-id", hex(owner), "XRDP_GET_TIME_ATOM"],
            capture_output=True, text=True, timeout=2,
        ).stdout
    except Exception:
        return False
    return "not found" not in out and "XRDP_GET_TIME_ATOM" in out


def xtest_device_ids():
    out = subprocess.run(["xinput", "list"], capture_output=True, text=True).stdout
    return {int(m.group(1)) for line in out.splitlines()
            if XTEST_KEYBOARD_NAME in line
            for m in [re.search(r"id=(\d+)", line)] if m}


def type_text(text, erase_v=False):
    try:
        if erase_v:
            subprocess.run(["xdotool", "key", "--clearmodifiers", "BackSpace"])
        subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay",
                        "4", "--", text])
        log.info("typed %d chars", len(text))
    except FileNotFoundError:
        log.error("xdotool is not installed")


# --- the Mac helper's connection ----------------------------------------------
# The Mac runs: ssh <vm> socat STDIO UNIX-CONNECT:<SOCKET_PATH>
# Lines from the Mac:  "CLIP <change count> <base64 text, or ->"  and "PING".
# Lines to the Mac:    "COPY <base64 text>".
DICTATION_BEFORE = 1.0    # s: a Mac clipboard change this long before a bare "v"
DICTATION_AFTER = 0.8     # s: ... or this long after it, is a dictation
QUIET_AFTER_DICTATION = 1.5   # s: Wispr Flow then puts the old clipboard back;
                              # that change must not count as a dictation


class MacLink:
    def __init__(self):
        self.server = None
        self.conn = None
        self.buf = b""
        self.text = None              # latest Mac clipboard text
        self.changes = collections.deque(maxlen=20)   # (monotonic, text)
        self.first_clip = True        # the first CLIP is the state, not a change
        self.sent = None              # last text sent with Cmd+C: its echo
                                      # back from the Mac isn't a dictation
        self.quiet_until = 0.0

    @property
    def connected(self):
        return self.conn is not None

    def listen(self):
        try:
            os.unlink(SOCKET_PATH)
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)    # socket usable by this user only
        try:
            server.bind(SOCKET_PATH)
        finally:
            os.umask(old_umask)
        server.listen(2)
        self.server = server
        GLib.io_add_watch(server.fileno(), GLib.IO_IN, self.on_accept)

    def on_accept(self, _fd, _cond):
        conn, _ = self.server.accept()
        if self.conn is not None:
            self.close("replaced by a new connection")
        conn.setblocking(False)
        self.conn, self.buf, self.first_clip = conn, b"", True
        GLib.io_add_watch(conn.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                          self.on_data, conn)
        log.info("Mac helper connected")
        return True

    def close(self, why):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
            self.conn = None
            log.info("Mac helper disconnected (%s)", why)

    def on_data(self, _fd, _cond, conn):
        if conn is not self.conn:
            return False              # an old, replaced connection
        try:
            chunk = conn.recv(65536)
        except BlockingIOError:
            return True
        except OSError:
            chunk = b""
        if not chunk:
            self.close("connection closed")
            return False
        self.buf += chunk
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.on_line(line.decode("ascii", "replace").strip())
        return True

    def on_line(self, line):
        parts = line.split(" ")
        if parts[0] != "CLIP" or len(parts) != 3:
            return                    # PING, or something unknown
        text = None
        if parts[2] != "-":
            try:
                text = base64.b64decode(parts[2]).decode("utf-8", "replace")
            except ValueError:
                return
        self.text = text
        if DEBUG:
            log.info("debug: Mac clipboard: %s",
                     "not text" if text is None else "%d chars" % len(text))
        if self.first_clip:
            self.first_clip = False
            return
        if time.monotonic() < self.quiet_until:
            return
        if text is not None and text != self.sent:
            self.changes.append((time.monotonic(), text))
            dictations.check()

    def send_copy(self, text):
        if self.conn is None:
            log.error("Cmd+C: Mac helper not connected")
            return
        self.sent = text
        data = b"COPY " + base64.b64encode(text.encode("utf-8")) + b"\n"
        try:
            self.conn.setblocking(True)
            self.conn.sendall(data)
            self.conn.setblocking(False)
            log.info("copied %d chars to the Mac", len(text))
        except OSError:
            self.close("send failed")


mac = MacLink()


class Dictations:
    """Bare "v"s waiting for the Mac clipboard change that marks a dictation."""

    def __init__(self):
        self.waiting = []             # monotonic times of bare "v"s

    def on_bare_v(self):
        self.waiting.append(time.monotonic())
        self.check()
        GLib.timeout_add(int(DICTATION_AFTER * 1000) + 50, self.expire)

    def expire(self):
        now = time.monotonic()
        self.waiting = [t for t in self.waiting if now - t <= DICTATION_AFTER]
        return False

    def check(self):
        for tv in list(self.waiting):
            for tc, text in mac.changes:
                if -DICTATION_BEFORE <= tc - tv <= DICTATION_AFTER:
                    self.waiting.remove(tv)
                    mac.changes.clear()
                    type_text(text, erase_v=True)
                    mac.quiet_until = time.monotonic() + QUIET_AFTER_DICTATION
                    return


dictations = Dictations()


# --- fallback without the Mac helper: the RDP clipboard -----------------------
RECHECK_MS = (300, 500, 700, 1000, 1400, 2000)   # after the "v"
FETCH_TIMEOUT = 2.0       # give up on a clipboard request that never answers

UTF8_STRING = Gdk.Atom.intern("UTF8_STRING", False)
remote_owner = None       # cached window id of xrdp's clipboard window
v_seq = 0                 # counts bare "v" presses; only the latest is followed


def is_remote():
    global remote_owner
    owner = xlib.XGetSelectionOwner(dpy, CLIPBOARD_ATOM)
    if owner and owner == remote_owner:
        return True
    if clipboard_is_remote():
        remote_owner = owner
        return True
    return False


class RdpPaste:
    """Follows one bare "v": its first clipboard text, then the rechecks."""

    def __init__(self, seq):
        self.seq = seq
        self.first = None         # clipboard text when the "v" arrived
        self.done = False
        self.waiting_since = None

    def fetch(self):
        if self.done or self.seq != v_seq or not is_remote():
            if DEBUG and not self.done:
                log.info("debug: v#%d stopped: %s", self.seq,
                         "newer v" if self.seq != v_seq else "VM owns clipboard")
            self.done = True      # superseded, or the VM owns the clipboard
            return False
        if self.waiting_since and time.monotonic() - self.waiting_since < FETCH_TIMEOUT:
            return False          # the previous request hasn't answered yet
        self.waiting_since = time.monotonic()
        # Ask for UTF8_STRING directly: xrdp doesn't offer the format GTK's
        # request_text tries first, which would cost an extra round trip.
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).request_contents(
            UTF8_STRING, self.on_text)
        return False

    def on_text(self, _clip, data):
        self.waiting_since = None
        if self.done:
            return
        raw = data.get_data() if data is not None else None
        text = raw.decode("utf-8", "replace") if raw else None
        if DEBUG:
            log.info("debug: v#%d check: %s", self.seq,
                     "no text" if text is None else "%d chars" % len(text))
        if text is None:
            return
        if self.first is None:
            self.first = text
        elif text != self.first:
            self.done = True      # Wispr Flow put the old clipboard back
            type_text(self.first, erase_v=True)


# --- key actions (run in the GTK main loop) -----------------------------------
def on_bare_v():
    global v_seq
    if mac.connected:
        dictations.on_bare_v()
        return False
    v_seq += 1
    paste = RdpPaste(v_seq)
    paste.fetch()
    for ms in RECHECK_MS:
        GLib.timeout_add(ms, paste.fetch)
    return False


def on_cmd_c():
    # The text selected with the mouse (the X PRIMARY selection). Reading it
    # stays inside the VM: it never goes through the RDP clipboard.
    def got(_clip, text):
        if text:
            mac.send_copy(text)
        else:
            log.info("Cmd+C: nothing selected")
    Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY).request_text(got)
    return False


def on_cmd_v():
    if not mac.connected:
        log.error("Cmd+V: Mac helper not connected")
    elif mac.text:
        type_text(mac.text)       # (no stray "v" to erase: the key is grabbed)
    return False


# --- key watcher thread -------------------------------------------------------
def watch_keys():
    # Restart xinput if it exits; quit only if it keeps failing straight away.
    quick_failures = 0
    while quick_failures < 10:
        started = time.monotonic()
        read_keys()
        if time.monotonic() - started < 5:
            quick_failures += 1
        else:
            quick_failures = 0
        log.error("xinput exited, restarting")
        time.sleep(2)
    log.error("xinput keeps failing, giving up")
    GLib.idle_add(Gtk.main_quit)


def die_with_parent():
    # Only one client may hold xinput's root listener, so a leftover
    # xinput would block the next start: have it killed when we exit.
    ctypes.CDLL("libc.so.6").prctl(1, 15)   # PR_SET_PDEATHSIG, SIGTERM


def read_keys():
    skip = xtest_device_ids()
    held = set()      # modifier keys held
    cmd_v_down = False   # Cmd+V pressed; paste when the "v" is released
    down = set()      # every key held, for debug mode
    proc = subprocess.Popen(["xinput", "test-xi2", "--root"],
                            stdout=subprocess.PIPE, text=True, bufsize=1,
                            preexec_fn=die_with_parent)
    etype = source = None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("EVENT type"):
            m = re.match(r"EVENT type (\d+)", line)
            etype = int(m.group(1)) if m else None
            source = None
        elif line.startswith("device:"):
            m = re.search(r"\((\d+)\)", line)
            source = int(m.group(1)) if m else None
        elif line.startswith("detail:") and etype in (13, 14):
            if source in skip:
                continue
            code = int(line.split()[1])
            if etype == 13:   # RawKeyPress
                if DEBUG and code == KEY_V:
                    log.info("debug: v pressed, other keys held: %s",
                             sorted(down) or "none")
                down.add(code)
                if code in MOD_KEYS:
                    held.add(code)
                elif code in (KEY_C, KEY_V):
                    cmd_only = bool(held) and held <= SUPER_KEYS
                    if code == KEY_V and not held:
                        GLib.idle_add(on_bare_v)
                    elif code == KEY_V and cmd_only:
                        # The key grab sends the whole keyboard to the watcher
                        # until this "v" is released, so typing now would be
                        # swallowed: paste on release instead.
                        cmd_v_down = True
                    elif code == KEY_C and cmd_only:
                        GLib.idle_add(on_cmd_c)
            else:             # RawKeyRelease
                held.discard(code)
                down.discard(code)
                if code == KEY_V and cmd_v_down:
                    cmd_v_down = False
                    GLib.idle_add(on_cmd_v)
    proc.wait()


def main():
    log.info("RDP Mac-Linux Clipboard started on %s", os.environ.get("DISPLAY"))
    mac.listen()
    grab_cmd_keys()
    threading.Thread(target=watch_keys, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
