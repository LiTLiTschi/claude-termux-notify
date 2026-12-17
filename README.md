# claude-termux-notify

A Claude Code plugin that talks to your Android phone through
[Termux:API](https://wiki.termux.com/wiki/Termux:API):

- **Hooks:** a notification when Claude finishes a turn, needs input, or asks a question. Notify only, never blocks.
- **Skill + `tnotify` CLI:** Claude can notify you, ask you something and get your reply, or show a `termux-dialog`.
- **Three transports:** localhost, remote IP, or a reverse SSH tunnel opened from the phone.

```
Claude Code ──HTTP + token──▶ tnotify-bridge.py (phone, :7878) ──▶ termux-notification / termux-dialog
     ▲                                     │
     └────── reply ◀── curl 127.0.0.1 ◀────┘  (notification buttons)
```

## Phone setup (Termux)

1. Install the **Termux:API** app (from the same source as Termux: F-Droid or GitHub), then:
   ```bash
   pkg install termux-api python curl
   git clone https://github.com/LiTLiTschi/claude-termux-notify `/claude-termux-notify
   ```
2. Start the bridge. The first start generates a token in ``/.config/tnotify/token`:
   ```bash
   python3 `/claude-termux-notify/bridge/tnotify-bridge.py &          # localhost only
   python3 `/claude-termux-notify/bridge/tnotify-bridge.py --print-token
   ```
   To start it automatically, add the first line to ``/.bashrc`, or use the
   [termux-services](https://wiki.termux.com/wiki/Termux-services) unit in `bridge/sv/`.

The bridge uses the Python standard library only. When idle it just waits in `accept()`, with no
polling and no wakelock. If Android pauses Termux in Doze, requests wait until the phone wakes up.
`termux-wake-lock` prevents that, but it costs battery.

> **Replace old `nc` + `eval` bridges.** A loop like `CMD=$(nc -l -p 7878); eval "$CMD"` listens
> on every interface and runs whatever anyone sends it. Remove it from ``/.bashrc` and kill it
> before starting this bridge, which also uses port 7878.

## Claude side

```
/plugin marketplace add LiTLiTschi/claude-termux-notify
/plugin install claude-termux-notify@claude-termux-notify
```
Optionally put the CLI on PATH: `ln -s <plugin dir>/bin/tnotify `/.local/bin/tnotify`.

Configure in ``/.config/tnotify/config`, or with environment variables of the same name:
```
TNOTIFY_URL=http://127.0.0.1:7878
TNOTIFY_TOKEN=<token from the phone>
```
When Claude runs on the phone itself, no config is needed, because the client reads the same token file.

### Transport modes

| Mode | Phone | Claude host |
|---|---|---|
| localhost | `tnotify-bridge.py` | defaults |
| remote IP | `tnotify-bridge.py --host 0.0.0.0` | `TNOTIFY_URL=http://<phone-ip>:7878` |
| reverse SSH | bridge **and** `bridge/tnotify-tunnel.sh user@server` | `TNOTIFY_URL=http://127.0.0.1:7878` |

Remote-IP mode is plain HTTP, so use it only on a trusted LAN or VPN such as Tailscale. Reverse SSH
encrypts the traffic and needs no open port on the phone. The tunnel script reconnects with backoff
and sends a keepalive every 60 s. It needs key-based SSH login (`BatchMode=yes`). Use
`TNOTIFY_REMOTE_PORT` if 7878 is taken on the server.

To check it works, run `tnotify health`, then `tnotify ask "Hello?"`.

## CLI

```
tnotify health
tnotify notify "Build passed" [-t Title] [-i id] [--priority high] [--sound] [--vibrate]
tnotify ask "Which branch?" [--timeout 600]         # prints reply / (dismissed) / (timeout)
tnotify dialog confirm "Deploy?"                    # yes / no / (cancelled) / (timeout)
tnotify dialog radio "Env" --values dev,staging,prod
tnotify toast "hi" | vibrate [-d ms] | remove <id>
```
Exit code 2 means the bridge is unreachable or rejected the token.

## Hooks

| Event | Notification |
|---|---|
| `Stop` | ✅ Claude done · *project*, plus the first line of the last reply |
| `Notification` (except `idle_prompt`) | ⏳ Claude needs input · *project* |
| `PreToolUse` for `AskUserQuestion` | ❓ Claude asks · *project*, plus the question |

Each project reuses one notification ID, so a new notification replaces the old one. Hooks time out
after 3 s and fail silently. Set `TNOTIFY_HOOKS=0` to disable them.

## Bridge API

Every request needs `Authorization: Bearer <token>`, and bodies are JSON:
`GET /health`, `POST /notify {title,content,id?,priority?,sound?,vibrate?}`,
`POST /ask {title,content,id?,timeout?}`, `POST /dialog {widget,title,hint?,values?,multiline?,timeout?}`,
`POST /toast {text}`, `POST /vibrate {duration_ms}`, `POST /remove {id}`.
Commands run as argument lists, never through a shell. `/notify`, `/toast`, `/vibrate` and `/remove` answer `202` at once and call Termux:API in the background, because a Termux:API call can take several seconds. Notification buttons reply through
`/_reply/<id>` with a one-time nonce, so the token never appears in notification actions.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
