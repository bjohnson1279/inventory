-- Extended retail and accounting feature stores:
-- accounting periods, cost layers, lots, serial numbers, kits, procurement, and transfers.
-- Names resolve inside the runner-selected canonical schema.

CREATE TABLE IF NOT EXISTS accounting_periods (
    tenant_id varchar(100) NOT NULL REFERENCES tenants(id),
    id varchar(100) NOT NULL,
    name text NOT NULL CHECK (length(btrim(name)) > 0),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    status varchar(16) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    closed_at timestamptz,
    closed_by varchar(100),
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, start_date, end_date),
    CHECK ((status = 'CLOSED') = (closed_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS cost_layers (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    location_id varchar(100) NOT NULL,
    method varchar(24) NOT NULL DEFAULT 'FIFO' CHECK (method IN ('FIFO', 'LIFO', 'WEIGHTED_AVERAGE', 'STANDARD')),
    initial_quantity numeric(20,6) NOT NULL CHECK (initial_quantity > 0),
    remaining_quantity numeric(20,6) NOT NULL CHECK (remaining_quantity >= 0 AND remaining_quantity <= initial_quantity),
    unit_cost_cents bigint NOT NULL CHECK (unit_cost_cents BETWEEN 0 AND 9007199254740991),
    currency varchar(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    received_at timestamptz NOT NULL DEFAULT now(),
    source_movement_id varchar(100),
    version bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS cost_layers_open_lookup
    ON cost_layers (tenant_id, variant_id, location_id, received_at)
    WHERE remaining_quantity > 0;

CREATE TABLE IF NOT EXISTS lots (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    location_id varchar(100) NOT NULL,
    lot_number varchar(100) NOT NULL CHECK (length(btrim(lot_number)) > 0),
    quantity numeric(20,6) NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    manufactured_at timestamptz,
    expires_at timestamptz,
    status varchar(20) NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'QUARANTINED', 'EXPIRED', 'DEPLETED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, variant_id, location_id, lot_number),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id),
    CHECK (expires_at IS NULL OR manufactured_at IS NULL OR expires_at >= manufactured_at)
);

CREATE TABLE IF NOT EXISTS serial_numbers (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    location_id varchar(100),
    lot_id varchar(100),
    serial_number varchar(128) NOT NULL CHECK (length(btrim(serial_number)) > 0),
    status varchar(20) NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'ALLOCATED', 'IN_TRANSIT', 'SOLD', 'RETURNED', 'QUARANTINED', 'SCRAPPED')),
    unit_cost_cents bigint CHECK (unit_cost_cents IS NULL OR unit_cost_cents BETWEEN 0 AND 9007199254740991),
    currency varchar(3) CHECK (currency IS NULL OR currency ~ '^[A-Z]{3}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, serial_number),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id),
    FOREIGN KEY (tenant_id, lot_id) REFERENCES lots(tenant_id, id)
);

CREATE TABLE IF NOT EXISTS kit_components (
    tenant_id varchar(100) NOT NULL,
    kit_variant_id varchar(100) NOT NULL,
    component_variant_id varchar(100) NOT NULL,
    quantity numeric(20,6) NOT NULL CHECK (quantity > 0),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, kit_variant_id, component_variant_id),
    FOREIGN KEY (tenant_id, kit_variant_id) REFERENCES variants(tenant_id, id),
    FOREIGN KEY (tenant_id, component_variant_id) REFERENCES variants(tenant_id, id),
    CHECK (kit_variant_id <> component_variant_id)
);

CREATE TABLE IF NOT EXISTS suppliers (
    tenant_id varchar(100) NOT NULL REFERENCES tenants(id),
    id varchar(100) NOT NULL,
    code varchar(100) NOT NULL CHECK (length(btrim(code)) > 0),
    name text NOT NULL CHECK (length(btrim(name)) > 0),
    email text CHECK (email IS NULL OR (email = lower(btrim(email)) AND length(email) > 0)),
    currency varchar(3) NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, code)
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    supplier_id varchar(100) NOT NULL,
    location_id varchar(100) NOT NULL,
    po_number varchar(100) NOT NULL CHECK (length(btrim(po_number)) > 0),
    status varchar(24) NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'SUBMITTED', 'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED')),
    currency varchar(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    expected_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, po_number),
    FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers(tenant_id, id),
    FOREIGN KEY (tenant_id, location_id) REFERENCES locations(tenant_id, id)
);

CREATE TABLE IF NOT EXISTS purchase_order_lines (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    purchase_order_id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    ordered_quantity numeric(20,6) NOT NULL CHECK (ordered_quantity > 0),
    received_quantity numeric(20,6) NOT NULL DEFAULT 0 CHECK (received_quantity >= 0 AND received_quantity <= ordered_quantity),
    unit_cost_cents bigint NOT NULL CHECK (unit_cost_cents BETWEEN 0 AND 9007199254740991),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, purchase_order_id, variant_id),
    FOREIGN KEY (tenant_id, purchase_order_id) REFERENCES purchase_orders(tenant_id, id),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id)
);

CREATE TABLE IF NOT EXISTS transfers (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    from_location_id varchar(100) NOT NULL,
    to_location_id varchar(100) NOT NULL,
    status varchar(24) NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'IN_TRANSIT', 'RECEIVED', 'CANCELLED')),
    shipped_at timestamptz,
    received_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, from_location_id) REFERENCES locations(tenant_id, id),
    FOREIGN KEY (tenant_id, to_location_id) REFERENCES locations(tenant_id, id),
    CHECK (from_location_id <> to_location_id),
    CHECK (received_at IS NULL OR shipped_at IS NULL OR received_at >= shipped_at)
);

CREATE TABLE IF NOT EXISTS transfer_lines (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    transfer_id varchar(100) NOT NULL,
    variant_id varchar(100) NOT NULL,
    quantity numeric(20,6) NOT NULL CHECK (quantity > 0),
    received_quantity numeric(20,6) NOT NULL DEFAULT 0 CHECK (received_quantity >= 0 AND received_quantity <= quantity),
    source_metadata jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, transfer_id, variant_id),
    FOREIGN KEY (tenant_id, transfer_id) REFERENCES transfers(tenant_id, id),
    FOREIGN KEY (tenant_id, variant_id) REFERENCES variants(tenant_id, id)
);

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'accounting_periods',
        'cost_layers',
        'lots',
        'serial_numbers',
        'kit_components',
        'suppliers',
        'purchase_orders',
        'purchase_order_lines',
        'transfers',
        'transfer_lines'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''inventory.tenant_id'', true)) WITH CHECK (tenant_id = current_setting(''inventory.tenant_id'', true))',
            table_name
        );
    END LOOP;
END $$;
