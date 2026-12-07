-- Portfolio Hierarchies on PostgreSQL: all data is stored in one existing, generic table.
--
-- The app does NOT create or alter tables. It expects this table to exist (in DB_SCHEMA, or
-- on the search_path when DB_SCHEMA is not set) and only INSERTs into and SELECTs from it.
-- For reference, the table definition:
--
--   CREATE TABLE public.events (
--       id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
--       entity_type    text        NOT NULL,
--       schema_version int         NOT NULL DEFAULT 1,
--       source         text,
--       payload        jsonb       NOT NULL,
--       created_at     timestamptz NOT NULL DEFAULT now()
--   );
--
-- How the app uses it
-- -------------------
-- * Append-only: every change inserts a new event holding the whole current state (snapshot)
--   of one entity. Rows are never updated or deleted.
-- * Our events have source = 'portfolio-hierarchies' and schema_version = 1.
-- * The current state of an entity is its event with the highest payload.rev (per entity_type
--   and payload.id). created_at is not used for ordering: it is the transaction start time, so
--   events written in the same transaction share it.
-- * A deleted entity's newest event is a tombstone: {"id": 5, "rev": 4, "deleted": true}.
-- * Writers are serialized with pg_advisory_xact_lock(7014220431).
--
--   entity_type                    payload
--   portfolio_node                 {"id": 19, "rev": 3, "code": "ALT",
--                                   "versions": [{"valid_from": "2025-12-04", "valid_until": null,
--                                                 "name": "Alternatives", "description": "...", "tag": "asset-class"}]}
--   portfolio_node_tree            {"id": 1, "rev": 1,
--                                   "versions": [{"valid_from": ..., "valid_until": ..., "name": ..., "description": ...}]}
--   portfolio_node_tree_hierarchy  {"id": 1 (= tree id), "rev": 7,
--                                   "rows": [{"child_node_id": 19, "parent_node_id": 1, "child_sort_order": 3,
--                                             "valid_from": "2025-12-04", "valid_until": null}]}
--
-- Dates are ISO strings; null = unbounded. Periods are half-open [valid_from, valid_until).
-- portfolio_node.code is the node's business key (unique case-insensitively among existing
-- nodes, not versioned, can be changed). Root-level hierarchy rows have parent_node_id = null.
--
-- Optional, for performance once there are many events (the app works without it; it is an
-- index, not a table – create it only if your DBA agrees):
--
--   CREATE INDEX ix_events_portfolio ON events (entity_type, ((payload->>'id')::int))
--       WHERE source = 'portfolio-hierarchies';
--
-- Queries for the data warehouse
-- ------------------------------
-- The current state as flat rows (same columns as the earlier table model). Join on the
-- business key portfolio_node_code + date, not on the generated ids.

-- Node versions (SCD2 dimension)
WITH latest AS (
    SELECT DISTINCT ON ((payload->>'id')::int) payload
    FROM events
    WHERE source = 'portfolio-hierarchies' AND entity_type = 'portfolio_node'
    ORDER BY (payload->>'id')::int, (payload->>'rev')::int DESC
)
SELECT
    (l.payload->>'id')::int         AS portfolio_node_id,
    l.payload->>'code'              AS portfolio_node_code,
    v->>'name'                      AS portfolio_node_name,
    v->>'description'               AS description,
    v->>'tag'                       AS tag,
    (v->>'valid_from')::date        AS valid_from,
    (v->>'valid_until')::date       AS valid_until
FROM latest l
CROSS JOIN LATERAL jsonb_array_elements(l.payload->'versions') AS v   -- tombstones have no versions
ORDER BY portfolio_node_id, valid_from NULLS FIRST;

-- Tree versions
WITH latest AS (
    SELECT DISTINCT ON ((payload->>'id')::int) payload
    FROM events
    WHERE source = 'portfolio-hierarchies' AND entity_type = 'portfolio_node_tree'
    ORDER BY (payload->>'id')::int, (payload->>'rev')::int DESC
)
SELECT
    (l.payload->>'id')::int         AS portfolio_node_tree_id,
    v->>'name'                      AS portfolio_node_tree_name,
    v->>'description'               AS description,
    (v->>'valid_from')::date        AS valid_from,
    (v->>'valid_until')::date       AS valid_until
FROM latest l
CROSS JOIN LATERAL jsonb_array_elements(l.payload->'versions') AS v
ORDER BY portfolio_node_tree_id, valid_from NULLS FIRST;

-- Hierarchy rows with parent / child business keys
WITH latest AS (
    SELECT DISTINCT ON (entity_type, (payload->>'id')::int) entity_type, payload
    FROM events
    WHERE source = 'portfolio-hierarchies'
      AND entity_type IN ('portfolio_node', 'portfolio_node_tree_hierarchy')
    ORDER BY entity_type, (payload->>'id')::int, (payload->>'rev')::int DESC
),
codes AS (
    SELECT (payload->>'id')::int AS node_id, payload->>'code' AS code
    FROM latest WHERE entity_type = 'portfolio_node'
)
SELECT
    (h.payload->>'id')::int         AS portfolio_node_tree_id,
    p.code                          AS parent_node_code,
    c.code                          AS child_node_code,
    (r->>'child_sort_order')::int   AS child_sort_order,
    (r->>'valid_from')::date        AS valid_from,
    (r->>'valid_until')::date       AS valid_until
FROM latest h
CROSS JOIN LATERAL jsonb_array_elements(h.payload->'rows') AS r
JOIN codes c      ON c.node_id = (r->>'child_node_id')::int
LEFT JOIN codes p ON p.node_id = (r->>'parent_node_id')::int
WHERE h.entity_type = 'portfolio_node_tree_hierarchy'
ORDER BY portfolio_node_tree_id, valid_from NULLS FIRST, parent_node_code NULLS FIRST, child_sort_order;
