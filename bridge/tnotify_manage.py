"""Phone-side management for tnotify: settings, autostart and the bridge/tunnel processes.

Used by bin/tnotify for: config [show|get|set], start [--quiet], stop, restart, status, update [--check].
Settings live in ~/.config/tnotify/config as TNOTIFY_<KEY>=value lines, next to the
client's TNOTIFY_URL / TNOTIFY_TOKEN, which are preserved.
"""
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "bin", "tnotify")
MARK_START = "# >>> claude-termux-notify >>>"
MARK_END = "# <<< claude-termux-notify <<<"

ONOFF = ("on", "off")
PORT = re.compile(r"^\d{1,5}$")


def _port(v):
    return bool(PORT.match(v)) and 1 <= int(v) <= 65535


# name, default, check, hint, applies ("now" or "restart")
SETTINGS = [
    ("autostart", "off", lambda v: v in ONOFF, "on/off", "now"),
    ("connection", "local", lambda v: v in ("local", "lan", "reverse-ssh"), "local/lan/reverse-ssh", "restart"),
    ("server", "", lambda v: v == "" or bool(re.match(r"^([A-Za-z0-9._-]+@)?[A-Za-z0-9._-]+$", v)),
     "user@host for reverse-ssh", "restart"),
    ("port", "7878", _port, "port of the bridge on this phone", "restart"),
    ("remote_port", "7878", _port, "port on the server (reverse-ssh)", "restart"),
    ("vibrate", "off", lambda v: v == "off" or bool(re.match(r"^\d+(,\d+)*$", v)), "off or ms pattern like 200,100,200", "now"),
    ("sound", "off", lambda v: v in ONOFF, "on/off", "now"),
    ("permission", "on", lambda v: v in ONOFF, "on/off ('Claude needs your permission' notifications)", "now"),
    ("popups", "on", lambda v: v in ONOFF, "on/off (Termux:GUI popups)", "restart"),
]
IDLE_CONDITIONS = [("agents", "no background agents running"), ("shells", "no background shells running")]


def _idle_parts(v):
    return [p.strip() for p in v.split(",")]


def _idle_ok(v):
    if v == "turn":
        return True
    parts = _idle_parts(v)
    names = [c for c, _ in IDLE_CONDITIONS]
    return bool(v) and all(p in names for p in parts) and len(set(parts)) == len(parts)


def _idle_norm(v):
    if v == "turn":
        return v
    chosen = set(_idle_parts(v))
    return ",".join(c for c, _ in IDLE_CONDITIONS if c in chosen)


SETTINGS.append(("idle", "turn", _idle_ok,
                 "when 'done' is sent: turn (every turn) or any of agents,shells", "now"))
SETTINGS.append(("settle", "10", lambda v: bool(re.match(r"^\d{1,3}$", v)) and int(v) <= 600,
                 "seconds Claude must stay quiet before 'done' is sent (0 = at once)", "now"))
def _seconds(v):
    try:
        return 0 < float(v) <= 120 and bool(re.match(r"^\d+(\.\d+)?$", v))
    except ValueError:
        return False


SETTINGS += [
    ("notes", "popup", lambda v: v in ("popup", "toast"),
     "tapped notification text: popup, or toast", "now"),
    ("toast_duration", "5", _seconds, "seconds a toast stays (made of 2 s / 3.5 s toasts, never shorter)", "now"),
    ("debug", "off", lambda v: v in ("off", "error", "all"), "toasts on the phone: off, error, all", "now"),
]
NORMALISE = {"idle": _idle_norm}
BY_NAME = {s[0]: s for s in SETTINGS}


class Error(Exception):
    pass


def config_dir():
    return os.path.expanduser(os.environ.get("TNOTIFY_CONFIG_DIR", "~/.config/tnotify"))


def config_path():
    return os.path.join(config_dir(), "config")


def _env_key(name):
    return "TNOTIFY_" + name.upper()


def _lines():
    try:
        with open(config_path()) as f:
            return f.read().splitlines()
    except OSError:
        return []


def get(name):
    if name not in BY_NAME:
        raise Error(f"unknown setting '{name}' (known: {', '.join(BY_NAME)})")
    key = _env_key(name) + "="
    for line in _lines():
        if line.startswith(key):
            return line[len(key):].strip().strip("'\"")
    return BY_NAME[name][1]


