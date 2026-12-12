#!/bin/sh
# Install RDP Wispr Flow Auto Paste: auto-start at login, and start it now.
set -e

DIR=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$DIR/rdp-wispr-flow-auto-paste.py"
AUTOSTART="$HOME/.config/autostart/rdp-wispr-flow-auto-paste.desktop"

command -v xdotool >/dev/null || echo "Warning: xdotool is missing. Install it with: sudo apt install xdotool"

mkdir -p "$(dirname "$AUTOSTART")"
cat > "$AUTOSTART" <<EOF
[Desktop Entry]
Type=Application
Name=RDP Wispr Flow Auto Paste
Comment=Types Mac clipboard text when Wispr Flow or Cmd+V pastes into this RDP session
Exec=/usr/bin/python3 "$SCRIPT"
X-GNOME-Autostart-enabled=true
Hidden=false
EOF
echo "Auto-start entry written: $AUTOSTART"

if pgrep -f "rdp-wispr-flow-auto-paste.py" >/dev/null; then
    echo "Already running."
else
    setsid nohup /usr/bin/python3 "$SCRIPT" >/dev/null 2>&1 </dev/null &
    echo "Started."
fi
