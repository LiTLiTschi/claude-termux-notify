# claude-termux-notify — Design

Date: 2026-12-17

## Goal
Let Claude Code communicate with the user's Android phone through Termux:API:
push notifications when Claude needs input or finished a turn, and let Claude
ask questions and receive the answer. The phone is reachable via one of three
transports: localhost, a remote IP, or a reverse SSH tunnel opened from the phone.

## Components
| Path | Runs on | Purpose |
|---|---|---|
| `bridge/tnotify-bridge.py` | phone | stdlib-Python HTTP server, token auth, allow-listed Termux:API actions |
| `bridge/tnotify-tunnel.sh` | phone | keeps `ssh -R` reverse tunnel alive (reconnect loop, keepalives) |
| `bridge/sv/tnotify-bridge/run` | phone | optional termux-services (runit) service |
| `bin/tnotify` | Claude host | stdlib-Python client CLI |
| `hooks/notify-hook.py` + `hooks/hooks.json` | Claude host | notify-only hooks |
| `skills/termux-notify/SKILL.md` | Claude | when/how to use `tnotify` |

## Bridge protocol
- HTTP on `127.0.0.1:7878` by default (`--host`, `--port` to change).
- All endpoints except the internal reply callback require `Authorization: Bearer <token>`.
  Token: `$TNOTIFY_TOKEN` or `~/.config/tnotify/token` (generated 0600 on first start).
- Requests and responses are JSON. Commands are executed as argv lists, never via a shell.
- Endpoints (POST unless noted):
  - `GET /health` → `{"ok":true,"version":...}`
  - `/notify` `{title, content, id?, priority?, sound?, vibrate?}` → fire and forget
  - `/ask` `{title, content, id?, timeout?}` → notification with Reply / OK buttons; blocks until
    a button is tapped, the notification is swiped away, or `timeout` seconds (default 600) pass.
    Returns `{"ok":true,"reply":"...","status":"reply|dismissed|timeout"}`.
  - `/dialog` `{widget: confirm|text|radio|checkbox|spinner|date|time|counter, title, hint?, values?}` → runs
    `termux-dialog`, returns its parsed JSON.
  - `/toast` `{text}`, `/vibrate` `{duration_ms?}`, `/remove` `{id}`.
  - `/_reply/<rid>?k=<nonce>` — internal: notification button actions call it via `curl` on
    127.0.0.1. Authenticated by a per-request random nonce, so the main token never appears in
    notification actions. Only one port is ever needed.
- Fire-and-forget actions (notify, toast, vibrate, remove) reply `202 {"ok":true,"queued":true}` immediately and
  run Termux:API in a background thread (calls take 8–10 s on some devices); failures are logged by the bridge.
- Threaded server, no polling, no wakelock: idle cost is a blocked `accept()`.

## Transports
Client resolves `TNOTIFY_URL` / `TNOTIFY_TOKEN` from the environment, else from
`~/.config/tnotify/config` (KEY=VALUE), else defaults to `http://127.0.0.1:7878` and
`~/.config/tnotify/token`.
- localhost: Claude runs on the phone; defaults work.
- remote IP: bridge started with `--host 0.0.0.0`; client `TNOTIFY_URL=http://<phone-ip>:7878`.
- reverse SSH: phone runs `tnotify-tunnel.sh user@server` (`ssh -N -R 7878:127.0.0.1:7878`,
  `ServerAliveInterval=60`, exponential backoff reconnect); on the server the URL is localhost.

## Hooks (notify only, never block or decide)
| Event | Filter | Notification |
|---|---|---|
| `Stop` | — | "Claude done · <project>" + first line of `last_assistant_message` (falls back to transcript) |
| `Notification` | skip `idle_prompt` (duplicates Stop) | "Claude needs input · <project>" + message |
| `PreToolUse` | `AskUserQuestion` | "Claude asks · <project>" + first question |

Notification id is `claude-<project>` so new notifications replace older ones. Hook HTTP timeout
3 s; any failure exits 0 silently. `TNOTIFY_HOOKS=0` disables hooks.

## Error handling
Client exits 2 when the bridge is unreachable / unauthorized and prints a clear message.
Bridge returns `{"ok":false,"error":...}` with 4xx/5xx codes.

## Testing
`unittest` suite runs the real bridge on a random port with a fake command runner
(recording argv, simulating button presses by executing the button action with `sh`), and
exercises the client and hook script against it. Final manual end-to-end check on the device.

## Out of scope
Remote allow/deny of permission prompts (Claude runs in auto mode).
