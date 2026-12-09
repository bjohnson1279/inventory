-- Cycle counts: tenant-owned count headers and counted lines.
-- Reconciling a count writes stock and stock_movements in the same transaction.
CREATE TABLE IF NOT EXISTS cycle_counts (
    tenant_id varchar(100) NOT NULL REFERENCES tenants(id),
    id varchar(100) NOT NULL,
    name text NOT NULL CHECK (length(btrim(name)) > 0),
    status varchar(16) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'COMPLETED', 'CANCELLED')),
    abc_class varchar(1) NOT NULL DEFAULT 'A' CHECK (abc_class IN ('A', 'B', 'C')),
    zone varchar(100),
    location_id varchar(100),
    is_blind boolean NOT NULL DEFAULT false,
    created_by varchar(100),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    version bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id),
    CHECK ((status = 'COMPLETED') = (completed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS cycle_counts_tenant_created ON cycle_counts (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS cycle_count_lines (
    tenant_id varchar(100) NOT NULL,
    cycle_count_id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    location_id varchar(100) NOT NULL,
    previous_quantity numeric(20,6) NOT NULL CHECK (previous_quantity >= 0),
    counted_quantity numeric(20,6) NOT NULL CHECK (counted_quantity >= 0),
    stock_movement_id varchar(100),
    counted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, cycle_count_id, variant_id, location_id),
    FOREIGN KEY (tenant_id, cycle_count_id) REFERENCES cycle_counts(tenant_id, id),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id),
    FOREIGN KEY (tenant_id, stock_movement_id) REFERENCES stock_movements(tenant_id, id)
);

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['cycle_counts', 'cycle_count_lines'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''inventory.tenant_id'', true)) WITH CHECK (tenant_id = current_setting(''inventory.tenant_id'', true))',
            table_name
        );
    END LOOP;
END $$;
