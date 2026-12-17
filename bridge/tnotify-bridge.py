#!/usr/bin/env python3
"""tnotify bridge: tiny authenticated HTTP front-end for Termux:API.

Runs on the phone inside Termux. Standard library only. Idle cost is a blocked
accept(); it never takes a wakelock and never polls.
"""
import argparse
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.0"
CONFIG_DIR = os.path.expanduser(os.environ.get("TNOTIFY_CONFIG_DIR", "~/.config/tnotify"))
DIALOG_WIDGETS = {"confirm", "text", "radio", "checkbox", "spinner", "date", "time", "counter"}
PRIORITIES = {"min", "low", "default", "high", "max"}
MAX_BODY = 64 * 1024
MODES = ("desk", "away", "silent")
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


def unquote_reply(body):
    """Undo Termux:API's direct-reply quoting: "text with \" inside" -> text with " inside."""
    if len(body) >= 2 and body[0] == '"' and body[-1] == '"':
        return body[1:-1].replace('\\"', '"')
    return body


class Pending:
    def __init__(self):
        self.event = threading.Event()
        self.reply = None
        self.status = None
        self.index = None
        self.nonce = secrets.token_urlsafe(16)


class Bridge:
    ROUTES = {"/notify": "notify", "/ask": "ask", "/dialog": "dialog", "/choose": "choose",
              "/toast": "toast", "/vibrate": "vibrate", "/remove": "remove"}

    def __init__(self, token, port, run=None):
        self.token = token
        self.port = port
        self.pending = {}
        self.lock = threading.Lock()
        self.run = run or self._run

    @staticmethod
    def _run(argv, timeout=None):
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr

    def fire(self, argv, timeout=60):
        """Run a slow Termux:API call in the background (calls can take ~10 s) and answer at once."""
        def go():
            try:
                rc, _, err = self.run(argv, timeout=timeout)
                if rc != 0:
                    print(f"[tnotify] {os.path.basename(argv[0])} failed: {(err or '').strip()}", file=sys.stderr)
            except Exception as e:
                print(f"[tnotify] {os.path.basename(argv[0])} error: {e}", file=sys.stderr)
        threading.Thread(target=go, daemon=True).start()
        return 202, {"ok": True, "queued": True}

    @staticmethod
    def _result(rc, err):
        return (200, {"ok": True}) if rc == 0 else (502, {"ok": False, "error": (err or "").strip() or f"exit {rc}"})

    # ---- actions -------------------------------------------------------
    def notify(self, d):
        argv = [which("termux-notification"), "-t", s(d.get("title") or "Claude"), "-c", s(d.get("content"))]
        if d.get("id"):
            argv += ["--id", s(d["id"], 100)]
        if d.get("priority") in PRIORITIES:
            argv += ["--priority", d["priority"]]
        if d.get("sound"):
            argv += ["--sound"]
        if d.get("vibrate"):
            v = d["vibrate"]
            argv += ["--vibrate", s(v, 100) if isinstance(v, str) else "200,100,200"]
        return self.fire(argv)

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

    def ask(self, d):
        rid, p = self._new_pending()
        nid = s(d.get("id") or f"tnotify-ask-{rid}", 100)
        timeout = num(d.get("timeout"), 600.0)
        argv = [
            which("termux-notification"), "--id", nid, "--ongoing", "--priority", "high",
            "-t", s(d.get("title") or "Claude asks"), "-c", s(d.get("content")),
            "--button1", "Reply", "--button1-action", self._cb(rid, p.nonce, "reply", reply=True),
            "--button2", "OK", "--button2-action", self._cb(rid, p.nonce, "dismissed"),
            "--on-delete", self._cb(rid, p.nonce, "dismissed"),
        ]
        try:
            rc, _, err = self.run(argv, timeout=60)
            if rc != 0:
                return self._result(rc, err)
            if not p.event.wait(timeout if timeout > 0 else None):
                return 200, {"ok": True, "status": "timeout", "reply": ""}
            return 200, {"ok": True, "status": p.status, "reply": p.reply}
        finally:
            with self.lock:
                self.pending.pop(rid, None)
            self.fire([which("termux-notification-remove"), nid])

    def _new_pending(self):
        rid = secrets.token_hex(8)
        p = Pending()
        with self.lock:
            self.pending[rid] = p
        return rid, p

    def choose(self, d):
        try:
            questions = validate_questions(d.get("questions"))
        except ValueError as e:
            return 400, {"ok": False, "error": str(e)}
        timeout = num(d.get("timeout"), 600.0)
        rid, p = self._new_pending()
        nid = f"tnotify-choose-{rid}"
        plan = plan_notification(questions, project=s(d.get("project") or "Claude", 60))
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
        try:
            rc, _, err = self.run(argv, timeout=60)
            if rc != 0:
                return self._result(rc, err)
            if not p.event.wait(timeout if timeout > 0 else None):
                return 200, {"ok": True, "status": "timeout", "answers": {}}
            first = questions[0]
            if p.status == "option" and p.index is not None and 0 <= p.index < len(first["options"]):
                return 200, {"ok": True, "status": "answered",
                             "answers": {first["question"]: first["options"][p.index]["label"]}}
            if p.status == "reply" and p.reply:
                return 200, {"ok": True, "status": "answered", "answers": {first["question"]: p.reply}}
            status = "terminal" if p.status == "terminal" else "dismissed"
            return 200, {"ok": True, "status": status, "answers": {}}
        finally:
            with self.lock:
                self.pending.pop(rid, None)
            self.fire([which("termux-notification-remove"), nid])

    def deliver(self, rid, nonce, status, body, index=None):
        with self.lock:
            p = self.pending.get(rid)
        if not p or not hmac.compare_digest(p.nonce, nonce or ""):
            return 404, {"ok": False, "error": "unknown request"}
        if not p.event.is_set():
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
                    self._send(200, {"ok": True, "mode": read_mode()})
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            u = urllib.parse.urlsplit(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self.close_connection = True
                return self._send(413, {"ok": False, "error": "body too large"})
            raw = self.rfile.read(n) if n else b""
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
                code, obj = getattr(bridge, name)(d)
            except Exception as e:  # never crash the server
                code, obj = 500, {"ok": False, "error": f"{type(e).__name__}: {e}"}
            self._send(code, obj)

    return Handler


def serve(host, port, token, run=None):
    httpd = ThreadingHTTPServer((host, port), BaseHTTPRequestHandler)
    bridge = Bridge(token, httpd.server_address[1], run=run)
    httpd.RequestHandlerClass = make_handler(bridge)
    httpd.daemon_threads = True
    return httpd, bridge


def main():
    ap = argparse.ArgumentParser(description="Termux:API HTTP bridge for claude-termux-notify")
    ap.add_argument("--host", default=os.environ.get("TNOTIFY_HOST", "127.0.0.1"),
                    help="bind address (default 127.0.0.1; use 0.0.0.0 for remote-IP mode)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("TNOTIFY_PORT", "7878")))
    ap.add_argument("--print-token", action="store_true", help="print the token and exit")
    a = ap.parse_args()
    token = load_token()
    if a.print_token:
        print(token)
        return
    httpd, _ = serve(a.host, a.port, token)
    print(f"[tnotify] bridge {VERSION} listening on {a.host}:{httpd.server_address[1]}", file=sys.stderr)
    try:
        httpd.serve_forever(poll_interval=3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
