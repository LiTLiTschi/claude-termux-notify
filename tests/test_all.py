import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["TNOTIFY_CONFIG_DIR"] = tempfile.mkdtemp()
os.environ["TNOTIFY_SETTLE"] = "0"  # hooks notify at once unless a test sets a settle time


def load(name, rel):
    loader = importlib.machinery.SourceFileLoader(name, os.path.join(ROOT, rel))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


bridge_mod = load("tnotify_bridge", "bridge/tnotify-bridge.py")
client = load("tnotify_cli", "bin/tnotify")
hook = load("tnotify_hook", "hooks/notify-hook.py")
TOKEN = "test-token"


class FakeRunner:
    """Records argv instead of calling Termux:API; can simulate button presses."""

    def __init__(self):
        self.calls = []
        self.on_notify = None
        self.dialog_out = '{"code":-1,"text":"yes"}'
        self.dialog_outs = []

    def __call__(self, argv, timeout=None):
        self.calls.append(argv)
        prog = os.path.basename(argv[0])
        if prog == "termux-notification" and self.on_notify and "--alert-once" not in argv:  # not re-posts
            self.on_notify(argv)
        if prog == "termux-dialog":
            return 0, (self.dialog_outs.pop(0) if self.dialog_outs else self.dialog_out), ""
        return 0, "", ""


def termux_shell_escape(text):
    """What Termux:API's NotificationAPI does to a direct reply before substituting $REPLY."""
    return '"' + text.replace('"', '\\"') + '"'


def press(argv, button, typed=None):
    """Run a notification button's action through sh, exactly like Termux:API does:
    the literal $REPLY in the action is replaced by the escaped reply, then sh -c runs it."""
    action = argv[argv.index(button) + 1]
    env = dict(os.environ)
    env.pop("REPLY", None)
    if typed is not None:
        action = action.replace("$REPLY", termux_shell_escape(typed))

    def go():
        time.sleep(0.2)
        subprocess.run(["sh", "-c", action], env=env, capture_output=True)

    threading.Thread(target=go, daemon=True).start()


class Base(unittest.TestCase):
    presenter = None

    def setUp(self):
        mode_file = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "mode")
        if os.path.exists(mode_file):
            os.unlink(mode_file)
        self.runner = FakeRunner()
        self.presenter = self.make_presenter()
        self.httpd, self.bridge = bridge_mod.serve("127.0.0.1", 0, TOKEN, run=self.runner,
                                                   presenter=self.presenter)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        os.environ["TNOTIFY_URL"] = self.url
        os.environ["TNOTIFY_TOKEN"] = TOKEN
        os.environ.pop("TNOTIFY_HOOKS", None)
        os.environ["TNOTIFY_STATE_DIR"] = tempfile.mkdtemp()  # hook state (pending/shown/agents) per test

    def make_presenter(self):
        return None

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def wait_calls(self, n=1, prog=None):
        deadline = time.time() + 5
        while time.time() < deadline:
            calls = [c for c in self.runner.calls if not prog or os.path.basename(c[0]) == prog]
            if len(calls) >= n:
                return calls
            time.sleep(0.02)
        self.fail(f"expected {n} call(s) to {prog}, got {self.runner.calls}")

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = client.main(list(args))
        return rc, out.getvalue().strip(), err.getvalue()

    def raw(self, path, body, token=TOKEN):
        h = {"Authorization": "Bearer " + token} if token else {}
        req = urllib.request.Request(self.url + path, data=body, method="POST", headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code


class BridgeTests(Base):
    def test_health_requires_token(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.url + "/health")
        self.assertEqual(cm.exception.code, 401)
        self.assertEqual(self.cli("health")[:2], (0, "ok (bridge 0.3.0)"))

    def test_wrong_token_runs_nothing(self):
        os.environ["TNOTIFY_TOKEN"] = "nope"
        rc, _, err = self.cli("notify", "x")
        self.assertEqual(rc, 2)
        self.assertIn("401", err)
        self.assertEqual(self.runner.calls, [])

    def test_notify_argv_no_shell(self):
        rc, out, _ = self.cli("notify", "hi; rm -rf /", "-t", "$(id)", "--priority", "high", "-i", "x1")
        self.assertEqual((rc, out), (0, "sent"))
        argv = self.wait_calls()[0]
        self.assertEqual(os.path.basename(argv[0]), "termux-notification")
        self.assertIn("hi; rm -rf /", argv)
        self.assertIn("$(id)", argv)
        self.assertEqual(argv[argv.index("--priority") + 1], "high")
        self.assertEqual(argv[argv.index("--id") + 1], "x1")

    def test_ask_reply_roundtrip(self):
        typed = "it's \"main\"; $HOME \x60id\x60"
        self.runner.on_notify = lambda argv: press(argv, "--button1-action", typed=typed)
        self.assertEqual(self.cli("ask", "Which branch?", "--timeout", "10")[:2], (0, typed))
        self.wait_calls(1, "termux-notification-remove")
        self.assertEqual(self.bridge.pending, {})

    def test_ask_reply_with_spaces_and_shell_characters(self):
        typed = 'hello world "quoted" $HOME and \x60id\x60 ; rm -rf x'
        self.runner.on_notify = lambda argv: press(argv, "--button1-action", typed=typed)
        self.assertEqual(self.cli("ask", "q", "--timeout", "10")[:2], (0, typed))

    def test_ask_ok_and_swipe(self):
        self.runner.on_notify = lambda argv: press(argv, "--button2-action")
        self.assertEqual(self.cli("ask", "q", "--timeout", "10")[1], "(dismissed)")
        self.runner.on_notify = lambda argv: press(argv, "--on-delete")
        self.assertEqual(self.cli("ask", "q", "--timeout", "10")[1], "(dismissed)")

    def test_ask_timeout(self):
        self.assertEqual(self.cli("ask", "q", "--timeout", "0.5")[1], "(timeout)")
        self.assertEqual(self.bridge.pending, {})

    def test_ask_action_contains_no_token(self):
        self.cli("ask", "q", "--timeout", "0.2")
        self.assertNotIn(TOKEN, " ".join(self.runner.calls[0]))

    def test_reply_bad_nonce(self):
        self.assertEqual(self.raw("/_reply/abc?k=bad", b"x", token=None), 404)

    def test_dialog(self):
        self.assertEqual(self.cli("dialog", "confirm", "Deploy?")[1], "yes")
        self.runner.dialog_out = '{"code":-1,"text":"prod"}'
        self.assertEqual(self.cli("dialog", "radio", "Env", "--values", "dev,prod")[1], "prod")
        argv = self.runner.calls[-1]
        self.assertEqual(argv[1], "radio")
        self.assertEqual(argv[argv.index("-v") + 1], "dev,prod")
        self.runner.dialog_out = '{"code":-2,"text":""}'
        self.assertEqual(self.cli("dialog", "text", "Msg")[1], "(cancelled)")

    def test_bad_requests(self):
        self.assertEqual(self.raw("/dialog", b'{"widget":"evil"}'), 400)
        self.assertEqual(self.raw("/notify", b'[1]'), 400)
        self.assertEqual(self.raw("/nope", b'{}'), 404)
        self.assertEqual(self.raw("/notify", b"x" * (70 * 1024)), 413)

    def test_notify_returns_before_slow_termux_call(self):
        def slow(argv, timeout=None):
            time.sleep(2)
            return 0, "", ""
        self.bridge.run = slow
        t0 = time.time()
        self.assertEqual(self.cli("notify", "x")[:2], (0, "sent"))
        self.assertLess(time.time() - t0, 1)

    def test_unreachable(self):
        os.environ["TNOTIFY_URL"] = "http://127.0.0.1:1"
        rc, _, err = self.cli("health")
        self.assertEqual(rc, 2)
        self.assertIn("cannot reach", err)

    def test_config_file(self):
        del os.environ["TNOTIFY_URL"], os.environ["TNOTIFY_TOKEN"]
        path = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        with open(path, "w") as f:
            f.write(f"# comment\nTNOTIFY_URL={self.url}\nTNOTIFY_TOKEN='{TOKEN}'\n")
        try:
            self.assertEqual(self.cli("health")[0], 0)
        finally:
            os.unlink(path)


class ModeTests(Base):
    def mode_file(self):
        return os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "mode")

    def test_default_mode_is_away(self):
        self.assertEqual(self.cli("mode")[:2], (0, "away"))

    def test_set_mode_persists_to_file(self):
        self.assertEqual(self.cli("mode", "desk")[:2], (0, "desk"))
        self.assertEqual(self.cli("mode")[1], "desk")
        with open(self.mode_file()) as f:
            self.assertEqual(f.read().strip(), "desk")

    def test_mode_file_written_by_widget_is_used(self):
        with open(self.mode_file(), "w") as f:
            f.write("silent\n")
        self.assertEqual(self.cli("mode")[1], "silent")

    def test_invalid_mode_rejected(self):
        self.assertEqual(self.raw("/mode", b'{"mode":"party"}'), 400)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.cli("mode", "party")

    def test_garbage_in_mode_file_falls_back_to_away(self):
        with open(self.mode_file(), "w") as f:
            f.write("???")
        self.assertEqual(self.cli("mode")[1], "away")

    def test_mode_requires_token(self):
        self.assertEqual(self.raw("/mode", b'{"mode":"desk"}', token="nope"), 401)


