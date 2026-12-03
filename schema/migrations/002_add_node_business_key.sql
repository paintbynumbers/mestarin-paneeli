-- Adds the business key portfolio_node_code to portfolio_node and the data warehouse view.
-- Run the steps in order; step 2 must fill a unique code for every existing node.

-- 1. Add the column (nullable for now)
ALTER TABLE portfolio_node ADD COLUMN IF NOT EXISTS portfolio_node_code varchar(100) NULL;

-- 2. Backfill codes for existing nodes, e.g. from a mapping table:
--    UPDATE portfolio_node n SET portfolio_node_code = m.code
--    FROM node_code_mapping m WHERE m.portfolio_node_id = n.portfolio_node_id;
--    Check that nothing is missing:  SELECT * FROM portfolio_node WHERE portfolio_node_code IS NULL;

-- 3. Enforce the rules
ALTER TABLE portfolio_node ALTER COLUMN portfolio_node_code SET NOT NULL;
ALTER TABLE portfolio_node ADD CONSTRAINT ck_portfolio_node_code_format
    CHECK (portfolio_node_code ~ '^[A-Za-z0-9_.-]+$');
CREATE UNIQUE INDEX ux_portfolio_node_code ON portfolio_node (upper(portfolio_node_code));

-- 4. Data warehouse view
CREATE OR REPLACE VIEW v_portfolio_node_tree_hierarchy AS
SELECT
    t.portfolio_node_tree_id,
    t.portfolio_node_tree_name,
    p.portfolio_node_code       AS parent_node_code,
    c.portfolio_node_code       AS child_node_code,
    c.portfolio_node_name       AS child_node_name,
    h.child_sort_order,
    lower(h.valid_range)        AS valid_from,
    upper(h.valid_range)        AS valid_until,
    h.valid_range
FROM portfolio_node_tree_hierarchy h
JOIN portfolio_node_tree t ON t.portfolio_node_tree_id = h.portfolio_node_tree_id
JOIN portfolio_node c      ON c.portfolio_node_id = h.child_node_id
LEFT JOIN portfolio_node p ON p.portfolio_node_id = h.parent_node_id;
