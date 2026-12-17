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
    """Return (title, content), or None to skip."""
    name = ev.get("hook_event_name")
    project = project_name(ev)
    if name == "Stop":
        if ev.get("stop_hook_active"):
            return None
        text = ev.get("last_assistant_message") or last_assistant_text(ev.get("transcript_path") or "")
        return f"✅ Claude done · {project}", first_line(text) or "Finished, waiting for you."
    if name == "Notification":
        if ev.get("notification_type") == "idle_prompt":
            return None  # duplicates Stop
        return f"⏳ Claude needs input · {project}", first_line(ev.get("message")) or "Waiting for input."
    if name == "PreToolUse" and ev.get("tool_name") == "AskUserQuestion":
        qs = (ev.get("tool_input") or {}).get("questions") or []
        q = qs[0].get("question", "") if qs and isinstance(qs[0], dict) else ""
        more = f" (+{len(qs) - 1} more)" if len(qs) > 1 else ""
        return f"❓ Claude asks · {project}", (first_line(q) or "Claude has a question.") + more
    return None


def main():
    if os.environ.get("TNOTIFY_HOOKS", "1") == "0":
        return
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return
    msg = build(ev)
    if not msg:
        return
    nid = "claude-" + re.sub(r"[^A-Za-z0-9_.-]", "_", project_name(ev))[:60]
    load_client().call("/notify", {"title": msg[0], "content": msg[1], "id": nid, "priority": "high"},
                       timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never disturb Claude
        if os.environ.get("TNOTIFY_DEBUG"):
            print(f"tnotify hook: {e}", file=sys.stderr)
    sys.exit(0)
