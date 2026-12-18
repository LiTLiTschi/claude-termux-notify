"""Native question popups through Termux:GUI, over one long-lived connection.

Connecting to Termux:GUI can take ~9 s (Termux 0.118 has no am socket), so the
Presenter connects once in a background thread, reconnects when the connection
drops, and builds each popup on the open connection in well under a second.
"""
import base64
import threading

ACCENT = 0xffd97757
HTML_HEAD = ("<meta name=viewport content='width=device-width,initial-scale=1'>"
             "<style>body{margin:0}</style>")


class NotReady(Exception):
    """No Termux:GUI connection (yet)."""


class Dialog:
    def __init__(self, rid, act, questions, deliver):
        self.rid = rid
        self.act = act
        self.questions = questions
        self.deliver = deliver
        self.done = False
        self.buttons = {}      # view id -> (question index, label)  (one-tap answers)
        self.checks = {}       # view id -> (question index, label)
        self.groups = {}       # radio group id -> question index
        self.radios = {}       # radio button id -> label
        self.others = {}       # question index -> EditText
        self.checked = {}      # question index -> set of labels
        self.selected = {}     # question index -> label
        self.send_id = None
        self.terminal_id = None


def data_uri(html):
    return "data:text/html;charset=utf-8;base64," + base64.b64encode((HTML_HEAD + html).encode()).decode()


