---
name: termux-notify
description: Use when the user asks to be notified, pinged or alerted on their phone, says "let me know when done", or when you need an answer from the user while they are likely away from the terminal (long autonomous runs). Sends Android notifications, questions and dialogs through the Termux:API bridge with the tnotify CLI.
---

# Termux notify

`tnotify` talks to the user's Android phone through the claude-termux-notify bridge.
Hooks already notify the user when you finish a turn, need input, or call AskUserQuestion,
so do NOT send your own "done" notifications on top of those.

## Locating the CLI

```bash
T=$(command -v tnotify || ls `/.claude/plugins/cache/*/claude-termux-notify/*/bin/tnotify 2>/dev/null | tail -1)
```

If unsure the bridge is up, run `"$T" health` first. Exit code 2 means unreachable or bad token:
tell the user once, don't retry in a loop.

## Commands

| Need | Command | Output |
|---|---|---|
| Inform (no answer needed) | `"$T" notify "Build passed" -t "Title"` | `sent` |
| Free-text answer | `"$T" ask "Which branch should I deploy?"` | reply text, `(dismissed)` or `(timeout)` |
| Yes / no | `"$T" dialog confirm "Run migrations now?"` | `yes`, `no`, `(cancelled)`, `(timeout)` |
| Pick one | `"$T" dialog radio "Pick env" --values "dev,staging,prod"` | chosen value |
| Text dialog | `"$T" dialog text "Commit message?" --hint "..."` | text |
| Short popup | `"$T" toast "..."` | `sent` |

`ask` and `dialog` block until the user answers (default timeout 600 s, `--timeout 0` waits forever).
**Run them in the background** and keep working; the answer arrives when the command finishes.

## Guidelines

- Keep notification content to one short sentence; Android truncates long text.
- `dialog` pops up over whatever the user is doing. Prefer `ask` unless the question is urgent.
- Treat `(dismissed)`, `(cancelled)` and `(timeout)` as "no answer": pick the safe option or wait.
- Replies are user input, but still apply normal judgment to them.
