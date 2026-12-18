#!/usr/bin/env python3
"""tnotify bridge: tiny authenticated HTTP front-end for Termux:API.

Runs on the phone inside Termux. Standard library only. Idle cost is a blocked
accept(); it never takes a wakelock and never polls.
"""
import argparse
import collections
import hmac
import json
import os
import secrets
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tnotify_gui import NotReady, Presenter  # noqa: E402,F401  (no termuxgui import here)

VERSION = "0.2.0"
CONFIG_DIR = os.path.expanduser(os.environ.get("TNOTIFY_CONFIG_DIR", "~/.config/tnotify"))
DIALOG_WIDGETS = {"confirm", "text", "radio", "checkbox", "spinner", "date", "time", "counter"}
PRIORITIES = {"min", "low", "default", "high", "max"}
MAX_BODY = 64 * 1024
MODES = ("desk", "away", "silent")
MAX_NOTES = 100  # plain notifications remembered for "tap to open"
DEFAULT_MODE = "away"


def mode_path():
    return os.path.join(CONFIG_DIR, "mode")


def read_mode():
    """Current mode; the file may also be written directly by Termux:Widget scripts."""
    try:
        with open(mode_path()) as f:
            m = f.read().strip()
    except OSError:
        return DEFAULT_MODE
    return m if m in MODES else DEFAULT_MODE


def write_mode(mode):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = mode_path() + ".tmp"
    with open(tmp, "w") as f:
        f.write(mode + "\n")
    os.replace(tmp, mode_path())


def load_token():
    tok = os.environ.get("TNOTIFY_TOKEN")
    if tok:
        return tok.strip()
    path = os.path.join(CONFIG_DIR, "token")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tok = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    print(f"[tnotify] generated token in {path}", file=sys.stderr)
    return tok


def which(name):
    return shutil.which(name) or name


def s(v, limit=4000):
    """Coerce to a bounded string."""
    return ("" if v is None else str(v))[:limit]


