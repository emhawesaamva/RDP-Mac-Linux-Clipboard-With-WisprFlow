#!/bin/bash
# Connect the Mac clipboard to the VM's RDP Mac-Linux Clipboard watcher.
# Usage: rdp-mac-clipboard.sh user@vm-host
#
# One SSH connection carries both directions:
#   Mac -> VM: clipwatch.js reports every Mac clipboard change
#   VM -> Mac: "COPY <base64>" lines, put on the Mac clipboard with pbcopy
# Run by launchd (see install.sh), which starts it again whenever it exits.
set -u
HOST="$1"
DIR="$(cd "$(dirname "$0")" && pwd)"
export LANG=en_US.UTF-8          # so pbcopy keeps accents and symbols

echo "$(date '+%F %T') connecting to $HOST" >&2
/usr/bin/osascript -l JavaScript "$DIR/clipwatch.js" \
  | /usr/bin/ssh -T -o BatchMode=yes -o ConnectTimeout=10 \
        -o ServerAliveInterval=15 -o ServerAliveCountMax=2 "$HOST" \
        'exec socat STDIO UNIX-CONNECT:"$HOME/.local/state/rdp-mac-clipboard.sock"' \
  | while IFS= read -r line; do
        case "$line" in
            "COPY "*) printf '%s' "${line#COPY }" | /usr/bin/base64 -D | /usr/bin/pbcopy ;;
        esac
    done
echo "$(date '+%F %T') disconnected" >&2
sleep 5                          # don't hammer the VM while it's unreachable
