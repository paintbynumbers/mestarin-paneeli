# Portfolio Hierarchies

Web app for maintaining portfolio nodes, trees and the tree hierarchies as time series:
names, descriptions, tags and hierarchies can change effective from any date.

All data is stored in one existing, generic PostgreSQL table `events`
(`id, entity_type, schema_version, source, payload jsonb, created_at`). The app creates no
tables; it only inserts into and reads from that table. See [Storage](#storage-the-events-table).

Backend: Python / FastAPI / SQLAlchemy Core. Frontend: plain HTML + JavaScript (no build step).

## Running (test mode, in-memory database)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000. Without `DATABASE_URL` the app uses an in-memory SQLite
database loaded with an investment portfolio demo hierarchy (branches 2–4 levels deep) with
some history and planned changes: a retired node, a renamed node, a rename and a hierarchy
change planned 30 days ahead. Data is lost when the server stops.

Tests: `.venv\Scripts\python -m pytest`

## Production

The database connection is configured separately via environment variables
(or a `.env` file in the project root – see `.env.example`):

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | SQLAlchemy URL, e.g. `postgresql+psycopg://user:pw@host:5432/db` |
| `DB_SCHEMA` | Optional schema of the `events` table (default: the connection's `search_path`) |
| `SEED_DEMO_DATA` | Load demo data into an empty database (default `false` outside test mode) |
| `DB_POOL_SIZE`, `DB_ECHO` | Pool size, SQL logging |

```powershell
.venv\Scripts\pip install -r requirements-postgres.txt
$env:DATABASE_URL = "postgresql+psycopg://portfolio_app:***@db-host:5432/portfolio"
.venv\Scripts\python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4
```

The `events` table must exist: at startup the app checks it and stops with a clear error if it
is missing. Only SQLite (test mode, or a `sqlite:///file.db` URL) gets its own `events` table
created automatically.

## Storage: the events table

The table is used **append-only**: every change inserts one event per changed entity, holding
that entity's whole current state (a snapshot). Nothing is updated or deleted; the full change
history stays in the table. The current state of an entity is its event with the highest
`payload.rev`.

| `entity_type` | `payload` |
|---|---|
| `portfolio_node` | `{id, rev, code, versions: [{valid_from, valid_until, name, description, tag}]}` |
| `portfolio_node_tree` | `{id, rev, versions: [{valid_from, valid_until, name, description}]}` |
| `portfolio_node_tree_hierarchy` | `{id` (= tree id)`, rev, rows: [{child_node_id, parent_node_id, child_sort_order, valid_from, valid_until}]}` |

* Our events have `source = 'portfolio-hierarchies'` and `schema_version = 1`; events of other
  sources or entity types in the same table are ignored.
* A deletion appends a tombstone `{id, rev, deleted: true}`. Ids are never reused.
* Writes are serialized with a PostgreSQL advisory lock, so checks (unique codes, optimistic
  locking of the hierarchy, revisions) see the latest committed state.
* [schema/postgresql.sql](schema/postgresql.sql) documents the payloads and has data warehouse
  queries that flatten the current state into rows (node versions, tree versions, hierarchy rows
  with parent / child codes), plus an optional index for large tables.
* [dataform/](dataform/README.md) has Dataform SQLX models that build the BigQuery tables
  `portfolio_node`, `portfolio_node_tree` and `portfolio_node_tree_hierarchy` from the events
  replicated to BigQuery (one model per table).

The app has no authentication – put it behind your organization's SSO / reverse proxy.

## Data model conventions

* Validity periods are half-open `[valid_from, valid_until)`; an empty bound means unbounded.
* **Nodes and trees are versioned (SCD type 2).** An entity has an identity (id, and for nodes
  the business key) and a list of versions of its attribute values. A node's versions are
  contiguous and do not overlap, so together they form its time series. The start of the first
  version and the end of the last one are the node's *lifespan*.
* **Change effective from date D**: the version valid on D is split – the old values stay until
  D, the new values apply from D until the next existing version. A change already planned for
  a later date is therefore kept. If D is the version's start date the version is updated in
  place, so no empty ranges are produced. Changes in the past (retroactive) are allowed but
  the UI warns, because they rewrite history that other systems may have loaded.
* **Correction** edits the version valid on D in place (no new version).
* Removing a version lets the previous (or, for the first one, the next) version take over its
  period. Changing the lifespan stretches or cuts the first / last version.
* Adjacent versions with identical values are merged automatically.
* **Hierarchies work the same way.** The editor shows the tree as of a date; saving replaces
  that state from the date until the tree's next change date (planned changes are kept).
  Rows of nodes whose position did not change are left untouched. The editor lists the tree's
  change dates for navigation.
* A node's position in a tree (one hierarchy row) gets its validity from the editor's date
  and the tree's next change. Both ends can be set afterwards (📅 on a tree row, or
  *Validity…* in the change history). The hierarchy must stay valid on every date: a child row
  must fit inside the period its parent is in the tree, and there must be no cycles. If the new
  period overlaps a directly adjacent row of the same node (its previous / next position),
  that row is shortened; any other overlap is rejected.
* Root nodes of a tree have `parent_node_id = NULL`. A node appears at most once per tree at
  any given date.
* The node `code` (`portfolio_node_code` in the warehouse queries) is the node's **business key** for linking it to other systems and the
  data warehouse. It is not versioned, is required, may contain only `A–Z a–z 0–9 _ - .`, and
  is unique case-insensitively across all nodes – also ended ones (a deleted node's code is free again). It can be changed at any
  time (also for nodes used in hierarchies); the change applies to all versions, so systems
  that refer to the old code must be updated. The data warehouse should join on the code, not on
  `portfolio_node_id`, which is generated by the app and differs between environments.
* For the data warehouse, [schema/postgresql.sql](schema/postgresql.sql) has queries that turn
  the events into node versions, tree versions and hierarchy rows (with parent / child codes)
  with explicit `valid_from` / `valid_until`.
* `description` (max 2000 chars) and `tag` (max 100 chars, nodes only) are optional; empty
  values are stored as `null`. A change replaces all versioned values, so omitted fields are cleared.
* Saving a hierarchy uses optimistic locking: if someone else saved the same tree after you
  opened it, the save is rejected and you are asked to reload.
* Nodes referenced by any hierarchy row (including history) cannot be deleted – end their
  lifespan instead. Deleting a tree hides it and its hierarchy (tombstone events); the earlier
  events stay in the table.

## API

Read endpoints take `?as_of=YYYY-MM-DD` (default today) and return the values valid on that date.

| Method | Path | |
|---|---|---|
| GET/POST | `/api/nodes` | list / create (`code, name, description, tag, valid_from, valid_until`) |
| GET/DELETE | `/api/nodes/{id}` | |
| PUT | `/api/nodes/{id}` | `{code?, name, description, tag, effective_from, mode: "change"\|"correct"}` |
| PUT | `/api/nodes/{id}/lifespan` | `{valid_from, valid_until}` |
| GET | `/api/nodes/{id}/versions` | all versions |
| DELETE | `/api/nodes/{id}/versions/{date}` | remove the version valid on the date |
| GET | `/api/nodes/{id}/usage` | trees using the node on the date |
| GET/POST, GET/PUT/DELETE, … | `/api/trees…` | the same for trees (no code / tag) |
| GET | `/api/trees/{id}/hierarchy?as_of=` | hierarchy on a date + `version`, `period_from/until`, `change_dates` |
| PUT | `/api/trees/{id}/hierarchy` | save `{version, effective_from, items:[{child_node_id, parent_node_id, child_sort_order}]}` |
| PUT | `/api/trees/{id}/hierarchy/row-validity` | change one row's validity `{version, child_node_id, row_valid_from, row_valid_until, valid_from, valid_until}` |
| GET | `/api/trees/{id}/history` | all hierarchy rows |

Interactive API docs: http://localhost:8000/docs
