"""The desktop app's database: Postgres that ships with TwiceShy, Postgres in Docker Desktop, or a Postgres URL.

Bundled Postgres keeps its data in %LOCALAPPDATA%\\TwiceShy\\pgdata, listens on 127.0.0.1 only and needs a
password (scram-sha-256) that TwiceShy makes on first start and keeps encrypted in its settings. The Docker
container publishes its port on 127.0.0.1 only. Nothing here ever logs a password or a URL that holds one."""
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import psycopg
from psycopg.conninfo import make_conninfo

from ..config import ROOT
from . import store

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window flashes up from the windowed app
USER = DBNAME = "twiceshy"
DOCKER_NAME = "twiceshy-desktop-db"
DOCKER_VOLUME = "twiceshy-desktop-pgdata"
DOCKER_IMAGE = "postgres:17"
INTERNAL_SECRETS = ("secret_key", "db_password", "docker_db_password")


class DatabaseError(RuntimeError):
    """A plain message for the person, with what to do next."""


class WrongPassword(DatabaseError):
    pass


@dataclass
class Running:
    mode: str
    url: str = field(repr=False)                   # holds the password
    identity: tuple = ()                            # same identity: a restart can keep this database running
    stop: Callable[[], None] = lambda: None


def identity(d: store.Desktop) -> tuple:
    if d.db_mode == "url":
        return ("url", d.sealed.get("database_url"))
    return (d.db_mode,)


def ensure_internal(d: store.Desktop) -> bool:
    """Make the values TwiceShy needs for itself before anything uses them. True when one was made (save it)."""
    made = False
    for name in INTERNAL_SECRETS:
        if not d.has(name):
            d.internal_secret(name)
            made = True
    return made


def pgsql_dir() -> Path | None:
    """The Postgres programs: beside TwiceShy.exe, or build/vendor/pgsql when run from the repository."""
    candidates = [os.environ.get("TWICESHY_PGSQL")]
    if getattr(sys, "frozen", False):
        candidates.append(str(Path(sys.executable).parent / "pgsql"))
    candidates.append(str(ROOT / "build" / "vendor" / "pgsql"))
    for c in candidates:
        if c and (Path(c) / "bin" / "postgres.exe").is_file():
            return Path(c)
    return None