def q(question, labels, multi=False, header="Pick"):
    return {"question": question, "header": header, "multiSelect": multi,
            "options": [{"label": l, "description": f"about {l}"} for l in labels]}


class PlanTests(unittest.TestCase):
    def plan(self, questions):
        return bridge_mod.plan_notification(questions, project="proj")

    def test_three_options_become_buttons(self):
        p = self.plan([q("Which layout?", ["Sidebar", "Tabs", "Single page"])])
        self.assertEqual([b["label"] for b in p["buttons"]], ["Sidebar", "Tabs", "Single page"])
        self.assertEqual([b["kind"] for b in p["buttons"]], ["option"] * 3)

    def test_two_options_get_other_reply_button(self):
        p = self.plan([q("Deploy?", ["Yes", "No"])])
        self.assertEqual([(b["label"], b["kind"]) for b in p["buttons"]],
                         [("Yes", "option"), ("No", "option"), ("Other…", "reply")])

    def test_complex_questions_only_offer_terminal(self):
        for qs in ([q("A?", ["1", "2", "3", "4"])],
                   [q("A?", ["1", "2"], multi=True)],
                   [q("A?", ["1", "2"]), q("B?", ["3", "4"])]):
            with self.subTest(qs=qs):
                self.assertEqual([b["kind"] for b in self.plan(qs)["buttons"]], ["terminal"])

    def test_content_lists_options_with_descriptions(self):
        p = self.plan([q("Which layout?", ["Sidebar", "Tabs"], header="UI approach")])
        self.assertIn("UI approach", p["title"])
        self.assertIn("proj", p["title"])
        self.assertIn("Which layout?", p["content"])
        self.assertIn("• Sidebar: about Sidebar", p["content"])
        self.assertIn("Tap", p["content"])


class ChooseTests(Base):
    def choose(self, questions, timeout=10):
        req = urllib.request.Request(self.url + "/choose", method="POST",
                                     data=json.dumps({"questions": questions, "timeout": timeout}).encode(),
                                     headers={"Authorization": "Bearer " + TOKEN})
        with urllib.request.urlopen(req, timeout=timeout + 10) as r:
            return json.loads(r.read())

    def test_option_button_answers(self):
        self.runner.on_notify = lambda argv: press(argv, "--button2-action")
        res = self.choose([q("Which layout?", ["Sidebar", "Tabs", "Single page"])])
        self.assertEqual(res["status"], "answered")
        self.assertEqual(res["answers"], {"Which layout?": "Tabs"})

    def test_labels_with_quotes_survive(self):
        self.runner.on_notify = lambda argv: press(argv, "--button1-action")
        res = self.choose([q("Pick", ['say "hi"; rm -rf x', "b"])])
        self.assertEqual(res["answers"], {"Pick": 'say "hi"; rm -rf x'})

    def test_other_reply_answers_free_text(self):
        typed = 'use "both" $HOME'
        self.runner.on_notify = lambda argv: press(argv, "--button3-action", typed=typed)
        res = self.choose([q("Deploy?", ["Yes", "No"])])
        self.assertEqual(res["answers"], {"Deploy?": typed})

    def test_terminal_button(self):
        self.runner.on_notify = lambda argv: press(argv, "--button1-action")
        res = self.choose([q("A?", ["1", "2", "3", "4"])])
        self.assertEqual((res["status"], res["answers"]), ("terminal", {}))

    def test_timeout_and_cleanup(self):
        res = self.choose([q("A?", ["1", "2"])], timeout=0.5)
        self.assertEqual(res["status"], "timeout")
        self.assertEqual(self.bridge.pending, {})
        self.wait_calls(1, "termux-notification-remove")

    def test_invalid_questions_rejected(self):
        self.assertEqual(self.raw("/choose", b'{"questions": []}'), 400)
        self.assertEqual(self.raw("/choose", b'{"questions": [{"question": "x", "options": []}]}'), 400)

    def test_cli_choose_with_html_mockups(self):
        seen = {}
        orig = self.bridge.choose
        def spy(d, alive=None):
            seen.update(d)
            return 200, {"ok": True, "status": "answered", "answers": {"Layout?": "Tabs"}}
        self.bridge.choose = spy
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
                f.write("<div>tabs mock</div>")
            rc, out, _ = self.cli("choose", "Layout?", "Sidebar=left nav", "Tabs=top tabs",
                                  "--html", f"Tabs={f.name}", "--timeout", "10")
        finally:
            self.bridge.choose = orig
            os.unlink(f.name)
        self.assertEqual((rc, out), (0, "Tabs"))
        opts = seen["questions"][0]["options"]
        self.assertEqual(opts[1]["html"], "<div>tabs mock</div>")
        self.assertNotIn("html", opts[0])

    def test_cli_choose(self):
        self.runner.on_notify = lambda argv: press(argv, "--button1-action")
        rc, out, _ = self.cli("choose", "Deploy?", "Yes=ship it", "No=wait", "--timeout", "10")
        self.assertEqual((rc, out), (0, "Yes"))


