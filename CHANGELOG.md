# Changelog

## 0.4.0 (2026-12-19)
- **`tnotify update [--check]`** updates tnotify itself. In a git checkout (the phone) it fetches, fast-forwards the current branch from its upstream (it refuses with local changes or a diverged branch), lists the new commits and restarts the bridge if it was running. Installed as a Claude Code plugin (the server), it runs `claude plugin marketplace update` and `claude plugin update`. `--check` only reports. `tnotify stop`/`restart` now also find a bridge started from another checkout (by the pid file).
- Fix: a question notification no longer disappears when you tap its text. Termux:API clears it on tap (even with `--ongoing`), so when the popup failed ("Answer with the notification buttons…") the buttons were already gone. The bridge now posts it again silently (`--alert-once`, same id) and removes it only once the question is answered, timed out or cancelled. Also fixed: `tnotify ask --id X` now removes notification `X` when done.
- Questions no longer fall back to `termux-dialog` when the Termux:GUI popup cannot open (also with `notes popup`): a red toast explains it and the notification stays, so you can tap it again to retry or answer with its buttons. Plain notifications still fall back to `termux-dialog`.
- Claude is now told, in the prompt context and the skill, to use HTML rendering (`choose --html`) whenever it might help: mockups, tables, diffs, diagrams, small charts.
- Fix: "Claude done" no longer stays held back after you interrupt a background agent. Claude Code sends no `SubagentStop` for an agent stopped with Esc, so with `idle` set to `agents` the session counted as busy until the 6 h expiry. An agent now stops counting when its own transcript ends with an interruption, or when the Claude process that started it has exited (quit, crash, `--resume`).

## 0.3.0 (2026-12-18)
- **Notifications go away when they are stale:** a question answered in the terminal is cancelled on the phone (new `POST /cancel {session}`, sent by a `PostToolUse` hook for `AskUserQuestion`; the bridge also cancels when the waiting client disconnects). "Done" / "needs input" are removed once Claude is busy again (`UserPromptSubmit`, `PreToolUse`, `PostToolUse`; shell-guarded so nothing runs while no notification is shown).
- **`settle` setting** (`tnotify config`, default 10 s): "Claude done" is sent only after Claude has stayed quiet that long, so a turn that is followed right away by another (background task results, queued messages) no longer notifies. The Stop hook defers to a detached checker and returns at once.
- **`notes` setting** (`popup` / `toast`): show a tapped notification's text as a toast instead of a popup; questions then use only the Termux:GUI popup, and a red error toast explains when it cannot open (no termux-dialog Yes/No fallback).
- **`toast_duration`** (seconds): toasts are chained from Android's 2 s / 3.5 s toasts, the closest total that is not shorter.
- **`debug` setting** (`off` / `error` / `all`): bridge errors (and with `all`, normal events) as toasts on the phone.
- Fix: a custom `vibrate` pattern now takes effect. Android 8+ ignores `--vibrate` on Termux:API's fixed notification channel, so the bridge posts on its own channel `Claude-tnotify` (created on first use) and plays the pattern with `termux-vibrate`. Mute that channel's own vibration once in Android settings (Termux:API > Notifications > Claude-tnotify); `tnotify config set vibrate` reminds you. Without channel support it falls back to `--vibrate`. `vibrate off` is unchanged.
- **`permission` setting** (`tnotify config set permission off`): turns off the "⏳ Claude needs your permission" notifications. Other notifications are unaffected.
- Fix: AskUserQuestion no longer also triggers a "Claude needs your permission" notification. Claude Code sends one a few seconds after the question starts, but the question is already on the phone.

## 0.2.0 (2026-12-17)
- **`idle` setting** (`tnotify config`, multi-select): hold "Claude done" while background **agents** and/or background **shells** still run. Agents are tracked with `SubagentStart`/`SubagentStop`; shells are detected among Claude's child processes. The phone sends the setting to the hooks through `GET /mode`.
- **`tnotify config` / `start` / `stop` / `restart` / `status` on the phone:** settings for autostart, connection (local / lan / reverse-ssh), server, ports, vibration, sound and popups. Processes are fully detached, with PID files in ``/.config/tnotify/`. The installer links `tnotify` into `$PREFIX/bin`.
- Tapping any notification opens a popup with its full text (Claude's whole last message for "done").
- **Modes:** desk (popup right away), away (notification) and silent (all hooks off), stored on the phone. Switch them with `/tdesk`, `/taway`, `/tsilent`, `tnotify mode` or Termux:Widget buttons (`bridge/install-widgets.sh`).
- **AskUserQuestion answered on the phone** through a `PermissionRequest` hook. If there's no answer, the terminal dialog shows as usual.
- **`tnotify choose`** / `POST /choose`: option buttons in notifications, `Other…` for typing, and `Terminal`.
- **Termux:GUI popups:** descriptions, preview text, HTML mockups (`--html`), multi-select and several questions at once. One connection is kept open, so popups appear in under a second. Without Termux:GUI, a `termux-dialog` fallback is used.
- `UserPromptSubmit` hook tells Claude the mode and the `tnotify` commands.
- Fix: notification replies with spaces, quotes, `$` or backticks now arrive unchanged.
- Secret scanner (`scripts/check_secrets.py`) as a pre-commit hook and in the test suite.

## 0.1.0
- Bridge with token auth, `tnotify` CLI, Stop/Notification hooks, reverse SSH tunnel helper.
