// The PostgreSQL `events` table replicated to BigQuery (e.g. with Datastream).
// `payload` may be a JSON or a STRING column: the models use JSON functions that accept both.
declare({
  database: dataform.projectConfig.vars.events_project,
  schema: dataform.projectConfig.vars.events_dataset,
  name: dataform.projectConfig.vars.events_table,
  description: "Generic append-only event table (id, entity_type, schema_version, source, payload, created_at). " +
    "Portfolio Hierarchies writes one snapshot event per changed entity; the newest payload.rev per entity is its current state.",
});
