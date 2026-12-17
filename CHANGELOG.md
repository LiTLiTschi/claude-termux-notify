# Changelog

## 0.2.0 (2026-12-17)
- **Modes:** desk (popup right away), away (notification) and silent (all hooks off), stored on the phone. Switch them with `/tdesk`, `/taway`, `/tsilent`, `tnotify mode` or Termux:Widget buttons (`bridge/install-widgets.sh`).
- **AskUserQuestion answered on the phone** through a `PermissionRequest` hook. If there's no answer, the terminal dialog shows as usual.
- **`tnotify choose`** / `POST /choose`: option buttons in notifications, `Other…` for typing, and `Terminal`.
- **Termux:GUI popups:** descriptions, preview text, HTML mockups (`--html`), multi-select and several questions at once. One connection is kept open, so popups appear in under a second. Without Termux:GUI, a `termux-dialog` fallback is used.
- `UserPromptSubmit` hook tells Claude the mode and the `tnotify` commands.
- Fix: notification replies with spaces, quotes, `$` or backticks now arrive unchanged.
- Secret scanner (`scripts/check_secrets.py`) as a pre-commit hook and in the test suite.

## 0.1.0
- Bridge with token auth, `tnotify` CLI, Stop/Notification hooks, reverse SSH tunnel helper.
