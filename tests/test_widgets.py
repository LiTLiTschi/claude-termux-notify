import os
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLER = os.path.join(ROOT, "bridge", "install-widgets.sh")
SHEBANG = "#!/data/data/com.termux/files/usr/bin/sh"


class WidgetInstallerTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.bin = tempfile.mkdtemp()
        self.toasts = os.path.join(self.home, "toasts")
        with open(os.path.join(self.bin, "termux-toast"), "w") as f:
            f.write(f"#!/bin/sh\necho \"$*\" >> {self.toasts}\n")
        os.chmod(os.path.join(self.bin, "termux-toast"), 0o755)
        self.env = dict(os.environ, HOME=self.home, PATH=self.bin + ":" + os.environ["PATH"])
        self.env.pop("TNOTIFY_CONFIG_DIR", None)
        p = subprocess.run(["sh", INSTALLER], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.tasks = os.path.join(self.home, ".shortcuts", "tasks")

    def test_installs_four_private_widgets_with_termux_shebang(self):
        names = sorted(os.listdir(self.tasks))
        self.assertEqual(names, sorted(["Claude · At desk", "Claude · Away", "Claude · Silent",
                                        "Claude · Restart bridge"]))
        for n in names:
            path = os.path.join(self.tasks, n)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700, n)
            with open(path) as f:
                self.assertEqual(f.readline().strip(), SHEBANG, n)

    def test_mode_widgets_write_mode_and_toast(self):
        for name, mode in (("Claude · At desk", "desk"), ("Claude · Silent", "silent"), ("Claude · Away", "away")):
            with self.subTest(name=name):
                p = subprocess.run(["sh", os.path.join(self.tasks, name)], env=self.env,
                                   capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stderr)
                with open(os.path.join(self.home, ".config", "tnotify", "mode")) as f:
                    self.assertEqual(f.read().strip(), mode)
        with open(self.toasts) as f:
            self.assertIn("Away", f.read())

    def test_restart_widget_points_at_this_bridge(self):
        with open(os.path.join(self.tasks, "Claude · Restart bridge")) as f:
            body = f.read()
        self.assertIn(os.path.join(ROOT, "bin", "tnotify") + '" restart', body)

    def test_reinstall_is_idempotent(self):
        p = subprocess.run(["sh", INSTALLER], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(os.listdir(self.tasks)), 4)


if __name__ == "__main__":
    unittest.main()
