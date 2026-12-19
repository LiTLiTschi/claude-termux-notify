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
import subprocess
import sys
import time
import uuid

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


# ---- idle tracking: background agents (SubagentStart/Stop) and background shells -------------
AGENT_TTL = 6 * 3600  # forget agents whose SubagentStop never arrived


def state_dir():
    return os.path.expanduser(os.environ.get("TNOTIFY_STATE_DIR", "~/.cache/tnotify"))


def _agents_file(session):
    return os.path.join(state_dir(), "agents", re.sub(r"[^A-Za-z0-9_.-]", "_", session or "none") + ".json")


def _load_agents(path):
    """{agent_id: {"t": start time, "pid": Claude's pid or None}}; old files held bare start times."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    agents = {}
    for k, v in (data.items() if isinstance(data, dict) else ()):
        try:
            agents[k] = {"t": float(v["t"]), "pid": v.get("pid")} if isinstance(v, dict) else {"t": float(v), "pid": None}
        except (KeyError, TypeError, ValueError):
            continue
    return agents


def track_agent(ev):
    path = _agents_file(ev.get("session_id"))
    agents = _load_agents(path)
    aid = str(ev.get("agent_id") or "")
    if ev.get("hook_event_name") == "SubagentStart":
        agents[aid] = {"t": time.time(), "pid": claude_pid()}
    else:
        agents.pop(aid, None)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(agents, f)
    os.replace(tmp, path)


def _alive(pid):
    if not pid:
        return True  # unknown: rely on the other checks
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, TypeError, OSError):
        return True
    return _stat(int(pid))[0] not in ("Z", "X")


INTERRUPTED = "[Request interrupted by user"


def _interrupted(transcript_path, session, aid):
    """True if the subagent's own transcript ends with an interruption: Claude Code sends no
    SubagentStop for an agent stopped with Esc, so without this it would count as running."""
    if not transcript_path:
        return False
    path = os.path.join(os.path.dirname(transcript_path), session or "", "subagents", f"agent-{aid}.jsonl")
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 20_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("type") not in ("user", "assistant"):
            continue
        content = (e.get("message") or {}).get("content")
        texts = [content] if isinstance(content, str) else \
            [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
        return e.get("type") == "user" and any(t.startswith(INTERRUPTED) for t in texts)
    return False


def running_agents(session, transcript_path=None):
    """Agents that may still run: not stopped, not interrupted, started by a Claude that still runs."""
    now = time.time()
    return [a for a, info in _load_agents(_agents_file(session)).items()
            if now - info["t"] < AGENT_TTL and _alive(info["pid"])
            and not _interrupted(transcript_path, session, a)]


def _stat(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return fields[0], int(fields[1])  # state, ppid
    except (OSError, IndexError, ValueError):
        return None, 0


def _cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


CLAUDE_CMD = re.compile(r"(^|/)claude(\s|$)|/claude/versions/|claude-code")


def claude_pid():
    """The Claude Code process this hook runs under (walks up the parents)."""
    if os.environ.get("TNOTIFY_CLAUDE_PID"):
        return int(os.environ["TNOTIFY_CLAUDE_PID"])
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            return None
        if CLAUDE_CMD.search(_cmdline(pid).split(" ", 1)[0]):
            return pid
        pid = _stat(pid)[1]
    return None


def background_shells():
    """Heuristic: shells Claude's Bash tool started (they source a shell snapshot) that still run
    when the turn ends. Foreground commands have finished by then; our own ancestors don't count."""
    parent = claude_pid()
    if not parent or not os.path.isdir("/proc"):
        return []
    mine, pid = set(), os.getpid()
    while pid > 1 and pid not in mine:
        mine.add(pid)
        pid = _stat(pid)[1]
    found = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) in mine:
            continue
        state, ppid = _stat(int(d))
        if ppid == parent and state not in (None, "Z") and "/shell-snapshots/" in _cmdline(int(d)):
            found.append(int(d))
    return found


# ---- AskUserQuestion in progress --------------------------------------------------------------
# While our PermissionRequest hook waits for the phone, Claude Code fires a "Claude needs your
# permission to use AskUserQuestion" Notification after a few seconds. The question is already on
# the phone, so that notification is suppressed while a question runs and shortly after it ends.
ASK_GRACE = 30  # seconds after the question hook ended
PERMISSION_TYPES = ("permission_prompt", "worker_permission_prompt")


