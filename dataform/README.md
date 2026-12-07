# Dataform: events → BigQuery tables

This Dataform project turns the Portfolio Hierarchies events into flat BigQuery tables. It reads
the PostgreSQL `events` table after it has been replicated to BigQuery (for example with
Datastream). There is one SQLX model per output table:

| Table | Model | Rows |
|---|---|---|
| `portfolio_node` | [definitions/portfolio_node.sqlx](definitions/portfolio_node.sqlx) | one per node version (SCD type 2), with the business key `portfolio_node_code` |
| `portfolio_node_tree` | [definitions/portfolio_node_tree.sqlx](definitions/portfolio_node_tree.sqlx) | one per tree version |
| `portfolio_node_tree_hierarchy` | [definitions/portfolio_node_tree_hierarchy.sqlx](definitions/portfolio_node_tree_hierarchy.sqlx) | one per hierarchy row (node position in a tree for a period), with parent / child codes |

The source table is declared in [definitions/sources/events.js](definitions/sources/events.js).

## How the models read the events

* Only events with `source = 'portfolio-hierarchies'` (the `event_source` variable) and the
  model's `entity_type` are read. Other systems' events in the same table are ignored.
* Every event is a full snapshot of one entity. A model picks the newest event per entity
  (highest `payload.rev`) and unnests its `versions` / `rows` array. Deleted entities (newest event
  `{"deleted": true}`) produce no rows.
* The tables hold the current state, including the history and planned changes the app keeps.
  The earlier revisions stay in the events table.
* Periods are half-open: `valid_from` is inclusive and `valid_until` is exclusive. `NULL` means
  unbounded. A row valid on date `d`:
  `(valid_from IS NULL OR valid_from <= d) AND (valid_until IS NULL OR d < valid_until)`.
* Join on the business key `portfolio_node_code` + date, not on the ids: the app generates the
  ids, so they differ between environments.
* `portfolio_node_tree_hierarchy` takes the codes from `portfolio_node`, so it runs after that
  model.

`payload` can be a BigQuery `JSON` or `STRING` column. `JSON_VALUE` and `JSON_QUERY_ARRAY`
accept both.

## Setup

1. Fill in [workflow_settings.yaml](workflow_settings.yaml):
   * `defaultProject`, `defaultLocation`, `defaultDataset`: where the tables are written.
   * `vars.events_project`, `vars.events_dataset`, `vars.events_table`: where the replicated
     events table is in BigQuery.
2. Connect the repository to a Dataform repository in Google Cloud with `dataform/` as the
   root directory, or run it locally with the Dataform CLI:

   ```powershell
   npx @dataform/cli@3 compile
   npx @dataform/cli@3 run
   ```

3. Schedule a workflow (e.g. hourly) to keep the tables up to date. Each run rebuilds the
   three tables in full. That is cheap, because there is only one current event per entity.

## Checks

Each model has Dataform assertions in its config, which run after the table is built:
* unique key per version or row
* required columns are not null
* `valid_from < valid_until`
* the hierarchy has no parent id without a code
