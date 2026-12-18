# claude-termux-notify v0.2 — Modes, choices and popups

Date: 2026-12-17. Extends `2026-12-17-claude-termux-notify-design.md`.

## Goals
1. Claude picks the *kind* of interaction; the phone-side *mode* picks the delivery.
2. AskUserQuestion can be answered from the phone.
3. Fast native popups (Termux:GUI) with descriptions and HTML design mockups.
4. No secrets ever enter the repository.

## Modes (stored on the phone in `~/.config/tnotify/mode`, default `away`)
| Mode | Questions | Done / needs-input notifications | Hooks |
|---|---|---|---|
| `desk` | Termux:GUI popup opens immediately | yes | on |
| `away` | notification (≤3 buttons + expandable text); tapping the text opens the popup | yes | on |
| `silent` | terminal only | no | every hook exits at once |

The bridge re-reads the mode file on every request. Termux:Widget scripts write it directly (no token needed).

## Interaction kinds (CLI → bridge)
| Kind | CLI | Endpoint | desk | away |
|---|---|---|---|---|
| inform | `tnotify notify` | `/notify` | notification | notification |
| free text | `tnotify ask` | `/ask` | popup with text field | notification with Reply |
| choice | `tnotify choose` | `/choose` | popup | buttons if 1 question, single-select, ≤3 options; else text + tap → popup |
| design choice | `tnotify choose --html LABEL=FILE` | `/choose` | popup with WebView mockups | text + tap → popup |

`/choose` body: `{questions:[{question, header, multiSelect, options:[{label, description, preview?, html?}]}], timeout?}`
(AskUserQuestion schema plus optional `html`). Response: `{ok, status: answered|terminal|timeout|dismissed, answers:{question: answer}}`;
multi-select answers are joined with `", "`. "Other" answers are free text.

Away-mode buttons: ≤2 options → options + `Other…` (Reply); exactly 3 → the 3 options. Content is multi-line (BigTextStyle) listing every option with its description. Tap → `/_open/<rid>?k=<nonce>` opens the popup. A `Terminal` choice exists in the popup.

## Popup (`bridge/tnotify_gui.py`)
- One persistent Termux:GUI connection opened in a background thread at bridge start (connect costs ~9 s once on Termux 0.118 because the am socket is missing); auto-reconnect on failure. Popups then appear in < 1 s.
- Dialog layout: header chip, question, per option: label, description, optional monospace preview, optional WebView mockup, button. Multi-select uses checkboxes + Send. "Other" text field + Send, and Terminal button.
- HTML is loaded as `data:text/html;base64,…` (raw `setData` truncates at `#`). JavaScript stays disabled.
- First answer wins between popup and notification; the other is closed/removed.
- No `termuxgui` importable → fall back to `termux-dialog` (radio/checkbox, labels only); desk behaves like away.
- Launcher re-execs with `$TNOTIFY_PYTHON` or `~/.venv/bin/python3` when the current interpreter lacks `termuxgui`.

## Hooks
| Event | Behaviour (skipped entirely in `silent`) |
|---|---|
| `UserPromptSubmit` | adds `additionalContext`: current mode + which `tnotify` kind to use |
| `PermissionRequest` matcher `AskUserQuestion` | `/choose` with the tool's questions; answered → `{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow","updatedInput":{…input, "answers":{…}}}}}`; terminal/timeout/error → no output (terminal dialog shows) |
| `Stop`, `Notification` | notify only (unchanged) |
The old `PreToolUse` AskUserQuestion notification is removed. Hooks read the mode via `GET /mode`; bridge unreachable → silent exit 0.
Question timeout `TNOTIFY_QUESTION_TIMEOUT` (default 600 s); hook timeout 660 s.

## Fixes
- `$REPLY`: Termux:API substitutes `"…"` with only `"` escaped. Actions pass it through a quoted heredoc (`<<'TNEOF'`); the bridge strips the outer quotes and unescapes `\"`. Tests reproduce this substitution exactly.