class Presenter:
    def __init__(self, tg, retry_delay=5.0):
        self.tg = tg
        self.retry_delay = retry_delay
        self.conn = None
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._ui = threading.RLock()
        self._by_aid = {}
        self._by_rid = {}
        self._infos = {}       # aid -> (activity, ok button id)
        self.on_state = None   # called with True / False when the connection comes up / goes down

    # ---- connection ---------------------------------------------------
    def start(self):
        threading.Thread(target=self._loop, name="tnotify-gui", daemon=True).start()

    def stop(self):
        self._stopped.set()
        self._ready.clear()

    def wait_ready(self, timeout=None):
        return self._ready.wait(timeout)

    @property
    def ready(self):
        return self._ready.is_set()

    def _loop(self):
        while not self._stopped.is_set():
            try:
                conn = self.tg.Connection()
            except Exception:
                self._stopped.wait(self.retry_delay)
                continue
            self.conn = conn
            self._ready.set()
            self._state(True)
            try:
                for ev in conn.events():
                    if self._stopped.is_set():
                        break
                    self._dispatch(ev)
            except Exception:
                pass
            finally:
                self._ready.clear()
                self.conn = None
                self._state(False)
                with self._ui:
                    lost = list(self._by_rid.values())
                for d in lost:
                    self._finish(d, "dismissed", {}, close=False)
            self._stopped.wait(self.retry_delay)

    def _state(self, up):
        if self.on_state:
            try:
                self.on_state(up)
            except Exception:
                pass

    # ---- popups -------------------------------------------------------
    def present(self, rid, questions, deliver):
        """Show a popup for AskUserQuestion-style questions; deliver(status, answers) is called once."""
        conn = self.conn
        if not self._ready.is_set() or conn is None:
            raise NotReady("Termux:GUI not connected")
        tg = self.tg
        with self._ui:
            act = tg.Activity(conn, dialog=True, canceloutside=False)
            d = Dialog(rid, act, questions, deliver)
            root = tg.LinearLayout(act, tg.NestedScrollView(act))
            one_tap = len(questions) == 1 and not questions[0].get("multiSelect") and questions[0]["options"]
            for qi, q in enumerate(questions):
                if q.get("header"):
                    chip = tg.TextView(act, q["header"].upper(), root)
                    chip.settextsize(12)
                    chip.settextcolor(ACCENT)
                title = tg.TextView(act, q["question"], root)
                title.settextsize(20)
                multi = q.get("multiSelect")
                group = None
                if q["options"] and not one_tap and not multi:
                    group = tg.RadioGroup(act, root)
                    d.groups[group.id] = qi
                d.checked[qi] = set()
                for o in q["options"]:
                    if one_tap:
                        d.buttons[tg.Button(act, o["label"], root).id] = (qi, o["label"])
                    elif multi:
                        d.checks[tg.Checkbox(act, o["label"], root).id] = (qi, o["label"])
                    else:
                        d.radios[tg.RadioButton(act, o["label"], group).id] = o["label"]
                    self._details(act, root, o)
                d.others[qi] = tg.EditText(act, "", root)
            row = tg.LinearLayout(act, root, vertical=False)
            d.send_id = tg.Button(act, "Send", row).id
            # free-text questions mirror the notification's Reply/OK; choices offer Terminal
            d.free = all(not q["options"] for q in questions)
            d.terminal_id = tg.Button(act, "OK" if d.free else "Terminal", row).id
            self._by_aid[act.aid] = d
            self._by_rid[rid] = d

    def _details(self, act, root, o):
        tg = self.tg
        if o.get("description"):
            tg.TextView(act, o["description"], root).settextsize(14)
        if o.get("preview"):
            tg.TextView(act, o["preview"], root).settextsize(12)
        if o.get("html"):
            w = tg.WebView(act, root)
            w.setheight(200)
            w.loaduri(data_uri(o["html"]))

    def info(self, rid, title, text):
        """Popup showing a notification's full text with an OK button (no answer is collected)."""
        conn = self.conn
        if not self._ready.is_set() or conn is None:
            raise NotReady("Termux:GUI not connected")
        tg = self.tg
        with self._ui:
            act = tg.Activity(conn, dialog=True, canceloutside=True)
            root = tg.LinearLayout(act, tg.NestedScrollView(act))
            head = tg.TextView(act, title, root)
            head.settextsize(18)
            tg.TextView(act, text, root, selectabletext=True).settextsize(15)
            ok = tg.Button(act, "OK", root)
            self._infos[act.aid] = (act, ok.id)

    def close(self, rid):
        """Close a popup because the question was answered elsewhere; nothing is delivered."""
        with self._ui:
            d = self._by_rid.get(rid)
            if d:
                d.done = True
                self._forget(d)
        if d:
            try:
                d.act.finish()
            except Exception:
                pass

    # ---- events -------------------------------------------------------
    def _forget(self, d):
        self._by_rid.pop(d.rid, None)
        self._by_aid.pop(d.act.aid, None)

    def _finish(self, d, status, answers, close=True):
        with self._ui:
            if d.done:
                return
            d.done = True
            self._forget(d)
        if close:
            try:
                d.act.finish()
            except Exception:
                pass
        d.deliver(status, answers)

    def _dispatch(self, ev):
        v = ev.value or {}
        with self._ui:
            info = self._infos.get(v.get("aid"))
        if info:
            act, ok_id = info
            if ev.type == self.tg.Event.destroy or (ev.type == self.tg.Event.click and v.get("id") == ok_id):
                with self._ui:
                    self._infos.pop(act.aid, None)
                if ev.type == self.tg.Event.click:
                    try:
                        act.finish()
                    except Exception:
                        pass
            return
        with self._ui:
            d = self._by_aid.get(v.get("aid"))
        if not d or d.done:
            return
        if ev.type == self.tg.Event.destroy:
            return self._finish(d, "dismissed", {}, close=False)
        if ev.type == self.tg.Event.selected and v.get("id") in d.groups:
            label = d.radios.get(v.get("selected"))
            if label is not None:
                d.selected[d.groups[v["id"]]] = label
            return
        if ev.type != self.tg.Event.click:
            return
        vid = v.get("id")
        if vid in d.buttons:
            qi, label = d.buttons[vid]
            return self._finish(d, "answered", {d.questions[qi]["question"]: label})
        if vid in d.checks:
            qi, label = d.checks[vid]
            (d.checked[qi].add if v.get("set") else d.checked[qi].discard)(label)
            return
        if vid == d.terminal_id:
            return self._finish(d, "dismissed" if d.free else "terminal", {})
        if vid == d.send_id:
            answers = self._collect(d)
            if answers is None:
                try:
                    self.conn.toast("Please answer every question")
                except Exception:
                    pass
                return
            return self._finish(d, "answered", answers)

    def _collect(self, d):
        answers = {}
        for qi, q in enumerate(d.questions):
            other = (d.others[qi].gettext() or "").strip()
            if q.get("multiSelect"):
                picks = [o["label"] for o in q["options"] if o["label"] in d.checked[qi]]
                answer = ", ".join(picks + ([other] if other else []))
            else:
                answer = other or d.selected.get(qi, "")
            if not answer:
                return None
            answers[q["question"]] = answer
        return answers
