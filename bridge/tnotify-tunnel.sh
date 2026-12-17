#!/data/data/com.termux/files/usr/bin/bash
# Keep a reverse SSH tunnel from the phone to a server open, so Claude Code on
# that server reaches the bridge at http://127.0.0.1:7878.
#
# usage: tnotify-tunnel.sh [ssh options...] user@server
#   env: TNOTIFY_PORT (local bridge port, default 7878)
#        TNOTIFY_REMOTE_PORT (port on the server, default = TNOTIFY_PORT)
set -u
PORT="${TNOTIFY_PORT:-7878}"
RPORT="${TNOTIFY_REMOTE_PORT:-$PORT}"
[ $# -ge 1 ] || { echo "usage: $0 [ssh options...] user@server" >&2; exit 64; }

delay=5
while true; do
  start=$(date +%s)
  echo "[tnotify-tunnel] connecting: -R $RPORT:127.0.0.1:$PORT $*" >&2
  ssh -N -T \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=60 -o ServerAliveCountMax=3 \
    -o BatchMode=yes -o ConnectTimeout=15 \
    -R "$RPORT:127.0.0.1:$PORT" "$@"
  rc=$?
  # Reset backoff if the tunnel was up for a while.
  [ $(( $(date +%s) - start )) -gt 120 ] && delay=5
  echo "[tnotify-tunnel] ssh exited ($rc); retrying in ${delay}s" >&2
  sleep "$delay"
  delay=$(( delay * 2 )); [ "$delay" -gt 300 ] && delay=300
done
