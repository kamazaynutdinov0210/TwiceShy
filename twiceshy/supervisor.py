"""Runs the worker as separate operating-system processes and restarts any that die.

    python -m twiceshy.supervisor            (WORKER_PROCESSES workers, default 2)

Render's free plan has no background-worker service, so start.sh runs this next to the web server
inside the one web service. "Kill worker" on the Break-it screen really kills a worker process
(exit 137); this supervisor notices within half a second and starts a new one. The work the dead
process was doing is recovered by the executor's leases and reconciliation, not by the supervisor."""
import os
import signal
import subprocess
import sys
import time

from . import logs
from .config import env_int

log = logs.setup("twiceshy.supervisor")
_stop = False


def _handle(signum, frame):
    global _stop
    _stop = True


def pid_alive(pid: int) -> bool:
    """True if the process exists. Never sends a signal (on Windows os.kill would terminate it)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_pid(pid: int) -> None:
    """Hard-kill one process (SIGKILL on Linux, TerminateProcess on Windows)."""
    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


def _spawn(n: int) -> subprocess.Popen:
    env = dict(os.environ, TWICESHY_SUPERVISOR_PID=str(os.getpid()), TWICESHY_WORKER_SLOT=str(n))
    return subprocess.Popen([sys.executable, "-m", "twiceshy.worker"], env=env)


def main() -> None:
    count = env_int("WORKER_PROCESSES", 2)
    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)
    procs = {i: _spawn(i) for i in range(count)}
    restarts: list[float] = []
    log.info(logs.kv("supervisor_started", workers=count, pids=",".join(str(p.pid) for p in procs.values())))
    while not _stop:
        time.sleep(0.5)
        for i, p in list(procs.items()):
            code = p.poll()
            if code is None:
                continue
            now = time.monotonic()
            restarts = [t for t in restarts if now - t < 30] + [now]
            pause = 10 if len(restarts) > 10 else 1   # crash loop: slow down, keep trying
            log.warning(logs.kv("worker_exited", slot=i, pid=p.pid, code=code, restart_in_s=pause))
            time.sleep(pause)
            procs[i] = _spawn(i)
            log.info(logs.kv("worker_restarted", slot=i, pid=procs[i].pid))
    for p in procs.values():
        p.terminate()
    for p in procs.values():
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
    log.info(logs.kv("supervisor_stopped"))


if __name__ == "__main__":
    main()