def _ask_file(session):
    return os.path.join(state_dir(), "asking", re.sub(r"[^A-Za-z0-9_.-]", "_", session or "none"))


def mark_asking(session, active):
    path = _ask_file(session)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"active": active, "t": time.time()}, f)
    except OSError:
        pass


def asking(session, max_active):
    try:
        with open(_ask_file(session)) as f:
            data = json.load(f)
        age = time.time() - float(data["t"])
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return age < (max_active if data.get("active") else ASK_GRACE)


def question_timeout():
    return float(os.environ.get("TNOTIFY_QUESTION_TIMEOUT", "600"))


def skip_permission(ev, state):
    """True when a permission Notification must not be sent."""
    if ev.get("hook_event_name") != "Notification" or ev.get("notification_type") not in PERMISSION_TYPES:
        return False
    if state.get("permission") is False:
        return True  # turned off on the phone: tnotify config set permission off
    if "AskUserQuestion" in (ev.get("message") or ""):
        return True
    return asking(ev.get("session_id"), question_timeout() + 60)


def busy(ev, conditions):
    """Why the session is not idle yet, or "" when 'done' may be sent."""
    if "agents" in conditions and running_agents(ev.get("session_id"), ev.get("transcript_path")):
        return "background agents"
    if "shells" in conditions and background_shells():
        return "background shells"
    return ""


# ---- settle: "done" waits until Claude has stayed quiet for a while ------------------------------
def _pending_file(session):
    return os.path.join(state_dir(), "pending", re.sub(r"[^A-Za-z0-9_.-]", "_", session or "none") + ".json")


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def cancel_pending(session, token=None):
    """Drop the session's pending "done" (only if it is still `token`, when given)."""
    path = _pending_file(session)
    if token is not None and (_read_json(path) or {}).get("token") != token:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def turn_started(transcript_path, offset):
    """True if the transcript got a user or assistant entry after `offset` (Claude is working again)."""
    if not transcript_path or offset is None:
        return False
    try:
        with open(transcript_path, "rb") as f:
            f.seek(offset)
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") in ("user", "assistant"):
            return True
    return False


def defer_done(ev, seconds):
    """Save this Stop as the session's pending "done" and check back in the background, so Claude never waits."""
    path = _pending_file(ev.get("session_id"))
    token = uuid.uuid4().hex
    _write_json(path, {"token": token, "event": ev, "offset": _size(ev.get("transcript_path") or "")})
    env = dict(os.environ)
    pid = claude_pid()
    if pid:
        env["TNOTIFY_CLAUDE_PID"] = str(pid)  # the detached checker no longer has Claude as an ancestor
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--settle", path, token, str(seconds)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True, env=env)


def settle_main(path, token, seconds):
    """Background checker: after `seconds`, send "done" unless Claude started another turn meanwhile."""
    time.sleep(float(seconds))
    pending = _read_json(path) or {}
    if pending.get("token") != token:
        return  # cancelled by UserPromptSubmit or replaced by a later Stop
    ev = pending.get("event") or {}
    session = ev.get("session_id")
    if turn_started(ev.get("transcript_path"), pending.get("offset")):
        return cancel_pending(session, token)
    client = load_client()
    state = client.call("/mode", timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))
    cancel_pending(session, token)
    if state.get("mode") == "silent" or busy(ev, state.get("idle") or []):
        return
    send(client, ev)


def settle_time(state):
    try:
        return max(0.0, float(os.environ.get("TNOTIFY_SETTLE", state.get("settle") or 0)))
    except ValueError:
        return 0.0


CONTEXT = """[claude-termux-notify] Phone mode: {mode}. {where}
AskUserQuestion is answered on the phone automatically. For other cases use {cli}:
- notify "text"                                   status only, no answer needed
- ask "question"                                  free-text answer
- choose "question" "Label=description" ...       2-4 options (--multi for several answers)
- choose ... --html "Label=/path/mock.html"       render an HTML card per option in the popup
HTML rendering: the phone popup renders each option's --html file (inline CSS, no JS, ~360px wide).
Use it whenever it could even remotely help the user decide: UI/layout/color options, but also
tables, diagrams, before/after diffs, code side by side, data or trade-off comparisons.
Pick the lightest kind that fits. Run ask/choose in the background; they block until answered."""

