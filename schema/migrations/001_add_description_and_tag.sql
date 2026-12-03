-- Adds description and tag to an existing database created before these columns existed.
ALTER TABLE portfolio_node      ADD COLUMN IF NOT EXISTS description varchar(2000) NULL;
ALTER TABLE portfolio_node      ADD COLUMN IF NOT EXISTS tag         varchar(100)  NULL;
ALTER TABLE portfolio_node_tree ADD COLUMN IF NOT EXISTS description varchar(2000) NULL;
CREATE INDEX IF NOT EXISTS ix_portfolio_node_tag ON portfolio_node (tag);
