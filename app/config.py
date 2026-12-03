"""Application settings.

The database connection is configured with environment variables (or a `.env`
file in the project root). If DATABASE_URL is not set, the app starts in test
mode with an internal in-memory SQLite database loaded with demo data.

Environment variables:
  DATABASE_URL      SQLAlchemy connection URL, e.g.
                    postgresql+psycopg://user:password@host:5432/dbname
  DB_SCHEMA         (optional) database schema, e.g. "portfolio"
  DB_CREATE_SCHEMA  true/false – create tables on startup.
                    Default: true in in-memory mode, false otherwise.
  SEED_DEMO_DATA    true/false – load demo data into an empty database.
                    Default: true in in-memory mode, false otherwise.
  DB_POOL_SIZE      (optional) connection pool size, default 5
  DB_ECHO           true/false – log SQL statements
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

IN_MEMORY_URL = "sqlite+pysqlite:///:memory:"


def _load_dotenv(path: Path) -> None:
    """Reads a simple KEY=VALUE .env file. Variables already set are not overwritten."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    db_schema: str | None
    create_schema: bool
    seed_demo_data: bool
    pool_size: int
    echo: bool

    @property
    def in_memory(self) -> bool:
        return self.database_url.startswith("sqlite") and ":memory:" in self.database_url

    @property
    def display_url(self) -> str:
        """Connection URL without the password (shown in the UI)."""
        from sqlalchemy.engine import make_url

        return make_url(self.database_url).render_as_string(hide_password=True)


def load_settings(env_file: Path | None = None) -> Settings:
    _load_dotenv(env_file or Path(__file__).resolve().parent.parent / ".env")
    url = os.environ.get("DATABASE_URL", "").strip() or IN_MEMORY_URL
    in_memory = url.startswith("sqlite") and ":memory:" in url
    return Settings(
        database_url=url,
        db_schema=os.environ.get("DB_SCHEMA", "").strip() or None,
        create_schema=_bool("DB_CREATE_SCHEMA", in_memory),
        seed_demo_data=_bool("SEED_DEMO_DATA", in_memory),
        pool_size=int(os.environ.get("DB_POOL_SIZE", "5")),
        echo=_bool("DB_ECHO", False),
    )