class FakePresenter:
    def __init__(self, ready=True):
        self.ready = ready
        self.shown = []
        self.closed = []
        self.infos = []
        self.on_present = None

    def present(self, rid, questions, deliver):
        if not self.ready:
            raise bridge_mod.NotReady("no")
        self.shown.append((rid, questions, deliver))
        if self.on_present:
            threading.Thread(target=self.on_present, args=(questions, deliver), daemon=True).start()

    def close(self, rid):
        self.closed.append(rid)

    def info(self, rid, title, text):
        if not self.ready:
            raise bridge_mod.NotReady("no")
        self.infos.append((title, text))


def answer_later(status, answers):
    def go(questions, deliver):
        time.sleep(0.1)
        deliver(status, answers)
    return go


class PopupTests(ChooseTests):
    def make_presenter(self):
        return FakePresenter()

    def notifications(self):
        return [c for c in self.runner.calls if os.path.basename(c[0]) == "termux-notification"]

    def test_desk_mode_opens_popup_without_notification(self):
        self.cli("mode", "desk")
        self.presenter.on_present = answer_later("answered", {"Which layout?": "Tabs"})
        res = self.choose([q("Which layout?", ["Sidebar", "Tabs", "Single page"])])
        self.assertEqual((res["status"], res["answers"]), ("answered", {"Which layout?": "Tabs"}))
        self.assertEqual(self.notifications(), [])

    def test_desk_mode_falls_back_to_notification_when_gui_not_ready(self):
        self.cli("mode", "desk")
        self.presenter.ready = False
        self.runner.on_notify = lambda argv: press(argv, "--button1-action")
        res = self.choose([q("A?", ["1", "2"])])
        self.assertEqual(res["answers"], {"A?": "1"})

    def test_away_tap_opens_popup_and_removes_notification(self):
        self.presenter.on_present = answer_later("answered", {"A?": "custom"})
        self.runner.on_notify = lambda argv: press(argv, "--action")
        res = self.choose([q("A?", ["1", "2", "3", "4"])])
        self.assertEqual(res["answers"], {"A?": "custom"})
        self.assertEqual(len(self.presenter.shown), 1)
        self.wait_calls(1, "termux-notification-remove")

    def test_button_answer_closes_open_popup(self):
        def both(argv):
            press(argv, "--action")
            threading.Timer(0.6, lambda: press(argv, "--button2-action")).start()
        self.runner.on_notify = both
        res = self.choose([q("A?", ["1", "2"])])
        self.assertEqual(res["answers"], {"A?": "2"})
        self.assertEqual(len(self.presenter.closed), 1)

    def test_tap_puts_notification_back_until_answered(self):
        self.runner.on_notify = lambda argv: press(argv, "--action")  # popup opens, never answered
        done = {}
        t = threading.Thread(target=lambda: done.update(res=self.choose([q("A?", ["1", "2"])])))
        t.start()
        first, again = self.wait_calls(2, "termux-notification")[:2]
        self.assertIn("--alert-once", again)
        self.assertNotIn("--alert-once", first)
        self.assertEqual(again[again.index("--id") + 1], first[first.index("--id") + 1])
        self.assertNotIn("--sound", again)
        press(again, "--button2-action")
        t.join(10)
        self.assertEqual(done["res"]["answers"], {"A?": "2"})
        self.assertEqual(len(self.wait_calls(2, "termux-notification")), 2)

    def test_popup_terminal_status(self):
        self.cli("mode", "desk")
        self.presenter.on_present = answer_later("terminal", {})
        self.assertEqual(self.choose([q("A?", ["1", "2"])])["status"], "terminal")

    def write_config(self, text):
        path = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        with open(path, "w") as f:
            f.write(text)
        self.addCleanup(os.unlink, path)

    def vibrations(self, n=None):
        """Durations passed to termux-vibrate, once the background player has finished."""
        deadline = time.time() + 5
        while time.time() < deadline:
            d = [c[c.index("-d") + 1] for c in self.runner.calls if os.path.basename(c[0]) == "termux-vibrate"]
            if n is None or len(d) >= n:
                return d
            time.sleep(0.02)
        self.fail(f"expected {n} termux-vibrate calls, got {self.runner.calls}")

    def test_custom_vibration_uses_own_channel_and_plays_pattern(self):
        self.write_config("TNOTIFY_VIBRATE=300,100,250,50,200\nTNOTIFY_SOUND=on\n")
        slept = []
        self.bridge.sleep = slept.append
        self.cli("notify", "x")
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertEqual(argv[argv.index("--channel") + 1], "tnotify")
        self.assertNotIn("--vibrate", argv)
        self.assertIn("--sound", argv)
        self.assertEqual(self.vibrations(3), ["300", "250", "200"])
        self.assertEqual(len(slept), 4)  # waits for on, off, on, off between the calls
        for got, want in zip(slept, [0.3, 0.1, 0.25, 0.05]):
            self.assertAlmostEqual(got, want, delta=0.05)
        for c in self.runner.calls:
            if os.path.basename(c[0]) == "termux-vibrate":
                self.assertNotIn("-f", c)  # a silent ringer stays silent
        chan = [c for c in self.runner.calls if "tnotify" in c and "--channel" not in c]
        self.assertEqual(len(chan), 1)
        self.assertIn("Claude-tnotify", chan[0])

    def test_channel_created_once_before_first_notification(self):
        self.write_config("TNOTIFY_VIBRATE=100\n")
        self.bridge.sleep = lambda s: None
        self.cli("notify", "a")
        self.cli("notify", "b")
        self.wait_calls(2, "termux-notification")
        creates = [c for c in self.runner.calls if "Claude-tnotify" in c]
        self.assertEqual(len(creates), 1)
        first_note = next(i for i, c in enumerate(self.runner.calls) if os.path.basename(c[0]) == "termux-notification")
        self.assertLess(self.runner.calls.index(creates[0]), first_note)

    def test_questions_use_custom_vibration_too(self):
        self.write_config("TNOTIFY_VIBRATE=300,100,300\n")
        self.bridge.sleep = lambda s: None
        self.runner.on_notify = lambda a: press(a, "--button1-action")
        self.choose([q("A?", ["1", "2"])])
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertEqual(argv[argv.index("--channel") + 1], "tnotify")
        self.assertEqual(self.vibrations(2), ["300", "300"])

    def test_falls_back_to_notification_vibrate_without_channel_support(self):
        self.write_config("TNOTIFY_VIBRATE=300,100,300\n")
        orig = self.runner.__call__

        def failing(argv, timeout=None):
            if "Claude-tnotify" in argv:
                self.runner.calls.append(argv)
                return 1, "", "no such command"
            return orig(argv, timeout=timeout)
        self.bridge.run = failing
        self.cli("notify", "x")
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertEqual(argv[argv.index("--vibrate") + 1], "300,100,300")
        self.assertNotIn("--channel", argv)
        time.sleep(0.2)
        self.assertEqual(self.vibrations(), [])

    def test_vibration_off_by_default(self):
        self.cli("notify", "x")
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertNotIn("--vibrate", argv)
        self.assertNotIn("--channel", argv)
        time.sleep(0.2)
        self.assertEqual([c for c in self.runner.calls if os.path.basename(c[0]) != "termux-notification"], [])

    def test_tapping_plain_notification_opens_full_text_popup(self):
        self.cli("notify", "short", "-t", "Build")
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertIn("--action", argv)
        press(argv, "--action")
        deadline = time.time() + 5
        while not self.presenter.infos and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.presenter.infos, [("Build", "short")])

    def test_notify_detail_shown_in_popup(self):
        self.raw("/notify", json.dumps({"title": "T", "content": "first", "detail": "first\nall the rest"}).encode())
        press(self.wait_calls(1, "termux-notification")[0], "--action")
        deadline = time.time() + 5
        while not self.presenter.infos and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.presenter.infos, [("T", "first\nall the rest")])

    def test_old_plain_notifications_are_forgotten(self):
        for i in range(bridge_mod.MAX_NOTES + 5):
            self.bridge.remember_note("t", str(i))
        self.assertEqual(len(self.bridge.notes), bridge_mod.MAX_NOTES)

    def test_open_with_bad_nonce(self):
        self.assertEqual(self.raw("/_open/abc?k=bad", b"", token=None), 404)

    def test_desk_ask_uses_popup_free_text(self):
        self.cli("mode", "desk")
        self.presenter.on_present = answer_later("answered", {"Commit message?": "fix it"})
        self.assertEqual(self.cli("ask", "Commit message?", "--timeout", "10")[1], "fix it")
        self.assertEqual(self.presenter.shown[0][1][0]["options"], [])


