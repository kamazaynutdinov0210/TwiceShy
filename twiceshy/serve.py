"""Run the whole service in one place: migrations, the worker supervisor (separate processes) and
the web server. Used by start.sh in the container and by `make run` / verify locally.

    python -m twiceshy.serve [--port 8000]"""
import argparse
import os
import secrets
import subprocess
import sys
import threading
import time

import uvicorn

from . import logs
from .config import ConfigError, load_settings
from .migrate import migrate

log = logs.setup("twiceshy.serve")


def _keep_supervisor(stop: threading.Event) -> None:
    """If the supervisor itself dies, start it again (it in turn restarts workers)."""
    while not stop.is_set():
        p = subprocess.Popen([sys.executable, "-m", "twiceshy.supervisor"])
        while p.poll() is None and not stop.is_set():
            time.sleep(0.5)
        if stop.is_set():
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            return
        log.warning(logs.kv("supervisor_exited", code=p.returncode))
        time.sleep(1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8000))
    ap.add_argument("--host", default=os.environ.get("HOST") or "0.0.0.0")
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
        from . import models
        models.build(settings)
    except ConfigError as e:
        log.error(logs.kv("config_error", error=str(e)))
        print(f"\nTwiceShy will not start: {e}\n", file=sys.stderr)
        return 2
    os.environ.setdefault("OUTBOX_TOKEN", secrets.token_hex(16))
    os.environ.setdefault("OUTBOX_URL", f"http://127.0.0.1:{args.port}/outbox")
    os.environ.setdefault("SECRET_KEY", secrets.token_hex(32))
    applied = migrate(settings.database_url)
    log.info(logs.kv("migrations", applied=",".join(applied) or "none"))
    stop = threading.Event()
    t = threading.Thread(target=_keep_supervisor, args=(stop,), daemon=True)
    t.start()
    try:
        # proxy_headers=False: uvicorn's own support, trusting every proxy, would take the first
        # X-Forwarded-For entry, which the client writes. The app trusts only TRUSTED_PROXY_HOPS
        # proxies instead (twiceshy/web/visitor.py, apply_proxy_hops).
        uvicorn.run("twiceshy.web.app:app", host=args.host, port=args.port, proxy_headers=False,
                    log_level="warning", access_log=False)
    finally:
        stop.set()
        t.join(timeout=15)
    return 0


if __name__ == "__main__":
    sys.exit(main())
