"""Minimal stand-in for the termuxgui package, mirroring the real signatures."""
import itertools
import queue


class Event:
    click = "click"
    selected = "selected"
    destroy = "destroy"
    text = "text"

    def __init__(self, type, value):
        self.type = type
        self.value = value
        self.aid = value.get("aid")
        self.id = value.get("id")


class Connection:
    instances = []
    fail_next = 0

    def __init__(self):
        if Connection.fail_next:
            Connection.fail_next -= 1
            raise RuntimeError("plugin not reachable")
        self.q = queue.Queue()
        self.ids = itertools.count(1)
        self.activities = []
        self.toasts = []
        self.closed = False
        Connection.instances.append(self)

    def events(self):
        while True:
            ev = self.q.get()
            if ev is None:
                raise ConnectionError("connection lost")
            yield ev

    def toast(self, text, long=False):
        self.toasts.append(text)

    def close(self):
        self.closed = True

    # test helpers
    def push(self, type, **value):
        self.q.put(Event(type, value))

    def drop(self):
        self.q.put(None)


class Activity:
    def __init__(self, connection, tid=None, dialog=None, pip=False, overlay=None, lockscreen=None,
                 canceloutside=True, intercept=False):
        self.c = connection
        self.aid = next(connection.ids)
        self.dialog = dialog
        self.views = []
        self.finished = False
        connection.activities.append(self)

    def finish(self):
        self.finished = True


class View:
    def __init__(self, activity, parent=None):
        self.a = activity
        self.id = next(activity.c.ids)
        self.parent = parent
        activity.views.append(self)

    def setmargin(self, margin, dir=None):
        pass

    def setheight(self, height, px=False):
        self.height = height

    def setwidth(self, width, px=False):
        self.width = width

    def setlinearlayoutparams(self, weight, position=None):
        pass


class LinearLayout(View):
    def __init__(self, activity, parent=None, vertical=True, visibility=None):
        super().__init__(activity, parent)
        self.vertical = vertical


class NestedScrollView(View):
    def __init__(self, activity, parent=None, fillviewport=False, snapping=False, nobar=False, visibility=None):
        super().__init__(activity, parent)


class RadioGroup(LinearLayout):
    def __init__(self, activity, parent=None, visibility=None):
        super().__init__(activity, parent)


class TextView(View):
    def __init__(self, activity, text, parent=None, selectabletext=False, clickablelinks=False, visibility=None):
        super().__init__(activity, parent)
        self.text = text

    def settextsize(self, size):
        self.size = size

    def settextcolor(self, color):
        pass

    def settext(self, text):
        self.text = text

    def gettext(self):
        return self.text


class Button(TextView):
    def __init__(self, activity, text, parent=None, allcaps=False, visibility=None):
        super().__init__(activity, text, parent)


class EditText(TextView):
    def __init__(self, activity, text, parent=None, singleline=False, line=True, blockinput=False,
                 inputtype="text", visibility=None):
        super().__init__(activity, text, parent)


class Checkbox(Button):
    def __init__(self, activity, text, parent=None, checked=False, visibility=None):
        super().__init__(activity, text, parent)
        self.checked = checked


class RadioButton(Button):
    def __init__(self, activity, text, parent=None, checked=False, visibility=None):
        super().__init__(activity, text, parent)
        self.checked = checked


class WebView(View):
    def __init__(self, activity, parent=None, visibility=None):
        super().__init__(activity, parent)
        self.uri = None
        self.js = False

    def allowjavascript(self, allow):
        self.js = allow

    def loaduri(self, uri):
        self.uri = uri

    def setdata(self, data):
        raise AssertionError("setdata truncates at '#'; use loaduri with a base64 data: URI")
