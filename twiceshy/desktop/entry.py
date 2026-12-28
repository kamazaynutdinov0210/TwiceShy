"""Entry point of TwiceShy.exe, the app built by scripts/build_desktop.py (PyInstaller).

The same exe is every process of the app. Without arguments it is the launcher. The service starts its parts
as `sys.executable -m twiceshy.supervisor` and `-m twiceshy.worker`; in the built app sys.executable is
TwiceShy.exe, so those arguments arrive here and run that module, as python -m would.

A windowed exe has no console: output goes to a log file in the settings folder instead."""
import os
import sys

MODULES = {"twiceshy.serve", "twiceshy.supervisor", "twiceshy.worker"}


def _streams(role: str) -> None:
    if sys.stdout is None or sys.stderr is None:
        from twiceshy.desktop.store import home
        logs = home() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        f = open(logs / f"{role}.log", "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass


def _self_check(out: str) -> int:
    """Used by the build: import every part and find every file the app needs, then write what was found."""
    import json
    from pathlib import Path
    report = {}
    try:
        import importlib
        for name in ("twiceshy.serve", "twiceshy.supervisor", "twiceshy.worker", "twiceshy.migrate", "twiceshy.llm",
                     "twiceshy.desktop.launcher", "uvicorn.protocols.http.h11_impl", "uvicorn.lifespan.on",
                     "uvicorn.loops.auto", "anthropic", "httpx", "jinja2", "psycopg_pool"):
            importlib.import_module(name)
        import psycopg
        report["psycopg_impl"] = psycopg.pq.__impl__
        from twiceshy import config, migrate
        from twiceshy.desktop import database
        here = Path(sys.executable).parent
        report["files"] = {
            "templates": (Path(config.ROOT) / "twiceshy" / "web" / "templates" / "base.html").is_file(),
            "static": (Path(config.ROOT) / "twiceshy" / "web" / "static" / "velvet.js").is_file(),
            "migrations": len(list(Path(migrate.MIGRATIONS_DIR).glob("*.sql"))),
            "recordings": (Path(config.RECORDINGS_DIR) / "manifest.json").is_file(),
            "postgres": str(database.pgsql_dir() or "") .startswith(str(here)),
        }
        report["ok"] = (report["psycopg_impl"] == "binary" and all(report["files"].values()))
    except Exception as e:   # report it: the build prints this and fails
        report["ok"], report["error"] = False, f"{type(e).__name__}: {e}"
    Path(out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1


def main() -> int:
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "-m":
        module = args[1]
        if module not in MODULES:
            print(f"TwiceShy.exe runs only {', '.join(sorted(MODULES))} with -m", file=sys.stderr)
            return 2
        _streams(module.rsplit(".", 1)[1])
        sys.argv = [sys.argv[0], *args[2:]]
        import runpy
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return 0
    if len(args) == 2 and args[0] == "--self-check":
        return _self_check(args[1])
    _streams("launcher-output")
    os.environ.pop("TWICESHY_DESKTOP_NOTICE", None)
    from twiceshy.desktop.launcher import main as launch
    return launch()


def run() -> int:
    """main(), but an unexpected error goes to the role's log instead of the windowed app's traceback dialog,
    which would pop up for every crashing worker. The launcher also says so in a message box."""
    launcher = len(sys.argv) == 1          # decided first: the -m path rewrites sys.argv
    try:
        return main()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        traceback.print_exc()
        if launcher:
            try:
                import ctypes
                from twiceshy.desktop.store import home
                ctypes.windll.user32.MessageBoxW(None, "TwiceShy stopped because of an error. The details are in "
                                                 f"{home() / 'logs'}.", "TwiceShy", 0x10)
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(run())