def set_value(name, value):
    if name not in BY_NAME:
        raise Error(f"unknown setting '{name}' (known: {', '.join(BY_NAME)})")
    _, _, check, hint, applies = BY_NAME[name]
    value = value.strip()
    if not check(value):
        raise Error(f"invalid value for {name}: '{value}' (expected {hint})")
    value = NORMALISE.get(name, lambda v: v)(value)
    if name == "autostart":
        set_autostart(value == "on")
    key = _env_key(name) + "="
    lines = [l for l in _lines() if not l.startswith(key)] + [key + value]
    os.makedirs(config_dir(), exist_ok=True)
    tmp = config_path() + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, config_path())
    return applies


# ---- autostart ---------------------------------------------------------------
def login_shell():
    link = os.path.join(os.path.expanduser("~"), ".termux", "shell")
    target = os.readlink(link) if os.path.islink(link) else os.environ.get("SHELL", "bash")
    return os.path.basename(target or "bash")


def rc_file():
    shell = login_shell()
    home = os.path.expanduser("~")
    if shell == "bash":
        return os.path.join(home, ".bashrc")
    if shell == "zsh":
        return os.path.join(os.environ.get("ZDOTDIR", home), ".zshrc")
    return None


def _strip_block(text):
    out, skip = [], False
    for line in text.splitlines(keepends=True):
        if line.rstrip("\n") == MARK_START:
            skip = True
        if not skip:
            out.append(line)
        if line.rstrip("\n") == MARK_END:
            skip = False
    return "".join(out)


def set_autostart(enable):
    rc = rc_file()
    if rc is None:
        raise Error(f"autostart is supported for bash and zsh, not {login_shell()}; add this to its startup "
                    f"file yourself: python3 \"{CLI}\" start --quiet")
    try:
        with open(rc) as f:
            text = f.read()
    except OSError:
        text = ""
    text = _strip_block(text)
    if enable:
        if text and not text.endswith("\n"):
            text += "\n"
        text += f'{MARK_START}\npython3 "{CLI}" start --quiet\n{MARK_END}\n'
    with open(rc, "w") as f:
        f.write(text)


# ---- processes ---------------------------------------------------------------
def bridge_script():
    return os.environ.get("TNOTIFY_BRIDGE_SCRIPT") or os.path.join(ROOT, "bridge", "tnotify-bridge.py")


def tunnel_script():
    return os.environ.get("TNOTIFY_TUNNEL_SCRIPT") or os.path.join(ROOT, "bridge", "tnotify-tunnel.sh")


def _pidfile(name):
    return os.path.join(config_dir(), name + ".pid")


def _cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def _running(name, script):
    """PID of our process (from the pid file, or found by its script path), else None.
    The pid file matches by script name, so a bridge started from another checkout counts too."""
    try:
        with open(_pidfile(name)) as f:
            pid = int(f.read().strip())
        if _alive(pid) and os.path.basename(script) in _cmdline(pid):
            return pid
    except (OSError, ValueError):
        pass
    for pid in _scan(script):
        return pid
    return None


def _scan(script):
    me = os.getpid()
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != me and _alive(int(d)) and script in _cmdline(int(d)):
            yield int(d)


def _children(pid):
    kids = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                if int(f.read().rsplit(")", 1)[1].split()[1]) == pid:
                    kids.append(int(d))
        except (OSError, IndexError, ValueError):
            pass
    return kids


def _kill(pid):
    victims = [pid]
    i = 0
    while i < len(victims):
        victims += _children(victims[i])
        i += 1
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for v in victims:
            try:
                os.kill(v, sig)
            except OSError:
                pass
        deadline = time.time() + 3
        while time.time() < deadline and any(_alive(v) for v in victims):
            time.sleep(0.05)
        if not any(_alive(v) for v in victims):
            return


def _spawn(name, argv, env=None):
    os.makedirs(config_dir(), exist_ok=True)
    log = open(os.path.join(config_dir(), name + ".log"), "ab")
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True, env=env, close_fds=True)
    with open(_pidfile(name), "w") as f:
        f.write(str(p.pid))
    return p.pid


