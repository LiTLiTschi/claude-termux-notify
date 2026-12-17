#!/usr/bin/env python3
"""Claude Code hook: push a phone notification through the tnotify bridge.

Notify only: never blocks Claude, never prints a decision, always exits 0.
Set TNOTIFY_HOOKS=0 to disable.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_client():
    path = os.path.join(HERE, "..", "bin", "tnotify")
    loader = importlib.machinery.SourceFileLoader("tnotify_client", path)
    spec = importlib.util.spec_from_loader("tnotify_client", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def first_line(text, limit=180):
    for line in (text or "").splitlines():
        line = re.sub(r"[*_#>\x60]+", "", line).strip()
        if line:
            return line[:limit]
    return ""


def last_assistant_text(transcript_path):
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("message") or {}
        if e.get("type") == "assistant" and msg.get("role") == "assistant":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
            if any(t.strip() for t in texts):
                return "\n".join(texts)
    return ""


def project_name(ev):
    return os.path.basename((ev.get("cwd") or os.getcwd()).rstrip("/")) or "claude"


def build(ev):
    """Return (title, content[, detail]), or None to skip. detail is shown when the notification is tapped."""
    name = ev.get("hook_event_name")
    project = project_name(ev)
    if name == "Stop":
        if ev.get("stop_hook_active"):
            return None
        text = ev.get("last_assistant_message") or last_assistant_text(ev.get("transcript_path") or "")
        return f"✅ Claude done · {project}", first_line(text) or "Finished, waiting for you.", (text or "").strip()[:8000]
    if name == "Notification":
        if ev.get("notification_type") == "idle_prompt":
            return None  # duplicates Stop
        return f"⏳ Claude needs input · {project}", first_line(ev.get("message")) or "Waiting for input.", (ev.get("message") or "").strip()
    if name == "PreToolUse" and ev.get("tool_name") == "AskUserQuestion":
        qs = (ev.get("tool_input") or {}).get("questions") or []
        q = qs[0].get("question", "") if qs and isinstance(qs[0], dict) else ""
        more = f" (+{len(qs) - 1} more)" if len(qs) > 1 else ""
        return f"❓ Claude asks · {project}", (first_line(q) or "Claude has a question.") + more
    return None


CONTEXT = """[claude-termux-notify] Phone mode: {mode}. {where}
AskUserQuestion is answered on the phone automatically. For other cases use {cli}:
- notify "text"                                   status only, no answer needed
- ask "question"                                  free-text answer
- choose "question" "Label=description" ...       2-4 options (--multi for several answers)
- choose ... --html "Label=/path/mock.html"       design choices: HTML mockups in the popup
Pick the lightest kind that fits. Run ask/choose in the background; they block until answered."""

WHERE = {"desk": "The user is at their desk: questions pop up on the phone immediately.",
         "away": "The user is away: questions arrive as phone notifications; expect slower answers."}


def emit(event, **fields):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def answer_questions(client, ev):
    """PermissionRequest for AskUserQuestion: ask on the phone, allow with the answers."""
    tool_input = ev.get("tool_input") or {}
    timeout = float(os.environ.get("TNOTIFY_QUESTION_TIMEOUT", "600"))
    res = client.call("/choose", {"questions": tool_input.get("questions"), "project": project_name(ev),
                                  "timeout": timeout}, timeout=timeout + 40)
    if res.get("status") != "answered" or not res.get("answers"):
        return  # terminal / timeout / dismissed: Claude Code shows its own dialog
    emit("PermissionRequest", decision={"behavior": "allow",
                                        "updatedInput": {**tool_input, "answers": res["answers"]}})


def main():
    if os.environ.get("TNOTIFY_HOOKS", "1") == "0":
        return
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return
    name = ev.get("hook_event_name")
    if name == "PermissionRequest" and ev.get("tool_name") != "AskUserQuestion":
        return
    client = load_client()
    mode = client.call("/mode", timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3"))).get("mode")
    if mode == "silent":
        return
    if name == "PermissionRequest":
        return answer_questions(client, ev)
    if name == "UserPromptSubmit":
        cli = f'python3 "{os.path.join(HERE, "..", "bin", "tnotify")}"'
        return emit("UserPromptSubmit", additionalContext=CONTEXT.format(
            mode=mode, where=WHERE.get(mode, ""), cli=os.path.normpath(cli)))
    msg = build(ev)
    if not msg:
        return
    nid = "claude-" + re.sub(r"[^A-Za-z0-9_.-]", "_", project_name(ev))[:60]
    client.call("/notify", {"title": msg[0], "content": msg[1], "detail": msg[2] if len(msg) > 2 else "",
                            "id": nid, "priority": "high"},
                timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never disturb Claude
        if os.environ.get("TNOTIFY_DEBUG"):
            print(f"tnotify hook: {e}", file=sys.stderr)
    sys.exit(0)
