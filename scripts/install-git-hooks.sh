#!/bin/sh
# Install the secret-scanning pre-commit hook.
# usage: sh scripts/install-git-hooks.sh [REPO_DIR]   (default: this repository)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "${1:-$here/..}" && pwd)
hooks=$(git -C "$repo" rev-parse --git-path hooks)
case "$hooks" in /*) ;; *) hooks="$repo/$hooks" ;; esac
mkdir -p "$hooks"
sh_path=$(command -v sh)
py=$(command -v python3)
cat > "$hooks/pre-commit" <<EOF
#!$sh_path
# Installed by claude-termux-notify: block commits that contain secrets.
exec "$py" "$here/check_secrets.py" --staged
EOF
chmod +x "$hooks/pre-commit"
echo "installed $hooks/pre-commit"