def start(quiet=False):
    say = (lambda *a: None) if quiet else print
    conn, server = get("connection"), get("server")
    if conn == "reverse-ssh" and not server:
        raise Error("connection reverse-ssh needs a server: tnotify config set server user@host")
    pid = _running("bridge", bridge_script())
    if pid:
        say(f"bridge: already running (pid {pid})")
    else:
        argv = [sys.executable, bridge_script(), "--host", "0.0.0.0" if conn == "lan" else "127.0.0.1",
                "--port", get("port")]
        if get("popups") == "off":
            argv.append("--no-gui")
        say(f"bridge: started (pid {_spawn('bridge', argv)})")
    if conn == "reverse-ssh":
        pid = _running("tunnel", tunnel_script())
        if pid:
            say(f"tunnel: already running (pid {pid})")
        else:
            env = dict(os.environ, TNOTIFY_PORT=get("port"), TNOTIFY_REMOTE_PORT=get("remote_port"))
            say(f"tunnel: started to {server} (pid {_spawn('tunnel', ['bash', tunnel_script(), server], env)})")


def stop(quiet=False):
    say = (lambda *a: None) if quiet else print
    for name, script in (("tunnel", tunnel_script()), ("bridge", bridge_script())):
        pids = set(_scan(script))
        pid = _running(name, script)
        if pid:
            pids.add(pid)
        for p in pids:
            _kill(p)
        try:
            os.unlink(_pidfile(name))
        except OSError:
            pass
        if pids:
            say(f"{name}: stopped")


def status(health=None):
    conn = get("connection")
    lines = []
    pid = _running("bridge", bridge_script())
    lines.append(f"bridge: running (pid {pid})" if pid else "bridge: stopped")
    tpid = _running("tunnel", tunnel_script())
    if conn == "reverse-ssh" or tpid:
        lines.append(f"tunnel: running to {get('server')} (pid {tpid})" if tpid else "tunnel: stopped")
    lines.append(f"connection: {conn}" + (f" ({get('server') or 'no server set'})" if conn == "reverse-ssh" else ""))
    try:
        with open(os.path.join(config_dir(), "mode")) as f:
            lines.append("mode: " + (f.read().strip() or "away"))
    except OSError:
        lines.append("mode: away")
    if pid and health:
        lines.append("health: " + health())
    return "\n".join(lines)


# ---- update ------------------------------------------------------------------
PLUGIN = "claude-termux-notify@claude-termux-notify"


def _git(*args):
    p = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise Error(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip() or f'exit {p.returncode}'}")
    return p.stdout.strip()


