# RDP Wispr Flow Auto Paste

Makes [Wispr Flow](https://wisprflow.ai) dictation, and plain `Cmd+V`, work when
you're typing into a Linux desktop over RDP from a Mac.

## The problem

Wispr Flow inserts dictated text by putting it on the Mac clipboard and then
pressing `Cmd+V` for you. Inside an RDP session that goes wrong:

1. **Wispr Flow can't see a text box.** From the Mac's point of view, the RDP
   window is just a picture of a remote screen, so it reports that you're not
   in a text field.
2. **The `Cmd` key is dropped.** The Mac RDP client sends only the `v` through.
   The Linux desktop receives a stray letter `v`, with no Ctrl or Cmd, and
   nothing is pasted.

The text *does* reach the Linux side: xrdp's clipboard service
(`xrdp-chansrv`) syncs the Mac clipboard into the session. It just never gets
pasted.

## How it works

A paste from the Mac has a fingerprint inside the VM:

- **new clipboard text arrives from the Mac**, and
- **a bare `v` keypress arrives** (no Ctrl, Alt or Super held)

within 2 seconds of each other.

The watcher looks for exactly that. When it sees both, it:

1. sends `BackSpace` to erase the stray `v`, then
2. types the clipboard text into the focused window with `xdotool`.

Either signal alone does nothing:

- A `v` you type normally doesn't trigger it, because no new clipboard text came with it.
- Copying something on the Mac without pasting doesn't trigger it, because no `v` follows.
- Copies made *inside* the VM are ignored. The watcher only acts when xrdp's
  clipboard window owns the clipboard. It recognises that window by its
  `XRDP_GET_TIME_ATOM` property.
- Keys typed by the watcher itself come from the X server's XTEST device and are ignored.

### Implementation notes

- **Clipboard: polled, not event-driven.** xrdp swaps new Mac text in without
  emitting a clipboard-owner-change event, so the watcher reads the clipboard
  text every 100 ms while xrdp owns it, and compares it with the last text seen.
  It also checks as soon as a `v` arrives, and a few more times over the next
  2 seconds, in case the text lands slightly after the key.
- **Fast checks matter.** Wispr Flow puts your previous clipboard back within
  about a second of pasting. At the original 300 ms interval, a dictation could
  come and go between two checks and be missed.
- **One round trip per check.** The watcher asks for `UTF8_STRING` directly.
  xrdp doesn't offer the format GTK's `request_text` tries first, so that would
  cost an extra round trip to the Mac. A request that never gets an answer is
  dropped after 2 seconds, so polling can't get stuck.
- **Keys: `xinput test-xi2 --root`.** This reports raw key events from every
  window, whichever has focus. The watcher tracks held modifier keys from those
  events to tell a bare `v` from a shortcut.
- **One key listener at a time.** The X server allows only one client to hold
  the root listener `xinput` uses. The watcher has its `xinput` child killed
  whenever the watcher exits (`PR_SET_PDEATHSIG`), so a leftover can't block the
  next start. If `xinput` exits, the watcher restarts it. It gives up only after
  10 failures in a row within seconds of starting.
- **Wispr Flow restores your old clipboard after pasting.** Clipboard changes
  in the 3 seconds after a paste are therefore treated as background, not as new
  text, so a `v` typed just afterwards won't paste the old clipboard.

## Limitations

- **Copying inside the VM stops the Mac clipboard from syncing.** After any
  app inside the VM puts something on the clipboard, the Mac RDP client stops
  sending Mac clipboard changes, including Wispr Flow's. The watcher then has
  nothing to type. To recover, press `Cmd+C` on any text on the Mac, or
  disconnect and reconnect the RDP window.
  - **Claude Code users:** turn off **Copy on select** in `/config`. Otherwise
    every highlight copies to the VM clipboard and triggers this.

- **Text is typed, not pasted.** Long dictations take a moment (about 250
  characters per second).
- **Unwanted paste:** if you copy something on the Mac and type a `v` in the
  VM within 2 seconds, that text gets typed.
- **Stray BackSpace:** if nothing editable is focused when you paste, the
  BackSpace is still sent. In some apps that can mean "go back".
- **Tested setup:** xrdp with an X11 desktop (XFCE on Ubuntu 24.04) and a Mac
  RDP client. It won't work on Wayland.

## Copying and pasting in the terminal

With **Copy on select** off, highlighting text in Claude Code no longer copies
it. To copy on purpose (tested in XFCE Terminal):

1. Hold `Shift` while you drag over the text. This makes the terminal window
   select the text itself, instead of the app inside it handling the mouse.
2. Press `Ctrl+Shift+C` to copy it.

- **Paste into the terminal:** `Ctrl+Shift+V`.
- **Claude Code shortcut:** `/copy` copies Claude's last response.
- **Copy to the Mac:** text copied in the VM also lands on the Mac clipboard,
  so `Cmd+V` on the Mac pastes it.

**Afterwards, Wispr Flow stops working until you recover it.** Copying inside
the VM stops the Mac clipboard from syncing (see Limitations). Press `Cmd+C`
on any text on the Mac, or reconnect, to get dictation working again.

## To do

- [ ] **Make copying and pasting in the terminal take fewer keypresses.** The
  current routine (Shift-drag, `Ctrl+Shift+C`, then `Cmd+C` on the Mac to get
  dictation back) is too many buttons. Ideas to explore:
  - fix the clipboard sync stall, so copying inside the VM doesn't break
    Wispr Flow;
  - have the watcher recover the Mac clipboard sync by itself after a copy
    made inside the VM;
  - a simpler copy shortcut, or making copy on select safe to turn back on.

## Requirements

- An xrdp session on X11
- `python3` with GTK 3 bindings (`python3-gi`, preinstalled on most desktops)
- `xinput` and `xprop` (usually preinstalled)
- `xdotool`: `sudo apt install xdotool`

## Install

```sh
./install.sh
```

This adds a login auto-start entry
(`~/.config/autostart/rdp-wispr-flow-auto-paste.desktop`) that runs the script
from this folder, then starts the script in the current session.

To stop it starting at login, delete that file, or untick
**RDP Wispr Flow Auto Paste** under XFCE's *Session and Startup → Application
Autostart*.

## Troubleshooting

The log is at `~/.local/state/rdp-wispr-flow-auto-paste.log`. It records
when the watcher starts, each time the Mac clipboard text changes (character
count only, never the text), and each paste it types.

- **Nothing in the log when you paste:** check that the watcher is running
  (`pgrep -af rdp-wispr-flow-auto-paste`). If it is, something inside the VM
  probably owns the clipboard (see Limitations). Press `Cmd+C` on the Mac, or
  reconnect.
- **"xinput exited, restarting" repeating:** another `xinput test-xi2 --root`
  is holding the key listener. Find it with `pgrep -af "xinput test-xi2"` and stop it.
- **"xdotool is not installed":** install it with `sudo apt install xdotool`.
