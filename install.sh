#!/usr/bin/env bash
# claude-termux-notify installer for Termux.
#   curl -fsSL https://raw.githubusercontent.com/LiTLiTschi/claude-termux-notify/main/install.sh | bash
# Options: --yes (accept all defaults, no prompts)
# Env: TNOTIFY_DIR (clone target, default ~/claude-termux-notify), TNOTIFY_VENV (default ~/.venv)
set -u

# Everything runs inside main(), which is called on the last line: with `curl | bash`
# bash then has read the whole script before any command can consume stdin.
main() {
REPO_URL="https://github.com/LiTLiTschi/claude-termux-notify"
MARK_START="# >>> claude-termux-notify >>>"
MARK_END="# <<< claude-termux-notify <<<"
ASSUME_YES=0
[ "${1:-}" = "--yes" ] && ASSUME_YES=1

say() { printf '\033[1;33m==>\033[0m %s\n' "$*"; }
ok() { printf '    %s\n' "$*"; }

# Prompts read from TNOTIFY_INPUT (tests), else /dev/tty (works with curl | bash), else defaults.
HAVE_INPUT=0
if [ "$ASSUME_YES" = 0 ]; then
  if [ -n "${TNOTIFY_INPUT:-}" ]; then
    exec 3<"$TNOTIFY_INPUT" && HAVE_INPUT=1
  elif { exec 3</dev/tty; } 2>/dev/null; then
    HAVE_INPUT=1
  fi
fi

ask() { # ask "question" default(y|n) -> 0 for yes
  local q="$1" def="$2" hint ans=""
  [ "$def" = y ] && hint="[Y/n]" || hint="[y/N]"
  if [ "$HAVE_INPUT" = 1 ]; then
    printf '\033[1m?\033[0m %s %s ' "$q" "$hint"
    IFS= read -r ans <&3 || ans=""
    [ -t 3 ] || echo "$ans"
  else
    printf '\033[1m?\033[0m %s %s (default)\n' "$q" "$hint"
  fi
  ans=$(printf '%s' "${ans:-$def}" | tr 'A-Z' 'a-z')
  case "$ans" in y|yes|j|ja) return 0 ;; *) return 1 ;; esac
}

# --- 1. packages --------------------------------------------------------------
say "claude-termux-notify installer"
missing=""
for p in termux-api python curl git; do
  dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"
done
missing="${missing# }"
if [ -z "$missing" ]; then
  ok "packages already installed: termux-api python curl git"
elif ask "Install missing Termux packages ($missing)?" y; then
  # stdin from /dev/null and keep existing config files: never prompt, never eat the script
  pkg install -y $missing </dev/null -o Dpkg::Options::=--force-confold 2>&1 \
    || pkg install -y $missing </dev/null
fi
ok "Also install the Termux:API and Termux:GUI apps (same source as Termux: F-Droid or GitHub)."

# --- 2. get the code ----------------------------------------------------------
src="${BASH_SOURCE[0]:-}"
if [ -n "$src" ] && [ -f "$(dirname "$src")/bridge/tnotify-bridge.py" ]; then
  DIR=$(cd "$(dirname "$src")" && pwd)
else
  DIR="${TNOTIFY_DIR:-$HOME/claude-termux-notify}"
  if [ -d "$DIR/.git" ]; then
    say "Updating $DIR"; git -C "$DIR" pull --ff-only || ok "update failed; using existing checkout"
  else
    say "Cloning into $DIR"; git clone --depth 1 "$REPO_URL" "$DIR" </dev/null || { echo "clone failed" >&2; exit 1; }
  fi
fi
BRIDGE="$DIR/bridge/tnotify-bridge.py"
ok "code: $DIR"

# --- 3. native popups ---------------------------------------------------------
VENV="${TNOTIFY_VENV:-$HOME/.venv}"
if [ -x "$VENV/bin/python3" ] && "$VENV/bin/python3" -c "import termuxgui" </dev/null >/dev/null 2>&1; then
  ok "native popups: termuxgui already installed in $VENV"
elif ask "Enable native popups (Python venv $VENV with termuxgui)?" y; then
  [ -x "$VENV/bin/python3" ] || python3 -m venv "$VENV" </dev/null
  if "$VENV/bin/python3" -m pip --version >/dev/null 2>&1; then
    "$VENV/bin/python3" -m pip install --upgrade termuxgui </dev/null || ok "pip install failed; popups fall back to termux-dialog"
  elif command -v uv >/dev/null 2>&1; then
    uv pip install --python "$VENV/bin/python3" --upgrade termuxgui </dev/null || ok "uv install failed; popups fall back to termux-dialog"
  else
    ok "no pip in $VENV and no uv; install termuxgui yourself (popups fall back to termux-dialog)"
  fi
