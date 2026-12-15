#!/bin/sh
# Install the RDP Mac-Linux clipboard watcher: auto-start at login, and
# (re)start it now. The Mac helper is installed separately: see mac/install.sh.
# Uninstall: ./install.sh --uninstall
set -e

DIR=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$DIR/rdp-mac-linux-clipboard.py"
AUTOSTART="$HOME/.config/autostart/rdp-mac-linux-clipboard.desktop"
# Earlier name of this tool: its auto-start entry is replaced.
OLD_AUTOSTART="$HOME/.config/autostart/rdp-wispr-flow-auto-paste.desktop"
RUNNING='^/usr/bin/python3 .*/rdp-(mac-linux-clipboard|wispr-flow-auto-paste)\.py$'

if [ "${1:-}" = "--uninstall" ]; then
    pkill -f "$RUNNING" && echo "Stopped the watcher." || true
    rm -f "$AUTOSTART" "$OLD_AUTOSTART" "$HOME/.local/state/rdp-mac-clipboard.sock"
    echo "Uninstalled: the watcher won't start at login."
    echo "Its log is kept: ~/.local/state/rdp-mac-linux-clipboard.log"
    exit 0
fi

command -v xdotool >/dev/null || echo "Warning: xdotool is missing. Install it with: sudo apt install xdotool"
command -v socat >/dev/null || echo "Warning: socat is missing (the Mac helper needs it). Install it with: sudo apt install socat"

mkdir -p "$(dirname "$AUTOSTART")"
rm -f "$OLD_AUTOSTART"
cat > "$AUTOSTART" <<EOF
[Desktop Entry]
Type=Application
Name=RDP Mac-Linux Clipboard
Comment=Wispr Flow dictation, and Cmd+C / Cmd+V with the Mac clipboard, in this RDP session
Exec=/usr/bin/python3 "$SCRIPT"
X-GNOME-Autostart-enabled=true
Hidden=false
EOF
echo "Auto-start entry written: $AUTOSTART"

# Only one watcher may run (one key listener, one socket): stop any running
# copy, including one under the old name, then start this one.
if pkill -f "$RUNNING"; then
    echo "Stopped the running watcher."
    sleep 1
fi
setsid nohup /usr/bin/python3 "$SCRIPT" >/dev/null 2>&1 </dev/null &
echo "Started."
