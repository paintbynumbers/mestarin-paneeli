"""Database connection and the event store.

All data is kept in one existing, generic table `events` (see schema/postgresql.sql):

    id uuid, entity_type text, schema_version int, source text, payload jsonb, created_at timestamptz

The app never creates or alters tables on PostgreSQL. Only the in-memory / file SQLite
database used for tests and local trials gets its own `events` table.

The table is used append-only: every change adds a new event holding the *whole* current
state (a snapshot) of one entity; rows are never updated or deleted. The current state of
an entity is its event with the highest `payload.rev`. A deletion is an event with
`payload.deleted = true`. Our events are recognised by `source` + `entity_type`:

    entity_type                     payload
    portfolio_node                  {id, rev, code, versions: [{valid_from, valid_until, name, description, tag}]}
    portfolio_node_tree             {id, rev, versions: [{valid_from, valid_until, name, description}]}
    portfolio_node_tree_hierarchy   {id (= tree id), rev, rows: [{child_node_id, parent_node_id,
                                     child_sort_order, valid_from, valid_until}]}

Dates are ISO strings, null = unbounded. valid_until is exclusive.
"""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import (
    Column,
    Connection,
    DateTime,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    and_,
    case,
    create_engine,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import JSON

from .config import Settings

metadata = MetaData()

DESCRIPTION_MAX = 2000
TAG_MAX = 100
CODE_MAX = 100
CODE_PATTERN = r"^[A-Za-z0-9_.\-]+$"

EVENT_SOURCE = "portfolio-hierarchies"
SCHEMA_VERSION = 1

NODE_EVENT = "portfolio_node"
TREE_EVENT = "portfolio_node_tree"
HIERARCHY_EVENT = "portfolio_node_tree_hierarchy"

# Serializes writers on PostgreSQL (pg_advisory_xact_lock key; arbitrary but fixed).
WRITE_LOCK_KEY = 7_014_220_431

events = Table(
    "events",
    metadata,
    Column("id", Uuid, primary_key=True, default=uuid.uuid4),
    Column("entity_type", Text, nullable=False),
    Column("schema_version", Integer, nullable=False, default=SCHEMA_VERSION),
    Column("source", Text),
    Column("payload", JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

def _ours(entity_type: str):
    return (events.c.entity_type == entity_type, events.c.source == EVENT_SOURCE)


def _int_field(entity_type: str, field: str):
    """payload.<field> as integer – only evaluated for our own events. The table is shared, and
    PostgreSQL may evaluate WHERE conditions in any order, so an unguarded cast could fail on
    another system's payload; CASE keeps the evaluation order."""
    return case((and_(*_ours(entity_type)), events.c.payload[field].as_integer()))


def latest(conn: Connection, entity_type: str, eid: int | None = None) -> dict[int, dict]:
    """Current state (payload of the newest revision) per entity id, deleted ones excluded."""
    _id, _rev = _int_field(entity_type, "id"), _int_field(entity_type, "rev")
    rn = func.row_number().over(partition_by=_id, order_by=_rev.desc())
    q = select(events.c.payload, rn.label("rn")).where(*_ours(entity_type))
    if eid is not None:
        q = q.where(_id == eid)
    sub = q.subquery()
    out = {}
    for (payload,) in conn.execute(select(sub.c.payload).where(sub.c.rn == 1)):
        if not payload.get("deleted"):
            out[payload["id"]] = payload
    return out


def append(conn: Connection, entity_type: str, payload: dict) -> dict:
    """Appends a new revision of the entity `payload["id"]`; returns the stored payload."""
    eid = payload["id"]
    _id, _rev = _int_field(entity_type, "id"), _int_field(entity_type, "rev")
    current = conn.execute(select(func.max(_rev)).where(*_ours(entity_type), _id == eid)).scalar()
    stored = {**payload, "rev": (current or 0) + 1}
    conn.execute(events.insert().values(
        entity_type=entity_type, schema_version=SCHEMA_VERSION, source=EVENT_SOURCE, payload=stored,
    ))
    return stored


def next_id(conn: Connection, entity_type: str) -> int:
    """A new entity id: ids are never reused, also not those of deleted entities."""
    _id = _int_field(entity_type, "id")
    return (conn.execute(select(func.max(_id)).where(*_ours(entity_type))).scalar() or 0) + 1


def has_any(conn: Connection, entity_type: str) -> bool:
    return conn.execute(select(events.c.id).where(*_ours(entity_type)).limit(1)).first() is not None


class Database:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.engine = self._create_engine(settings)
        self.is_postgres = self.engine.dialect.name == "postgresql"
        # In-memory SQLite uses one shared connection, so all transactions are serialized.
        # Other SQLite databases serialize writers in-process; PostgreSQL uses an advisory lock.
        self._lock = threading.RLock() if settings.in_memory else None
        self._write_lock = threading.RLock() if not self.is_postgres and not settings.in_memory else None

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
        if settings.db_schema:
            engine = engine.execution_options(schema_translate_map={None: settings.db_schema})
        return engine

    def prepare(self) -> None:
        """SQLite: creates the events table if missing. PostgreSQL: only checks that it exists."""
        with self.engine.begin() as conn:
            if not self.is_postgres:
                metadata.create_all(conn)
                return
            try:
                conn.execute(select(events.c.id).limit(0))
            except Exception as exc:  # noqa: BLE001 – re-raised with a clearer message
                where = f'schema "{self.settings.db_schema}"' if self.settings.db_schema else "the search_path"
                raise RuntimeError(
                    f"Table 'events' not found in {where}. The app does not create tables on PostgreSQL; "
                    "create it first (schema/postgresql.sql)."
                ) from exc

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[Connection]:
        if self._lock is not None:
            with self._lock, self.engine.begin() as conn:
                yield conn
        elif self._write_lock is not None and write:
            with self._write_lock, self.engine.begin() as conn:
                yield conn
        else:
            with self.engine.begin() as conn:
                if write and self.is_postgres:
                    # Taken before anything is read, so checks (unique codes, optimistic
                    # locking, revisions) see the latest committed state.
                    conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": WRITE_LOCK_KEY})
                yield conn

    def dispose(self) -> None:
        self.engine.dispose()