class DialogFallbackTests(ChooseTests):
    """No Termux:GUI: a tapped plain notification falls back to termux-dialog; a question does not."""

    def test_plain_notification_tap_shows_confirm_dialog(self):
        self.cli("notify", "hello there", "-t", "Hi")
        press(self.wait_calls(1, "termux-notification")[0], "--action")
        dialog = self.wait_calls(1, "termux-dialog")[0]
        self.assertEqual(dialog[1:], ["confirm", "-t", "Hi", "-i", "hello there"])

    def test_question_tap_keeps_notification_instead_of_dialog(self):
        self.runner.on_notify = lambda argv: press(argv, "--action")
        done = {}
        t = threading.Thread(target=lambda: done.update(res=self.choose([q("A?", ["1", "2"])])))
        t.start()
        again = self.wait_calls(2, "termux-notification")[1]
        self.assertIn("--alert-once", again)
        toast = self.wait_calls(1, "termux-toast")[0]
        self.assertEqual(toast[toast.index("-b") + 1], "red")
        self.assertIn("Tap the notification to retry", toast[-1])
        press(again, "--button2-action")
        t.join(10)
        self.assertEqual(done["res"]["answers"], {"A?": "2"})
        self.assertNotIn("termux-dialog", [os.path.basename(c[0]) for c in self.runner.calls])


class ToastPlanTests(unittest.TestCase):
    """A toast of N seconds is made of short (2 s) and long (3.5 s) toasts: the total closest to N, never below."""

    def test_plans(self):
        for secs, plan in [(1, ["short"]), (2, ["short"]), (3, ["long"]), (3.5, ["long"]), (4, ["short", "short"]),
                           (5, ["long", "short"]), (6, ["short", "short", "short"]), (7, ["long", "long"]),
                           (9, ["long", "long", "short"]), (0, [])]:
            with self.subTest(secs=secs):
                self.assertEqual(bridge_mod.toast_plan(secs), plan)

    def test_never_below_and_closest(self):
        for tenths in range(1, 400):
            n = tenths / 10
            plan = bridge_mod.toast_plan(n)
            total = sum(2 if p == "short" else 3.5 for p in plan)
            self.assertGreaterEqual(total, n)
            self.assertLess(total - n, 2, n)


class NoteModeTests(ChooseTests):
    """notes=toast: plain notification text as a toast; questions only in the GUI popup, never termux-dialog."""
    gui = True

    def make_presenter(self):
        return FakePresenter(ready=self.gui)

    def setUp(self):
        super().setUp()
        self.cfgfile = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        self.addCleanup(lambda: os.path.exists(self.cfgfile) and os.unlink(self.cfgfile))
        self.slept = []
        self.bridge.sleep = self.slept.append

    def config(self, **kv):
        with open(self.cfgfile, "w") as f:
            f.writelines(f"TNOTIFY_{k.upper()}={v}\n" for k, v in kv.items())

    def toasts(self, n=1):
        return self.wait_calls(n, "termux-toast")

    def tap_note(self, text="hello there", title="Hi"):
        self.cli("notify", text, "-t", title)
        press(self.wait_calls(1, "termux-notification")[0], "--action")

    def test_popup_mode_is_default(self):
        self.tap_note()
        deadline = time.time() + 5
        while not self.presenter.infos and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.presenter.infos, [("Hi", "hello there")])

    def test_toast_mode_shows_note_as_toasts_for_duration(self):
        self.config(notes="toast", toast_duration="5")
        self.tap_note()
        self.toasts(2)
        time.sleep(0.2)
        calls = self.wait_calls(1, "termux-toast")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("-s", calls[0])          # long first ...
        self.assertIn("-s", calls[1])             # ... then short: 3.5 + 2 = 5.5 >= 5
        self.assertEqual(calls[0][-1], "Hi\nhello there")
        self.assertEqual(self.presenter.infos, [])
        self.assertNotIn("termux-dialog", [os.path.basename(c[0]) for c in self.runner.calls])

    def test_toast_mode_question_uses_gui(self):
        self.config(notes="toast")
        self.presenter.on_present = answer_later("answered", {"A?": "2"})
        self.runner.on_notify = lambda argv: press(argv, "--action")
        self.assertEqual(self.choose([q("A?", ["1", "2"])])["answers"], {"A?": "2"})


class NoteModeNoGuiTests(NoteModeTests):
    gui = False

    def test_popup_mode_is_default(self):
        self.tap_note()
        self.assertEqual(self.wait_calls(1, "termux-dialog")[0][1], "confirm")

    def test_toast_mode_question_without_gui_shows_error_toast(self):
        self.config(notes="toast", toast_duration="2")
        self.runner.on_notify = lambda argv: press(argv, "--action")
        res = self.choose([q("A?", ["1", "2"])], timeout=1)
        self.assertEqual(res["status"], "timeout")
        toast = self.toasts(1)[0]
        self.assertIn("-s", toast)
        self.assertEqual(toast[toast.index("-b") + 1], "red")
        self.assertIn("Termux:GUI", toast[-1])
        self.assertNotIn("termux-dialog", [os.path.basename(c[0]) for c in self.runner.calls])

    def test_toast_mode_question_uses_gui(self):
        pass

    def test_error_toast_leaves_notification_buttons_usable(self):
        """The tap clears the notification; it comes back so "answer with the buttons" can be followed."""
        self.config(notes="toast", toast_duration="2")
        self.runner.on_notify = lambda argv: press(argv, "--action")
        done = {}
        t = threading.Thread(target=lambda: done.update(res=self.choose([q("A?", ["1", "2"])])))
        t.start()
        again = self.wait_calls(2, "termux-notification")[1]
        self.assertIn("--alert-once", again)
        self.toasts(1)
        press(again, "--button1-action")
        t.join(10)
        self.assertEqual(done["res"]["answers"], {"A?": "1"})

    def test_toast_mode_note_without_gui_still_toasts(self):
        self.config(notes="toast", toast_duration="2")
        self.tap_note()
        self.assertEqual(self.toasts(1)[0][-1], "Hi\nhello there")


