"""Table definitions and database connection."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import (
    Column,
    Connection,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    create_engine,
    event,
    func,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from .config import Settings
from .ranges import DateRangeType, sqlite_range_contains

metadata = MetaData()

DESCRIPTION_MAX = 2000
TAG_MAX = 100
CODE_MAX = 100
CODE_PATTERN = r"^[A-Za-z0-9_.\-]+$"

# ---------------------------------------------------------------- time model
#
# Nodes and trees are versioned (SCD type 2): the *_key table holds the entity's
# identity (id, and for nodes the business key) and the version table holds one row
# per version of its attributes. valid_range is the half-open period [from, until)
# during which the version applies. Versions of one entity are contiguous and do not
# overlap, so together they form the entity's time series; the first version's start
# and the last version's end are the entity's lifespan.
#
# The hierarchy table is versioned the same way: each row is a node's position in a
# tree during valid_range.

portfolio_node_key = Table(
    "portfolio_node_key",
    metadata,
    Column("portfolio_node_id", Integer, Identity(), primary_key=True),
    # Business key: links the node to data in other systems / the data warehouse.
    # Unique (case-insensitively) across all nodes, also ended ones. Not versioned; can be changed.
    Column("portfolio_node_code", String(CODE_MAX), nullable=False),
)
Index("ux_portfolio_node_code", func.upper(portfolio_node_key.c.portfolio_node_code), unique=True)

portfolio_node = Table(
    "portfolio_node",
    metadata,
    Column("portfolio_node_id", Integer, ForeignKey("portfolio_node_key.portfolio_node_id"), nullable=False),
    Column("portfolio_node_name", String(255), nullable=False),
    Column("valid_range", DateRangeType(), nullable=False),
    Column("description", String(DESCRIPTION_MAX), nullable=True),
    Column("tag", String(TAG_MAX), nullable=True),
    PrimaryKeyConstraint("portfolio_node_id", "valid_range"),
)

portfolio_node_tree_key = Table(
    "portfolio_node_tree_key",
    metadata,
    Column("portfolio_node_tree_id", Integer, Identity(), primary_key=True),
)

portfolio_node_tree = Table(
    "portfolio_node_tree",
    metadata,
    Column(
        "portfolio_node_tree_id",
        Integer,
        ForeignKey("portfolio_node_tree_key.portfolio_node_tree_id"),
        nullable=False,
    ),
    Column("portfolio_node_tree_name", String(255), nullable=False),
    Column("valid_range", DateRangeType(), nullable=False),
    Column("description", String(DESCRIPTION_MAX), nullable=True),
    PrimaryKeyConstraint("portfolio_node_tree_id", "valid_range"),
)

# Root-level nodes have parent_node_id = NULL.
portfolio_node_tree_hierarchy = Table(
    "portfolio_node_tree_hierarchy",
    metadata,
    Column(
        "portfolio_node_tree_id",
        Integer,
        ForeignKey("portfolio_node_tree_key.portfolio_node_tree_id"),
        nullable=False,
    ),
    Column("parent_node_id", Integer, ForeignKey("portfolio_node_key.portfolio_node_id"), nullable=True),
    Column("child_node_id", Integer, ForeignKey("portfolio_node_key.portfolio_node_id"), nullable=False),
    Column("child_sort_order", Integer, nullable=False),
    Column("valid_range", DateRangeType(), nullable=False),
    PrimaryKeyConstraint("portfolio_node_tree_id", "child_node_id", "valid_range"),
)


def postgres_dw_view_sql(prefix: str = "") -> list[str]:
    """Data warehouse views (business keys instead of internal ids, explicit from/until dates).

    Keep in sync with schema/postgresql.sql.
    """
    return [
        f"""
CREATE OR REPLACE VIEW {prefix}v_portfolio_node AS
SELECT
    k.portfolio_node_id,
    k.portfolio_node_code,
    n.portfolio_node_name,
    n.description,
    n.tag,
    lower(n.valid_range)        AS valid_from,
    upper(n.valid_range)        AS valid_until,
    n.valid_range
FROM {prefix}portfolio_node n
JOIN {prefix}portfolio_node_key k ON k.portfolio_node_id = n.portfolio_node_id
""",
        f"""
CREATE OR REPLACE VIEW {prefix}v_portfolio_node_tree AS
SELECT
    t.portfolio_node_tree_id,
    t.portfolio_node_tree_name,
    t.description,
    lower(t.valid_range)        AS valid_from,
    upper(t.valid_range)        AS valid_until,
    t.valid_range
FROM {prefix}portfolio_node_tree t
""",
        f"""
CREATE OR REPLACE VIEW {prefix}v_portfolio_node_tree_hierarchy AS
SELECT
    h.portfolio_node_tree_id,
    p.portfolio_node_code       AS parent_node_code,
    c.portfolio_node_code       AS child_node_code,
    h.child_sort_order,
    lower(h.valid_range)        AS valid_from,
    upper(h.valid_range)        AS valid_until,
    h.valid_range
FROM {prefix}portfolio_node_tree_hierarchy h
JOIN {prefix}portfolio_node_key c      ON c.portfolio_node_id = h.child_node_id
LEFT JOIN {prefix}portfolio_node_key p ON p.portfolio_node_id = h.parent_node_id
""",
    ]


class Database:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.engine = self._create_engine(settings)
        # In-memory SQLite uses one shared connection, so transactions are serialized.
        self._lock = threading.RLock() if settings.in_memory else None

    @staticmethod
    def _create_engine(settings: Settings) -> Engine:
        if settings.in_memory:
            engine = create_engine(
                settings.database_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
                echo=settings.echo,
            )
        elif settings.database_url.startswith("sqlite"):
            engine = create_engine(
                settings.database_url,
                connect_args={"check_same_thread": False},
                echo=settings.echo,
            )
        else:
            engine = create_engine(
                settings.database_url,
                pool_size=settings.pool_size,
                pool_pre_ping=True,
                echo=settings.echo,
            )

        if engine.dialect.name == "sqlite":

            @event.listens_for(engine, "connect")
            def _sqlite_setup(dbapi_conn, _record):
                dbapi_conn.create_function("range_contains", 2, sqlite_range_contains, deterministic=True)
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()

        if settings.db_schema:
            engine = engine.execution_options(schema_translate_map={None: settings.db_schema})
        return engine

    def create_schema(self) -> None:
        with self.engine.begin() as conn:
            metadata.create_all(conn)
            if conn.dialect.name == "postgresql":
                prefix = f'"{self.settings.db_schema}".' if self.settings.db_schema else ""
                for sql in postgres_dw_view_sql(prefix):
                    conn.execute(text(sql))

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        if self._lock is None:
            with self.engine.begin() as conn:
                yield conn
        else:
            with self._lock, self.engine.begin() as conn:
                yield conn

    def dispose(self) -> None:
        self.engine.dispose()
