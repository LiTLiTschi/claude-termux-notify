import base64
import importlib.machinery
import importlib.util
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import fake_termuxgui as tg  # noqa: E402


def load(name, rel):
    loader = importlib.machinery.SourceFileLoader(name, os.path.join(ROOT, rel))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


gui = load("tnotify_gui", "bridge/tnotify_gui.py")


def q(question, labels, multi=False, **extra):
    opts = [{"label": l, "description": f"about {l}", "preview": "", "html": ""} for l in labels]
    for o in opts:
        o.update(extra.get(o["label"], {}))
    return {"question": question, "header": "Pick", "multiSelect": multi, "options": opts}


class Collector:
    def __init__(self):
        self.calls = []
        self.done = threading.Event()

    def __call__(self, status, answers):
        self.calls.append((status, answers))
        self.done.set()

    def wait(self):
        assert self.done.wait(5), "deliver was not called"
        time.sleep(0.05)
        return self.calls


class PresenterTests(unittest.TestCase):
    def setUp(self):
        tg.Connection.instances.clear()
        tg.Connection.fail_next = 0
        self.p = gui.Presenter(tg, retry_delay=0.05)
        self.p.start()
        self.assertTrue(self.p.wait_ready(5))
        self.c = tg.Connection.instances[-1]

    def tearDown(self):
        self.p.stop()

    def show(self, questions):
        d = Collector()
        self.p.present("r1", questions, d)
        return d, self.c.activities[-1]

    def find(self, act, cls, text=None):
        for v in act.views:
            if type(v) is cls and (text is None or getattr(v, "text", None) == text):
                return v
        raise AssertionError(f"no {cls.__name__} {text!r} in {[(type(v).__name__, getattr(v, 'text', '')) for v in act.views]}")

    def click(self, act, view, **extra):
        self.c.push(tg.Event.click, aid=act.aid, id=view.id, **extra)

    def test_single_choice_button_answers_and_closes(self):
        d, act = self.show([q("Which layout?", ["Sidebar", "Tabs"])])
        self.assertTrue(act.dialog)
        self.assertIsNotNone(self.find(act, tg.TextView, "Which layout?"))
        self.assertIsNotNone(self.find(act, tg.TextView, "about Tabs"))
        self.click(act, self.find(act, tg.Button, "Tabs"))
        self.assertEqual(d.wait(), [("answered", {"Which layout?": "Tabs"})])
        self.assertTrue(act.finished)

    def test_other_text_answer(self):
        d, act = self.show([q("Which layout?", ["Sidebar", "Tabs"])])
        self.find(act, tg.EditText).text = "both, please"
        self.click(act, self.find(act, tg.Button, "Send"))
        self.assertEqual(d.wait(), [("answered", {"Which layout?": "both, please"})])

    def test_terminal_button(self):
        d, act = self.show([q("A?", ["1", "2"])])
        self.click(act, self.find(act, tg.Button, "Terminal"))
        self.assertEqual(d.wait(), [("terminal", {})])
        self.assertTrue(act.finished)

    def test_closing_the_popup_is_dismissed(self):
        d, act = self.show([q("A?", ["1", "2"])])
        self.c.push(tg.Event.destroy, aid=act.aid, finishing=True)
        self.assertEqual(d.wait(), [("dismissed", {})])

    def test_multi_select_checkboxes(self):
        d, act = self.show([q("Which features?", ["A", "B", "C"], multi=True)])
        self.click(act, self.find(act, tg.Checkbox, "A"), set=True)
        self.click(act, self.find(act, tg.Checkbox, "C"), set=True)
        self.click(act, self.find(act, tg.Checkbox, "C"), set=False)
        self.click(act, self.find(act, tg.Checkbox, "B"), set=True)
        self.click(act, self.find(act, tg.Button, "Send"))
        self.assertEqual(d.wait(), [("answered", {"Which features?": "A, B"})])

    def test_several_questions_use_radio_groups(self):
        d, act = self.show([q("First?", ["1", "2"]), q("Second?", ["3", "4"])])
        g1, g2 = [v for v in act.views if type(v) is tg.RadioGroup]
        self.c.push(tg.Event.selected, aid=act.aid, id=g1.id, selected=self.find(act, tg.RadioButton, "2").id)
        send = self.find(act, tg.Button, "Send")
        self.click(act, send)
        time.sleep(0.2)
        self.assertEqual(d.calls, [])
        self.assertTrue(self.c.toasts, "should tell the user to answer every question")
        self.c.push(tg.Event.selected, aid=act.aid, id=g2.id, selected=self.find(act, tg.RadioButton, "3").id)
        self.click(act, send)
        self.assertEqual(d.wait(), [("answered", {"First?": "2", "Second?": "3"})])

    def test_html_mockup_loaded_as_base64_without_javascript(self):
        html = "<div style='color:#2b2d42'>Sidebar mock</div>"
        d, act = self.show([q("Layout?", ["Sidebar", "Tabs"], Sidebar={"html": html})])
        webviews = [v for v in act.views if type(v) is tg.WebView]
        self.assertEqual(len(webviews), 1)
        prefix = "data:text/html;charset=utf-8;base64,"
        self.assertTrue(webviews[0].uri.startswith(prefix))
        self.assertIn(html, base64.b64decode(webviews[0].uri[len(prefix):]).decode())
        self.assertFalse(webviews[0].js)

    def test_preview_text_shown(self):
        d, act = self.show([q("Layout?", ["Sidebar", "Tabs"], Tabs={"preview": "[A][B]\n----"})])
        self.assertIsNotNone(self.find(act, tg.TextView, "[A][B]\n----"))

    def test_free_text_question_without_options(self):
        d, act = self.show([{"question": "Commit message?", "header": "", "multiSelect": False, "options": []}])
        self.find(act, tg.EditText).text = "fix bug"
        self.click(act, self.find(act, tg.Button, "Send"))
        self.assertEqual(d.wait(), [("answered", {"Commit message?": "fix bug"})])

    def test_close_from_bridge_finishes_without_delivering(self):
        d, act = self.show([q("A?", ["1", "2"])])
        self.p.close("r1")
        self.assertTrue(act.finished)
        self.c.push(tg.Event.destroy, aid=act.aid, finishing=True)
        time.sleep(0.2)
        self.assertEqual(d.calls, [])

    def test_delivers_only_once(self):
        d, act = self.show([q("A?", ["1", "2"])])
        b = self.find(act, tg.Button, "1")
        self.click(act, b)
        self.click(act, b)
        self.c.push(tg.Event.destroy, aid=act.aid, finishing=True)
        self.assertEqual(d.wait(), [("answered", {"A?": "1"})])

    def test_reconnects_after_connection_loss(self):
        self.c.drop()
        deadline = time.time() + 5
        while len(tg.Connection.instances) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(tg.Connection.instances), 2)
        self.assertTrue(self.p.wait_ready(5))


