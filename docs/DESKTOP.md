# TwiceShy desktop app (Windows)

TwiceShy also runs as a Windows app: `TwiceShy.exe` starts its own database, the usual service
(`twiceshy.serve`: web app, supervisor and workers) on `127.0.0.1`, and opens it in its own window. Nothing
listens on the network. The public web demo is unchanged: none of this runs there.

## Run it

Unpack `TwiceShy-windows-x64.zip` and double-click `TwiceShy.exe`. The first start makes a new database (up to a
minute); later starts take about 15 seconds. Closing the window stops the service, its workers and the database.

From the repository, without building: `uv run python -m twiceshy.desktop` (it uses `build/vendor/pgsql`).
With `TWICESHY_NO_WINDOW=1` (for tests) it opens no window and prints the window's one-time address on standard
output instead, for another browser.

## Connections

The app's menu has a **Connections** page. It exists only in the desktop app, only for a loopback client, and
only when the request's Host is `127.0.0.1`, `localhost` or `[::1]`. The Host check stops a web page from
reaching it through a DNS name re-pointed at 127.0.0.1. On the public site the routes answer 404.

It also needs the **launch token**, so it opens only in the window the launcher opened. A proxy on the same
computer passes the loopback and Host checks with its default settings, but it does not have the token. The
launcher makes a new token at each launch and gives it to every service start of that launch. The window comes
in through `/desktop/open` with a one-time code made from the token, which works once and for two minutes. That
route keeps the token in an HttpOnly, SameSite=Strict cookie that ends when the window closes. The token is never
logged, saved, or put in an address. A browser without the cookie gets 404 on every Connections route, and its
menu has no Connections entry.

| Section | Choices |
|---|---|
| Model provider | Recorded replay (no key, nothing sent anywhere), local Ollama (address and model), OpenRouter (key, model), Claude (Anthropic key, model) |
| Payments | Simulated payments, or Stripe test mode (only `sk_test_`/`rk_test_` keys; a key whose account reports live mode is refused) |
| Database | Postgres inside TwiceShy, Postgres in Docker Desktop (container `twiceshy-desktop-db`, port on 127.0.0.1 only), or a Postgres URL such as Supabase's |

**Check connection** makes one small read-only request and saves nothing:

| Provider | Request |
|---|---|
| Claude | `GET /v1/models` |
| OpenRouter | `GET /api/v1/key` |
| Ollama | `GET /api/tags` |
| Stripe | `GET /v1/balance` |
| Postgres | `show server_version` |

A key with the wrong prefix is refused before it is sent anywhere.

**Save and restart** writes the new settings beside the current ones and asks the launcher to restart the
service with them. The launcher keeps them only once the service is healthy. Otherwise it falls back, and the
Connections page says which fallback ran and why:

1. The previous settings.
2. Recorded replay with simulated payments.
3. If the database was the problem, the Postgres inside TwiceShy.

## What is stored where

Everything is in `%LOCALAPPDATA%\TwiceShy` (or `TWICESHY_HOME`):

| Path | What |
|---|---|
| `settings.json` | The choices, plus encrypted values |
| `pgdata\` | The bundled database |
| `logs\` | `launcher.log`, `service.log`, `supervisor.log`, `worker.log`, `postgres.log` |
| `window\` | The app window's browser profile |

The encrypted values are the API keys, the Stripe key, a Postgres URL, the database passwords and the cookie
signing key. Windows DPAPI encrypts them for the signed-in Windows user, so the file cannot be read on another
account or computer.

The page never receives a saved key back. It shows only whether a key is saved and its last four characters.
Logs never contain keys or URLs that hold passwords.

The bundled Postgres listens on 127.0.0.1 only. It uses scram-sha-256 with a random password that TwiceShy makes
on first start.

## Processes

The launcher puts itself in a Windows job object that ends every process it started when it ends: service,
supervisor, workers, Postgres and the app window. If it crashes, nothing is left running.

A second `TwiceShy.exe` only asks the running one, which holds the launch token, to open another window.

## Build it

```powershell
uv run --with pyinstaller==6.22.3 python scripts/build_desktop.py --zip
```

The build needs the PostgreSQL 17 programs in `build/vendor/pgsql`. Unpack them once from the EnterpriseDB
binaries zip with `--postgres-zip PATH`.

Before every build, every `.exe` and `.dll` there must carry a valid EnterpriseDB Authenticode signature.

The build then:

1. Draws the icon from the brand mark.
2. Runs PyInstaller (one folder, windowed).
3. Copies Postgres beside the exe.
4. Runs `TwiceShy.exe --self-check`, which imports every part and checks that the templates, static files,
   migrations, recordings and Postgres are found.

`build/` and `dist/` are ignored by git and Docker.
