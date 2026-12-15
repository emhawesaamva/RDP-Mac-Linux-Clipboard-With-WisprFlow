#!/bin/bash
# Install the Mac clipboard helper as a login agent.
# Usage: ./install.sh user@vm-host      (the same address you ssh to)
#
# Copies clipwatch.js and rdp-mac-clipboard.sh to
# ~/Library/Application Support/RDPMacClipboard and starts them with launchd,
# now and at every login. Log: ~/Library/Logs/rdp-mac-clipboard.log
# Uninstall: ./install.sh --uninstall
set -eu
LABEL=local.rdp-mac-clipboard
DEST="$HOME/Library/Application Support/RDPMacClipboard"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/rdp-mac-clipboard.log"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$PLIST"
    rm -rf "$DEST"
    echo "Uninstalled."
    exit 0
fi

HOST="${1:?Usage: ./install.sh user@vm-host}"

echo "Checking SSH to $HOST ..."
if ! ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" \
        'test -S "$HOME/.local/state/rdp-mac-clipboard.sock" && command -v socat >/dev/null'; then
    echo "Couldn't confirm the VM side. Check that:"
    echo "  - 'ssh $HOST' logs in without asking for a password,"
    echo "  - the watcher is running on the VM (it creates ~/.local/state/rdp-mac-clipboard.sock),"
    echo "  - socat is installed on the VM (sudo apt install socat)."
    exit 1
fi

SRC="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$DEST" "$(dirname "$PLIST")" "$(dirname "$LOG")"
cp "$SRC/clipwatch.js" "$SRC/rdp-mac-clipboard.sh" "$DEST/"
chmod +x "$DEST/rdp-mac-clipboard.sh"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$DEST/rdp-mac-clipboard.sh</string>
        <string>$HOST</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>10</integer>
    <key>StandardErrorPath</key><string>$LOG</string>
    <key>StandardOutPath</key><string>$LOG</string>
</dict>
</plist>
EOF

launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed and started. Log: $LOG"