def _is_checkout():
    p = subprocess.run(["git", "-C", ROOT, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    return p.returncode == 0 and os.path.realpath(p.stdout.strip()) == os.path.realpath(ROOT)


def _update_plugin(check):
    """Installed as a Claude Code plugin (no git checkout): let Claude Code update it."""
    claude = os.environ.get("TNOTIFY_CLAUDE") or "claude"
    if check:
        print(f"installed as the Claude Code plugin {PLUGIN} in {ROOT}")
        print("run: tnotify update   (refreshes the marketplace and updates the plugin)")
        return
    for argv in ([claude, "plugin", "marketplace", "update", PLUGIN.split("@")[1]],
                 [claude, "plugin", "update", PLUGIN]):
        print("$ claude " + " ".join(argv[1:]))
        try:
            p = subprocess.run(argv, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise Error(f"installed as a Claude Code plugin, but 'claude' is not on PATH; run: "
                        f"claude plugin update {PLUGIN}")
        if p.returncode != 0:
            raise Error(f"'{' '.join(argv[1:3])}' failed (exit {p.returncode})")
    print("restart Claude Code to load the new version")


def update(check=False):
    """Pull the checkout tnotify runs from (fast-forward only), then restart the bridge if it ran."""
    if not _is_checkout():
        return _update_plugin(check)
    branch = subprocess.run(["git", "-C", ROOT, "symbolic-ref", "--short", "-q", "HEAD"],
                            capture_output=True, text=True).stdout.strip()
    if not branch:
        raise Error(f"{ROOT} is on a detached HEAD; check out a branch first")
    try:
        upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    except Error:
        raise Error(f"branch {branch} in {ROOT} has no upstream; run: git -C {ROOT} branch -u origin/{branch}")
    remote = upstream.split("/", 1)[0]
    print(f"checking {upstream} for {ROOT} ...")
    _git("fetch", "--quiet", remote)
    old, new = _git("rev-parse", "HEAD"), _git("rev-parse", "@{u}")
    commits = _git("log", "--oneline", "--no-decorate", "HEAD..@{u}")
    if not commits:
        print(f"already up to date ({old[:7]} on {branch})")
        return
    count = len(commits.splitlines())
    if check:
        print(f"update available: {count} new commit(s) on {upstream}\n{commits}\nrun: tnotify update")
        return
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise Error(f"local changes in {ROOT}; commit or stash them, then run tnotify update again")
    try:
        _git("merge", "--ff-only", "--quiet", "@{u}")
    except Error:
        raise Error(f"{branch} has diverged from {upstream}; update {ROOT} by hand (git pull --rebase)")
    print(f"updated {old[:7]} -> {new[:7]} ({count} commit(s)):\n{commits}")
    if _running("bridge", bridge_script()):
        # restart with the new code, not the modules already loaded in this process
        subprocess.run([sys.executable, CLI, "restart"], stdin=subprocess.DEVNULL)
    else:
        print("bridge not running; start it with: tnotify start")


# ---- CLI ---------------------------------------------------------------------
def show():
    width = max(len(n) for n, *_ in SETTINGS)
    return "\n".join(f"{n.ljust(width)} = {get(n)}" for n, *_ in SETTINGS)


VIBRATE_HINT = ("hint: turn vibration off once for the notification channel in Android settings\n"
                "      (Settings > Apps > Termux:API > Notifications > Claude-tnotify), or the default buzz plays too.")


def _msg(name, applies):
    msg = f"{name} = {get(name)}" + ("   (applies after: tnotify restart)" if applies == "restart" else "")
    if name == "vibrate" and get(name) not in ("off", "", None):
        msg += "\n" + VIBRATE_HINT
    return msg


def _pick_idle():
    """Checkbox list for the idle setting; returns the new value, or None on EOF."""
    cur = get("idle")
    chosen = set() if cur == "turn" else set(_idle_parts(cur))
    print("'Claude done' is sent when the turn ends and every checked condition holds"
          " (none checked: every turn).")
    while True:
        for i, (c, desc) in enumerate(IDLE_CONDITIONS, 1):
            print(f"  {i}) [{'x' if c in chosen else ' '}] {c.ljust(7)} {desc}")
        try:
            pick = input("Toggle (number, Enter to save): ").strip()
        except EOFError:
            print()
            return None
        if not pick:
            return ",".join(c for c, _ in IDLE_CONDITIONS if c in chosen) or "turn"
        if pick.isdigit() and 1 <= int(pick) <= len(IDLE_CONDITIONS):
            chosen ^= {IDLE_CONDITIONS[int(pick) - 1][0]}
        else:
            print("invalid choice")


def menu():
    while True:
        print()
        for i, (n, _, _, hint, _) in enumerate(SETTINGS, 1):
            print(f"  {str(i) + ')':>3} {n.ljust(12)} = {get(n) or '-':<22} {hint}")
        try:
            choice = input("Setting to change (number, Enter to finish): ").strip()
        except EOFError:
            print()
            return
        if not choice:
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(SETTINGS):
            print("invalid choice")
            continue
        name, _, _, hint, _ = SETTINGS[int(choice) - 1]
        if name == "idle":
            value = _pick_idle()
            if value is None:
                return
            print(_msg(name, set_value(name, value)))
            continue
        try:
            value = input(f"New value for {name} [{get(name)}] ({hint}): ").strip()
        except EOFError:
            print()
            return
        if not value:
            continue
        try:
            print(_msg(name, set_value(name, value)))
        except Error as e:
            print(f"invalid: {e}")


def main(argv, health=None):
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "config":
            if not rest:
                menu()
            elif rest[0] == "show":
                print(show())
            elif rest[0] == "get" and len(rest) == 2:
                print(get(rest[1]))
            elif rest[0] == "set" and len(rest) == 3:
                print(_msg(rest[1], set_value(rest[1], rest[2])))
            else:
                raise Error("usage: tnotify config [show | get KEY | set KEY VALUE]")
        elif cmd == "start":
            start(quiet="--quiet" in rest)
        elif cmd == "stop":
            stop()
        elif cmd == "restart":
            stop(quiet=True)
            start()
        elif cmd == "status":
            print(status(health))
        elif cmd == "update":
            update(check="--check" in rest)
    except Error as e:
        print(f"tnotify: {e}", file=sys.stderr)
        return 1
    return 0
