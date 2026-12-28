"""Desktop launcher: start the database and the service on 127.0.0.1, open the app window, restart on request.

    TwiceShy.exe                    the built app (scripts/build_desktop.py)
    uv run python -m twiceshy.desktop   the same from the repository

Saving in Connections writes settings.pending.json and restart.request in the settings folder. The launcher
stops the service, starts it with the pending settings and keeps them once the service is healthy. If they do
not start, it goes back to the previous settings; if those fail too, to recorded replay and simulated payments;
and if the database is the problem, to the Postgres inside TwiceShy. The Connections page says which and why.
Closing the window, or Quit in Connections, stops the service, its workers and the database.

Each launch makes one launch token (twiceshy/desktop/access.py). Every service start of that launch gets it in
its environment, and the window opens with a one-time code made from it, so only that window can use
Connections. The token is never logged or saved. A second start of TwiceShy asks this one, through
window.request, to open another window, because only this one holds the token."""
import copy
import ctypes
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from . import access, database, store

HEALTH_SECONDS = 180            # first start: a new database, migrations, two workers
LOG_LIMIT = 5 * 1024 * 1024
NO_WINDOW = database.NO_WINDOW
_KEEP = []                      # Windows handles that must live as long as this process


class Failure(RuntimeError):
    """Why a start did not work, in words for the Connections page."""


def _setup_logging(home: Path) -> logging.Logger:
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    for f in logs.glob("*.log"):
        try:
            if f.stat().st_size > LOG_LIMIT:
                os.replace(f, f.with_suffix(".log.1"))
        except OSError:
            pass   # in use by a process from an earlier start; it rotates next time
    log = logging.getLogger("twiceshy.desktop")
    if not log.handlers:
        h = logging.FileHandler(logs / "launcher.log", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log


# ------------------------------------------------------------------------------------- Windows

def _kernel32():
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    return k32


def _single_instance(home: Path) -> bool:
    """One launcher per settings folder. False when another one already runs."""
    k32 = _kernel32()
    name = "Local\\TwiceShy.Desktop." + hashlib.sha256(str(home).lower().encode()).hexdigest()[:16]
    handle = k32.CreateMutexW(None, False, name)
    _KEEP.append(handle)
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


def _join_kill_on_close_job(log: logging.Logger) -> None:
    """Put this process, and so everything it starts, in a job that Windows ends when this process ends.
    If the launcher crashes or is killed, no worker, service or database process is left running."""
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = _kernel32()
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) \
            or not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        log.warning("could not join a kill-on-close job (error %s); child processes may outlive a crash",
                    ctypes.get_last_error())
        return
    _KEEP.append(job)


def _message(text: str, error: bool = False) -> None:
    logging.getLogger("twiceshy.desktop").log(logging.ERROR if error else logging.INFO, "message: %s", text)
    if os.environ.get("TWICESHY_NO_WINDOW") == "1":   # tests: no dialog waiting for a click
        print(text, file=sys.stderr)
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, text, "TwiceShy", 0x10 if error else 0x40)
    except Exception:
        print(text, file=sys.stderr)


