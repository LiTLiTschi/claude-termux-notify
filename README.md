# claude-termux-notify

A Claude Code plugin that talks to you through your Android phone with
[Termux:API](https://github.com/termux/termux-api) and [Termux:GUI](https://github.com/termux/termux-gui):

- **Notifications** when Claude finishes or needs input.
- **AskUserQuestion answered on the phone**, as option buttons in a notification or as a native popup.
- **Popups** that show descriptions, preview text and **rendered HTML** (mockups, tables, diffs, diagrams). Claude is told to use it whenever it helps you decide.
- **Three modes:** `/tdesk` opens a popup right away, `/taway` sends a notification, `/tsilent` turns everything off. You can also switch them from Termux:Widget buttons.
- **Three ways to connect:** localhost, a remote IP, or a reverse SSH tunnel opened from the phone.

```
Claude Code ──hooks / tnotify──HTTP+token──▶ tnotify-bridge (phone :7878) ──▶ notification / Termux:GUI popup
     ▲                                              │
     └────────────── answer ◀───────────────────────┘
```

## Modes

| Mode | Questions from Claude | "Done / needs input" pings |
|---|---|---|
| **desk** (`/tdesk`) | A popup opens on the phone right away | yes |
| **away** (`/taway`, default) | A notification: up to 3 option buttons, `Other…` for typing; tap the text for the full popup | yes |
| **silent** (`/tsilent`) | Terminal only; all hooks off | no |

The mode is stored on the phone (``/.config/tnotify/mode`), so it also applies when Claude runs on a server.
If you tap **Terminal**, don't answer in time (10 min by default), or the phone can't be reached, the question shows in the terminal as usual.

A question's notification stays until the question is answered (on the phone or in the terminal), times out or is cancelled.
Tapping its text opens the popup but leaves the notification in place. If the popup can't open, a red toast says why:
tap the notification again to retry, or use its buttons.

## Phone setup (Termux)

One-liner: it checks what is already installed, asks y/n for every change, and adds autostart only to your login shell's config (`.bashrc` or `.zshrc`):
```bash
curl -fsSL https://raw.githubusercontent.com/LiTLiTschi/claude-termux-notify/main/install.sh | bash
```
It sets up the phone only; the plugin itself is installed in Claude Code on the machine that runs it (see below). Manual steps:


1. Install **Termux:API** and **Termux:GUI**, from the same source as Termux (F-Droid or GitHub). Optionally install **Termux:Widget** too. Then run:
   ```bash
   pkg install termux-api python curl
   python3 -m venv `/.venv && `/.venv/bin/pip install termuxgui   # native popups
   git clone https://github.com/LiTLiTschi/claude-termux-notify `/claude-termux-notify
   ```
2. Start the bridge. The first start creates a token in ``/.config/tnotify/token`:
   ```bash
   python3 `/claude-termux-notify/bridge/tnotify-bridge.py >> `/.config/tnotify/bridge.log 2>&1 &
   ```
   If the current Python lacks `termuxgui`, the bridge restarts itself with `$TNOTIFY_PYTHON` or ``/.venv/bin/python3`.
   Without `termuxgui`, tapping a plain notification falls back to `termux-dialog`, and desk mode behaves like away mode. Questions never use `termux-dialog`: when the popup cannot open, a red toast says so and the notification stays, so you can tap it again or use its buttons.
   To start it automatically, add that line to ``/.bashrc` inside an `if ! pgrep -f tnotify-bridge.py` check.
3. Optional widgets: run `sh `/claude-termux-notify/bridge/install-widgets.sh`, then add the Termux:Widget widget.
   This gives you **Claude · At desk / Away / Silent / Restart bridge** buttons.

**Battery:** when idle, the bridge waits in `accept()` and does nothing else: no polling and no wakelock. The one Termux:GUI connection is opened once at startup. That can take about 10 s on Termux 0.118, but after that popups appear in under a second.

> **Replace old `nc` + `eval` bridges.** A loop like `CMD=$(nc -l -p 7878); eval "$CMD"` runs whatever anyone sends it.

## Claude side

```
/plugin marketplace add LiTLiTschi/claude-termux-notify
/plugin install claude-termux-notify@claude-termux-notify
```
If Claude runs on the phone itself, there's nothing to configure. On another machine, create ``/.config/tnotify/config`
(or set environment variables with the same names):
```
TNOTIFY_URL=http://127.0.0.1:7878
TNOTIFY_TOKEN=<output of: python3 bridge/tnotify-bridge.py --print-token>
```

| Connection | Phone | Claude host |
|---|---|---|
| localhost | bridge | defaults |
| remote IP | bridge `--host 0.0.0.0` | `TNOTIFY_URL=http://<phone-ip>:7878` (trusted LAN/VPN only: plain HTTP) |
| reverse SSH | bridge + `bridge/tnotify-tunnel.sh user@server` | `TNOTIFY_URL=http://127.0.0.1:7878` |

## Updating

- **Phone:** `tnotify update` pulls the checkout `tnotify` runs from (fast-forward only; it stops if you have local
  changes) and restarts the bridge if it was running. `tnotify update --check` only shows the new commits.
  Make sure `$PREFIX/bin/tnotify` points into the checkout the bridge runs from (the installer links it).
- **Claude side:** `tnotify update` run from the plugin install refreshes the marketplace and runs
  `claude plugin update claude-termux-notify@claude-termux-notify`; or use `/plugin` in Claude Code. Restart Claude Code afterwards.

Updating from 0.3.0 or older (no `update` command yet): `git -C ~/claude-termux-notify pull && tnotify restart` once.

## Commands

**Slash commands:** `/tdesk`, `/taway`, `/tsilent`.

**`tnotify` CLI** (`bin/tnotify`; exit code 2 means the bridge can't be reached or rejected the token):

| Command | What it does |
|---|---|
| `tnotify health` | Check the bridge |
| `tnotify mode [desk\|away\|silent]` | Show or set the mode |
| `tnotify notify "text" [-t title] [--priority high] [--sound] [--vibrate]` | Status notification |
| `tnotify ask "question" [--timeout 600]` | Free-text answer |
| `tnotify choose "question" "Label=description" … [--multi] [--html "Label=card.html"]` | Pick an option; each `--html` file is rendered in the popup (inline CSS/SVG, no JS, ~360 px wide) |
| `tnotify dialog confirm\|text\|radio\|… "title" [--values a,b]` | Plain `termux-dialog` |
| `tnotify toast "text"` · `vibrate` · `remove <id>` | Helpers |

**On the phone** (the installer puts `tnotify` on PATH):

| Command | What it does |
|---|---|
| `tnotify config` | Interactive settings menu; also `config show` / `get KEY` / `set KEY VALUE` |
| `tnotify start` / `stop` / `restart` / `status` | Control the bridge and, with `connection reverse-ssh`, the tunnel |
| `tnotify update [--check]` | Update tnotify itself. In a git checkout: fast-forward from its upstream and restart a running bridge. As a Claude Code plugin: `claude plugin marketplace update` + `claude plugin update`. `--check` only looks |

Settings: `autostart` (on/off, edits your login shell's rc file), `connection` (local / lan / reverse-ssh), `server` (user@host),
`port`, `remote_port`, `vibrate` (off or a pattern like `200,100,200`: on, off, on, ... in ms; see below), `sound` (on/off),
`permission` (on/off: "Claude needs your permission" notifications), `popups` (on/off),
`idle` (when "done" is sent: `turn` = every turn, or any combination of `agents`, `shells`; a checkbox list in the menu),
`settle` (seconds Claude must stay quiet before "done" is sent, default `10`; `0` = at once),
`notes` (`popup` or `toast`, see below), `toast_duration` (seconds, default `5`), `debug` (`off` / `error` / `all`).
**Custom vibration:** Android 8+ ignores a notification's own vibration pattern, so with a pattern set the bridge posts notifications on its own channel `Claude-tnotify` and plays the pattern itself with `termux-vibrate` (a silent ringer stays silent). Turn vibration off for that channel once (Settings > Apps > Termux:API > Notifications > Claude-tnotify), otherwise the default buzz plays on top. Applies to "done" and question notifications. `vibrate off` changes nothing.
Example for a reverse SSH tunnel: `tnotify config set connection reverse-ssh; tnotify config set server liu@192.168.178.2; tnotify restart`.

**Popups or toasts** (`notes`, for plain notifications): with `popup` (default), tapping a notification opens its full
text in a Termux:GUI popup, or a `termux-dialog` when Termux:GUI is unavailable (that dialog always has No/Yes buttons;
they do nothing). With `toast`, the text is shown as a toast instead. Questions are not affected: they only ever use
the Termux:GUI popup, and keep their notification when it cannot open (see [Modes](#modes)).
Android toasts last only 2 s or 3.5 s, so a toast of `toast_duration` seconds is a row of them whose total is
the closest to that value but never shorter (5 → 3.5 + 2, 6 → 3 × 2, 7 → 2 × 3.5).

**Debug** (`debug`): `error` shows every bridge error as a red toast (popup failures and why, failed Termux:API
calls, channel problems); `all` also shows normal events (notification sent, question asked/answered, Termux:GUI
connected/disconnected). Everything is also written to the bridge log.

Lower-level scripts: `bridge/tnotify-bridge.py [--host] [--port] [--no-gui] [--print-token]`, `bridge/tnotify-tunnel.sh user@server`,
`bridge/install-widgets.sh`.

## Hooks

| Event | Behaviour (all are skipped in silent mode) |
|---|---|
| `PermissionRequest` for `AskUserQuestion` | Asks on the phone and fills in Claude's answers; otherwise the terminal dialog shows |
| `UserPromptSubmit` | Tells Claude the current mode and the `tnotify` commands; cancels a pending "done" and removes a shown one |
| `PreToolUse` / `PostToolUse` | Claude is busy again: removes this session's "done" / "needs input" notification. Guarded in the shell, so Python only starts while one is showing |
| `PostToolUse` for `AskUserQuestion` | The question was answered (e.g. in the terminal): the phone question is cancelled, its notification removed and its popup closed |
| `Stop` | ✅ Claude done · *project*, plus the first line of the reply. Sent only after Claude stayed quiet for `settle` seconds, and held back while background work selected by `idle` still runs |
| `SubagentStart` / `SubagentStop` | Local bookkeeping of running agents per session (for `idle agents`); never notifies |
| `Notification` (except idle) | ⏳ Claude needs input · *project*. Permission prompts are skipped with `permission off`, and always while an AskUserQuestion is being asked on the phone |

**What counts as idle** (`tnotify config set idle agents,shells` on the phone): with `agents`, "done" waits until no
background agent of that session is running; with `shells`, until no background shell started by Claude's Bash tool
is running (found by scanning Claude's child processes for shell snapshots, a heuristic that needs `/proc`).
When the background work ends, Claude gets a new turn, and that turn's Stop sends the notification. "Needs input" is never held back.

**Settle** (`tnotify config set settle 10`): a turn that ends is not idle if Claude starts the next one right away
(a background task reports back, a queued message, a Stop hook continues). So `Stop` only saves a pending "done"
and returns at once; a detached checker sends it after `settle` seconds unless, meanwhile, the transcript got a new
user/assistant entry, you submitted a prompt, a later `Stop` replaced it, or the phone went silent. Pending state
lives in `~/.cache/tnotify/pending/` (`TNOTIFY_STATE_DIR`); the `TNOTIFY_SETTLE` environment variable overrides the phone setting.

**Answered elsewhere:** if you answer a question in the terminal while the phone still shows it, the phone
notification and popup go away (via `PostToolUse`, or because the bridge notices the waiting hook's connection
closed). Likewise "done" and "needs input" disappear as soon as Claude works again (next prompt or tool call).

Set `TNOTIFY_HOOKS=0` to disable the hooks, and `TNOTIFY_QUESTION_TIMEOUT` (seconds) to change how long a question waits.

## Bridge API

Every request needs `Authorization: Bearer <token>`, with JSON bodies. Endpoints: `GET /health`, `GET|POST /mode`, `POST /notify`,
`POST /ask`, `POST /choose {questions:[{question, header, multiSelect, options:[{label, description, preview?, html?}]}], timeout, session?}`
→ `{status: answered|terminal|timeout|dismissed|cancelled, answers}`, plus `/dialog`, `/toast`, `/vibrate`, `/remove`
and `POST /cancel {session}` (cancels that session's open questions; a disconnected client cancels its own too).
Commands run as argument lists, never through a shell. Notification buttons reply through `/_reply` and `/_open`
with one-time nonces, so the token never appears in a notification.

## Development

```bash
sh scripts/install-git-hooks.sh          # pre-commit secret scan
python3 -m unittest discover -s tests    # full suite (also scans the repo for secrets)
```
Secrets stay in ``/.config/tnotify/` and never go in the repo: `scripts/check_secrets.py` blocks commits that contain tokens or keys.

## License

MIT