## Slash commands
Plugin commands `/tdesk`, `/taway`, `/tsilent` (in `commands/`) set the mode through the bridge (`POST /mode`, token from the client config) and print the result. `/tmode`-style status is shown by running any of them; `tnotify mode` prints the current mode.

## Widgets (`bridge/install-widgets.sh`)
Installs into `~/.shortcuts/tasks/` (full Termux shebang, mode 700): `Claude · At desk`, `Claude · Away`, `Claude · Silent`, `Claude · Restart bridge`. Each writes the mode file and shows a toast.

## Secret safety
- `scripts/check-secrets.sh`: scans staged/tracked files for GitHub/AWS/Slack/Cloudflare/JWT/private-key patterns and `TOKEN=`/`SECRET=` assignments with real-looking values; exits 1 on a hit.
- `scripts/install-git-hooks.sh` installs it as `pre-commit`; the unittest suite also runs it over the repo.
- Tokens live only in `~/.config/tnotify/`; `.gitignore` excludes `*.env`, `token`, `config`, `*.log`. Tests use the literal `test-token`.

## Testing (strict TDD: each test written and seen failing before its code)
Units: reply unquoting; mode store; notification plan (buttons/content); `/choose` + `/mode` + `/_open` endpoints with fake runner and fake presenter; GUI presenter against a fake `termuxgui` module (widgets built, click → answer, Other, Terminal, multi-select, base64 HTML); hooks (allow output, fallback, silent); CLI payloads; widget installer in a temp `HOME`; secret scanner.

## Implementation order
1. Secret scanner + git hook. 2. Reply fix. 3. Mode store + `/mode` + CLI + `/tdesk` `/taway` `/tsilent` commands. 4. Notification plan + `/choose` (away). 5. GUI presenter + persistent connection + desk delivery + `/_open`. 6. Hooks. 7. Widgets. 8. README/skill, live device test.

## Idle conditions (added 2026-12-18)
- Phone setting `idle`: `turn` (default) or a set of `agents`, `shells`, stored as `TNOTIFY_IDLE=agents,shells`.
  The menu shows it as a checkbox list. `GET /mode` returns `{"mode", "idle": [...]}`.
- `SubagentStart`/`SubagentStop` hooks keep `{agent_id: started}` per session in `~/.cache/tnotify/agents/<session>.json`
  (`TNOTIFY_STATE_DIR`). Entries older than 6 h are ignored. These hooks never call the bridge and run in every mode.
- On `Stop`, if a selected condition is still busy, nothing is sent. The background work finishing gives Claude a new turn,
  and that turn's Stop notifies. `Notification` ("needs input") is never held.
- Shells: direct children of the Claude process (found by walking up the hook's parents, or `TNOTIFY_CLAUDE_PID`)
  whose command line contains `/shell-snapshots/`, excluding the hook's own ancestors.

## Settle (added 2026-12-18)
- Problem: Stop fires at the end of every turn, also when Claude starts the next turn right away, so "done" arrived while Claude was still working.
- Phone setting `settle` (seconds, default 10, `0` = old behaviour), stored as `TNOTIFY_SETTLE`; `GET /mode` returns it. Env `TNOTIFY_SETTLE` overrides.
- On `Stop` (not `stop_hook_active`) the hook writes `~/.cache/tnotify/pending/<session>.json` = `{token, event, offset}` (offset = transcript size)
  and spawns itself detached (`--settle <file> <token> <seconds>`, new session, stdio closed, `TNOTIFY_CLAUDE_PID` passed on), then exits.
- The checker sleeps, then drops the notification if the token changed (a later Stop replaced it, or `UserPromptSubmit` deleted it),
  if the transcript has a `user`/`assistant` entry past the offset, if the mode is silent, or if an `idle` condition is busy. Otherwise it notifies.
