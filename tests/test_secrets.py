import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNER = os.path.join(ROOT, "scripts", "check_secrets.py")

# Fake secrets are assembled at runtime so this file never contains one.
FAKES = {
    "github": "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "aws": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "jwt": "ey" + "JhIjoiYjBiYWUyZmI4YTRh" + "." + "eyJ0IjoiNTQxZjI4NTgtMTEy",
    "pem": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "assign": "TNOTIFY_" + "TOKEN=" + "q8Zr3xLm2Vt7Kp9Wd4Hs6Jy1",
}


def scan(*paths):
    return subprocess.run([sys.executable, SCANNER, *paths], capture_output=True, text=True)


class SecretScannerTests(unittest.TestCase):
    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_detects_each_kind(self):
        for kind, secret in FAKES.items():
            with self.subTest(kind=kind):
                p = scan(self.write(f"line one\nvalue = {secret}\n"))
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn(":2:", p.stdout)

    def test_clean_file_passes(self):
        p = scan(self.write("TNOTIFY_TOKEN=<token from the phone>\nTOKEN = 'test-token'\n"))
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_allow_marker(self):
        p = scan(self.write(f"x = {FAKES['aws']}  # secret-scan: allow\n"))
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_output_never_prints_the_secret(self):
        p = scan(self.write(FAKES["github"] + "\n"))
        self.assertNotIn(FAKES["github"], p.stdout + p.stderr)

    def test_pre_commit_hook_blocks_secret(self):
        repo = tempfile.mkdtemp()
        run = lambda *a: subprocess.run(a, cwd=repo, capture_output=True, text=True)
        run("git", "init", "-q")
        run("git", "config", "user.email", "t@example.invalid")
        run("git", "config", "user.name", "t")
        p = subprocess.run(["sh", os.path.join(ROOT, "scripts", "install-git-hooks.sh"), repo],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write(FAKES["github"] + "\n")
        run("git", "add", "a.txt")
        self.assertNotEqual(run("git", "commit", "-qm", "x").returncode, 0)
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("harmless\n")
        run("git", "add", "a.txt")
        c = run("git", "commit", "-qm", "x")
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)

    def test_repository_is_clean(self):
        p = scan("--repo", ROOT)
        self.assertEqual(p.returncode, 0, p.stdout)


if __name__ == "__main__":
    unittest.main()