fi

# --- 4. old insecure nc bridge ------------------------------------------------
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  [ -f "$rc" ] || continue
  if grep -Eq '^[^#]*termux-api-bridge\.sh' "$rc"; then
    if ask "Disable the old nc/eval bridge (termux-api-bridge.sh) in $(basename "$rc")? It runs anything sent to port 7878." y; then
      sed -i -E 's/^([^#]*termux-api-bridge\.sh.*)$/# \1/' "$rc"
      pkill -f termux-api-bridge.sh 2>/dev/null || true
      pkill -f "nc -l -p 7878" 2>/dev/null || true
      ok "commented out in $rc"
    fi
  fi
done

# --- 5. autostart -------------------------------------------------------------
block() {
  cat <<EOF
$MARK_START
if ! pgrep -f "tnotify-bridge.py" >/dev/null 2>&1; then
  mkdir -p "\$HOME/.config/tnotify"
  (python3 "$BRIDGE" >> "\$HOME/.config/tnotify/bridge.log" 2>&1 &)
fi
$MARK_END
EOF
}
install_block() { # rc file
  local rc="$1" tmp
  tmp=$(mktemp)
  [ -f "$rc" ] && awk -v s="$MARK_START" -v e="$MARK_END" '$0==s{skip=1} !skip{print} $0==e{skip=0}' "$rc" > "$tmp"
  block >> "$tmp"
  cat "$tmp" > "$rc" && rm -f "$tmp"
  ok "autostart added to $rc"
}
# Login shell: Termux sets it with chsh as the link ~/.termux/shell, else $SHELL.
login_shell=""
[ -L "$HOME/.termux/shell" ] && login_shell=$(readlink "$HOME/.termux/shell")
[ -n "$login_shell" ] || login_shell="${SHELL:-bash}"
login_shell=$(basename "$login_shell")
ok "login shell: $login_shell"
case "$login_shell" in
  bash) rc="$HOME/.bashrc" ;;
  zsh) rc="${ZDOTDIR:-$HOME}/.zshrc" ;;
  *) rc="" ;;
esac
if [ -z "$rc" ]; then
  ok "no automatic autostart for $login_shell; add this to its startup file yourself:"
  ok "  pgrep -f tnotify-bridge.py >/dev/null || python3 $BRIDGE >> ~/.config/tnotify/bridge.log 2>&1 &"
elif ask "Start the bridge automatically from $(basename "$rc")?" y; then
  install_block "$rc"
  if awk -v s="$MARK_START" -v e="$MARK_END" '$0==s{skip=1} !skip && /tnotify-bridge\.py/ && !/^[[:space:]]*#/{f=1} $0==e{skip=0} END{exit !f}' "$rc"; then
    ok "note: $rc has another tnotify-bridge.py line outside the managed block; remove it to avoid starting twice."
  fi
fi

# --- 6. widgets ---------------------------------------------------------------
if ask "Install Termux:Widget buttons (At desk / Away / Silent / Restart bridge)?" y; then
  sh "$DIR/bridge/install-widgets.sh" </dev/null
fi

# --- 7. start -----------------------------------------------------------------
if ask "Start (or restart) the bridge now?" y; then
  if pgrep -f "tnotify-bridge.py" >/dev/null 2>&1; then
    pkill -f tnotify-bridge.py; sleep 1
  fi
  mkdir -p "$HOME/.config/tnotify"
  (python3 "$BRIDGE" </dev/null >> "$HOME/.config/tnotify/bridge.log" 2>&1 &)
  ok "bridge started; log: ~/.config/tnotify/bridge.log"
fi

# --- 8. next steps (Claude Code itself runs elsewhere) ----------------------
cat <<EOF

Phone side done.
Modes: /tdesk /taway /tsilent in Claude Code, or the widgets.   Check: python3 $DIR/bin/tnotify health

On the machine running Claude Code:
  /plugin marketplace add LiTLiTschi/claude-termux-notify
  /plugin install claude-termux-notify@claude-termux-notify
and create ~/.config/tnotify/config there with
  TNOTIFY_URL=http://127.0.0.1:7878        (reverse SSH: run bridge/tnotify-tunnel.sh user@server here)
  TNOTIFY_TOKEN=<output of: python3 $BRIDGE --print-token>
(Claude Code running on this phone itself needs no config.)
EOF

}

main "$@"
