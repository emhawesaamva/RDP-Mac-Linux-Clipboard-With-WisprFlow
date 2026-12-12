#!/usr/bin/env python3
"""RDP Wispr Flow Auto Paste: make Wispr Flow and Cmd+V work in an xrdp session.

The Mac RDP client drops the Cmd key, so a paste from the Mac arrives in the VM
as a bare "v" keypress. This watcher looks for that fingerprint:

    the clipboard is taken over by xrdp (new text from the Mac)
    AND a bare "v" (no Ctrl/Alt/Super) arrives within WINDOW seconds of it

When both happen, it erases the stray "v" with BackSpace and types the
clipboard text into the focused window with xdotool.

Copies made inside the VM are ignored (their owner is not xrdp's window), and
so is a Mac copy with no paste after it. Keys typed by xdotool itself come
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

WINDOW = 2.0          # seconds allowed between the clipboard change and the "v"
SETTLE = 0.15         # wait before acting, so the text and the "v" have landed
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


# --- state shared with the GTK main loop --------------------------------------
# xrdp swaps new Mac clipboard text in without a "clipboard changed" signal,
# so the clipboard text is polled and compared instead.
POLL_MS = 100            # Wispr Flow restores the old clipboard within about a
                         # second of pasting, so checks must be frequent
FETCH_TIMEOUT = 2.0      # give up on a clipboard request that never answers
QUIET_AFTER_PASTE = 3.0   # ignore clipboard changes this long after typing
                          # (Wispr Flow puts the old clipboard back afterwards)

cur_text = None       # last clipboard text seen
initialized = False
changed_at = None     # monotonic time the remote clipboard text last changed
last_v = None         # monotonic time of the last bare "v"
last_paste = 0.0
fetching = False
fetch_started = 0.0
pending = False
remote_owner = None   # cached window id of xrdp's clipboard window


def is_remote():
    global remote_owner
    owner = xlib.XGetSelectionOwner(dpy, CLIPBOARD_ATOM)
    if owner and owner == remote_owner:
        return True
    if clipboard_is_remote():
        remote_owner = owner
        return True
    return False


UTF8_STRING = Gdk.Atom.intern("UTF8_STRING", False)


def poll():
    global fetching, fetch_started
    if fetching and time.monotonic() - fetch_started > FETCH_TIMEOUT:
        fetching = False          # request lost; don't stay stuck on it
    if not fetching and is_remote():
        fetching = True
        fetch_started = time.monotonic()
        # Ask for UTF8_STRING directly: xrdp doesn't offer the format GTK's
        # request_text tries first, which would cost an extra round trip.
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).request_contents(
            UTF8_STRING, on_contents)
    return True


def on_contents(_clip, data):
    raw = data.get_data() if data is not None else None
    text = raw.decode("utf-8", "replace") if raw else None
    on_polled(text)


def on_polled(text):
    global fetching, cur_text, initialized, changed_at
    fetching = False
    if text is not None and text != cur_text:
        now = time.monotonic()
        if initialized and now - last_paste > QUIET_AFTER_PASTE:
            changed_at = now
            log.info("remote clipboard text changed (%d chars)", len(text))
        cur_text = text
        initialized = True
    evaluate()


def evaluate():
    global pending, changed_at, last_v, last_paste
    if pending or changed_at is None or last_v is None:
        return
    if abs(changed_at - last_v) > WINDOW:
        return
    pending = True
    changed_at = last_v = None
    text = cur_text
    try:
        if text:
            subprocess.run(["xdotool", "key", "--clearmodifiers", "BackSpace"])
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay",
                            "4", "--", text])
            log.info("typed %d chars", len(text))
    except FileNotFoundError:
        log.error("xdotool is not installed")
    finally:
        last_paste = time.monotonic()
        pending = False


def on_owner_change(_clip, _event):
    poll()


def on_bare_v():
    global last_v
    last_v = time.monotonic()
    evaluate()
    poll()
    for ms in (150, 400, 800, 1400, 2000):   # catch text that lands just after
        GLib.timeout_add(ms, lambda: (poll(), False)[1])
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
    clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clip.connect("owner-change", on_owner_change)
    poll()
    GLib.timeout_add(POLL_MS, poll)
    threading.Thread(target=watch_keys, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