def num(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def validate_questions(qs):
    """Return a cleaned list of AskUserQuestion-style questions or raise ValueError."""
    if not isinstance(qs, list) or not 1 <= len(qs) <= 4:
        raise ValueError("questions must be a list of 1-4 questions")
    out = []
    for q in qs:
        if not isinstance(q, dict) or not str(q.get("question") or "").strip():
            raise ValueError("each question needs a 'question' text")
        opts = q.get("options")
        if not isinstance(opts, list) or not 2 <= len(opts) <= 10:
            raise ValueError("each question needs 2-10 options")
        clean = []
        for o in opts:
            label = s((o or {}).get("label"), 200).strip() if isinstance(o, dict) else ""
            if not label:
                raise ValueError("every option needs a label")
            clean.append({"label": label, "description": s(o.get("description"), 1000),
                          "preview": s(o.get("preview"), 8000), "html": s(o.get("html"), 200000)})
        if len({o["label"] for o in clean}) != len(clean):
            raise ValueError("option labels must be unique")
        out.append({"question": s(q["question"], 1000), "header": s(q.get("header"), 40),
                     "multiSelect": bool(q.get("multiSelect")), "options": clean})
    return out


def plan_notification(questions, project="Claude"):
    """Decide what an away-mode question notification looks like (Android allows 3 buttons)."""
    first = questions[0]
    title = f"❓ {first.get('header') or 'Claude asks'} · {project}"
    lines = []
    for q in questions:
        lines.append(q["question"])
        for o in q["options"]:
            lines.append(f"• {o['label']}: {o['description']}" if o.get("description") else f"• {o['label']}")
        lines.append("")
    lines.append("Tap to open the full view.")
    opts = first["options"]
    if len(questions) == 1 and not first.get("multiSelect") and len(opts) <= 3:
        buttons = [{"label": o["label"], "kind": "option", "index": i} for i, o in enumerate(opts)]
        if len(opts) <= 2:
            buttons.append({"label": "Other…", "kind": "reply"})
    else:
        buttons = [{"label": "Terminal", "kind": "terminal"}]
    return {"title": title, "content": "\n".join(lines).strip(), "buttons": buttons}


def phone_config():
    """TNOTIFY_* settings written by tnotify config (~/.config/tnotify/config)."""
    vals = {}
    try:
        with open(os.path.join(CONFIG_DIR, "config")) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                vals[k] = v.strip().strip("'\"")
    except OSError:
        pass
    return vals


IDLE_CONDITIONS = ("agents", "shells")


def idle_conditions():
    """Background work that must be finished before 'Claude done' is sent (empty: every turn)."""
    parts = {p.strip() for p in phone_config().get("TNOTIFY_IDLE", "").split(",")}
    return [c for c in IDLE_CONDITIONS if c in parts]


SETTLE_DEFAULT = 10.0


def settle_seconds():
    """How long 'Claude done' waits for Claude to stay quiet before it is sent (0: at once)."""
    try:
        v = float(phone_config().get("TNOTIFY_SETTLE", SETTLE_DEFAULT))
    except ValueError:
        return SETTLE_DEFAULT
    return v if 0 <= v <= 600 else SETTLE_DEFAULT


TOAST_SHORT, TOAST_LONG = 2.0, 3.5  # Android's only toast lengths (LENGTH_SHORT / LENGTH_LONG)


def toast_plan(seconds, gap=0.0):
    """Short/long toasts shown one after another, with `gap` seconds between them: the total (toasts + gaps)
    closest to `seconds`, never below it (ties: fewer toasts). Long ones first."""
    if seconds <= 0:
        return []
    best = None
    for longs in range(int(seconds // TOAST_LONG) + 2):
        shorts = 0
        while True:
            n = longs + shorts
            total = longs * TOAST_LONG + shorts * TOAST_SHORT + gap * max(0, n - 1)
            if n and total >= seconds - 1e-9:
                break
            shorts += 1
        key = (round(total, 6), n)
        if best is None or key < best[0]:
            best = (key, longs, shorts)
    return ["long"] * best[1] + ["short"] * best[2]


def note_mode():
    """popup: a tapped notification opens a popup (termux-dialog without Termux:GUI); toast: it shows a toast."""
    return "toast" if phone_config().get("TNOTIFY_NOTES") == "toast" else "popup"


def toast_gap():
    """Pause in seconds between chained toasts (0: the next one is queued so it follows at once)."""
    try:
        v = float(phone_config().get("TNOTIFY_TOAST_GAP", "0"))
    except ValueError:
        return 0.0
    return v if 0 <= v <= 10 else 0.0


def toast_seconds():
    try:
        v = float(phone_config().get("TNOTIFY_TOAST_DURATION", "5"))
    except ValueError:
        return 5.0
    return v if 0 < v <= 120 else 5.0


DEBUG_LEVELS = {"off": 0, "error": 1, "all": 2}


def debug_level():
    return DEBUG_LEVELS.get(phone_config().get("TNOTIFY_DEBUG", "off"), 0)


def parse_pattern(v):
    """'200,100,200' -> [200, 100, 200] (on, off, on, ...); None if it is not a valid pattern."""
    if not isinstance(v, str) or not v or not all(p.strip().isdigit() for p in v.split(",")):
        return None
    return [int(p) for p in v.split(",")][:MAX_PATTERN_STEPS]


def configured_vibration():
    """The custom vibration pattern from tnotify config (a list of ms), or None when it is off."""
    vib = phone_config().get("TNOTIFY_VIBRATE", "off")
    return parse_pattern(vib) if vib != "off" else None


def notification_defaults():
    """Phone settings (tnotify config) applied to every notification: sound (vibration: see Bridge.post)."""
    return ["--sound"] if phone_config().get("TNOTIFY_SOUND") == "on" else []


def unquote_reply(body):
    """Undo Termux:API's direct-reply quoting: "text with \" inside" -> text with " inside."""
    if len(body) >= 2 and body[0] == '"' and body[-1] == '"':
        return body[1:-1].replace('\\"', '"')
    return body


# Android 8+ ignores a notification's own vibration pattern in favour of its channel's, and Termux:API
# posts everything on one channel that cannot be changed. A custom pattern is therefore played by the
# bridge with termux-vibrate, and the notification goes to a channel of its own that the user mutes once.
CHANNEL_ID = "tnotify"
CHANNEL_NAME = "Claude-tnotify"  # termux-notification-channel does not quote the name: no spaces
MAX_PATTERN_STEPS = 20
MAX_VIBRATION_MS = 5000


class Pending:
    def __init__(self):
        self.event = threading.Event()
        self.reply = None
        self.status = None
        self.index = None
        self.questions = None
        self.popup_status = None
        self.answers = {}
        self.session = None
        self.nonce = secrets.token_urlsafe(16)


class Bridge:
    ROUTES = {"/notify": "notify", "/ask": "ask", "/dialog": "dialog", "/choose": "choose",
              "/toast": "toast", "/vibrate": "vibrate", "/remove": "remove",
              "/cancel": "cancel"}
    WAITING = ("ask", "choose")  # long requests: told whether their client is still connected

    def __init__(self, token, port, run=None, presenter=None):
        self.presenter = presenter
        self.token = token
        self.port = port
        self.pending = {}
        self.notes = collections.OrderedDict()  # rid -> {nonce, title, text}
        self.lock = threading.Lock()
        self.run = run or self._run
        self.sleep = time.sleep  # injectable for tests
        self.channel_ok = None  # None: not tried yet
        self.channel_lock = threading.Lock()
        self.vibrate_lock = threading.Lock()
        self.toast_lock = threading.Lock()
        if presenter is not None and hasattr(presenter, "on_state"):
            presenter.on_state = lambda up: self.log("info", "Termux:GUI " + ("connected" if up else "disconnected"))

    @staticmethod
    def _run(argv, timeout=None):
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr

    # ---- toasts and debug log ------------------------------------------
    def show_toast(self, text, error=False):
        """Show `text` for the toast_duration setting, made of short/long toasts (see toast_plan)."""
        threading.Thread(target=self._play_toast, args=(text, error, toast_seconds(), toast_gap()),
                         daemon=True).start()

    def _play_toast(self, text, error, seconds, gap=0.0):
        with self.toast_lock:  # one message at a time; Android drops toasts past 5 queued per app
            plan = toast_plan(seconds, gap)
            for i, kind in enumerate(plan):
                argv = [which("termux-toast")] + (["-s"] if kind == "short" else []) + (["-b", "red"] if error else [])
                try:
                    self.run(argv + [s(text, 1000)], timeout=30)
                except Exception as e:
                    print(f"[tnotify] termux-toast error: {e}", file=sys.stderr)
                    return
                if i + 1 < len(plan):
                    shown = TOAST_SHORT if kind == "short" else TOAST_LONG
                    # no gap: queue the next one just before this one ends, so it follows at once
                    self.sleep(shown + gap if gap > 0 else max(0.0, shown - 0.3))

    def log(self, level, msg, toast=False):
        """Bridge log line; also a toast on the phone when the debug setting asks for it (or `toast`)."""
        print(f"[tnotify] {level}: {msg}", file=sys.stderr)
        wanted = DEBUG_LEVELS["error" if level == "error" else "all"]
        if toast or debug_level() >= wanted:
            self.show_toast(f"tnotify {level}: {msg}" if level == "error" else f"tnotify: {msg}", error=level == "error")

    def gui_problem(self):
        """Why the Termux:GUI popup cannot be used right now ("" if it can)."""
        if self.presenter is None:
            return "Termux:GUI is off (popups off, --no-gui, or the termuxgui module is missing)"
        if not getattr(self.presenter, "ready", False):
            return "Termux:GUI is not connected (is the Termux:GUI app installed?)"
        return ""

    def ensure_channel(self):
        """Create the notification channel once (re-creating an existing one changes nothing)."""
        with self.channel_lock:
            if self.channel_ok is None:
                self.channel_ok = self._create_channel()
            return self.channel_ok

    def _create_channel(self):
        attempts = []
        api = os.path.join(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"), "libexec", "termux-api")
        if os.path.exists(api):  # the script cannot set the importance; high shows heads-up popups
            attempts.append([api, "NotificationChannel", "--es", "id", CHANNEL_ID,
                             "--es", "name", CHANNEL_NAME, "--es", "priority", "high"])
        attempts.append([which("termux-notification-channel"), CHANNEL_ID, CHANNEL_NAME])
        for argv in attempts:
            try:
                rc, out, _ = self.run(argv, timeout=30)
            except Exception:
                continue
            # Termux:API reports failures on stdout with exit code 0
            if rc == 0 and (not out.strip() or "Created channel" in out):
                return True
        self.log("error", "cannot create notification channel; custom vibration uses the default channel")
        return False

    def post(self, argv, pattern=None, timeout=60):
        """Run termux-notification; a custom vibration pattern (list of ms) goes via the own channel
        and is played with termux-vibrate, falling back to --vibrate if there is no channel."""
        if pattern and self.ensure_channel():
            argv = argv + ["--channel", CHANNEL_ID]
        elif pattern:
            argv = argv + ["--vibrate", ",".join(map(str, pattern))]
            pattern = None
        result = self.run(argv, timeout=timeout)
        if pattern and result[0] == 0:
            threading.Thread(target=self.play, args=(pattern,), daemon=True).start()
        return result

    def play(self, pattern):
        """Vibrate on,off,on,... (ms). termux-vibrate returns at once, so wait out each step."""
        with self.vibrate_lock:
            for i, ms in enumerate(pattern):
                ms = min(ms, MAX_VIBRATION_MS)
                if i % 2:
                    self.sleep(ms / 1000)
                    continue
                if ms <= 0:
                    continue
                start = time.monotonic()
                try:
                    self.run([which("termux-vibrate"), "-d", str(ms)], timeout=10)
                except Exception as e:
                    self.log("error", f"termux-vibrate: {e}")
                    return
                if i + 1 < len(pattern):
                    self.sleep(max(0.0, ms / 1000 - (time.monotonic() - start)))

    def fire(self, argv, timeout=60, pattern=None):
        """Run a slow Termux:API call in the background (calls can take ~10 s) and answer at once."""
        def go():
            try:
                rc, _, err = (self.post(argv, pattern, timeout) if pattern else self.run(argv, timeout=timeout))
                if rc != 0:
                    self.log("error", f"{os.path.basename(argv[0])} failed: {(err or '').strip() or f'exit {rc}'}")
            except Exception as e:
                self.log("error", f"{os.path.basename(argv[0])}: {e}")
        threading.Thread(target=go, daemon=True).start()
        return 202, {"ok": True, "queued": True}

    @staticmethod
    def _result(rc, err):
        return (200, {"ok": True}) if rc == 0 else (502, {"ok": False, "error": (err or "").strip() or f"exit {rc}"})

    # ---- actions -------------------------------------------------------
    def remember_note(self, title, text):
        rid, nonce = secrets.token_hex(8), secrets.token_urlsafe(16)
        with self.lock:
            self.notes[rid] = {"nonce": nonce, "title": title, "text": text}
            while len(self.notes) > MAX_NOTES:
                self.notes.popitem(last=False)
        return rid, nonce

    def _show_note(self, note):
        if note_mode() == "toast":
            self.log("info", "showing notification text as a toast")
            return self.show_toast(f"{note['title']}\n{note['text']}")
        problem = self.gui_problem()
        if not problem:
            try:
                return self.presenter.info(None, note["title"], note["text"])
            except Exception as e:
                problem = f"Termux:GUI popup failed: {e}"
        self.log("error", f"{problem}; using termux-dialog")
        self.run([which("termux-dialog"), "confirm", "-t", note["title"], "-i", note["text"]], timeout=600)

    def notify(self, d):
        title, content = s(d.get("title") or "Claude"), s(d.get("content"))
        rid, nonce = self.remember_note(title, s(d.get("detail"), 8000) or content)
        argv = [which("termux-notification"), "-t", title, "-c", content,
                "--action", self._open_cb(rid, nonce)]
        if d.get("id"):
            argv += ["--id", s(d["id"], 100)]
        if d.get("priority") in PRIORITIES:
            argv += ["--priority", d["priority"]]
        defaults = notification_defaults()
        if d.get("sound") or "--sound" in defaults:
            argv += ["--sound"]
        if d.get("vibrate"):
            v = d["vibrate"]
            pattern = parse_pattern(s(v, 100)) if isinstance(v, str) else None
            pattern = pattern or [200, 100, 200]
        else:
            pattern = configured_vibration()
        self.log("info", f"notification: {title[:60]}")
        return self.fire(argv, pattern=pattern)

    def _cb(self, rid, nonce, status, reply=False, index=None):
        """Shell action for a notification button, run by Termux:API with sh -c.

        For reply buttons Termux:API replaces the literal $REPLY with the typed text wrapped
        in double quotes (only " escaped). A quoted heredoc keeps the shell from expanding
        it; the bridge removes the quoting again in unquote_reply()."""
        url = f"http://127.0.0.1:{self.port}/_reply/{rid}?k={nonce}&s={status}"
        if index is not None:
            url += f"&i={int(index)}"
        curl = f"{which('curl')} -s -m 5 -X POST"
        if reply:
            return f"{curl} --data-binary @- '{url}' <<'TNOTIFY_EOF'\n$REPLY\nTNOTIFY_EOF"
        return f"{curl} --data-binary '' '{url}'"

    def _new_pending(self, questions=None):
        rid = secrets.token_hex(8)
        p = Pending()
        p.questions = questions
        with self.lock:
            self.pending[rid] = p
        return rid, p

    def _popup_cb(self, p):
        def deliver(status, answers):
            with self.lock:
                if p.event.is_set():
                    return
                p.status, p.popup_status, p.answers = "popup", status, dict(answers or {})
                p.event.set()
        return deliver

    def _gui_ready(self):
        return self.presenter is not None and getattr(self.presenter, "ready", False)

    def cancel(self, d):
        """The question was answered elsewhere (in the terminal): drop the session's open questions."""
        session = s(d.get("session"), 200)
        with self.lock:
            hits = [p for p in self.pending.values() if session and p.session == session]
        for p in hits:
            p.status = "cancelled"
            p.event.set()
        if hits:
            self.log("info", f"{len(hits)} question(s) answered elsewhere")
        return 200, {"ok": True, "cancelled": len(hits)}

    def _question(self, questions, timeout, notification, session=None, alive=None):
        self.log("info", f"question: {questions[0]['question'][:60]}")
        status, answers, p = self._ask_questions(questions, timeout, notification, session, alive)
        self.log("error" if status == "error" else "info",
                 f"question {status}" + (f": {answers.get('error')}" if status == "error" else ""))
        return status, answers, p

    def _ask_questions(self, questions, timeout, notification, session=None, alive=None):
        """Shared flow for ask/choose. Desk mode with a ready popup shows it directly; otherwise
        a notification is posted (its text opens the popup). Returns (status, answers, pending)."""
        rid, p = self._new_pending(questions)
        p.session = session
        nid = f"tnotify-q-{rid}"
        popup = False
        if read_mode() == "desk" and self._gui_ready():
            try:
                self.presenter.present(rid, questions, self._popup_cb(p))
                popup = True
            except Exception:
                popup = False
        try:
            if not popup:
                argv = notification(rid, p, nid) + ["--action", self._open_cb(rid, p.nonce)] + notification_defaults()
                rc, _, err = self.post(argv, configured_vibration(), timeout=60)
                if rc != 0:
                    return "error", {"error": (err or "").strip() or f"exit {rc}"}, p
            if not self._wait(p, timeout, alive):
                return "timeout", {}, p
            if p.status == "cancelled":
                return "cancelled", {}, p
            if p.status == "popup":
                return p.popup_status, p.answers, p
            first = questions[0]
            if p.status == "option" and p.index is not None and 0 <= p.index < len(first["options"]):
                return "answered", {first["question"]: first["options"][p.index]["label"]}, p
            if p.status == "reply" and p.reply:
                return "answered", {first["question"]: p.reply}, p
            return ("terminal" if p.status == "terminal" else "dismissed"), {}, p
        finally:
            with self.lock:
                self.pending.pop(rid, None)
            if self.presenter is not None:
                try:
                    self.presenter.close(rid)
                except Exception:
                    pass
            if not popup:
                self.fire([which("termux-notification-remove"), nid])

    @staticmethod
    def _wait(p, timeout, alive):
        """Wait for an answer; a client that went away (hook killed) counts as cancelled."""
        deadline = time.monotonic() + timeout if timeout > 0 else None
        while True:
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                return False
            if p.event.wait(min(left, 0.5) if left is not None else 0.5):
                return True
            if alive is not None and not alive():
                p.status = "cancelled"
                return True

    def _open_cb(self, rid, nonce):
        url = f"http://127.0.0.1:{self.port}/_open/{rid}?k={nonce}"
        return f"{which('curl')} -s -m 5 -X POST --data-binary '' '{url}'"

    def open(self, rid, nonce):
        """Notification text tapped: show the popup (or the termux-dialog fallback)."""
        with self.lock:
            p = self.pending.get(rid)
            note = self.notes.get(rid)
        if note and hmac.compare_digest(note["nonce"], nonce or ""):
            threading.Thread(target=self._show_note, args=(note,), daemon=True).start()
            return 202, {"ok": True}
        if not p or not hmac.compare_digest(p.nonce, nonce or "") or not p.questions:
            return 404, {"ok": False, "error": "unknown request"}
        target = self._present_popup if self._gui_ready() else self._no_popup
        threading.Thread(target=target, args=(rid, p), daemon=True).start()
        return 202, {"ok": True}

    def _present_popup(self, rid, p):
        try:
            self.presenter.present(rid, p.questions, self._popup_cb(p))
        except Exception as e:
            self._no_popup(rid, p, f"Termux:GUI popup failed: {e}")

    def _no_popup(self, rid, p, problem=None):
        """The question popup cannot be shown: termux-dialog (notes=popup) or an error toast (notes=toast)."""
        problem = problem or self.gui_problem()
        if note_mode() == "toast":
            return self.log("error", f"{problem}. Answer with the notification buttons or in the terminal.", toast=True)
        self.log("error", f"{problem}; using termux-dialog")
        self._dialog_fallback(rid, p)

    def _dialog_value(self, argv):
        rc, out, _ = self.run(argv, timeout=600)
        try:
            res = json.loads(out or "{}")
        except json.JSONDecodeError:
            return None
        return None if rc != 0 or res.get("code") == -2 else res

    def _dialog_fallback(self, rid, p):
        """Ask each question with termux-dialog (labels only); cancelling leaves the question open."""
        dlg = which("termux-dialog")
        answers = {}
        for q in p.questions:
            labels = [o["label"].replace(",", " ") for o in q["options"]]
            if not labels:
                res = self._dialog_value([dlg, "text", "-t", q["question"]])
                answer = res and res.get("text", "").strip()
            elif q.get("multiSelect"):
                res = self._dialog_value([dlg, "checkbox", "-t", q["question"], "-v", ",".join(labels)])
                if res and isinstance(res.get("values"), list):
                    answer = ", ".join(v.get("text", "") for v in res["values"])
                else:
                    answer = res and res.get("text", "").strip("[] ")
            else:
                res = self._dialog_value([dlg, "radio", "-t", q["question"], "-v", ",".join(labels + ["Other…"])])
                answer = res and res.get("text", "")
                if answer == "Other…":
                    res = self._dialog_value([dlg, "text", "-t", q["question"]])
                    answer = res and res.get("text", "").strip()
            if not answer:
                return
            answers[q["question"]] = answer
        self._popup_cb(p)("answered", answers)

    def ask(self, d, alive=None):
        question = s(d.get("content"))
        questions = [{"question": question or "Claude asks", "header": s(d.get("title"), 40),
                      "multiSelect": False, "options": []}]

        def notification(rid, p, nid):
            return [which("termux-notification"), "--id", s(d.get("id") or nid, 100), "--ongoing",
                    "--priority", "high", "-t", s(d.get("title") or "Claude asks"), "-c", question,
                    "--button1", "Reply", "--button1-action", self._cb(rid, p.nonce, "reply", reply=True),
                    "--button2", "OK", "--button2-action", self._cb(rid, p.nonce, "dismissed"),
                    "--on-delete", self._cb(rid, p.nonce, "dismissed")]

        status, answers, _ = self._question(questions, num(d.get("timeout"), 600.0), notification,
                                            session=s(d.get("session"), 200) or None, alive=alive)
        if status == "error":
            return 502, {"ok": False, **answers}
        if status == "answered":
            return 200, {"ok": True, "status": "reply", "reply": answers.get(questions[0]["question"], "")}
        return 200, {"ok": True, "status": "timeout" if status == "timeout" else "dismissed", "reply": ""}

    def choose(self, d, alive=None):
        try:
            questions = validate_questions(d.get("questions"))
        except ValueError as e:
            return 400, {"ok": False, "error": str(e)}
        plan = plan_notification(questions, project=s(d.get("project") or "Claude", 60))

        def notification(rid, p, nid):
            argv = [which("termux-notification"), "--id", nid, "--ongoing", "--priority", "high",
                    "-t", plan["title"], "-c", plan["content"],
                    "--on-delete", self._cb(rid, p.nonce, "dismissed")]
            for n, b in enumerate(plan["buttons"], 1):
                if b["kind"] == "option":
                    action = self._cb(rid, p.nonce, "option", index=b["index"])
                elif b["kind"] == "reply":
                    action = self._cb(rid, p.nonce, "reply", reply=True)
                else:
                    action = self._cb(rid, p.nonce, "terminal")
                argv += [f"--button{n}", b["label"], f"--button{n}-action", action]
            return argv

        status, answers, _ = self._question(questions, num(d.get("timeout"), 600.0), notification,
                                            session=s(d.get("session"), 200) or None, alive=alive)
        if status == "error":
            return 502, {"ok": False, **answers}
        return 200, {"ok": True, "status": status, "answers": answers if status == "answered" else {}}

    def deliver(self, rid, nonce, status, body, index=None):
        with self.lock:
            p = self.pending.get(rid)
        if not p or not hmac.compare_digest(p.nonce, nonce or ""):
            return 404, {"ok": False, "error": "unknown request"}
        if p.event.is_set():
            return 200, {"ok": True}
        with self.lock:
            if p.event.is_set():
                return 200, {"ok": True}
            p.reply = unquote_reply(body)
            p.status = status if status in ("reply", "dismissed", "option", "terminal") else "reply"
            p.index = index
            p.event.set()
        return 200, {"ok": True}

    def dialog(self, d):
        widget = d.get("widget", "confirm")
        if widget not in DIALOG_WIDGETS:
            return 400, {"ok": False, "error": f"widget must be one of {sorted(DIALOG_WIDGETS)}"}
        argv = [which("termux-dialog"), widget, "-t", s(d.get("title") or "Claude")]
        if d.get("hint"):
            argv += ["-i", s(d["hint"])]
        vals = d.get("values")
        if vals:
            argv += ["-v", ",".join(s(v, 200).replace(",", " ") for v in vals) if isinstance(vals, list) else s(vals)]
        if d.get("multiline") and widget == "text":
            argv += ["-m"]
        timeout = num(d.get("timeout"), 600.0)
        try:
            rc, out, err = self.run(argv, timeout=timeout if timeout > 0 else None)
        except subprocess.TimeoutExpired:
            return 200, {"ok": True, "status": "timeout"}
        if rc != 0:
            return self._result(rc, err)
        try:
            res = json.loads(out or "{}")
        except json.JSONDecodeError:
            res = {"text": out.strip()}
        res["ok"] = True
        return 200, res

    def toast(self, d):
        return self.fire([which("termux-toast"), s(d.get("text"))])

    def vibrate(self, d):
        ms = int(max(50, min(num(d.get("duration_ms"), 500), 5000)))
        return self.fire([which("termux-vibrate"), "-f", "-d", str(ms)])

    def remove(self, d):
        if not d.get("id"):
            return 400, {"ok": False, "error": "id required"}
        return self.fire([which("termux-notification-remove"), s(d["id"], 100)])


def make_handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        server_version = "tnotify/" + VERSION
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            if os.environ.get("TNOTIFY_DEBUG"):
                sys.stderr.write("[tnotify] " + fmt % args + "\n")

        def _send(self, code, obj):
            data = (json.dumps(obj) + "\n").encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # client gave up (e.g. a hook with a short timeout)

        def _client_alive(self):
            """False once the client closed its end (e.g. the hook was killed)."""
            try:
                readable, _, _ = select.select([self.connection], [], [], 0)
                return not readable or bool(self.connection.recv(1, socket.MSG_PEEK))
            except (OSError, ValueError):
                return False

        def _authed(self):
            h = self.headers.get("Authorization", "")
            ok = h.startswith("Bearer ") and hmac.compare_digest(h[7:].strip(), bridge.token)
            if not ok:
                self._send(401, {"ok": False, "error": "unauthorized"})
            return ok

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                if self._authed():
                    self._send(200, {"ok": True, "version": VERSION})
            elif path == "/mode":
                if self._authed():
                    self._send(200, {"ok": True, "mode": read_mode(), "idle": idle_conditions(),
                                     "settle": settle_seconds()})
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            u = urllib.parse.urlsplit(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self.close_connection = True
                return self._send(413, {"ok": False, "error": "body too large"})
            raw = self.rfile.read(n) if n else b""
            if u.path.startswith("/_open/"):
                q = urllib.parse.parse_qs(u.query)
                code, obj = bridge.open(u.path[len("/_open/"):], q.get("k", [""])[0])
                return self._send(code, obj)
            if u.path.startswith("/_reply/"):
                q = urllib.parse.parse_qs(u.query)
                try:
                    index = int(q["i"][0]) if "i" in q else None
                except ValueError:
                    index = None
                code, obj = bridge.deliver(u.path[len("/_reply/"):], q.get("k", [""])[0],
                                           q.get("s", ["reply"])[0], raw.decode("utf-8", "replace").strip(),
                                           index=index)
                return self._send(code, obj)
            if u.path == "/mode":
                if not self._authed():
                    return
                try:
                    mode = json.loads(raw or b"{}").get("mode")
                except (ValueError, AttributeError):
                    mode = None
                if mode not in MODES:
                    return self._send(400, {"ok": False, "error": f"mode must be one of {list(MODES)}"})
                write_mode(mode)
                return self._send(200, {"ok": True, "mode": mode})
            name = Bridge.ROUTES.get(u.path)
            if not name:
                return self._send(404, {"ok": False, "error": "not found"})
            if not self._authed():
                return
            try:
                d = json.loads(raw or b"{}")
                if not isinstance(d, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"ok": False, "error": "body must be a JSON object"})
            try:
                kw = {"alive": self._client_alive} if name in Bridge.WAITING else {}
                code, obj = getattr(bridge, name)(d, **kw)
            except Exception as e:  # never crash the server
                code, obj = 500, {"ok": False, "error": f"{type(e).__name__}: {e}"}
            self._send(code, obj)

    return Handler


def make_presenter(importer=__import__, start=True):
    """A Termux:GUI Presenter if the termuxgui package is importable, else None."""
    try:
        tg = importer("termuxgui")
    except ImportError:
        return None
    p = Presenter(tg)
    if start:
        p.start()
    return p


def gui_python(env=os.environ, home=os.path.expanduser("~"), current=sys.executable, exists=os.path.exists):
    """Interpreter to re-exec with when this one lacks termuxgui (None = stay)."""
    if env.get("TNOTIFY_REEXEC"):
        return None
    for cand in (env.get("TNOTIFY_PYTHON"), os.path.join(home, ".venv", "bin", "python3")):
        if cand and os.path.realpath(cand) != os.path.realpath(current) and cand != current and exists(cand):
            return cand
    return None


def serve(host, port, token, run=None, presenter=None):
    httpd = ThreadingHTTPServer((host, port), BaseHTTPRequestHandler)
    bridge = Bridge(token, httpd.server_address[1], run=run, presenter=presenter)
    httpd.RequestHandlerClass = make_handler(bridge)
    httpd.daemon_threads = True
    return httpd, bridge


def main():
    ap = argparse.ArgumentParser(description="Termux:API HTTP bridge for claude-termux-notify")
    ap.add_argument("--host", default=os.environ.get("TNOTIFY_HOST", "127.0.0.1"),
                    help="bind address (default 127.0.0.1; use 0.0.0.0 for remote-IP mode)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("TNOTIFY_PORT", "7878")))
    ap.add_argument("--print-token", action="store_true", help="print the token and exit")
    ap.add_argument("--no-gui", action="store_true", help="never use Termux:GUI popups")
    a = ap.parse_args()
    presenter = None if a.no_gui else make_presenter()
    if presenter is None and not a.no_gui and not a.print_token:
        py = gui_python()
        if py:
            os.execve(py, [py, os.path.abspath(__file__), *sys.argv[1:]], {**os.environ, "TNOTIFY_REEXEC": "1"})
    token = load_token()
    if a.print_token:
        print(token)
        return
    httpd, _ = serve(a.host, a.port, token, presenter=presenter)
    gui = "Termux:GUI popups" if presenter else "no Termux:GUI (termux-dialog fallback)"
    print(f"[tnotify] bridge {VERSION} listening on {a.host}:{httpd.server_address[1]}, {gui}", file=sys.stderr)
    try:
        httpd.serve_forever(poll_interval=3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