class DebugTests(NoteModeTests):
    gui = False

    def test_off_by_default_no_toasts(self):
        self.cli("notify", "x")
        self.wait_calls(1, "termux-notification")
        time.sleep(0.3)
        self.assertEqual([c for c in self.runner.calls if os.path.basename(c[0]) == "termux-toast"], [])

    def test_error_level_toasts_errors_in_red(self):
        self.config(debug="error", toast_duration="2")
        self.bridge.log("error", "boom")
        toast = self.toasts(1)[0]
        self.assertEqual((toast[toast.index("-b") + 1], toast[-1]), ("red", "tnotify error: boom"))
        self.bridge.log("info", "fine")
        time.sleep(0.3)
        self.assertEqual(len([c for c in self.runner.calls if os.path.basename(c[0]) == "termux-toast"]), 1)

    def test_all_level_toasts_info_too(self):
        self.config(debug="all", toast_duration="2")
        self.cli("notify", "x")
        toast = self.toasts(1)[0]
        self.assertNotIn("-b", toast)
        self.assertIn("notification", toast[-1])

    def test_popup_fallback_is_logged_as_error(self):
        self.config(debug="error", toast_duration="2")
        self.tap_note()
        self.wait_calls(1, "termux-dialog")
        self.assertIn("Termux:GUI", self.toasts(1)[0][-1])

    def test_popup_mode_is_default(self):
        pass

    def test_toast_mode_question_uses_gui(self):
        pass

    def test_toast_mode_shows_note_as_toasts_for_duration(self):
        pass


