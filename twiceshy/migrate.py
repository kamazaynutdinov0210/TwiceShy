"""Apply migrations/*.sql in order, once each. Usage: python -m twiceshy.migrate"""
import sys
from pathlib import Path

import os

from .config import load_dotenv
from .db import connect

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def migrate(database_url: str) -> list[str]:
    applied_now = []
    with connect(database_url) as conn:
        conn.execute("""create table if not exists schema_migrations (
                            name text primary key,
                            applied_at timestamptz not null default now())""")
        conn.commit()
        done = {r["name"] for r in conn.execute("select name from schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("insert into schema_migrations (name) values (%s)", (path.name,))
            applied_now.append(path.name)
    return applied_now


def main() -> int:
    load_dotenv()
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    applied = migrate(os.environ["DATABASE_URL"])
    print("applied:", ", ".join(applied) if applied else "nothing (up to date)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
