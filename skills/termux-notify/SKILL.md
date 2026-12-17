---
name: termux-notify
description: Use when the user asks to be notified or pinged on their phone, says "let me know when done", wants to answer or decide something from the phone, or when you need a decision while they are away from the terminal (phone mode desk/away is shown in the prompt context). Sends notifications, free-text questions, option choices and HTML design mockups through the tnotify CLI.
---

# Termux notify

The hooks already cover the common cases. They ping the user when you finish or need input, and they
send **AskUserQuestion** to the phone. Use `tnotify` for anything else. Don't send your own "done" notifications.

The prompt context shows the current mode:
- **desk:** a popup opens on the phone immediately.
- **away:** a notification arrives, and the user taps it to see details.
- **silent:** don't contact the phone at all.

## CLI

```bash
T=$(command -v tnotify || ls `/.claude/plugins/cache/*/claude-termux-notify/*/bin/tnotify 2>/dev/null | tail -1)
python3 "$T" health    # exit code 2 = bridge unreachable: tell the user once, don't retry in a loop
```

## Choose the lightest kind that fits

| Need | Command | Output |
|---|---|---|
| Inform only | `python3 "$T" notify "Build passed" -t "Title"` | `sent` |
| Free-text answer | `python3 "$T" ask "Which branch should I deploy?"` | text, `(dismissed)`, `(timeout)` |
| 2-4 clear options | `python3 "$T" choose "Deploy now?" "Yes=ship 1.4" "No=wait for QA"` | the chosen label or typed text |
| Several answers | add `--multi` | labels joined with `, ` |
| Design or UI choice | write one small self-contained HTML mockup per option, then `choose ... --html "Sidebar=/tmp/a.html" --html "Tabs=/tmp/b.html"` | label |

- `ask` and `choose` block until the user answers (default timeout 600 s). **Run them in the background.**
- A notification has room for 3 buttons. With 2 options the user also gets `Other…`, and anything bigger opens the popup.
- Keep labels to 1–5 words and descriptions to one sentence.
- Mockups: inline CSS only, no JavaScript (it is disabled), about 360×200 px, light background.
- Treat `(dismissed)`, `(timeout)` and `(terminal)` as "no answer": take the safe option, or ask in the terminal.