class CancelTests(ChooseTests):
    """A question answered elsewhere (in the terminal) is cancelled: notification removed, popup closed."""

    def make_presenter(self):
        return FakePresenter()

    def choose_async(self, session="s1", timeout=10):
        out = {}

        def go():
            req = urllib.request.Request(self.url + "/choose", method="POST", headers={"Authorization": "Bearer " + TOKEN},
                                         data=json.dumps({"questions": [q("A?", ["1", "2"])], "timeout": timeout,
                                                          "session": session}).encode())
            with urllib.request.urlopen(req, timeout=timeout + 10) as r:
                out.update(json.loads(r.read()))
        t = threading.Thread(target=go, daemon=True)
        t.start()
        self.wait_calls(1, "termux-notification")
        return t, out

    def test_cancel_by_session(self):
        t, out = self.choose_async()
        self.assertEqual(self.raw("/cancel", json.dumps({"session": "s1"}).encode()), 200)
        t.join(5)
        self.assertEqual(out["status"], "cancelled")
        self.wait_calls(1, "termux-notification-remove")
        self.assertEqual(len(self.presenter.closed), 1)

    def test_cancel_other_session_keeps_question(self):
        t, out = self.choose_async(timeout=1)
        self.raw("/cancel", json.dumps({"session": "other"}).encode())
        t.join(5)
        self.assertEqual(out["status"], "timeout")

    def test_client_disconnect_cancels(self):
        import socket
        body = json.dumps({"questions": [q("A?", ["1", "2"])], "timeout": 30}).encode()
        sock = socket.create_connection(self.httpd.server_address)
        sock.sendall(b"POST /choose HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode() +
                     b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        self.wait_calls(1, "termux-notification")
        sock.close()
        self.wait_calls(1, "termux-notification-remove")


class DismissHookTests(Base):
    """Phone notifications go away when Claude is busy again or the question was answered in the terminal."""

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()

    def run_hook(self, ev, **env):
        env.setdefault("TNOTIFY_STATE_DIR", self.state)
        ev = {"session_id": "s1", "cwd": "/p", **ev}
        return subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")],
                              input=json.dumps(ev), text=True, capture_output=True,
                              env=dict(os.environ, **env), timeout=40)

    def removed(self):
        time.sleep(0.3)
        return [c[1:] for c in self.runner.calls if os.path.basename(c[0]) == "termux-notification-remove"]

    def done(self):
        self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "done"})
        self.wait_calls(1, "termux-notification")

    def test_tool_use_removes_done_once(self):
        self.done()
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}})
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}})
        self.assertEqual(self.removed(), [["claude-p"]])

    def test_prompt_removes_done(self):
        self.done()
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "next"})
        self.assertEqual(self.removed(), [["claude-p"]])

    def test_needs_input_removed_after_tool_ran(self):
        self.run_hook({"hook_event_name": "Notification", "message": "Claude needs permission",
                       "notification_type": "permission_prompt"})
        self.wait_calls(1, "termux-notification")
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {}, "tool_response": {}})
        self.assertEqual(self.removed(), [["claude-p"]])

    def test_other_session_activity_keeps_it(self):
        self.done()
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s2"})
        self.assertEqual(self.removed(), [])

    def test_nothing_shown_no_bridge_call(self):
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash"})
        self.assertEqual(self.runner.calls, [])

    def test_question_answered_in_terminal_cancels_phone_question(self):
        out = {}
        ev = {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion",
              "tool_input": {"questions": [q("A?", ["1", "2"])]}}
        t = threading.Thread(target=lambda: out.update(p=self.run_hook(ev)), daemon=True)
        t.start()
        self.wait_calls(1, "termux-notification")
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion",
                       "tool_input": {"questions": [q("A?", ["1", "2"])], "answers": {"A?": "1"}}})
        t.join(10)
        self.assertEqual((out["p"].returncode, out["p"].stdout), (0, ""))
        self.wait_calls(1, "termux-notification-remove")

    def test_hooks_json_registers_tool_events(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        for ev in ("PreToolUse", "PostToolUse"):
            self.assertTrue(any("notify-hook.py" in h["command"] for e in hooks[ev] for h in e["hooks"]), ev)
        self.assertIn("AskUserQuestion", [e.get("matcher") for e in hooks["PostToolUse"]])


class GuiStartupTests(unittest.TestCase):
    def test_make_presenter_uses_termuxgui_when_importable(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        import fake_termuxgui
        p = bridge_mod.make_presenter(importer=lambda name: fake_termuxgui, start=False)
        self.assertIsInstance(p, bridge_mod.Presenter)

    def test_make_presenter_none_without_termuxgui(self):
        def missing(name):
            raise ImportError(name)
        self.assertIsNone(bridge_mod.make_presenter(importer=missing, start=False))

    def test_gui_python_choice(self):
        f = bridge_mod.gui_python
        self.assertEqual(f(env={"TNOTIFY_PYTHON": "/x/py"}, home="/h", current="/usr/bin/python3",
                           exists=lambda p: True), "/x/py")
        self.assertEqual(f(env={}, home="/h", current="/usr/bin/python3",
                           exists=lambda p: p == "/h/.venv/bin/python3"), "/h/.venv/bin/python3")
        self.assertIsNone(f(env={}, home="/h", current="/h/.venv/bin/python3", exists=lambda p: True))
        self.assertIsNone(f(env={}, home="/h", current="/usr/bin/python3", exists=lambda p: False))
        self.assertIsNone(f(env={"TNOTIFY_REEXEC": "1"}, home="/h", current="/usr/bin/python3",
                            exists=lambda p: True))


class SlashCommandTests(Base):
    def run_command_file(self, name):
        path = os.path.join(ROOT, "commands", name + ".md")
        with open(path) as f:
            text = f.read()
        self.assertTrue(text.startswith("---\n"), "needs frontmatter")
        self.assertIn("description:", text.split("---")[1])
        m = re.search(r"!\x60([^\x60]+)\x60", text)
        self.assertIsNotNone(m, "needs an inline !-command")
        cmd = m.group(1).replace("${CLAUDE_PLUGIN_ROOT}", ROOT)
        return subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=20)

    def test_mode_commands_switch_mode(self):
        for name, mode in (("tdesk", "desk"), ("tsilent", "silent"), ("taway", "away")):
            with self.subTest(name=name):
                p = self.run_command_file(name)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(mode, p.stdout)
                self.assertEqual(self.cli("mode")[1], mode)


class HookTests(Base):
    def test_build_stop(self):
        t, c, detail = hook.build({"hook_event_name": "Stop", "cwd": "/x/proj",
                                   "last_assistant_message": "\n**Done** fixing tests.\nmore"})
        self.assertEqual(t, "✅ Claude done · proj")
        self.assertEqual(c, "Done fixing tests.")
        self.assertEqual(detail, "**Done** fixing tests.\nmore")

    def test_stop_hook_sends_full_message_as_detail(self):
        msg = "Done fixing tests.\n\nDetails: 3 files changed."
        p = self.run_hook({"hook_event_name": "Stop", "cwd": "/p", "last_assistant_message": msg})
        self.assertEqual(p.returncode, 0)
        argv = self.wait_calls(1, "termux-notification")[0]
        self.assertIn("Done fixing tests.", argv)
        nid = [k for k, v in self.bridge.notes.items()][-1]
        self.assertEqual(self.bridge.notes[nid]["text"], msg)

    def test_build_stop_transcript_fallback(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant",
                                "content": [{"type": "text", "text": "All green."}]}}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant",
                                "content": [{"type": "tool_use", "name": "Bash"}]}}) + "\n")
        try:
            self.assertEqual(hook.build({"hook_event_name": "Stop", "cwd": "/p",
                                         "transcript_path": f.name})[1], "All green.")
        finally:
            os.unlink(f.name)

    def test_skips(self):
        self.assertIsNone(hook.build({"hook_event_name": "Notification", "notification_type": "idle_prompt"}))
        self.assertIsNone(hook.build({"hook_event_name": "Stop", "stop_hook_active": True}))
        self.assertIsNone(hook.build({"hook_event_name": "PreToolUse", "tool_name": "Bash"}))

    def test_ask_question(self):
        _, c = hook.build({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "cwd": "/p",
                           "tool_input": {"questions": [{"question": "Which DB?"}, {"question": "x"}]}})
        self.assertEqual(c, "Which DB? (+1 more)")

    def run_hook(self, ev, **env):
        if not hasattr(self, "state"):
            self.state = tempfile.mkdtemp()
        env.setdefault("TNOTIFY_STATE_DIR", self.state)
        return subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")],
                              input=json.dumps(ev), text=True, capture_output=True,
                              env=dict(os.environ, **env), timeout=20)

    def test_hook_end_to_end(self):
        p = self.run_hook({"hook_event_name": "Notification", "message": "Claude needs your permission",
                           "notification_type": "permission_prompt", "cwd": "/a/b/my proj"})
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        argv = self.wait_calls()[-1]
        self.assertIn("Claude needs your permission", argv)
        self.assertEqual(argv[argv.index("--id") + 1], "claude-my_proj")

    def test_hook_silent_when_unreachable(self):
        p = self.run_hook({"hook_event_name": "Stop", "cwd": "/p", "last_assistant_message": "x"},
                          TNOTIFY_URL="http://127.0.0.1:1")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def ask_event(self, questions):
        return {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion", "cwd": "/a/proj",
                "tool_input": {"questions": questions}}

    def test_ask_user_question_answered_from_phone(self):
        self.runner.on_notify = lambda argv: press(argv, "--button2-action")
        qs = [q("Which layout?", ["Sidebar", "Tabs", "Single page"], header="UI")]
        p = self.run_hook(self.ask_event(qs))
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PermissionRequest")
        self.assertEqual(out["decision"]["behavior"], "allow")
        self.assertEqual(out["decision"]["updatedInput"]["questions"], qs)
        self.assertEqual(out["decision"]["updatedInput"]["answers"], {"Which layout?": "Tabs"})
        notif = self.wait_calls(1, "termux-notification")[0]
        self.assertIn("proj", notif[notif.index("-t") + 1])

    def test_ask_user_question_terminal_falls_back(self):
        self.runner.on_notify = lambda argv: press(argv, "--button1-action")
        p = self.run_hook(self.ask_event([q("A?", ["1", "2", "3", "4"])]))
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def test_ask_user_question_bridge_down_falls_back(self):
        p = self.run_hook(self.ask_event([q("A?", ["1", "2"])]), TNOTIFY_URL="http://127.0.0.1:1")
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def test_other_permission_requests_ignored(self):
        p = self.run_hook({"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {}})
        self.assertEqual((p.returncode, p.stdout), (0, ""))
        self.assertEqual(self.runner.calls, [])

    def test_user_prompt_submit_tells_claude_the_mode(self):
        self.cli("mode", "desk")
        p = self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "hi", "cwd": "/p"})
        ctx = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("desk", ctx["additionalContext"])
        self.assertIn("tnotify", ctx["additionalContext"])
        self.assertIn("choose", ctx["additionalContext"])

    def test_silent_mode_disables_every_hook(self):
        self.cli("mode", "silent")
        events = [
            {"hook_event_name": "Stop", "cwd": "/p", "last_assistant_message": "x"},
            {"hook_event_name": "Notification", "message": "m", "notification_type": "permission_prompt"},
            {"hook_event_name": "UserPromptSubmit", "prompt": "hi"},
            self.ask_event([q("A?", ["1", "2"])]),
        ]
        for ev in events:
            with self.subTest(ev=ev["hook_event_name"]):
                p = self.run_hook(ev)
                self.assertEqual((p.returncode, p.stdout), (0, ""))
        time.sleep(0.3)
        self.assertEqual(self.runner.calls, [])

    def test_hooks_json_registration(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        # questions go through PermissionRequest; tool hooks only dismiss, and only run when something is showing
        for e in hooks["PreToolUse"]:
            self.assertIsNone(e.get("matcher"))
            self.assertIn("/shown/", e["hooks"][0]["command"])
        perm = hooks["PermissionRequest"][0]
        self.assertEqual(perm["matcher"], "AskUserQuestion")
        self.assertGreaterEqual(perm["hooks"][0]["timeout"], 660)
        for ev in ("Stop", "Notification", "UserPromptSubmit"):
            self.assertIn("notify-hook.py", hooks[ev][0]["hooks"][0]["command"])

    def test_hook_disabled(self):
        self.run_hook({"hook_event_name": "Stop", "cwd": "/p", "last_assistant_message": "x"}, TNOTIFY_HOOKS="0")
        time.sleep(0.3)
        self.assertEqual(self.runner.calls, [])

    def test_hook_garbage_input(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")], input="not json",
                           text=True, capture_output=True, timeout=20)
        self.assertEqual(p.returncode, 0)


class PermissionTests(Base):
    """'Claude needs your permission' notifications: phone setting and AskUserQuestion suppression."""

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()
        self.cfgfile = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        self.addCleanup(lambda: os.path.exists(self.cfgfile) and os.unlink(self.cfgfile))

    def set_permission(self, value):
        with open(self.cfgfile, "w") as f:
            f.write(f"TNOTIFY_PERMISSION={value}\n")

    def run_hook(self, ev, **env):
        env.setdefault("TNOTIFY_STATE_DIR", self.state)
        return subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")],
                              input=json.dumps(ev), text=True, capture_output=True,
                              env=dict(os.environ, **env), timeout=20)

    def perm(self, session="s1", message="Claude needs your permission to use Bash"):
        p = self.run_hook({"hook_event_name": "Notification", "session_id": session, "cwd": "/p",
                           "message": message, "notification_type": "permission_prompt"})
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def notified(self):
        time.sleep(0.4)
        return len([c for c in self.runner.calls if os.path.basename(c[0]) == "termux-notification"])

    def write_marker(self, active, age, session="s1"):
        os.makedirs(os.path.join(self.state, "asking"), exist_ok=True)
        with open(os.path.join(self.state, "asking", session), "w") as f:
            json.dump({"active": active, "t": time.time() - age}, f)

    def test_mode_reports_permission_setting(self):
        self.assertIs(client.call("/mode")["permission"], True)
        self.set_permission("off")
        self.assertIs(client.call("/mode")["permission"], False)

    def test_permission_off_skips_only_permission_prompts(self):
        self.set_permission("off")
        self.perm()
        self.assertEqual(self.notified(), 0)
        self.run_hook({"hook_event_name": "Notification", "session_id": "s1", "cwd": "/p",
                       "message": "Claude Code needs your input", "notification_type": "elicitation_dialog"})
        self.run_hook({"hook_event_name": "Stop", "session_id": "s1", "cwd": "/p", "last_assistant_message": "x"})
        self.assertEqual(self.notified(), 2)

    def test_permission_on_by_default(self):
        self.perm()
        self.assertEqual(self.notified(), 1)

    def test_ask_user_question_permission_message_skipped(self):
        self.perm(message="Claude needs your permission to use AskUserQuestion")
        self.assertEqual(self.notified(), 0)

    def test_skipped_while_question_is_on_the_phone(self):
        self.write_marker(True, 120)
        self.perm()
        self.assertEqual(self.notified(), 0)
        self.perm(session="other")
        self.assertEqual(self.notified(), 1)

    def test_skipped_shortly_after_question_ends_then_back(self):
        self.write_marker(False, 5)
        self.perm()
        self.assertEqual(self.notified(), 0)
        self.write_marker(False, 120)
        self.perm()
        self.assertEqual(self.notified(), 1)

    def test_stale_active_marker_expires(self):
        self.write_marker(True, 10_000)
        self.perm()
        self.assertEqual(self.notified(), 1)

    def test_question_hook_marks_session_while_waiting(self):
        seen = {}

        def on_notify(argv):
            with open(os.path.join(self.state, "asking", "s1")) as f:
                seen["during"] = json.load(f)["active"]
            press(argv, "--button2-action")

        self.runner.on_notify = on_notify
        p = self.run_hook({"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion",
                           "session_id": "s1", "cwd": "/p",
                           "tool_input": {"questions": [q("A?", ["x", "y", "z"])]}})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(seen["during"])
        with open(os.path.join(self.state, "asking", "s1")) as f:
            self.assertFalse(json.load(f)["active"])


