# RDP Wispr Flow Auto Paste

Makes [Wispr Flow](https://wisprflow.ai) dictation work when you're typing into
a Linux desktop over RDP from a Mac. It covers dictation only: plain `Cmd+V`
from the Mac is not handled.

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

A Wispr Flow paste has a signature inside the VM:

1. Wispr Flow puts the dictation on the Mac clipboard,
2. presses `Cmd+V`, which arrives as a **bare `v`** (no Ctrl, Alt or Super held),
3. then puts your **old clipboard back**, about half a second later.

The watcher does nothing until a bare `v` arrives. Then it reads the clipboard
text, and reads it again a few times over the next 2 seconds. If the text
changes, that was Wispr Flow putting the old clipboard back, so the watcher:

1. sends `BackSpace` to erase the stray `v`, then
2. types the text from when the `v` arrived (the dictation) into the focused
   window with `xdotool`.

Anything else does nothing:

- A `v` you type normally doesn't trigger it, because the clipboard doesn't
  change straight afterwards.
- Copying something on the Mac doesn't trigger it, because nothing is checked
  until a `v` arrives.
- `Cmd+V` from the Mac leaves the stray `v`: nothing puts the old clipboard
  back afterwards, so it doesn't look like a dictation.
- Copies made *inside* the VM are ignored. The watcher only acts when xrdp's
  clipboard window owns the clipboard. It recognises that window by its
  `XRDP_GET_TIME_ATOM` property.
- Keys typed by the watcher itself come from the X server's XTEST device and are ignored.

### Implementation notes

- **Checked only after a `v`.** Nothing is fetched between `v`s. Each fetch is
  a round trip to the Mac, and earlier versions that fetched the clipboard
  10 times a second seemed to overload the Mac RDP client (suspected, not
  proven): Mac clipboard changes reached the VM late, and its clipboard link
  could stop answering until the RDP window was reconnected.
- **Why not a timestamp?** xrdp's clipboard `TIMESTAMP` would be cheaper, but
  it only changes when xrdp takes the clipboard over, for example after a
  reconnect, not for each new Mac clipboard.
- **Ask for `UTF8_STRING` directly.** xrdp doesn't offer the format GTK's
  `request_text` tries first, so that would cost an extra round trip to the
  Mac. A request that never gets an answer is dropped after 2 seconds.
- **Keys: `xinput test-xi2 --root`.** This reports raw key events from every
  window, whichever has focus. The watcher tracks held modifier keys from those
  events to tell a bare `v` from a shortcut.
- **One key listener at a time.** The X server allows only one client to hold
  the root listener `xinput` uses. The watcher has its `xinput` child killed
  whenever the watcher exits (`PR_SET_PDEATHSIG`), so a leftover can't block the
  next start. If `xinput` exits, the watcher restarts it. It gives up only after
  10 failures in a row within seconds of starting.

## Limitations

- **Copying inside the VM breaks dictation until you recover it.** After any
  app inside the VM puts something on the clipboard, the Mac RDP client stops
  sending Mac clipboard changes to the VM, including Wispr Flow's. Dictating
  then leaves a stray `v`. To recover, try these in order:
  1. Press `Cmd+C` on any text in a Mac app, then click back into the RDP
     window.
  2. Quit the Mac RDP app completely (`Cmd+Q` in Windows App), reopen it and
     connect again. Your session on the VM keeps running.

  Disconnecting and reconnecting the RDP window is not always enough: the
  Mac RDP app's clipboard link can get stuck so that it stops answering at
  all, and only restarting the app clears it.
  - **Claude Code users:** turn off **Copy on select** in `/config`. Otherwise
    every highlight copies to the VM clipboard and triggers this.
- **Text is typed, not pasted.** It starts about half a second after the
  dictation, once Wispr Flow puts the old clipboard back, and long dictations
  take a moment (about 250 characters per second).
- **Unwanted paste:** if the Mac clipboard changes within 2 seconds after you
  type a `v` in the VM, the clipboard text from before the change gets typed.
- **Stray BackSpace:** if nothing editable is focused when you dictate, the
  BackSpace is still sent. In some apps that can mean "go back".
- **Tested setup:** xrdp with an X11 desktop (XFCE on Ubuntu 24.04) and a Mac
  RDP client. It won't work on Wayland.

## Out of scope

This tool covers dictation only. Regular copy and paste between the Mac and
the VM, including `Cmd+V` from the Mac, will be a separate solution.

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
when the watcher starts and how many characters each paste typed (never the
text itself).

- **Dictating leaves a stray `v` and nothing in the log:** check that the
  watcher is running (`pgrep -af rdp-wispr-flow-auto-paste`). If it is,
  something inside the VM probably owns the clipboard (see Limitations). Press
  `Cmd+C` on any text in a Mac app. If that doesn't help, the Mac RDP app's
  clipboard link has probably stopped answering: quit the app completely
  (`Cmd+Q`), reopen it and reconnect.
- **"xinput exited, restarting" repeating:** another `xinput test-xi2 --root`
  is holding the key listener. Find it with `pgrep -af "xinput test-xi2"` and stop it.
- **"xdotool is not installed":** install it with `sudo apt install xdotool`.
