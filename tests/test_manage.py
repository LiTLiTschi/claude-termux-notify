import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "bin", "tnotify")
START, END = "# >>> claude-termux-notify >>>", "# <<< claude-termux-notify <<<"


class ManageBase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.cfg = os.path.join(self.home, ".config", "tnotify")
        self.out = os.path.join(self.home, "argv")
        os.makedirs(self.cfg)
        bridge = os.path.join(self.home, "fake-bridge.py")
        with open(bridge, "w") as f:
            f.write("import sys, time, json, os\n"
                    f"open({self.out + '.bridge'!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                    "time.sleep(60)\n")
        tunnel = os.path.join(self.home, "fake-tunnel.sh")
        with open(tunnel, "w") as f:
            f.write(f'#!/bin/sh\necho "$* port=$TNOTIFY_PORT remote=$TNOTIFY_REMOTE_PORT" > {self.out}.tunnel\n'
                    "sleep 60 & wait\n")
        os.chmod(tunnel, 0o755)
        with open(os.path.join(self.home, ".bashrc"), "w") as f:
            f.write("export A=1\n")
        self.env = dict(os.environ, HOME=self.home, TNOTIFY_CONFIG_DIR=self.cfg, SHELL="/usr/bin/bash",
                        TNOTIFY_BRIDGE_SCRIPT=bridge, TNOTIFY_TUNNEL_SCRIPT=tunnel,
                        TNOTIFY_URL="http://127.0.0.1:1")
        self.env.pop("TNOTIFY_TOKEN", None)
        self.addCleanup(lambda: self.tn("stop"))

    def tn(self, *args, input=None):
        return subprocess.run([sys.executable, CLI, *args], env=self.env, input=input,
                              capture_output=True, text=True, timeout=30)

    def wait_file(self, path):
        deadline = time.time() + 10
        while not os.path.exists(path) and time.time() < deadline:
            time.sleep(0.05)
        with open(path) as f:
            return f.read()

    def config_text(self):
        with open(os.path.join(self.cfg, "config")) as f:
            return f.read()


class UpdateTests(ManageBase):
    """tnotify update in a git checkout: fast-forward from the upstream, restart a running bridge."""

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self):
        super().setUp()
        import shutil
        self.src = os.path.join(self.home, "src")
        os.makedirs(self.src)
        for d in ("bin", "bridge"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.src, d),
                            ignore=shutil.ignore_patterns("__pycache__"))
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        self.ident = ident
        self.git(self.src, "init", "-q", "-b", "main")
        self.git(self.src, "add", ".")
        self.git(self.src, *ident, "commit", "-q", "-m", "first")
        self.origin = os.path.join(self.home, "origin.git")
        subprocess.run(["git", "clone", "-q", "--bare", self.src, self.origin], check=True)
        self.inst = os.path.join(self.home, "inst")
        subprocess.run(["git", "clone", "-q", self.origin, self.inst], check=True)
        self.cli = os.path.join(self.inst, "bin", "tnotify")

    def push_change(self, name="new.txt", msg="add new file"):
        with open(os.path.join(self.src, name), "w") as f:
            f.write("x\n")
        self.git(self.src, "add", name)
        self.git(self.src, *self.ident, "commit", "-q", "-m", msg)
        self.git(self.src, "push", "-q", self.origin, "main")

    def update(self, *args):
        return subprocess.run([sys.executable, self.cli, "update", *args], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def test_up_to_date(self):
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("already up to date", p.stdout)

    def test_check_only_reports(self):
        self.push_change(msg="shiny fix")
        p = self.update("--check")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("update available: 1 new commit", p.stdout)
        self.assertIn("shiny fix", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.inst, "new.txt")))

    def test_pulls_and_says_bridge_not_running(self):
        self.push_change(msg="shiny fix")
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("shiny fix", p.stdout)
        self.assertIn("bridge not running", p.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.inst, "new.txt")))

    def test_restarts_running_bridge(self):
        subprocess.run([sys.executable, self.cli, "start"], env=self.env, capture_output=True, timeout=30)
        self.wait_file(self.out + ".bridge")
        with open(os.path.join(self.cfg, "bridge.pid")) as f:
            before = f.read()
        os.unlink(self.out + ".bridge")
        self.push_change()
        p = self.update()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.wait_file(self.out + ".bridge")
        with open(os.path.join(self.cfg, "bridge.pid")) as f:
            self.assertNotEqual(f.read(), before)

    def test_refuses_with_local_changes(self):
        self.push_change()
        with open(os.path.join(self.inst, "bin", "tnotify"), "a") as f:
            f.write("# local edit\n")
        p = self.update()
        self.assertEqual(p.returncode, 1)
        self.assertIn("local changes", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.inst, "new.txt")))

    def test_plugin_install_uses_claude_plugin_update(self):
        import shutil
        plug = os.path.join(self.home, "plugin-copy")
        shutil.copytree(self.src, plug, ignore=shutil.ignore_patterns(".git"))
        fake = os.path.join(self.home, "fake-claude")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {self.out}.claude\n')
        os.chmod(fake, 0o755)
        env = dict(self.env, TNOTIFY_CLAUDE=fake, GIT_CEILING_DIRECTORIES=self.home)
        p = subprocess.run([sys.executable, os.path.join(plug, "bin", "tnotify"), "update"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(self.out + ".claude") as f:
            self.assertEqual(f.read().splitlines(),
                             ["plugin marketplace update claude-termux-notify",
                              "plugin update claude-termux-notify@claude-termux-notify"])


class ConfigTests(ManageBase):
    def test_defaults(self):
        p = self.tn("config", "show")
        self.assertEqual(p.returncode, 0, p.stderr)
        shown = [" ".join(l.split()) for l in p.stdout.splitlines()]
        for line in ("connection = local", "autostart = off", "vibrate = off", "sound = off",
                     "popups = on", "port = 7878", "remote_port = 7878", "server ="):
            self.assertIn(line, shown)

    def test_set_get_and_keep_other_lines(self):
        with open(os.path.join(self.cfg, "config"), "w") as f:
            f.write("TNOTIFY_TOKEN=keep-me\n")
        self.assertEqual(self.tn("config", "set", "vibrate", "300,100,300").returncode, 0)
        self.assertEqual(self.tn("config", "get", "vibrate").stdout.strip(), "300,100,300")
        self.assertIn("TNOTIFY_TOKEN=keep-me", self.config_text())
        self.assertIn("TNOTIFY_VIBRATE=300,100,300", self.config_text())

    def test_custom_vibration_prints_channel_hint(self):
        out = self.tn("config", "set", "vibrate", "300,100,300").stdout
        self.assertIn("Claude-tnotify", out)
        self.assertNotIn("Claude-tnotify", self.tn("config", "set", "vibrate", "off").stdout)

    def test_invalid_values_rejected(self):
        for key, value in (("connection", "carrier-pigeon"), ("vibrate", "buzz"), ("port", "99999"),
                           ("sound", "loud"), ("server", "no spaces allowed"), ("nonsense", "x")):
            with self.subTest(key=key):
                p = self.tn("config", "set", key, value)
                self.assertNotEqual(p.returncode, 0)
                self.assertTrue(p.stderr)

    def test_restart_hint(self):
        self.assertIn("tnotify restart", self.tn("config", "set", "connection", "lan").stdout)
        self.assertNotIn("restart", self.tn("config", "set", "sound", "on").stdout)

    def test_autostart_toggles_block_in_login_shell_rc(self):
        self.assertEqual(self.tn("config", "set", "autostart", "on").returncode, 0)
        with open(os.path.join(self.home, ".bashrc")) as f:
            text = f.read()
        self.assertEqual(text.count(START), 1)
        self.assertIn("start --quiet", text)
        self.assertEqual(subprocess.run(["bash", "-n", os.path.join(self.home, ".bashrc")]).returncode, 0)
        self.tn("config", "set", "autostart", "on")
        with open(os.path.join(self.home, ".bashrc")) as f:
            self.assertEqual(f.read().count(START), 1)
        self.tn("config", "set", "autostart", "off")
        with open(os.path.join(self.home, ".bashrc")) as f:
            self.assertEqual(f.read(), "export A=1\n")

    def test_autostart_uses_zshrc_for_zsh(self):
        self.env["SHELL"] = "/bin/zsh"
        self.tn("config", "set", "autostart", "on")
        with open(os.path.join(self.home, ".zshrc")) as f:
            self.assertIn(START, f.read())

    def test_interactive_menu(self):
        p = self.tn("config", input="2\nlan\n\n")  # setting #2 = connection
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("connection", p.stdout)
        self.assertEqual(self.tn("config", "get", "connection").stdout.strip(), "lan")

    def test_interactive_menu_rejects_bad_value_and_continues(self):
        p = self.tn("config", input="2\nfoo\n2\nreverse-ssh\n\n")
        self.assertIn("invalid", (p.stdout + p.stderr).lower())
        self.assertEqual(self.tn("config", "get", "connection").stdout.strip(), "reverse-ssh")


class ProcessTests(ManageBase):
    def bridge_args(self):
        return json.loads(self.wait_file(self.out + ".bridge"))

    def test_start_status_stop(self):
        p = self.tn("start")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.bridge_args(), ["--host", "127.0.0.1", "--port", "7878"])
        st = self.tn("status").stdout
        self.assertIn("bridge: running", st)
        self.assertIn("connection: local", st)
        self.assertEqual(self.tn("stop").returncode, 0)
        self.assertIn("bridge: stopped", self.tn("status").stdout)

    def test_start_twice_keeps_one_bridge(self):
        self.tn("start")
        pid1 = open(os.path.join(self.cfg, "bridge.pid")).read()
        self.assertIn("already running", self.tn("start").stdout)
        self.assertEqual(open(os.path.join(self.cfg, "bridge.pid")).read(), pid1)

    def test_restart_replaces_bridge(self):
        self.tn("start")
        pid1 = int(open(os.path.join(self.cfg, "bridge.pid")).read())
        self.tn("restart")
        pid2 = int(open(os.path.join(self.cfg, "bridge.pid")).read())
        self.assertNotEqual(pid1, pid2)
        time.sleep(0.3)
        self.assertFalse(os.path.exists(f"/proc/{pid1}"), "old bridge must be gone")

    def test_lan_and_no_popups_flags(self):
        self.tn("config", "set", "connection", "lan")
        self.tn("config", "set", "popups", "off")
        self.tn("config", "set", "port", "7999")
        self.tn("start")
        self.assertEqual(self.bridge_args(), ["--host", "0.0.0.0", "--port", "7999", "--no-gui"])

    def test_reverse_ssh_starts_and_stops_tunnel(self):
        self.tn("config", "set", "connection", "reverse-ssh")
        self.tn("config", "set", "server", "liu@192.168.178.2")
        self.tn("config", "set", "remote_port", "7900")
        self.assertEqual(self.tn("start").returncode, 0)
        self.assertEqual(self.wait_file(self.out + ".tunnel").strip(),
                         "liu@192.168.178.2 port=7878 remote=7900")
        self.assertIn("tunnel: running", self.tn("status").stdout)
        pid = int(open(os.path.join(self.cfg, "tunnel.pid")).read())
        self.tn("stop")
        time.sleep(0.3)
        self.assertFalse(os.path.exists(f"/proc/{pid}"))
        self.assertIn("tunnel: stopped", self.tn("status").stdout)

    def test_reverse_ssh_without_server_is_an_error(self):
        self.tn("config", "set", "connection", "reverse-ssh")
        p = self.tn("start")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("server", p.stderr)

    def test_quiet_start_prints_nothing(self):
        p = self.tn("start", "--quiet")
        self.assertEqual((p.returncode, p.stdout), (0, ""))

    def test_stale_pid_file_is_ignored(self):
        with open(os.path.join(self.cfg, "bridge.pid"), "w") as f:
            f.write("999999")
        self.assertIn("bridge: stopped", self.tn("status").stdout)
        self.assertEqual(self.tn("start").returncode, 0)
        self.assertIn("bridge: running", self.tn("status").stdout)


class IdleSettingTests(ManageBase):
    def test_default_is_turn(self):
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "turn")

    def test_multi_value_is_normalised(self):
        self.assertEqual(self.tn("config", "set", "idle", "shells,agents").returncode, 0)
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "agents,shells")
        self.assertIn("TNOTIFY_IDLE=agents,shells", self.config_text())
        self.tn("config", "set", "idle", "shells")
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "shells")
        self.tn("config", "set", "idle", "turn")
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "turn")

    def test_invalid_rejected(self):
        for v in ("agents,cats", "turn,agents", ""):
            with self.subTest(v=v):
                self.assertNotEqual(self.tn("config", "set", "idle", v).returncode, 0)

    def test_menu_toggles_conditions(self):
        n = str(self.idle_number())
        p = self.tn("config", input=f"{n}\n1\n2\n\n\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("[x] agents", p.stdout)
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "agents,shells")
        self.tn("config", input=f"{n}\n1\n\n\n")
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "shells")
        self.tn("config", input=f"{n}\n2\n\n\n")
        self.assertEqual(self.tn("config", "get", "idle").stdout.strip(), "turn")

    def idle_number(self):
        for line in self.tn("config", "show").stdout.splitlines():
            pass
        p = self.tn("config", input="\n")
        for line in p.stdout.splitlines():
            if " idle " in f" {line} ":
                return int(line.strip().split(")")[0])
        self.fail(p.stdout)


