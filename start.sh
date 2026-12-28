#!/bin/sh
# One container: migrations, the worker supervisor (worker processes it restarts when they die) and
# the web server. Render's free plan has no background-worker service, so all of it runs here.
set -e
. /app/.venv/bin/activate
exec python -m twiceshy.serve --port "${PORT:-8000}"
