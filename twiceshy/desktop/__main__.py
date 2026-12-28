"""python -m twiceshy.desktop: the desktop app from the repository (uses build/vendor/pgsql for Postgres)."""
import sys

from .launcher import main

sys.exit(main())