class InfoAndFreeTextTests(PresenterTests):
    def test_info_popup_shows_full_text_and_ok_closes(self):
        self.p.info("n1", "✅ Claude done · proj", "line one\nline two")
        act = self.c.activities[-1]
        self.assertIsNotNone(self.find(act, tg.TextView, "✅ Claude done · proj"))
        self.assertIsNotNone(self.find(act, tg.TextView, "line one\nline two"))
        self.click(act, self.find(act, tg.Button, "OK"))
        deadline = time.time() + 5
        while not act.finished and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(act.finished)

    def test_free_text_popup_mirrors_reply_and_ok(self):
        d, act = self.show([{"question": "Which branch?", "header": "", "multiSelect": False, "options": []}])
        self.assertTrue(any(type(v) is tg.Button and v.text == "OK" for v in act.views))
        self.assertFalse(any(type(v) is tg.Button and v.text == "Terminal" for v in act.views))
        self.click(act, self.find(act, tg.Button, "OK"))
        self.assertEqual(d.wait(), [("dismissed", {})])


class StartupTests(unittest.TestCase):
    def test_retries_until_plugin_reachable(self):
        tg.Connection.instances.clear()
        tg.Connection.fail_next = 2
        p = gui.Presenter(tg, retry_delay=0.05)
        p.start()
        try:
            self.assertTrue(p.wait_ready(5))
        finally:
            p.stop()

    def test_present_when_not_ready_raises(self):
        p = gui.Presenter(tg, retry_delay=0.05)
        with self.assertRaises(gui.NotReady):
            p.present("x", [q("A?", ["1", "2"])], lambda *a: None)


if __name__ == "__main__":
    unittest.main()
