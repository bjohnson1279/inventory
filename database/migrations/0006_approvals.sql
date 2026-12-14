-- Approvals: tenant-owned workflow definitions, approval requests and their decisions.
-- A request snapshots the workflow's steps when it opens, so a later edit to the workflow
-- never changes what an in-flight request still needs. Requests and decisions survive a
-- backend restart; no backend may keep pending approvals only in process memory.
CREATE TABLE IF NOT EXISTS approval_workflows (
    tenant_id varchar(100) NOT NULL REFERENCES tenants(id),
    id varchar(100) NOT NULL,
    name text NOT NULL CHECK (length(btrim(name)) > 0),
    trigger_event varchar(200) NOT NULL CHECK (length(btrim(trigger_event)) > 0),
    config jsonb NOT NULL CHECK (
        jsonb_typeof(config) = 'object'
        AND jsonb_typeof(config -> 'steps') = 'array'
        AND jsonb_array_length(config -> 'steps') > 0
    ),
    is_active boolean NOT NULL DEFAULT true,
    created_by varchar(100),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
    PRIMARY KEY (tenant_id, id)
);
-- At most one active workflow decides whether a given trigger needs approval.
CREATE UNIQUE INDEX IF NOT EXISTS approval_workflows_one_active_trigger
    ON approval_workflows (tenant_id, trigger_event) WHERE is_active;

CREATE TABLE IF NOT EXISTS approval_requests (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    workflow_id varchar(100) NOT NULL,
    trigger_event varchar(200) NOT NULL,
    reference_type varchar(100) NOT NULL CHECK (length(btrim(reference_type)) > 0),
    reference_id varchar(200) NOT NULL CHECK (length(btrim(reference_id)) > 0),
    requester_id varchar(100) NOT NULL CHECK (length(btrim(requester_id)) > 0),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload) = 'object'),
    steps jsonb NOT NULL CHECK (jsonb_typeof(steps) = 'array' AND jsonb_array_length(steps) > 0),
    status varchar(16) NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'ESCALATED', 'APPROVED', 'REJECTED', 'EXPIRED')),
    current_step integer NOT NULL DEFAULT 0 CHECK (current_step >= 0),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    version bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, workflow_id) REFERENCES approval_workflows(tenant_id, id),
    CHECK (current_step < jsonb_array_length(steps)),
    CHECK ((status IN ('APPROVED', 'REJECTED', 'EXPIRED')) = (decided_at IS NOT NULL))
);
-- One open request per referenced document: a retried submit cannot queue a second approval.
CREATE UNIQUE INDEX IF NOT EXISTS approval_requests_one_open_per_reference
    ON approval_requests (tenant_id, reference_type, reference_id) WHERE status IN ('PENDING', 'ESCALATED');
CREATE INDEX IF NOT EXISTS approval_requests_tenant_status
    ON approval_requests (tenant_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS approval_requests_tenant_workflow
    ON approval_requests (tenant_id, workflow_id);
CREATE INDEX IF NOT EXISTS approval_requests_open_expiry
    ON approval_requests (tenant_id, expires_at) WHERE status IN ('PENDING', 'ESCALATED');

CREATE TABLE IF NOT EXISTS approval_decisions (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    request_id varchar(100) NOT NULL,
    step_index integer NOT NULL CHECK (step_index >= 0),
    decider_id varchar(100) NOT NULL CHECK (length(btrim(decider_id)) > 0),
    decision varchar(16) NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    notes text,
    decided_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, request_id) REFERENCES approval_requests(tenant_id, id),
    -- Separation of duties: one person decides a request at most once, across all its steps.
    UNIQUE (tenant_id, request_id, decider_id)
);

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['approval_workflows', 'approval_requests', 'approval_decisions'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''inventory.tenant_id'', true)) WITH CHECK (tenant_id = current_setting(''inventory.tenant_id'', true))',
            table_name
        );
    END LOOP;
END $$;