class IdleTests(Base):
    """idle setting (phone config TNOTIFY_IDLE): which background work keeps "done" from being sent."""

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()
        self.cfgfile = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        self.addCleanup(lambda: os.path.exists(self.cfgfile) and os.unlink(self.cfgfile))

    def set_idle(self, value):
        with open(self.cfgfile, "w") as f:
            f.write(f"TNOTIFY_IDLE={value}\n")

    def run_hook(self, ev, **env):
        env.setdefault("TNOTIFY_STATE_DIR", self.state)
        env.setdefault("TNOTIFY_CLAUDE_PID", str(os.getpid()))
        return subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")],
                              input=json.dumps(ev), text=True, capture_output=True,
                              env=dict(os.environ, **env), timeout=20)

    def agent(self, kind, aid="a1", session="s1"):
        p = self.run_hook({"hook_event_name": kind, "session_id": session, "agent_id": aid,
                           "agent_type": "general-purpose", "cwd": "/p"})
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def stop(self, session="s1"):
        return self.run_hook({"hook_event_name": "Stop", "session_id": session, "cwd": "/p",
                              "last_assistant_message": "done"})

    def notified(self):
        time.sleep(0.4)
        return len([c for c in self.runner.calls if os.path.basename(c[0]) == "termux-notification"])

    def bg_shell(self):
        p = subprocess.Popen(["sh", "-c", ": /x/.claude/shell-snapshots/snapshot-bash-1.sh; sleep 30; true"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_mode_reports_idle_conditions(self):
        with urllib.request.urlopen(urllib.request.Request(
                self.url + "/mode", headers={"Authorization": "Bearer " + TOKEN})) as r:
            self.assertEqual(json.load(r)["idle"], [])
        self.set_idle("shells,agents,bogus")
        self.assertEqual(client.call("/mode")["idle"], ["agents", "shells"])

    def test_agent_hooks_are_local_and_quiet(self):
        self.cli("mode", "silent")
        self.agent("SubagentStart")
        self.agent("SubagentStop")
        self.assertEqual(self.runner.calls, [])

    def test_default_turn_ignores_background_agents(self):
        self.agent("SubagentStart")
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_running_agent_holds_done_until_it_stops(self):
        self.set_idle("agents")
        self.agent("SubagentStart")
        self.assertEqual((self.stop().returncode, self.notified()), (0, 0))
        self.agent("SubagentStop")
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_agents_are_per_session(self):
        self.set_idle("agents")
        self.agent("SubagentStart", session="other")
        self.stop(session="s1")
        self.assertEqual(self.notified(), 1)

    def test_stale_agent_entries_expire(self):
        self.set_idle("agents")
        self.agent("SubagentStart")
        path = os.path.join(self.state, "agents", "s1.json")
        with open(path) as f:
            data = json.load(f)
        with open(path, "w") as f:
            json.dump({k: dict(v, t=v["t"] - 7 * 3600) for k, v in data.items()}, f)
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_old_agent_file_format_still_counts(self):
        self.set_idle("agents")
        os.makedirs(os.path.join(self.state, "agents"))
        with open(os.path.join(self.state, "agents", "s1.json"), "w") as f:
            json.dump({"a1": time.time()}, f)
        self.stop()
        self.assertEqual(self.notified(), 0)

    def test_interrupted_agent_does_not_hold_done(self):
        # Esc on a running subagent: Claude Code writes the interruption into its transcript
        # but never sends SubagentStop
        self.set_idle("agents")
        self.agent("SubagentStart")
        tdir = tempfile.mkdtemp()
        transcript = os.path.join(tdir, "s1.jsonl")
        open(transcript, "w").close()
        sub = os.path.join(tdir, "s1", "subagents")
        os.makedirs(sub)
        entry = lambda kind, text: json.dumps({"type": kind, "agentId": "a1", "message": {
            "role": kind, "content": [{"type": "text", "text": text}]}}) + "\n"
        with open(os.path.join(sub, "agent-a1.jsonl"), "w") as f:
            f.write(entry("assistant", "working"))
        stop = lambda: self.run_hook({"hook_event_name": "Stop", "session_id": "s1", "cwd": "/p",
                                      "transcript_path": transcript, "last_assistant_message": "done"})
        stop()
        self.assertEqual(self.notified(), 0)
        with open(os.path.join(sub, "agent-a1.jsonl"), "a") as f:
            f.write(entry("user", "[Request interrupted by user for tool use]"))
        stop()
        self.assertEqual(self.notified(), 1)

    def test_agents_of_an_exited_claude_do_not_hold_done(self):
        # e.g. Claude was quit or crashed and the session resumed: its agents are gone
        self.set_idle("agents")
        dead = subprocess.Popen(["true"])
        dead.wait()
        p = self.run_hook({"hook_event_name": "SubagentStart", "session_id": "s1", "agent_id": "a1", "cwd": "/p"},
                          TNOTIFY_CLAUDE_PID=str(dead.pid))
        self.assertEqual(p.returncode, 0)
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_background_shell_holds_done(self):
        self.set_idle("shells")
        p = self.bg_shell()
        time.sleep(0.2)
        self.stop()
        self.assertEqual(self.notified(), 0)
        p.kill()
        p.wait()
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_only_selected_conditions_count(self):
        self.set_idle("agents")
        self.bg_shell()
        time.sleep(0.2)
        self.stop()
        self.assertEqual(self.notified(), 1)

    def test_both_conditions(self):
        self.set_idle("agents,shells")
        self.agent("SubagentStart")
        self.stop()
        self.assertEqual(self.notified(), 0)
        self.agent("SubagentStop")
        self.bg_shell()
        time.sleep(0.2)
        self.stop()
        self.assertEqual(self.notified(), 0)

    def test_needs_input_is_never_held(self):
        self.set_idle("agents,shells")
        self.agent("SubagentStart")
        self.run_hook({"hook_event_name": "Notification", "session_id": "s1", "message": "perm",
                       "notification_type": "permission_prompt", "cwd": "/p"})
        self.assertEqual(self.notified(), 1)

    def test_hooks_json_registers_agent_events(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        for ev in ("SubagentStart", "SubagentStop"):
            self.assertIn("notify-hook.py", hooks[ev][0]["hooks"][0]["command"])


class SettleTests(Base):
    """settle: "done" waits a few seconds and is dropped if Claude starts another turn meanwhile."""
    SETTLE = "0.6"

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()
        self.cfgfile = os.path.join(os.environ["TNOTIFY_CONFIG_DIR"], "config")
        self.addCleanup(lambda: os.path.exists(self.cfgfile) and os.unlink(self.cfgfile))

    notified = IdleTests.notified

    def run_hook(self, ev, **env):
        env.setdefault("TNOTIFY_SETTLE", self.SETTLE)
        env.setdefault("TNOTIFY_STATE_DIR", self.state)
        env.setdefault("TNOTIFY_CLAUDE_PID", str(os.getpid()))
        return subprocess.run([sys.executable, os.path.join(ROOT, "hooks/notify-hook.py")],
                              input=json.dumps(ev), text=True, capture_output=True,
                              env=dict(os.environ, **env), timeout=20)

    def transcript(self, *entries, session="s1"):
        path = os.path.join(self.state, session + ".jsonl")
        with open(path, "a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return path

    def stop(self, text="done", session="s1"):
        path = self.transcript({"type": "assistant", "message": {"role": "assistant", "content": text}},
                               session=session)
        return self.run_hook({"hook_event_name": "Stop", "session_id": session, "cwd": "/p",
                              "transcript_path": path, "last_assistant_message": text})

    def wait_settle(self):
        time.sleep(float(self.SETTLE) + 0.8)

    def contents(self):
        out = []
        for c in self.runner.calls:
            if os.path.basename(c[0]) == "termux-notification":
                out.append(c[c.index("-c") + 1])
        return out

    def test_hook_returns_without_waiting(self):
        t = time.time()
        self.assertEqual(self.stop().returncode, 0)
        self.assertLess(time.time() - t, float(self.SETTLE))
        self.assertEqual(self.notified(), 0)

    def test_quiet_session_notifies_after_settle(self):
        self.stop()
        self.wait_settle()
        self.assertEqual(self.notified(), 1)

    def test_new_turn_in_transcript_cancels(self):
        self.stop()
        self.transcript({"type": "system", "subtype": "stop_hook_summary"})
        self.transcript({"type": "user", "message": {"role": "user", "content": "<task-notification>"}})
        self.wait_settle()
        self.assertEqual(self.notified(), 0)

    def test_system_entries_do_not_cancel(self):
        self.stop()
        self.transcript({"type": "system", "subtype": "stop_hook_summary"})
        self.wait_settle()
        self.assertEqual(self.notified(), 1)

    def test_user_prompt_cancels(self):
        self.stop()
        self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "/p", "prompt": "go on"})
        self.wait_settle()
        self.assertEqual(self.notified(), 0)

    def test_later_stop_replaces_earlier(self):
        self.stop("first")
        self.stop("second")
        self.wait_settle()
        self.assertEqual(self.contents(), ["second"])

    def test_sessions_are_independent(self):
        self.stop(session="a")
        self.stop(session="b")
        self.wait_settle()
        self.assertEqual(self.notified(), 2)

    def test_silent_during_settle_drops_done(self):
        self.stop()
        self.cli("mode", "silent")
        self.wait_settle()
        self.assertEqual(self.notified(), 0)

    def test_needs_input_is_not_delayed(self):
        self.run_hook({"hook_event_name": "Notification", "session_id": "s1", "message": "perm",
                       "notification_type": "permission_prompt", "cwd": "/p"})
        self.assertEqual(self.notified(), 1)

    def test_settle_from_phone_config(self):
        with open(self.cfgfile, "w") as f:
            f.write("TNOTIFY_SETTLE=7\n")
        self.assertEqual(client.call("/mode")["settle"], 7.0)
        os.unlink(self.cfgfile)
        self.assertEqual(client.call("/mode")["settle"], 10.0)


if __name__ == "__main__":
    unittest.main()