WHERE = {"desk": "The user is at their desk: questions pop up on the phone immediately.",
         "away": "The user is away: questions arrive as phone notifications; expect slower answers."}


def emit(event, **fields):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def answer_questions(client, ev):
    """PermissionRequest for AskUserQuestion: ask on the phone, allow with the answers."""
    tool_input = ev.get("tool_input") or {}
    timeout = question_timeout()
    mark_asking(ev.get("session_id"), True)
    try:
        res = client.call("/choose", {"questions": tool_input.get("questions"), "project": project_name(ev),
                                      "timeout": timeout, "session": ev.get("session_id") or ""},
                          timeout=timeout + 40)
    finally:
        mark_asking(ev.get("session_id"), False)
    if res.get("status") != "answered" or not res.get("answers"):
        return  # terminal / timeout / dismissed: Claude Code shows its own dialog
    emit("PermissionRequest", decision={"behavior": "allow",
                                        "updatedInput": {**tool_input, "answers": res["answers"]}})


# ---- dismiss: take a "done" / "needs input" notification away once Claude is busy again ---------
def _shown_file(session):
    return os.path.join(state_dir(), "shown", re.sub(r"[^A-Za-z0-9_.-]", "_", session or "none"))


def mark_shown(ev, nid):
    path = _shown_file(ev.get("session_id"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(nid)


def dismiss(ev, client=None):
    """Remove this session's notification if one is showing; no bridge call otherwise."""
    path = _shown_file(ev.get("session_id"))
    try:
        with open(path) as f:
            nid = f.read().strip()
        os.unlink(path)
    except OSError:
        return
    if nid:
        (client or load_client()).call("/remove", {"id": nid},
                                       timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))


def main():
    if os.environ.get("TNOTIFY_HOOKS", "1") == "0":
        return
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return
    name = ev.get("hook_event_name")
    if name in ("SubagentStart", "SubagentStop"):
        return track_agent(ev)  # local bookkeeping only, in every mode
    if name == "PermissionRequest" and ev.get("tool_name") != "AskUserQuestion":
        return
    if name in ("PreToolUse", "PostToolUse", "UserPromptSubmit"):
        cancel_pending(ev.get("session_id"))  # Claude is busy: no pending "done" either
        dismiss(ev)
    if name == "PostToolUse" and ev.get("tool_name") == "AskUserQuestion":
        # answered (in the terminal, or on the phone): drop the phone question if it is still open
        return load_client().call("/cancel", {"session": ev.get("session_id") or ""},
                                  timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))
    if name in ("PreToolUse", "PostToolUse"):
        return
    client = load_client()
    state = client.call("/mode", timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))
    mode = state.get("mode")
    if mode == "silent":
        return
    if name == "PermissionRequest":
        return answer_questions(client, ev)
    if name == "UserPromptSubmit":
        cancel_pending(ev.get("session_id"))
        cli = f'python3 "{os.path.join(HERE, "..", "bin", "tnotify")}"'
        return emit("UserPromptSubmit", additionalContext=CONTEXT.format(
            mode=mode, where=WHERE.get(mode, ""), cli=os.path.normpath(cli)))
    if skip_permission(ev, state):
        return
    if name == "Stop" and not ev.get("stop_hook_active"):
        seconds = settle_time(state)
        if seconds > 0:
            return defer_done(ev, seconds)
        if busy(ev, state.get("idle") or []):
            return  # Claude gets a new turn when the background work ends; that Stop notifies
    send(client, ev)


def send(client, ev):
    msg = build(ev)
    if not msg:
        return
    nid = "claude-" + re.sub(r"[^A-Za-z0-9_.-]", "_", project_name(ev))[:60]
    mark_shown(ev, nid)
    client.call("/notify", {"title": msg[0], "content": msg[1], "detail": msg[2] if len(msg) > 2 else "",
                            "id": nid, "priority": "high"},
                timeout=float(os.environ.get("TNOTIFY_HOOK_TIMEOUT", "3")))


if __name__ == "__main__":
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "--settle":
            settle_main(*sys.argv[2:])
        else:
            main()
    except Exception as e:  # never disturb Claude
        if os.environ.get("TNOTIFY_DEBUG"):
            print(f"tnotify hook: {e}", file=sys.stderr)
    sys.exit(0)
