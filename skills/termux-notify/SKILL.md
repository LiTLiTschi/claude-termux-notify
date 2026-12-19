---
name: termux-notify
description: Use when the user asks to be notified or pinged on their phone, says "let me know when done", wants to answer or decide something from the phone, or when you need a decision while they are away from the terminal (phone mode desk/away is shown in the prompt context). Sends notifications, free-text questions, option choices and rendered HTML (mockups, tables, diffs, diagrams) through the tnotify CLI.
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
| Anything a picture helps with | write one small self-contained HTML card per option, then `choose ... --html "Sidebar=/tmp/a.html" --html "Tabs=/tmp/b.html"` | label |

- `ask` and `choose` block until the user answers (default timeout 600 s). **Run them in the background.**
- A notification has room for 3 buttons. With 2 options the user also gets `Other…`, and anything bigger opens the popup.
- Keep labels to 1–5 words and descriptions to one sentence.
- Treat `(dismissed)`, `(timeout)` and `(terminal)` as "no answer": take the safe option, or ask in the terminal.

## Use HTML rendering generously

The phone popup renders each option's `--html` file in a WebView. Reach for it whenever it could even
remotely help the user decide, not only for UI designs. A phone screen beats a wall of text:

- UI, layout, colour or typography options: a small mockup of each
- Code or config choices: the snippets side by side, or a before/after diff with red/green lines
- Trade-offs: a compact table (speed, size, risk) per option, with the recommended one highlighted
- Architecture or flow choices: a simple boxes-and-arrows diagram (HTML/CSS or inline SVG)
- Data: a tiny bar chart or sparkline in inline SVG

Rules: inline CSS and inline SVG only, no JavaScript (it is disabled) and no external files or fonts,
about 360 px wide and up to ~300 px tall, light background, readable at 14 px. Write the files to the
scratchpad or `$TMPDIR`, not the project. Plain `notify` and `ask` show text only.