def free_port(preferred: int | None = None) -> int:
    if preferred and _bindable(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _bindable(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _run(args, log, timeout=120, check=True, env=None) -> subprocess.CompletedProcess:
    """Run a tool and wait for it. Its output goes to a temporary file, not a pipe: pg_ctl start leaves Postgres
    running with the tool's output handles, so a pipe would never close and the read would never end."""
    name = Path(str(args[0])).name
    with tempfile.TemporaryFile() as out_file:
        try:
            r = subprocess.run([str(a) for a in args], stdout=out_file, stderr=subprocess.STDOUT, timeout=timeout,
                               creationflags=NO_WINDOW, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise DatabaseError(f"{name} did not finish within {timeout} seconds.")
        except OSError as e:
            raise DatabaseError(f"{name} could not be started ({type(e).__name__}).")
        out_file.seek(0)
        out = out_file.read().decode("utf-8", "replace").strip()
    r.stdout = out
    if out:
        log.info("%s said: %s", name, out[-1500:])
    if check and r.returncode != 0:
        last = out.splitlines()[-1] if out else f"exit code {r.returncode}"
        raise DatabaseError(f"{name} failed: {last[:300]}")
    return r


def wait_ready(url: str, seconds: float) -> None:
    deadline, last = time.monotonic() + seconds, None
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(url, connect_timeout=3) as conn:
                conn.execute("select 1")
            return
        except Exception as e:   # starting up, or refused: try again until the deadline
            last = e
            if "password authentication failed" in str(e):
                raise WrongPassword("The database refused the password.") from None
            time.sleep(1)
    detail = re.sub(r"postgres(ql)?://\S+", "[url]", str(last).strip().splitlines()[0]) if str(last).strip() else ""
    raise DatabaseError(f"The database did not answer within {int(seconds)} seconds"
                        f"{' (' + type(last).__name__ + ': ' + detail[:200] + ')' if last else ''}.")


def _ensure_database(url: str) -> None:
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True, connect_timeout=10) as conn:
        if conn.execute("select 1 from pg_database where datname = %s", (DBNAME,)).fetchone() is None:
            conn.execute(f'create database "{DBNAME}"')


def start(d: store.Desktop, log) -> Running:
    if d.db_mode == "url":
        url = d.secret("database_url")
        if not url:
            raise DatabaseError("No Postgres URL is saved. Enter one in Connections.")
        wait_ready(url, 20)
        return Running("url", url, identity(d))
    if d.db_mode == "docker":
        return _docker(d, log)
    return _bundled(d, log)


# ---------------------------------------------------------------------------------- bundled

def _bundled(d: store.Desktop, log) -> Running:
    pg = pgsql_dir()
    if pg is None:
        raise DatabaseError("The Postgres programs that come with TwiceShy are missing (the pgsql folder beside "
                            "TwiceShy.exe). Unpack TwiceShy again, or choose Docker or a Postgres URL in Connections.")
    bin_dir, home = pg / "bin", store.home()
    data, logs = home / "pgdata", home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    password = d.secret("db_password")
    if not password:   # the launcher makes it (ensure_internal) and saves it before the first start
        raise DatabaseError("TwiceShy has no database password yet. Start TwiceShy again.")
    if not (data / "PG_VERSION").is_file():
        if data.exists() and any(data.iterdir()):
            raise DatabaseError(f"The folder {data} holds files but no database. Move it somewhere else and start "
                                "TwiceShy again; it then makes a new, empty database.")
        log.info("making a new database in %s", data)
        pwfile = home / f"initdb-{secrets.token_hex(6)}.tmp"
        try:
            pwfile.write_text(password, encoding="utf-8")
            _run([bin_dir / "initdb.exe", "-D", data, "-U", USER, "-A", "scram-sha-256", f"--pwfile={pwfile}",
                  "-E", "UTF8", "--no-locale"], log, timeout=300)
        finally:
            pwfile.unlink(missing_ok=True)
    pg_ctl = bin_dir / "pg_ctl.exe"
    if _run([pg_ctl, "-D", data, "status"], log, check=False).returncode == 0:
        log.info("a Postgres from an earlier start is still running: stopping it first")
        _run([pg_ctl, "-D", data, "-m", "fast", "-w", "-t", "60", "stop"], log, check=False)
    port = free_port(store.BUNDLED_PORT)
    _run([pg_ctl, "-D", data, "-l", logs / "postgres.log", "-o", f"-p {port} -c listen_addresses=127.0.0.1",
          "-w", "-t", "90", "start"], log, timeout=120)
    url = f"postgresql://{USER}:{quote(password, safe='')}@127.0.0.1:{port}/{DBNAME}"
    try:
        wait_ready(make_conninfo(url, dbname="postgres"), 30)
        _ensure_database(url)
    except Exception:
        _run([pg_ctl, "-D", data, "-m", "fast", "-w", "-t", "60", "stop"], log, check=False)
        raise
    log.info("bundled Postgres ready on 127.0.0.1:%s", port)

    def stop():
        _run([pg_ctl, "-D", data, "-m", "fast", "-w", "-t", "60", "stop"], log, check=False, timeout=90)
    return Running("bundled", url, identity(d), stop)


# ---------------------------------------------------------------------------------- docker

def _docker(d: store.Desktop, log) -> Running:
    docker = shutil.which("docker")
    if docker is None:
        raise DatabaseError("Docker Desktop is not installed (there is no docker command). Install it, or choose "
                            "the Postgres inside TwiceShy in Connections.")
    if _run([docker, "version", "--format", "{{.Server.Version}}"], log, check=False, timeout=40).returncode != 0:
        raise DatabaseError("Docker Desktop is not running. Start it, then save again in Connections.")
    password = d.secret("docker_db_password")
    if not password:
        raise DatabaseError("TwiceShy has no database password yet. Start TwiceShy again.")
    state = _run([docker, "inspect", "-f", "{{.State.Running}}", DOCKER_NAME], log, check=False, timeout=40)
    if state.returncode != 0:
        log.info("creating the Docker container %s", DOCKER_NAME)
        env = {**os.environ, "POSTGRES_PASSWORD": password}   # by name below: never on a command line
        _run([docker, "run", "-d", "--name", DOCKER_NAME, "-e", f"POSTGRES_USER={USER}", "-e", f"POSTGRES_DB={DBNAME}",
              "-e", "POSTGRES_PASSWORD", "-p", f"127.0.0.1:{store.DOCKER_PORT}:5432",
              "-v", f"{DOCKER_VOLUME}:/var/lib/postgresql/data", DOCKER_IMAGE], log, timeout=900, env=env)
    elif state.stdout.strip() != "true":
        _run([docker, "start", DOCKER_NAME], log, timeout=120)
    mapped = _run([docker, "port", DOCKER_NAME, "5432/tcp"], log, timeout=40).stdout.split()
    port = mapped[0].rsplit(":", 1)[1] if mapped else str(store.DOCKER_PORT)
    url = f"postgresql://{USER}:{quote(password, safe='')}@127.0.0.1:{port}/{DBNAME}"
    try:
        wait_ready(url, 90)
    except WrongPassword:
        raise DatabaseError(f"The Docker container {DOCKER_NAME} was made with another password, by another copy "
                            "of TwiceShy's settings. To start it fresh, delete the container and its volume "
                            f"{DOCKER_VOLUME} in Docker Desktop, then save again.") from None
    log.info("Docker Postgres ready on 127.0.0.1:%s", port)

    def stop():
        _run([docker, "stop", "-t", "20", DOCKER_NAME], log, check=False, timeout=60)
    return Running("docker", url, identity(d), stop)
