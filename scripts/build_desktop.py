"""Build the Windows desktop app: dist/TwiceShy/TwiceShy.exe, with Postgres in dist/TwiceShy/pgsql.

    uv run --with pyinstaller==6.22.3 python scripts/build_desktop.py [--zip]

The app needs the PostgreSQL 17 programs for Windows in build/vendor/pgsql (bin, lib, share). To make that
folder from the binaries zip that EnterpriseDB publishes (https://www.enterprisedb.com/download-postgresql-binaries),
pass the zip once:

    uv run --with pyinstaller==6.22.3 python scripts/build_desktop.py --postgres-zip C:\\path\\postgresql-17.12-1-windows-x64-binaries.zip

This script downloads nothing. Before every build it checks that each program and library in build/vendor/pgsql
carries a valid Authenticode signature from EnterpriseDB. build/ and dist/ are ignored by git."""
import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
VENDOR = BUILD / "vendor" / "pgsql"
DIST = ROOT / "dist"
APP = DIST / "TwiceShy"
KEEP = ("pgsql/bin/", "pgsql/lib/", "pgsql/share/")
SKIP_SUFFIXES = (".lib", ".pdb")
README = """TwiceShy desktop app
====================

Double-click TwiceShy.exe. The first start makes a new database and takes up to a minute; later starts take
about 15 seconds. The app opens in its own window. Closing the window stops TwiceShy and its database.

Connections (in the app's menu) chooses the model (recorded replay, local Ollama, OpenRouter or Claude), the
payment provider (simulated, or Stripe test mode) and the database (the Postgres in this folder, Docker Desktop,
or a Postgres URL). Keys are encrypted by Windows for your account.

Settings, cases and logs:  %LOCALAPPDATA%\\TwiceShy
Remove TwiceShy:           delete this folder, then that one.
"""


# ------------------------------------------------------------------------------------- postgres

def extract_postgres(zip_path: Path) -> None:
    """Unpack bin, lib and share from the EnterpriseDB zip; never a path outside the target folder."""
    if VENDOR.exists():
        sys.exit(f"{VENDOR} already exists. Delete it first to unpack the zip again.")
    target = VENDOR.parent.resolve()
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir() or not name.startswith(KEEP) or name.endswith(SKIP_SUFFIXES) or "/pkgconfig/" in name:
                continue
            dest = (target / name).resolve()
            if target not in dest.parents:
                sys.exit(f"refused: {info.filename} would be written outside {target}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    print(f"unpacked {count} files into {VENDOR}")


def check_signatures() -> None:
    """Every .exe and .dll in build/vendor/pgsql must be signed by EnterpriseDB, and the signature valid."""
    if not (VENDOR / "bin" / "postgres.exe").is_file():
        sys.exit(f"{VENDOR} is missing or incomplete. Pass --postgres-zip (see the top of this file).")
    ps = ("$files = @(Get-ChildItem -LiteralPath $env:TS_VENDOR -Recurse -File |"
          " Where-Object { $_.Extension -in '.exe', '.dll' });"
          " $bad = @($files | ForEach-Object { Get-AuthenticodeSignature -LiteralPath $_.FullName } |"
          " Where-Object { $_.Status -ne 'Valid' -or $_.SignerCertificate.Subject -notmatch 'EnterpriseDB' });"
          " if ($files.Count -eq 0) { 'NONE' } elseif ($bad.Count) { $bad | ForEach-Object { 'BAD ' + $_.Path + ' '"
          " + $_.Status + ' ' + $_.SignerCertificate.Subject } } else { 'OK ' + $files.Count }")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                       text=True, env={**os.environ, "TS_VENDOR": str(VENDOR)})
    out = r.stdout.strip()
    if r.returncode != 0 or not out.startswith("OK "):
        sys.exit(f"Postgres signature check failed:\n{out}\n{r.stderr.strip()}")
    print(f"signatures: {out[3:]} programs and libraries signed by EnterpriseDB, all valid")


# ----------------------------------------------------------------------------------------- icon

