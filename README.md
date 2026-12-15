# RDP Mac-Linux Clipboard with Wispr Flow

Makes [Wispr Flow](https://wisprflow.ai) dictation, `Cmd+C` and `Cmd+V` work
when you're typing into a Linux desktop over RDP from a Mac, without using the
RDP app's clipboard sharing.

It has two parts:

- **The watcher** (`rdp-mac-linux-clipboard.py`) runs in the Linux RDP session.
  It reads the keyboard, and types dictations and pasted text.
- **The Mac helper** (`mac/`) runs on the Mac. It connects to the watcher over
  SSH and carries clipboard text in both directions.

## The problem

Wispr Flow inserts dictated text by putting it on the Mac clipboard and then
pressing `Cmd+V` for you. Inside an RDP session that goes wrong:

1. **Wispr Flow can't see a text box.** From the Mac's point of view, the RDP
   window is just a picture of a remote screen.
2. **Wispr Flow's `Cmd` key is dropped.** The Linux desktop receives a stray
   letter `v`, and nothing is pasted.
3. **The RDP app's clipboard sharing is unreliable.** It is meant to copy the
   Mac clipboard into the session, but:
   - after anything is copied inside the VM, it stops sending Mac clipboard
     changes until you copy something on the Mac and switch back, or reconnect;
   - sometimes it stops answering altogether, and only quitting and reopening
     the RDP app (Windows App) brings it back.

So this tool doesn't use the RDP app's clipboard sharing at all.

## How it works

The Mac helper watches the Mac clipboard and sends every change to the watcher
over SSH. Text you copy in the VM goes back the same way and lands on the Mac
clipboard. The Linux clipboard isn't involved in either direction.

The watcher acts on three keys:

| You press | The VM receives | The watcher |
|---|---|---|
| `Cmd+C` | Super+`c` | sends the selected text to the Mac clipboard |
| `Cmd+V` | Super+`v` | types the Mac clipboard text |
| Wispr Flow dictation | a bare `v` | types the dictation in place of the `v` |

- **Dictation.** Wispr Flow's `Cmd+V` arrives as a bare `v`, with no `Cmd`.
  When a bare `v` arrives within a second of a Mac clipboard change, that was
  a dictation: the watcher erases the `v` and types the new clipboard text.
  Wispr Flow then puts your old clipboard back. The watcher ignores Mac
  clipboard changes for 1.5 seconds after a dictation, so that doesn't count
  as another one.
- **A `v` you type** doesn't trigger anything, because no Mac clipboard change
  comes with it.
- **`Cmd+C` copies the selection** made with the mouse (the X "primary"
  selection). In Claude Code, hold `Shift` while you drag, so the terminal
  selects the text instead of Claude Code.
- **No stray letters.** The watcher claims Super+`c` and Super+`v` with an X
  key grab, so the app under the cursor never sees them. `Cmd+V` types its
  text when you release the `v`, after the grab ends.
- **Text you copy with `Cmd+C`** comes back from the Mac as a clipboard
  change. The watcher recognises it, so it never counts as a dictation.

### Without the Mac helper

If the Mac helper isn't connected, `Cmd+C` and `Cmd+V` do nothing, and
dictation falls back to the RDP app's clipboard sharing, if that's on. After a
bare `v`, the watcher reads the clipboard, then reads it again a few times over
the next 2 seconds. If the text changes, Wispr Flow has put the old clipboard
back, so the first text was a dictation.

### Implementation notes

- **The connection.** The watcher listens on a Unix socket,
  `~/.local/state/rdp-mac-clipboard.sock`, usable only by you. The Mac helper
  runs `ssh <vm> socat STDIO UNIX-CONNECT:<socket>`, so one SSH connection
  carries both directions. Lines from the Mac are
  `CLIP <change count> <base64 text>` and `PING`. Lines to the Mac are
  `COPY <base64 text>`.
- **The Mac helper checks the clipboard locally.** macOS counts every
  clipboard change (`NSPasteboard.changeCount`). The helper checks that number
  10 times a second, which never touches the network, and reads and sends the
  text only when it changed. It's JavaScript for Automation (`osascript`), so
  nothing needs installing on the Mac.
- **Reconnecting.** The helper sends `PING` every 5 seconds. When the SSH
  connection has died, that write fails and the helper exits. launchd starts it
  again, so it reconnects by itself after sleep, a network change, or a watcher
  restart, within about 20 seconds.
- **Keys: `xinput test-xi2 --root`.** This reports raw key events from every
  window, whichever has focus, and even during the watcher's own key grab. The
  watcher tracks held modifier keys from those events. xrdp's keyboard uses its
  own keycodes: Super (the Mac's `Cmd`) is 115, right Ctrl 109, right Alt 113.
- **One key listener at a time.** The X server allows only one client to hold
  the root listener `xinput` uses, so dictation, `Cmd+C` and `Cmd+V` live in
  one watcher. Its `xinput` child is killed whenever the watcher exits
  (`PR_SET_PDEATHSIG`), so a leftover can't block the next start. If `xinput`
  exits, the watcher restarts it. It gives up only after 10 failures in a row
  within seconds of starting.
- **The fallback doesn't poll.** Each read of the RDP clipboard is a round trip
  to the Mac, so the fallback reads it only after a bare `v`. An earlier
  version read it 10 times a second, which seemed to make the RDP app's
  clipboard sharing worse.

## Limitations

- **Text is typed, not pasted.** Long text takes a moment (about 250
  characters per second).
- **`Cmd+C` copies only text selected with the mouse** in the VM. Apps' own
  copy commands (such as `Ctrl+Shift+C`, or Claude Code's `/copy`) use the
  Linux clipboard, which stays inside the VM once the RDP app's clipboard
  sharing is off.
- **Unwanted paste:** if the Mac clipboard changes within a second of you
  typing a `v` in the VM, the new clipboard text gets typed.
- **Stray BackSpace:** if nothing editable is focused when you dictate, the
  BackSpace is still sent. In some apps that can mean "go back".
- **Tested setup:** xrdp with an X11 desktop (XFCE on Ubuntu 24.04), and
  Windows App on a Mac. It won't work on Wayland.

## Requirements

On the VM:

- An xrdp session on X11
- `python3` with GTK 3 bindings (`python3-gi`, preinstalled on most desktops)
- `xinput` and `xprop` (usually preinstalled)
- `xdotool` and `socat`: `sudo apt install xdotool socat`

On the Mac:

- SSH access to the VM with a key, so `ssh <vm>` logs in without a password

## Install

**1. On the VM**, in this folder:

```sh
./install.sh
```

This adds a login auto-start entry
(`~/.config/autostart/rdp-mac-linux-clipboard.desktop`) that runs the watcher
from this folder, then starts the watcher, replacing any copy already running.

**2. On the Mac**, copy the `mac` folder over and run its installer with the
address you use for `ssh`:

```sh
scp -r <vm>:<path to this folder>/mac ~/rdp-mac-clipboard-setup
~/rdp-mac-clipboard-setup/install.sh <vm>
```

The installer checks that it can reach the watcher, copies the helper to
`~/Library/Application Support/RDPMacClipboard`, and starts it as a login agent
(`~/Library/LaunchAgents/local.rdp-mac-clipboard.plist`). After changing the
files in `mac/`, run the installer again to update the copy.

If macOS asks whether `osascript` may read the clipboard, allow it: that's the
helper.

**3. Turn off clipboard sharing** for this PC in Windows App (in the PC's
settings, under devices). The tool doesn't need it, and with it off, nothing
copied in the VM can disturb the Mac clipboard. Leave it on only if you want
the dictation fallback for when the Mac helper isn't connected.

## Uninstall

**On the Mac:**

```sh
~/rdp-mac-clipboard-setup/install.sh --uninstall
```

This stops the helper, removes its login agent and its copy in
`~/Library/Application Support/RDPMacClipboard`. Its log,
`~/Library/Logs/rdp-mac-clipboard.log`, is kept. Delete it and the
`~/rdp-mac-clipboard-setup` folder by hand if you like.

If the `~/rdp-mac-clipboard-setup` folder is gone, uninstall by hand:

```sh
launchctl bootout "gui/$(id -u)/local.rdp-mac-clipboard"
rm ~/Library/LaunchAgents/local.rdp-mac-clipboard.plist
rm -r ~/Library/Application\ Support/RDPMacClipboard
```

**On the VM**, in this folder:

```sh
./install.sh --uninstall
```

This stops the watcher, removes its login auto-start entry and its socket. Its
log, `~/.local/state/rdp-mac-linux-clipboard.log`, is kept.

**In Windows App**, turn clipboard sharing for this PC back on if you want the
RDP app to share the clipboard again.

## Troubleshooting

The watcher's log is at `~/.local/state/rdp-mac-linux-clipboard.log`. It
records starts, the Mac helper connecting and disconnecting, and how many
characters each paste or copy moved, never the text itself. The Mac helper's
log is at `~/Library/Logs/rdp-mac-clipboard.log`.

For more detail, start the watcher with `RDP_CLIPBOARD_DEBUG=1`. It then also
logs each `v` with the other keys held, and each clipboard change (lengths
only).

- **Nothing happens on `Cmd+C`, `Cmd+V` or dictation:** check that the watcher
  is running (`pgrep -af rdp-mac-linux-clipboard`) and that the log's last
  connection line says "Mac helper connected". If not, see the Mac helper's
  log. After a watcher restart, give the Mac helper about 20 seconds to
  reconnect.
- **"X error (a key grab may be taken)":** another program already uses
  Super+`c` or Super+`v`, for example a desktop shortcut. `Cmd+C` and `Cmd+V`
  may then also type a stray letter.
- **"xinput exited, restarting" repeating:** another `xinput test-xi2 --root`
  is holding the key listener. Find it with `pgrep -af "xinput test-xi2"` and
  stop it.
- **"xdotool is not installed":** install it with `sudo apt install xdotool`.

## History

This started as *RDP Wispr Flow Auto Paste*, which handled dictation only, by
reading the RDP app's shared clipboard. That clipboard proved too unreliable,
so dictation, `Cmd+C` and `Cmd+V` now go through the Mac helper instead.
