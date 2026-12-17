#!/bin/sh
# Install Termux:Widget shortcuts for claude-termux-notify into ~/.shortcuts/tasks/
# (background tasks: tapping one switches the mode or restarts the bridge).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
bridge="$here/tnotify-bridge.py"
tasks="$HOME/.shortcuts/tasks"
shebang="#!/data/data/com.termux/files/usr/bin/sh"
mkdir -p "$tasks"
chmod 700 "$HOME/.shortcuts" "$tasks"

mode_widget() { # file mode label
  cat > "$tasks/$1" <<EOF
$shebang
# claude-termux-notify: switch to $3 mode
PATH="\$PATH:/data/data/com.termux/files/usr/bin"
d="\${TNOTIFY_CONFIG_DIR:-\$HOME/.config/tnotify}"
mkdir -p "\$d"
printf '%s\\n' $2 > "\$d/mode.tmp" && mv "\$d/mode.tmp" "\$d/mode"
termux-toast "Claude: $3" 2>/dev/null || true
EOF
  chmod 700 "$tasks/$1"
}

mode_widget "Claude · At desk" desk "At desk"
mode_widget "Claude · Away" away "Away"
mode_widget "Claude · Silent" silent "Silent"

cat > "$tasks/Claude · Restart bridge" <<EOF
$shebang
# claude-termux-notify: restart the bridge
PATH="\$PATH:/data/data/com.termux/files/usr/bin"
pkill -f "tnotify-bridge.py" 2>/dev/null || true
sleep 1
d="\${TNOTIFY_CONFIG_DIR:-\$HOME/.config/tnotify}"
mkdir -p "\$d"
python3 "$bridge" >> "\$d/bridge.log" 2>&1 &
termux-toast "Claude bridge restarted" 2>/dev/null || true
EOF
chmod 700 "$tasks/Claude · Restart bridge"

echo "Installed widgets in $tasks. Add the Termux:Widget widget to your home screen (or tap its refresh button)."