def _taskkill(pid: int) -> None:
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    subprocess.run([str(exe), "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)


# --------------------------------------------------------------------------------------- window

def _browser() -> Path | None:
    """Edge (on every Windows 11), else Chrome: both open a page as an app window without tabs."""
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        for rel in (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe")):
            if base and Path(base, *rel).is_file():
                return Path(base, *rel)
    found = shutil.which("msedge") or shutil.which("chrome")
    return Path(found) if found else None


def _open_window(url: str, home: Path, log: logging.Logger):
    browser = _browser()
    if browser is None:
        log.info("no Edge or Chrome found: opening the default browser")
        webbrowser.open(url)
        return None
    profile = home / "window"
    args = [str(browser), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--disable-features=Translate", "--window-size=1440,920"]
    log.info("opening the app window with %s", browser.name)
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _window_alive(window, home: Path) -> bool:
    """The browser holds 'lockfile' in its profile folder open while any of its windows is open."""
    if window is None:
        return True                     # the default browser: nothing to watch, Quit in Connections stops it
    if window.poll() is None:
        return True
    lock = home / "window" / "lockfile"
    try:
        lock.unlink()
        return False
    except FileNotFoundError:
        return False
    except PermissionError:
        return True


# -------------------------------------------------------------------------------------- session

class Session:
    def __init__(self, home: Path, log: logging.Logger):
        self.home, self.log = home, log
        self.port = database.free_port()
        self.port_changed = False
        self.db: database.Running | None = None
        self.proc: subprocess.Popen | None = None
        self.reason = ""
        self.notice = ""
        self.token = access.new_token()          # this launch's: every service start gets it, nothing stores it

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def entry_url(self, to: str = "") -> str:
        """An address that lets one window in: it holds a one-time code made from the token, not the token."""
        return f"{self.url}desktop/open?code={access.open_code(self.token)}" + (f"&to={to}" if to else "")

    def show(self, to: str = ""):
        """Open an app window. With TWICESHY_NO_WINDOW=1 (tests), print its address for another browser
        instead: the address works once, for two minutes, and is not written to the log."""
        url = self.entry_url(to)
        if os.environ.get("TWICESHY_NO_WINDOW") == "1":
            self.log.info("no app window (TWICESHY_NO_WINDOW=1): the address to open is on standard output")
            print(f"TwiceShy is running. Open this address within two minutes: {url}", flush=True)
            return None
        return _open_window(url, self.home, self.log)

    # ---------------------------------------------------------------- start, with fallbacks
    def start(self) -> bool:
        pending_path = self.home / "settings.pending.json"
        load_error = ""
        try:
            current = store.load()
        except store.StoreError as e:
            current, load_error = store.Desktop(), str(e)
        if database.ensure_internal(current) and not load_error:
            store.save(current)
        attempts = []
        if pending_path.exists():
            try:
                attempts.append(("pending", store.load(pending_path)))
            except store.StoreError as e:
                self.log.warning("the new settings could not be read: %s", e)
        attempts.append(("current", current))
        safe = copy.deepcopy(current)
        safe.model_provider, safe.payments = "replay", "sim"
        if (current.model_provider, current.payments) != ("replay", "sim"):
            attempts.append(("safe", safe))
        if current.db_mode != "bundled":
            last = copy.deepcopy(safe)
            last.db_mode = "bundled"
            attempts.append(("bundled", last))
        reasons = []
        try:
            for kind, d in attempts:
                for name in database.INTERNAL_SECRETS:      # one cookie key and database password for every attempt
                    d.sealed[name] = current.sealed[name]
                notice = self._notice(kind, reasons, load_error)
                try:
                    self._start_with(d, notice)
                except Failure as e:
                    reasons.append(str(e))
                    self.log.warning("start with the %s settings failed: %s", kind, e)
                    continue
                if kind == "pending":
                    store.save(d)
                self.notice = notice
                self.log.info("running: model=%s payments=%s db=%s port=%s (%s settings)",
                              d.model_provider, d.payments, d.db_mode, self.port, kind)
                return True
            self.reason = reasons[-1] if reasons else "No settings to start with."
            return False
        finally:
            pending_path.unlink(missing_ok=True)

    @staticmethod
    def _notice(kind: str, reasons: list, load_error: str) -> str:
        why = reasons[-1] if reasons else ""
        if kind == "current" and why:
            return f"The new settings did not start: {why} TwiceShy went back to the settings it had before."
        if kind == "safe":
            return (f"The saved settings did not start: {why} TwiceShy is running with recorded replay and "
                    "simulated payments for now. Check the settings below and save again.")
        if kind == "bundled":
            return (f"The database did not start: {why} TwiceShy is running with the Postgres inside TwiceShy, "
                    "recorded replay and simulated payments for now.")
        return load_error

    def _start_with(self, d: store.Desktop, notice: str) -> None:
        if self.db is None or self.db.identity != database.identity(d):
            self._stop_db()
            try:
                self.db = database.start(d, self.log)
            except database.DatabaseError as e:
                raise Failure(str(e)) from None
        self._free_the_port()
        env = self._service_env(d, notice)
        logs = self.home / "logs"
        with open(logs / "service.log", "ab") as out:
            out.write(f"\n---- start {time.strftime('%Y-%m-%d %H:%M:%S')} ----\n".encode())
            out.flush()
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "twiceshy.serve", "--host", "127.0.0.1", "--port", str(self.port)],
                env=env, cwd=str(self.home), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=NO_WINDOW)
        ok, why = self._wait_healthy()
        if not ok:
            self._stop_service()
            raise Failure(why)

    def _service_env(self, d: store.Desktop, notice: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in store.CLEARED_ENV}
        env.update(store.server_env(d, self.db.url))
        env.update({"TWICESHY_HOME": str(self.home), "TWICESHY_DB_MODE": self.db.mode, "PYTHONUTF8": "1",
                    "PYTHONUNBUFFERED": "1", access.ENV: self.token})
        if notice:
            env["TWICESHY_DESKTOP_NOTICE"] = notice
        return env

    def _free_the_port(self) -> None:
        for _ in range(30):
            if database._bindable(self.port):
                return
            time.sleep(0.5)
        self.port = database.free_port()
        self.port_changed = True
        self.log.warning("the old port stayed busy: moving to %s", self.port)

    def _wait_healthy(self) -> tuple[bool, str]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never through a system proxy
        deadline = time.monotonic() + HEALTH_SECONDS
        while time.monotonic() < deadline:
            code = self.proc.poll()
            if code is not None:
                return False, self._service_reason(code)
            try:
                with opener.open(f"http://127.0.0.1:{self.port}/healthz", timeout=3) as r:
                    if r.status == 200:
                        return True, ""
            except (urllib.error.URLError, OSError):
                pass                     # not listening yet, or 503 while the workers start
            time.sleep(0.5)
        return False, f"The service did not become ready within {HEALTH_SECONDS // 60} minutes."

    def _service_reason(self, code: int) -> str:
        try:
            with open(self.home / "logs" / "service.log", "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 8192))
                tail = f.read().decode("utf-8", "replace")
        except OSError:
            tail = ""
        for line in reversed(tail.splitlines()):
            if "TwiceShy will not start:" in line:
                why = line.split("TwiceShy will not start:", 1)[1].strip()
                return why[:1].upper() + why[1:] + ("" if why.endswith(".") else ".")
        return f"The service stopped (exit code {code}). The details are in {self.home / 'logs' / 'service.log'}."

    # ---------------------------------------------------------------- run and stop
    def watch(self, window) -> None:
        opened = time.monotonic()
        seen = False
        while True:
            time.sleep(0.5)
            if (self.home / "quit.request").exists():
                (self.home / "quit.request").unlink(missing_ok=True)
                self.log.info("quit from Connections")
                return
            if (self.home / "restart.request").exists():
                (self.home / "restart.request").unlink(missing_ok=True)
                self.log.info("restart with new settings from Connections")
                self._stop_service()
                if not self.start():
                    _message(f"TwiceShy could not start.\n\n{self.reason}\n\nThe logs are in {self.home / 'logs'}.",
                             error=True)
                    return
                if self.port_changed:
                    self.port_changed = False
                    window = self.show("done")
                continue
            if (self.home / "window.request").exists():
                (self.home / "window.request").unlink(missing_ok=True)
                self.log.info("another start of TwiceShy asked for a window")
                self.show()
                continue
            if self.proc is not None and self.proc.poll() is not None:
                self.log.warning("the service stopped by itself (exit code %s): starting it again", self.proc.returncode)
                if not self.start():
                    _message(f"TwiceShy stopped and could not start again.\n\n{self.reason}", error=True)
                    return
                continue
            if _window_alive(window, self.home):
                seen = True
            elif seen:
                self.log.info("the app window was closed")
                return
            elif time.monotonic() - opened > 20:
                self.log.warning("the app window did not open: using the default browser")
                webbrowser.open(self.entry_url())
                window = None

    def _stop_service(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            _taskkill(self.proc.pid)
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.log.warning("the service process %s did not stop", self.proc.pid)
        self.proc = None

    def _stop_db(self) -> None:
        if self.db is not None:
            self.db.stop()
            self.db = None

    def stop(self) -> None:
        self._stop_service()
        self._stop_db()


def _write_running(home: Path, url: str) -> None:
    (home / "running.json").write_text(json.dumps({"url": url, "pid": os.getpid()}), encoding="utf-8")


def _read_running(home: Path) -> str | None:
    try:
        return json.loads((home / "running.json").read_text(encoding="utf-8")).get("url")
    except (OSError, ValueError):
        return None


def main() -> int:
    if sys.platform != "win32":
        print("The TwiceShy desktop app runs on Windows. Elsewhere, run: python -m twiceshy.serve", file=sys.stderr)
        return 2
    home = store.home()
    home.mkdir(parents=True, exist_ok=True)
    log = _setup_logging(home)
    if not _single_instance(home):
        if _read_running(home):
            (home / "window.request").write_text("", encoding="utf-8")   # the running launcher holds the token
        else:
            _message("TwiceShy is already starting. Its window opens in a moment.")
        return 0
    _join_kill_on_close_job(log)
    for name in ("restart.request", "quit.request", "window.request", "running.json"):
        (home / name).unlink(missing_ok=True)
    log.info("TwiceShy desktop starting (settings in %s)", home)
    session = Session(home, log)
    try:
        if not session.start():
            _message(f"TwiceShy could not start.\n\n{session.reason}\n\nThe logs are in {home / 'logs'}.", error=True)
            return 1
        _write_running(home, session.url)
        window = session.show("connections" if session.notice else "")
        session.watch(window)
    except KeyboardInterrupt:
        log.info("stopped from the console")
    finally:
        session.stop()
        (home / "running.json").unlink(missing_ok=True)
        log.info("TwiceShy desktop stopped")
    return 0