def _png(size: int, pixels: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + pixels[y * size * 4:(y + 1) * size * 4] for y in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def _mark(size: int) -> bytes:
    """The TwiceShy mark (two rings: one solid pink-to-purple, one dashed lavender) on a black rounded square,
    drawn with signed distances so the edges are smooth at every size."""
    s = size / 34.0 * 0.9                  # the rings (28.5 of the mark's 34 units wide) fill about 3/4
    ox, oy = size / 2 - 16.97 * s, size / 2 - 17 * s
    rings = ((13, 17, 9, 2.6), (21.5, 17, 9, 1.5))
    half, radius = size / 2, size * 0.225
    out = bytearray()
    for y in range(size):
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            qx, qy = abs(px - half) - (half - radius), abs(py - half) - (half - radius)
            box = math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - radius
            a_bg = min(max(0.5 - box, 0.0), 1.0)
            glow = math.exp(-((px - half) ** 2 + (py - half * 1.02) ** 2) / (2 * (size * 0.3) ** 2))
            r, g, b = 8 + 30 * glow, 7 + 12 * glow, 10 + 40 * glow          # #08070A with a violet glow
            for i, (cx, cy, rr, w) in enumerate(rings):
                ux, uy = (px - ox) / s, (py - oy) / s
                d = (abs(math.hypot(ux - cx, uy - cy) - rr) - w / 2) * s
                cov = min(max(0.5 - d, 0.0), 1.0)
                if cov <= 0:
                    continue
                if i == 0:
                    t = min(max(((ux - (cx - rr)) + (uy - (cy - rr))) / (4 * rr), 0.0), 1.0)
                    col, alpha = (255 + (166 - 255) * t, 79 + (91 - 79) * t, 200 + (223 - 200) * t), cov
                else:                         # dashes 2.4 long, gaps 3.1, along the circle
                    along = (math.atan2(uy - cy, ux - cx) % (2 * math.pi)) * rr % 5.5
                    dash = min(max(min(along, 2.4 - along) * s + 0.5, 0.0), 1.0) if along < 2.4 else 0.0
                    col, alpha = (198, 154, 255), cov * dash * 0.62
                r, g, b = r + (col[0] - r) * alpha, g + (col[1] - g) * alpha, b + (col[2] - b) * alpha
            out += bytes((int(r + 0.5), int(g + 0.5), int(b + 0.5), int(a_bg * 255 + 0.5)))
    return bytes(out)


def write_icon(path: Path) -> None:
    sizes = (256, 64, 48, 32, 24, 16)
    images = [_png(n, _mark(n)) for n in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset, entries = 6 + 16 * len(sizes), b""
    for n, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entries + b"".join(images))
    print(f"icon: {path.relative_to(ROOT)}")


# ---------------------------------------------------------------------------------------- build

def pyinstaller(icon: Path) -> None:
    try:
        import PyInstaller.__main__
    except ImportError:
        sys.exit("PyInstaller is missing. Run: uv run --with pyinstaller==6.22.3 python scripts/build_desktop.py")
    sep = os.pathsep
    data = []
    for rel in ("twiceshy/web/templates", "twiceshy/web/static", "migrations", "recordings"):
        data += ["--add-data", f"{ROOT / rel}{sep}{rel}"]
    PyInstaller.__main__.run([
        str(ROOT / "twiceshy" / "desktop" / "entry.py"), "--name", "TwiceShy", "--onedir", "--windowed",
        "--noconfirm", "--clean", "--log-level", "WARN", "--icon", str(icon), "--paths", str(ROOT),
        "--distpath", str(DIST), "--workpath", str(BUILD / "pyinstaller"), "--specpath", str(BUILD),
        *data,
        "--collect-submodules", "twiceshy", "--collect-submodules", "uvicorn", "--collect-submodules", "anthropic",
        "--collect-submodules", "psycopg", "--collect-submodules", "psycopg_pool", "--collect-all", "psycopg_binary",
        "--exclude-module", "tkinter", "--exclude-module", "pytest", "--exclude-module", "IPython",
    ])


def self_check() -> None:
    report = BUILD / "self-check.json"
    report.unlink(missing_ok=True)
    env = {**os.environ, "TWICESHY_HOME": str(BUILD / "self-check-home")}
    code = subprocess.run([str(APP / "TwiceShy.exe"), "--self-check", str(report)], env=env, timeout=180).returncode
    result = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {"ok": False, "error": "no report"}
    print("self-check:", json.dumps(result))
    if code != 0 or not result.get("ok"):
        sys.exit("The built app failed its self-check (above).")


def main() -> None:
    if sys.platform != "win32":
        sys.exit("The desktop app is built on Windows.")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--postgres-zip", type=Path, help="unpack Postgres from this EnterpriseDB zip first")
    ap.add_argument("--zip", action="store_true", help="also write dist/TwiceShy-windows-x64.zip")
    args = ap.parse_args()
    if args.postgres_zip:
        extract_postgres(args.postgres_zip)
    check_signatures()
    icon = BUILD / "TwiceShy.ico"
    write_icon(icon)
    pyinstaller(icon)
    shutil.copytree(VENDOR, APP / "pgsql")
    (APP / "README.txt").write_text(README, encoding="utf-8")
    self_check()
    files = [p for p in APP.rglob("*") if p.is_file()]
    print(f"built {APP / 'TwiceShy.exe'}: {len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.0f} MB")
    if args.zip:
        archive = shutil.make_archive(str(DIST / "TwiceShy-windows-x64"), "zip", DIST, "TwiceShy")
        print(f"zip: {archive} ({Path(archive).stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
