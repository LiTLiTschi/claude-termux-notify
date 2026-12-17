import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(ROOT, "install.sh")
START, END = "# >>> claude-termux-notify >>>", "# <<< claude-termux-notify <<<"
OLD = "bash /sdcard/termux-api-bridge.sh &"


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.prefix = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.prefix, "bin"))
        self.bin = tempfile.mkdtemp()
        self.log = os.path.join(self.home, "calls.log")
        for name in ("pkg", "python3", "termux-toast", "pgrep", "dpkg"):
            self.fake(name, "exit 1" if name in ("pgrep", "dpkg") else "exit 0")
        venv = os.path.join(self.home, ".venv", "bin")
        os.makedirs(venv)
        for name in ("pip", "python3"):
            path = os.path.join(venv, name)
            with open(path, "w") as f:
                # "python3 -c 'import termuxgui'" fails: termuxgui not installed yet
                f.write(f"#!/bin/sh\necho \"venv-{name} $*\" >> {self.log}\n[ \"$1\" = -c ] && exit 1\nexit 0\n")
            os.chmod(path, 0o755)
        self.write_rc(".bashrc", f"export A=1\n{OLD}\nalias x=y\n")
        self.write_rc(".zshrc", "export Z=1\n")

    def fake(self, name, tail="exit 0"):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\necho \"{name} $*\" >> {self.log}\n{tail}\n")
        os.chmod(path, 0o755)

    def write_rc(self, name, text):
        with open(os.path.join(self.home, name), "w") as f:
            f.write(text)

    def rc(self, name):
        with open(os.path.join(self.home, name)) as f:
            return f.read()

    def calls(self):
        if not os.path.exists(self.log):
            return ""
        with open(self.log) as f:
            return f.read()

    def run_install(self, answers=None, *args, shell="/data/data/com.termux/files/usr/bin/bash"):
        env = dict(os.environ, HOME=self.home, PATH=self.bin + ":/usr/bin:/bin:" + os.environ["PATH"],
                   SHELL=shell, PREFIX=self.prefix)
        env.pop("TNOTIFY_CONFIG_DIR", None)
        if answers is not None:
            f = tempfile.NamedTemporaryFile("w", delete=False)
            f.write("\n".join(answers) + "\n")
            f.close()
            env["TNOTIFY_INPUT"] = f.name
        p = subprocess.run(["bash", INSTALL, *args], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    # answer order: packages, popups, old bridge, autostart .bashrc, autostart .zshrc, widgets, start, plugin
    def test_all_yes(self):
        out = self.run_install(["y"] * 8)
        calls = self.calls()
        self.assertIn("pkg install -y termux-api python curl git", calls)
        self.assertIn("venv-python3 -m pip install", calls)
        self.assertIn("termuxgui", calls)
        text = self.rc(".bashrc")
        self.assertEqual(text.count(START), 1)
        self.assertIn(os.path.join(ROOT, "bin", "tnotify") + '" start --quiet', text)
        self.assertNotIn(START, self.rc(".zshrc"), "bash user: .zshrc must stay untouched")
        link = os.path.join(self.prefix, "bin", "tnotify")
        self.assertEqual(os.path.realpath(link), os.path.join(ROOT, "bin", "tnotify"))
        self.assertIn("login shell: bash", out)
        self.assertIn("# " + OLD, self.rc(".bashrc"))
        self.assertTrue(os.path.exists(os.path.join(self.home, ".shortcuts", "tasks", "Claude · Away")))
        self.assertIn("python3 " + os.path.join(ROOT, "bin", "tnotify") + " restart", calls)

    def test_all_no_changes_nothing(self):
        before = (self.rc(".bashrc"), self.rc(".zshrc"))
        self.run_install(["n"] * 8)
        self.assertEqual((self.rc(".bashrc"), self.rc(".zshrc")), before)
        self.assertNotIn("pkg install", self.calls())
        self.assertFalse(os.path.exists(os.path.join(self.home, ".shortcuts")))

    def test_rerun_keeps_a_single_block(self):
        self.run_install(["y"] * 8)
        self.run_install(["y"] * 8)
        self.assertEqual(self.rc(".bashrc").count(START), 1)
        self.assertEqual(self.rc(".bashrc").count(END), 1)
        self.assertNotIn(START, self.rc(".zshrc"))

    def test_zsh_user_gets_zshrc_only(self):
        out = self.run_install(["y"] * 8, shell="/data/data/com.termux/files/usr/bin/zsh")
        self.assertIn("login shell: zsh", out)
        self.assertEqual(self.rc(".zshrc").count(START), 1)
        self.assertNotIn(START, self.rc(".bashrc"))

    def test_zsh_user_without_zshrc_gets_one_created(self):
        os.unlink(os.path.join(self.home, ".zshrc"))
        self.run_install(["y"] * 8, shell="/bin/zsh")
        self.assertEqual(self.rc(".zshrc").count(START), 1)

    def test_termux_shell_link_wins_over_SHELL(self):
        os.makedirs(os.path.join(self.home, ".termux"))
        os.symlink("/data/data/com.termux/files/usr/bin/zsh", os.path.join(self.home, ".termux", "shell"))
        out = self.run_install(["y"] * 8, shell="/data/data/com.termux/files/usr/bin/bash")
        self.assertIn("login shell: zsh", out)
        self.assertEqual(self.rc(".zshrc").count(START), 1)
        self.assertNotIn(START, self.rc(".bashrc"))

    def test_unsupported_shell_prints_manual_line(self):
        before = (self.rc(".bashrc"), self.rc(".zshrc"))
        out = self.run_install(["y"] * 8, shell="/usr/bin/fish")
        self.assertIn("login shell: fish", out)
        self.assertIn("tnotify-bridge.py", out)
        self.assertEqual((self.rc(".bashrc").replace("# " + OLD, OLD), self.rc(".zshrc")), before)

    def test_autostart_block_is_valid_shell(self):
        self.run_install(["y"] * 8)
        p = subprocess.run(["bash", "-n", os.path.join(self.home, ".bashrc")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_yes_flag_needs_no_input(self):
        self.run_install(None, "--yes")
        self.assertEqual(self.rc(".bashrc").count(START), 1)
        self.assertIn("pkg install", self.calls())

    def test_never_touches_claude_code_on_the_phone(self):
        self.fake("claude")
        out = self.run_install(["y"] * 8)
        self.assertNotIn("claude ", self.calls())
        self.assertNotIn("Install the Claude Code plugin", out)

    def test_prints_dev_machine_instructions(self):
        out = self.run_install(["y"] * 8)
        self.assertIn("On the machine running Claude Code", out)
        self.assertIn("/plugin install claude-termux-notify@claude-termux-notify", out)
        self.assertIn("TNOTIFY_URL=", out)
        self.assertIn("--print-token", out)

    def test_venv_without_pip_uses_uv(self):
        venv_py = os.path.join(self.home, ".venv", "bin", "python3")
        with open(venv_py, "w") as f:
            f.write(f"#!/bin/sh\necho \"venv-python3 $*\" >> {self.log}\n"
                    "[ \"$1 $2\" = \"-m pip\" ] && exit 1\n[ \"$1\" = -c ] && exit 1\nexit 0\n")
        self.fake("uv")
        self.run_install(["y"] * 8)
        self.assertIn("uv pip install --python " + venv_py + " --upgrade termuxgui", self.calls())

    def test_piped_through_bash_survives_commands_reading_stdin(self):
        self.fake("pkg", "cat > /dev/null")  # like dpkg's conffile prompt eating the script
        env = dict(os.environ, HOME=self.home, PATH=self.bin + ":/usr/bin:/bin:" + os.environ["PATH"])
        with open(INSTALL) as f:
            p = subprocess.run(["bash", "-s", "--", "--yes"], stdin=f, env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Phone side done.", p.stdout)
        self.assertEqual(self.rc(".bashrc").count(START), 1)

    def test_existing_dependencies_are_not_reinstalled(self):
        self.fake("dpkg", "exit 0")
        venv_py = os.path.join(self.home, ".venv", "bin", "python3")
        with open(venv_py, "w") as f:
            f.write(f"#!/bin/sh\necho \"venv-python3 $*\" >> {self.log}\nexit 0\n")
        out = self.run_install(["y"] * 6)  # no package or popup prompt
        calls = self.calls()
        self.assertNotIn("pkg install", calls)
        self.assertNotIn("pip install", calls)
        self.assertIn("already installed", out)
        self.assertEqual(self.rc(".bashrc").count(START), 1)

    def test_only_missing_packages_installed(self):
        self.fake("dpkg", '[ "$2" = git ] && exit 1\nexit 0')
        self.run_install(["y"] * 8)
        self.assertRegex(self.calls(), r"pkg install -y git( -o|\n)")
        self.assertNotIn("termux-api -o", self.calls())

    def test_running_bridge_is_restarted_not_duplicated(self):
        self.run_install(["y"] * 8)
        calls = self.calls()
        self.assertIn(os.path.join(ROOT, "bin", "tnotify") + " restart", calls)
        self.assertNotIn("bridge/tnotify-bridge.py", calls.replace("tnotify-bridge.py >>", ""))


if __name__ == "__main__":
    unittest.main()
