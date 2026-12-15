#!/usr/bin/env python3
"""RDP Wispr Flow Auto Paste: make Wispr Flow dictation work in an xrdp session.

Wispr Flow pastes by putting the dictation on the Mac clipboard and pressing
Cmd+V. The Mac RDP client drops the Cmd key, so the VM gets a bare "v", and
then Wispr Flow puts the old clipboard back. This watcher looks for that:

    a bare "v" (no Ctrl/Alt/Super) arrives
    AND the Mac clipboard changes within 2 seconds after it

When both happen, it erases the stray "v" with BackSpace and types the text
that was on the clipboard when the "v" arrived, with xdotool.

The clipboard is only checked after a bare "v". Copies made inside the VM are
ignored (their owner is not xrdp's window). Keys typed by xdotool itself come
from the XTEST device and are ignored too.

Log: ~/.local/state/rdp-wispr-flow-auto-paste.log
"""
import ctypes
import logging
import os
import re
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

KEY_V = 55
MOD_KEYS = {37, 105, 64, 108, 133, 134}   # Ctrl L/R, Alt L/R, Super L/R
XTEST_KEYBOARD_NAME = "XTEST"

state_dir = os.path.expanduser("~/.local/state")
os.makedirs(state_dir, exist_ok=True)
logging.basicConfig(
    filename=os.path.join(state_dir, "rdp-wispr-flow-auto-paste.log"),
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


# --- clipboard: checked only after a bare "v" ---------------------------------
# Wispr Flow's paste has a signature: it puts the dictation on the Mac
# clipboard, sends Cmd+V (a bare "v" here), then puts the old clipboard back
# about half a second later. So after each bare "v" the watcher fetches the
# clipboard text, then fetches it again a few times over the next 2 seconds.
# If it changes, the first text was a dictation. Nothing is fetched between
# "v"s: every fetch is a round trip to the Mac, and fetching 10 times a second
# seemed to overload the Mac RDP client.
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


class Paste:
    """Follows one bare "v": its first clipboard text, then the rechecks."""

    def __init__(self, seq):
        self.seq = seq
        self.first = None         # clipboard text when the "v" arrived
        self.done = False
        self.waiting_since = None

    def fetch(self):
        if self.done or self.seq != v_seq or not is_remote():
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
        if text is None:
            return
        if self.first is None:
            self.first = text
        elif text != self.first:
            self.done = True      # Wispr Flow put the old clipboard back
            type_text(self.first)


def type_text(text):
    try:
        subprocess.run(["xdotool", "key", "--clearmodifiers", "BackSpace"])
        subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay",
                        "4", "--", text])
        log.info("typed %d chars", len(text))
    except FileNotFoundError:
        log.error("xdotool is not installed")


def on_bare_v():
    global v_seq
    v_seq += 1
    paste = Paste(v_seq)
    paste.fetch()
    for ms in RECHECK_MS:
        GLib.timeout_add(ms, paste.fetch)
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
    held = set()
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
                if code in MOD_KEYS:
                    held.add(code)
                elif code == KEY_V and not held:
                    GLib.idle_add(on_bare_v)
            else:             # RawKeyRelease
                held.discard(code)
    proc.wait()


def main():
    log.info("RDP Wispr Flow Auto Paste started on %s", os.environ.get("DISPLAY"))
    threading.Thread(target=watch_keys, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