class SettleSettingTests(ManageBase):
    def test_default_and_set(self):
        self.assertEqual(self.tn("config", "get", "settle").stdout.strip(), "10")
        self.assertEqual(self.tn("config", "set", "settle", "3").returncode, 0)
        self.assertIn("TNOTIFY_SETTLE=3", self.config_text())
        self.assertEqual(self.tn("config", "set", "settle", "0").returncode, 0)

    def test_invalid_rejected(self):
        for v in ("-1", "abc", "", "1000"):
            with self.subTest(v=v):
                self.assertNotEqual(self.tn("config", "set", "settle", v).returncode, 0)


class NoteSettingTests(ManageBase):
    def test_defaults(self):
        for name, value in (("notes", "popup"), ("toast_duration", "5"), ("debug", "off")):
            with self.subTest(name=name):
                self.assertEqual(self.tn("config", "get", name).stdout.strip(), value)

    def test_valid_values(self):
        for name, value in (("notes", "toast"), ("notes", "popup"), ("toast_duration", "2"),
                            ("toast_duration", "7.5"), ("debug", "error"), ("debug", "all"), ("debug", "off")):
            with self.subTest(name=name, value=value):
                self.assertEqual(self.tn("config", "set", name, value).returncode, 0)
                self.assertEqual(self.tn("config", "get", name).stdout.strip(), value)

    def test_invalid_rejected(self):
        for name, value in (("notes", "dialog"), ("toast_duration", "0"), ("toast_duration", "121"),
                            ("toast_duration", "abc"), ("debug", "verbose")):
            with self.subTest(name=name, value=value):
                self.assertNotEqual(self.tn("config", "set", name, value).returncode, 0)


if __name__ == "__main__":
    unittest.main()
