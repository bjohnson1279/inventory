-- Reports: tenant-owned definitions, UTC schedules and executions whose result is stored.
-- An execution snapshots the definition's type and filters when it is queued and keeps the rows
-- it produced, so a download always returns what was reported at the time and never depends on a
-- file or URL outside the database. Finished executions are immutable.
--
-- What a report contains is defined here once, as functions, so that every backend returns the
-- same rows and the same CSV bytes: check_report_definition (input rules), build_report (rows),
-- report_csv (export), report_next_run (schedules), and the operations the backends call, such as
-- run_report. They run with the caller's rights, so forced RLS scopes them to inventory.tenant_id
-- like any other query.
CREATE TABLE IF NOT EXISTS report_definitions (
    tenant_id varchar(100) NOT NULL REFERENCES tenants(id),
    id varchar(100) NOT NULL,
    name varchar(200) NOT NULL CHECK (length(btrim(name)) > 0),
    description text,
    report_type varchar(32) NOT NULL CHECK (report_type IN (
        'STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING', 'MOVEMENTS',
        'TRIAL_BALANCE', 'INCOME_STATEMENT', 'BALANCE_SHEET'
    )),
    filters jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(filters) = 'object'),
    created_by varchar(100) NOT NULL CHECK (length(btrim(created_by)) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS report_schedules (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    report_definition_id varchar(100) NOT NULL,
    -- 'minute hour * * *' or 'minute hour * * weekday' (0 = Sunday), evaluated in UTC.
    cron_expression varchar(100) NOT NULL CHECK (cron_expression ~ '^[0-9]{1,2} [0-9]{1,2} \* \* (\*|[0-6])$'),
    format varchar(8) NOT NULL DEFAULT 'csv' CHECK (format IN ('csv', 'json')),
    delivery_method varchar(16) NOT NULL DEFAULT 'INTERNAL' CHECK (delivery_method IN ('INTERNAL')),
    active boolean NOT NULL DEFAULT true,
    next_run_at timestamptz NOT NULL,
    last_run_at timestamptz,
    created_by varchar(100) NOT NULL CHECK (length(btrim(created_by)) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    version bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, report_definition_id) REFERENCES report_definitions(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS report_schedules_due
    ON report_schedules (tenant_id, next_run_at) WHERE active;
CREATE INDEX IF NOT EXISTS report_schedules_definition
    ON report_schedules (tenant_id, report_definition_id);

CREATE TABLE IF NOT EXISTS report_executions (
    tenant_id varchar(100) NOT NULL,
    id varchar(100) NOT NULL,
    report_definition_id varchar(100) NOT NULL,
    schedule_id varchar(100),
    scheduled_for timestamptz,
    name varchar(200) NOT NULL,
    report_type varchar(32) NOT NULL,
    filters jsonb NOT NULL CHECK (jsonb_typeof(filters) = 'object'),
    format varchar(8) NOT NULL CHECK (format IN ('csv', 'json')),
    requested_by varchar(100) NOT NULL CHECK (length(btrim(requested_by)) > 0),
    status varchar(16) NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED', 'COMPLETED', 'FAILED')),
    -- {columns: [...], rows: [{...}], complete: bool, ...}; see database/README.md.
    result jsonb,
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, report_definition_id) REFERENCES report_definitions(tenant_id, id),
    FOREIGN KEY (tenant_id, schedule_id) REFERENCES report_schedules(tenant_id, id),
    -- Two workers that pick up the same due schedule cannot both queue its run.
    UNIQUE (tenant_id, schedule_id, scheduled_for),
    CHECK ((schedule_id IS NULL) = (scheduled_for IS NULL)),
    CHECK ((status = 'QUEUED') = (completed_at IS NULL)),
    CHECK ((status = 'FAILED') = (error IS NOT NULL)),
    CHECK ((status = 'COMPLETED') = (result IS NOT NULL)),
    CHECK (result IS NULL OR COALESCE(
        jsonb_typeof(result -> 'columns') = 'array'
        AND jsonb_typeof(result -> 'rows') = 'array'
        AND jsonb_typeof(result -> 'complete') = 'boolean', false))
);
CREATE INDEX IF NOT EXISTS report_executions_recent
    ON report_executions (tenant_id, created_at DESC, id);
CREATE INDEX IF NOT EXISTS report_executions_queued
    ON report_executions (tenant_id, created_at) WHERE status = 'QUEUED';
CREATE INDEX IF NOT EXISTS report_executions_definition
    ON report_executions (tenant_id, report_definition_id);

CREATE FUNCTION protect_report_execution() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Report history is immutable' USING ERRCODE = '23514';
    END IF;
    IF OLD.status <> 'QUEUED' THEN
        RAISE EXCEPTION 'A finished report execution is immutable; run the report again' USING ERRCODE = '23514';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['status', 'result', 'error', 'completed_at'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'result', 'error', 'completed_at']) THEN
        RAISE EXCEPTION 'A queued report request is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_executions_immutable BEFORE UPDATE OR DELETE ON report_executions
    FOR EACH ROW EXECUTE FUNCTION protect_report_execution();

-- Raises 22023 with a message that is safe to show the caller.
CREATE FUNCTION check_report_definition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    allowed text[] := CASE
        WHEN NEW.report_type IN ('STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING') THEN ARRAY['sku', 'locationId']
        WHEN NEW.report_type = 'MOVEMENTS' THEN ARRAY['sku', 'locationId', 'fromDate', 'toDate']
        WHEN NEW.report_type = 'INCOME_STATEMENT' THEN ARRAY['fromDate', 'toDate']
        WHEN NEW.report_type IN ('TRIAL_BALANCE', 'BALANCE_SHEET') THEN ARRAY['asOf'] END;
    item record;
BEGIN
    IF allowed IS NULL THEN
        RAISE EXCEPTION 'Unsupported report type: %', NEW.report_type USING ERRCODE = '22023';
    END IF;
    IF jsonb_typeof(NEW.filters) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'Report filters must be an object' USING ERRCODE = '22023';
    END IF;
    FOR item IN SELECT key, value FROM jsonb_each(NEW.filters) LOOP
        IF item.key <> ALL (allowed) THEN
            RAISE EXCEPTION 'Filter % is not supported for % reports', item.key, NEW.report_type USING ERRCODE = '22023';
        END IF;
        IF jsonb_typeof(item.value) <> 'string' OR length(btrim(item.value #>> '{}')) = 0 THEN
            RAISE EXCEPTION 'Filter % must be a non-empty string', item.key USING ERRCODE = '22023';
        END IF;
        IF item.key IN ('fromDate', 'toDate', 'asOf') THEN
            BEGIN
                IF to_char((item.value #>> '{}')::date, 'YYYY-MM-DD') IS DISTINCT FROM item.value #>> '{}' THEN
                    RAISE EXCEPTION USING ERRCODE = '22007';
                END IF;
            EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
                RAISE EXCEPTION 'Filter % must be a YYYY-MM-DD date', item.key USING ERRCODE = '22023';
            END;
        END IF;
    END LOOP;
    IF NEW.filters ->> 'fromDate' > NEW.filters ->> 'toDate' THEN
        RAISE EXCEPTION 'fromDate must not be after toDate' USING ERRCODE = '22023';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER report_definitions_check BEFORE INSERT OR UPDATE ON report_definitions
    FOR EACH ROW EXECUTE FUNCTION check_report_definition();

-- First run strictly after p_after, in UTC.
CREATE FUNCTION report_next_run(p_cron text, p_after timestamptz) RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
DECLARE
    part text[] := regexp_match(p_cron, '^([0-9]{1,2}) ([0-9]{1,2}) \* \* (\*|[0-6])$');
    after_utc timestamp := p_after AT TIME ZONE 'UTC';
    candidate timestamp;
BEGIN
    IF part IS NULL OR part[1]::int > 59 OR part[2]::int > 23 THEN
        RAISE EXCEPTION 'Schedules run daily or weekly in UTC: "minute hour * * *" or "minute hour * * weekday" (0 = Sunday)'
            USING ERRCODE = '22023';
    END IF;
    candidate := date_trunc('day', after_utc) + make_interval(hours => part[2]::int, mins => part[1]::int);
    WHILE candidate <= after_utc OR (part[3] <> '*' AND extract(dow FROM candidate)::text <> part[3]) LOOP
        candidate := candidate + interval '1 day';
    END LOOP;
    RETURN candidate AT TIME ZONE 'UTC';
END $$;

-- Rows are capped at 10,001 so a caller can tell "too many" from "exactly 10,000".
-- Quantities are decimal strings and money is integer minor units, as elsewhere in this schema.
-- `complete` is false when a value cannot be established, and that value is null, never a guess.
-- The body is parsed now, so its table names are bound to this schema and not to a search_path.
CREATE FUNCTION build_report(p_type text, p_filters jsonb, p_now timestamptz) RETURNS jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    WITH balances AS (
        SELECT s.variant_id, s.location_id, v.sku, v.base_unit, v.currency, s.quantity, s.allocated, s.in_transit, s.version
        FROM stock s JOIN variants v ON v.tenant_id = s.tenant_id AND v.id = s.variant_id
        WHERE p_type IN ('STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING')
          AND (p_filters ->> 'sku' IS NULL OR v.sku = p_filters ->> 'sku')
          AND (p_filters ->> 'locationId' IS NULL OR s.location_id = p_filters ->> 'locationId')
        ORDER BY v.sku, s.location_id LIMIT 10001
    ), layers AS (
        SELECT c.variant_id, c.location_id, sum(c.remaining_quantity) AS quantity,
               round(sum(c.remaining_quantity * c.unit_cost_cents)) AS value_cents,
               count(DISTINCT c.currency) AS currencies, min(c.currency) AS currency,
               sum(c.remaining_quantity) FILTER (WHERE c.received_at > p_now - interval '31 days') AS age_30,
               sum(c.remaining_quantity) FILTER (WHERE c.received_at <= p_now - interval '31 days' AND c.received_at > p_now - interval '61 days') AS age_60,
               sum(c.remaining_quantity) FILTER (WHERE c.received_at <= p_now - interval '61 days' AND c.received_at > p_now - interval '91 days') AS age_90,
               sum(c.remaining_quantity) FILTER (WHERE c.received_at <= p_now - interval '91 days') AS age_over
        FROM cost_layers c
        WHERE p_type IN ('INVENTORY_VALUATION', 'INVENTORY_AGING') AND c.remaining_quantity > 0
        GROUP BY c.variant_id, c.location_id
    ), layered AS (
        SELECT b.variant_id, b.location_id, b.sku, b.base_unit, b.quantity,
               COALESCE(l.value_cents, 0) AS value_cents, COALESCE(l.currency, b.currency) AS currency,
               COALESCE(l.quantity, 0) AS layer_quantity,
               COALESCE(l.quantity, 0) = b.quantity AS matched,
               COALESCE(l.currencies, 0) <= 1 AS one_currency,
               COALESCE(l.age_30, 0) AS age_30, COALESCE(l.age_60, 0) AS age_60,
               COALESCE(l.age_90, 0) AS age_90, COALESCE(l.age_over, 0) AS age_over
        FROM balances b LEFT JOIN layers l ON l.variant_id = b.variant_id AND l.location_id = b.location_id
    ), ledger AS (
        SELECT j.accounting_method, j.currency, l.account_code, max(l.account_name) AS account_name,
               upper(l.account_category) AS category,
               sum(CASE l.side WHEN 'DEBIT' THEN l.amount_cents ELSE -l.amount_cents END) AS net_debit
        FROM journals j JOIN journal_lines l ON l.tenant_id = j.tenant_id AND l.journal_id = j.id
        WHERE p_type IN ('TRIAL_BALANCE', 'INCOME_STATEMENT', 'BALANCE_SHEET') AND j.status = 'POSTED'
          AND (p_filters ->> 'fromDate' IS NULL OR j.entry_date >= (p_filters ->> 'fromDate')::date)
          AND (COALESCE(p_filters ->> 'toDate', p_filters ->> 'asOf') IS NULL
               OR j.entry_date <= COALESCE(p_filters ->> 'toDate', p_filters ->> 'asOf')::date)
        GROUP BY j.accounting_method, j.currency, l.account_code, upper(l.account_category)
    ), report(position, body, complete) AS (
        SELECT row_number() OVER (ORDER BY sku, location_id), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'allocated', trim_scale(allocated)::text,
            'available', trim_scale(quantity - allocated)::text, 'inTransit', trim_scale(in_transit)::text,
            'baseUnit', base_unit, 'stockVersion', version), true
        FROM balances WHERE p_type = 'STOCK'
        UNION ALL
        SELECT row_number() OVER (ORDER BY sku, location_id), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'baseUnit', base_unit,
            'valueCents', CASE WHEN matched AND one_currency THEN value_cents END,
            'currency', CASE WHEN one_currency THEN currency END,
            'complete', matched AND one_currency), matched AND one_currency
        FROM layered WHERE p_type = 'INVENTORY_VALUATION'
        UNION ALL
        SELECT row_number() OVER (ORDER BY sku, location_id), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'baseUnit', base_unit,
            'age0To30', trim_scale(age_30)::text, 'age31To60', trim_scale(age_60)::text, 'age61To90', trim_scale(age_90)::text,
            'ageOver90', trim_scale(age_over)::text, 'ageUnknown', trim_scale(GREATEST(quantity - layer_quantity, 0))::text,
            'complete', matched), matched
        FROM layered WHERE p_type = 'INVENTORY_AGING'
        UNION ALL
        SELECT row_number() OVER (ORDER BY m.occurred_at, m.id), jsonb_build_object(
            'movementId', m.id, 'sku', m.sku, 'locationId', m.location_id, 'quantityDelta', trim_scale(m.quantity_delta)::text,
            'quantityAfter', trim_scale(m.quantity_after)::text, 'reason', m.reason,
            'occurredAt', to_char(m.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')), true
        FROM (
            SELECT sm.id, v.sku, sm.location_id, sm.quantity_delta, sm.quantity_after, sm.reason, sm.occurred_at
            FROM stock_movements sm JOIN variants v ON v.tenant_id = sm.tenant_id AND v.id = sm.variant_id
            WHERE p_type = 'MOVEMENTS'
              AND (p_filters ->> 'sku' IS NULL OR v.sku = p_filters ->> 'sku')
              AND (p_filters ->> 'locationId' IS NULL OR sm.location_id = p_filters ->> 'locationId')
              AND (p_filters ->> 'fromDate' IS NULL OR sm.occurred_at >= (p_filters ->> 'fromDate')::timestamp AT TIME ZONE 'UTC')
              AND (p_filters ->> 'toDate' IS NULL OR sm.occurred_at < ((p_filters ->> 'toDate')::timestamp + interval '1 day') AT TIME ZONE 'UTC')
            ORDER BY sm.occurred_at, sm.id LIMIT 10001
        ) m
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, account_code, category), jsonb_build_object(
            'accountingMethod', accounting_method, 'currency', currency, 'accountCode', account_code, 'accountName', account_name,
            'accountCategory', category, 'debitCents', GREATEST(net_debit, 0), 'creditCents', GREATEST(-net_debit, 0)), true
        FROM ledger WHERE p_type = 'TRIAL_BALANCE'
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, category DESC, account_code), jsonb_build_object(
            'accountingMethod', accounting_method, 'currency', currency, 'accountCode', account_code, 'accountName', account_name,
            'accountCategory', category, 'amountCents', CASE category WHEN 'REVENUE' THEN -net_debit ELSE net_debit END), true
        FROM ledger WHERE p_type = 'INCOME_STATEMENT' AND category IN ('REVENUE', 'EXPENSE')
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, category, account_code NULLS LAST), jsonb_build_object(
            'accountingMethod', accounting_method, 'currency', currency, 'accountCode', account_code, 'accountName', account_name,
            'accountCategory', category, 'amountCents', CASE category WHEN 'ASSET' THEN net_debit ELSE -net_debit END), true
        FROM (
            SELECT accounting_method, currency, account_code, account_name, category, net_debit
            FROM ledger WHERE category IN ('ASSET', 'LIABILITY', 'EQUITY')
            UNION ALL
            SELECT accounting_method, currency, NULL, 'Current earnings', 'EQUITY', sum(net_debit)
            FROM ledger WHERE category IN ('REVENUE', 'EXPENSE') GROUP BY accounting_method, currency
        ) sheet WHERE p_type = 'BALANCE_SHEET'
    )
    SELECT jsonb_build_object(
        'reportType', p_type,
        'filters', p_filters,
        'generatedAt', to_char(p_now AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
        'columns', CASE p_type
            WHEN 'STOCK' THEN '["sku","locationId","quantity","allocated","available","inTransit","baseUnit","stockVersion"]'::jsonb
            WHEN 'INVENTORY_VALUATION' THEN '["sku","locationId","quantity","baseUnit","valueCents","currency","complete"]'::jsonb
            WHEN 'INVENTORY_AGING' THEN '["sku","locationId","quantity","baseUnit","age0To30","age31To60","age61To90","ageOver90","ageUnknown","complete"]'::jsonb
            WHEN 'MOVEMENTS' THEN '["movementId","sku","locationId","quantityDelta","quantityAfter","reason","occurredAt"]'::jsonb
            WHEN 'TRIAL_BALANCE' THEN '["accountingMethod","currency","accountCode","accountName","accountCategory","debitCents","creditCents"]'::jsonb
            ELSE '["accountingMethod","currency","accountCode","accountName","accountCategory","amountCents"]'::jsonb END,
        'rows', COALESCE((SELECT jsonb_agg(body ORDER BY position) FROM report WHERE position <= 10001), '[]'::jsonb),
        -- An account with an unknown category would silently drop out of a statement.
        'complete', COALESCE((SELECT bool_and(complete) FROM report), true)
            AND NOT EXISTS (SELECT 1 FROM ledger WHERE category NOT IN ('ASSET', 'LIABILITY', 'EQUITY', 'REVENUE', 'EXPENSE'))
    );
END;

-- RFC 4180 CSV. Text that a spreadsheet would run as a formula is prefixed with an apostrophe;
-- plain numbers, including negative ones, are left alone.
CREATE FUNCTION report_csv(p_result jsonb) RETURNS text LANGUAGE sql IMMUTABLE
BEGIN ATOMIC
    SELECT string_agg(line, E'\r\n' ORDER BY position) || E'\r\n' FROM (
        SELECT 0::bigint AS position, (SELECT string_agg(c.name, ',' ORDER BY c.n)
            FROM jsonb_array_elements_text(p_result -> 'columns') WITH ORDINALITY AS c(name, n)) AS line
        UNION ALL
        SELECT r.n, (
            SELECT string_agg(CASE WHEN safe.v ~ E'[",\r\n]' THEN '"' || replace(safe.v, '"', '""') || '"'
                                   ELSE COALESCE(safe.v, '') END, ',' ORDER BY c.n)
            FROM jsonb_array_elements_text(p_result -> 'columns') WITH ORDINALITY AS c(name, n)
            CROSS JOIN LATERAL (SELECT r.body ->> c.name AS v) raw
            CROSS JOIN LATERAL (SELECT CASE WHEN raw.v ~ '^\s*[=+@-]' AND raw.v !~ '^-?[0-9]+(\.[0-9]+)?$'
                                            THEN '''' || raw.v ELSE raw.v END AS v) safe
        )
        FROM jsonb_array_elements(p_result -> 'rows') WITH ORDINALITY AS r(body, n)
    ) lines;
END;

-- The operations below are the whole backend contract. Each takes the tenant from
-- inventory.tenant_id, returns the JSON the backend sends, and returns NULL when the id does not
-- exist for that tenant (HTTP 404). Invalid input raises 22023 (HTTP 400).
CREATE FUNCTION report_time(p_at timestamptz) RETURNS text LANGUAGE sql STABLE
RETURN to_char(p_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"');

CREATE FUNCTION report_definition_json(d report_definitions) RETURNS jsonb LANGUAGE sql STABLE
RETURN jsonb_build_object(
    'id', d.id, 'tenantId', d.tenant_id, 'name', d.name, 'description', d.description, 'type', d.report_type,
    'filters', d.filters, 'createdBy', d.created_by, 'createdAt', report_time(d.created_at));

CREATE FUNCTION report_schedule_json(s report_schedules) RETURNS jsonb LANGUAGE sql STABLE
RETURN jsonb_build_object(
    'id', s.id, 'tenantId', s.tenant_id, 'reportDefinitionId', s.report_definition_id, 'cronExpression', s.cron_expression,
    'format', s.format, 'deliveryMethod', s.delivery_method, 'active', s.active, 'nextRunAt', report_time(s.next_run_at),
    'lastRunAt', report_time(s.last_run_at), 'createdBy', s.created_by, 'createdAt', report_time(s.created_at));

CREATE FUNCTION report_execution_json(e report_executions) RETURNS jsonb LANGUAGE sql STABLE
RETURN jsonb_build_object(
    'id', e.id, 'tenantId', e.tenant_id, 'reportDefinitionId', e.report_definition_id, 'scheduleId', e.schedule_id,
    'name', e.name, 'type', e.report_type, 'filters', e.filters, 'format', e.format, 'status', e.status, 'error', e.error,
    'rowCount', jsonb_array_length(e.result -> 'rows'), 'complete', e.result -> 'complete',
    'requestedBy', e.requested_by, 'createdAt', report_time(e.created_at), 'completedAt', report_time(e.completed_at));

CREATE FUNCTION list_reports() RETURNS SETOF jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT report_definition_json(d) FROM report_definitions d ORDER BY d.created_at, d.id;
END;

CREATE FUNCTION list_report_schedules() RETURNS SETOF jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT report_schedule_json(s) FROM report_schedules s ORDER BY s.next_run_at, s.id;
END;

CREATE FUNCTION list_report_executions(p_limit integer) RETURNS SETOF jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT report_execution_json(e) FROM report_executions e ORDER BY e.created_at DESC, e.id LIMIT p_limit;
END;

CREATE FUNCTION get_report_execution(p_id text) RETURNS jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT report_execution_json(e) FROM report_executions e WHERE e.id = p_id;
END;

-- The file itself: CSV or JSON text. NULL unless the execution completed.
CREATE FUNCTION report_content(p_id text) RETURNS text LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT CASE e.format WHEN 'csv' THEN report_csv(e.result) ELSE e.result::text END
    FROM report_executions e WHERE e.id = p_id AND e.status = 'COMPLETED';
END;

CREATE FUNCTION create_report(p_id text, p_name text, p_description text, p_type text, p_filters jsonb, p_actor text)
RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE d report_definitions;
BEGIN
    IF length(btrim(COALESCE(p_name, ''))) NOT BETWEEN 1 AND 200 THEN
        RAISE EXCEPTION 'A report needs a name of 1 to 200 characters' USING ERRCODE = '22023';
    END IF;
    IF p_type IS NULL OR length(p_type) > 32 THEN
        RAISE EXCEPTION 'Unsupported report type' USING ERRCODE = '22023';
    END IF;
    INSERT INTO report_definitions(tenant_id, id, name, description, report_type, filters, created_by)
    VALUES (current_setting('inventory.tenant_id', true), p_id, btrim(p_name), p_description, p_type, p_filters, p_actor)
    RETURNING * INTO d;
    RETURN report_definition_json(d);
END $$;

CREATE FUNCTION check_report_format(p_format text) RETURNS void LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF p_format IS NULL OR p_format NOT IN ('csv', 'json') THEN
        RAISE EXCEPTION 'Report format must be csv or json' USING ERRCODE = '22023';
    END IF;
END $$;

CREATE FUNCTION schedule_report(p_report_id text, p_id text, p_cron text, p_format text, p_delivery text, p_actor text)
RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE s report_schedules;
BEGIN
    PERFORM check_report_format(p_format);
    IF p_delivery IS DISTINCT FROM 'INTERNAL' THEN
        RAISE EXCEPTION 'Report delivery must be INTERNAL' USING ERRCODE = '22023';
    END IF;
    INSERT INTO report_schedules(tenant_id, id, report_definition_id, cron_expression, format, delivery_method, next_run_at, created_by)
    SELECT d.tenant_id, p_id, d.id, p_cron, p_format, p_delivery, report_next_run(p_cron, now()), p_actor
    FROM report_definitions d WHERE d.id = p_report_id
    RETURNING * INTO s;
    RETURN CASE WHEN FOUND THEN report_schedule_json(s) END;
END $$;

-- Resuming a paused schedule starts from now; a time that passed while it was paused is not run.
CREATE FUNCTION set_report_schedule_active(p_id text, p_active boolean)
RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE s report_schedules;
BEGIN
    IF p_active IS NULL THEN
        RAISE EXCEPTION 'active must be true or false' USING ERRCODE = '22023';
    END IF;
    UPDATE report_schedules
    SET active = p_active, version = version + 1,
        next_run_at = CASE WHEN p_active AND NOT active THEN report_next_run(cron_expression, now()) ELSE next_run_at END
    WHERE id = p_id
    RETURNING * INTO s;
    RETURN CASE WHEN FOUND THEN report_schedule_json(s) END;
END $$;

CREATE FUNCTION finish_report(p_id text) RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    e report_executions;
    built jsonb;
    problem text;
BEGIN
    SELECT * INTO e FROM report_executions WHERE id = p_id FOR UPDATE;
    BEGIN
        built := build_report(e.report_type, e.filters, now());
        IF jsonb_array_length(built -> 'rows') > 10000 THEN
            built := NULL;
            problem := 'The report has more than 10,000 rows; narrow its filters';
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'Report execution % failed: %', p_id, SQLERRM;
        problem := 'The report could not be built';
    END;
    UPDATE report_executions
    SET status = CASE WHEN problem IS NULL THEN 'COMPLETED' ELSE 'FAILED' END,
        result = built, error = problem, completed_at = clock_timestamp()
    WHERE id = p_id
    RETURNING * INTO e;
    RETURN report_execution_json(e);
END $$;

CREATE FUNCTION run_report(p_report_id text, p_id text, p_format text, p_actor text)
RETURNS jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM check_report_format(p_format);
    INSERT INTO report_executions(tenant_id, id, report_definition_id, name, report_type, filters, format, requested_by)
    SELECT d.tenant_id, p_id, d.id, d.name, d.report_type, d.filters, p_format, p_actor
    FROM report_definitions d WHERE d.id = p_report_id;
    RETURN CASE WHEN FOUND THEN finish_report(p_id) END;
END $$;

-- Runs the tenant's due schedules, once each however many times were missed. Schedules that
-- another worker holds are skipped.
CREATE FUNCTION run_due_reports(p_limit integer) RETURNS SETOF jsonb LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    s report_schedules;
    execution_id text;
BEGIN
    FOR s IN SELECT * FROM report_schedules WHERE active AND next_run_at <= now()
             ORDER BY next_run_at, id LIMIT p_limit FOR UPDATE SKIP LOCKED LOOP
        execution_id := gen_random_uuid()::text;
        INSERT INTO report_executions(tenant_id, id, report_definition_id, schedule_id, scheduled_for, name, report_type, filters, format, requested_by)
        SELECT d.tenant_id, execution_id, d.id, s.id, s.next_run_at, d.name, d.report_type, d.filters, s.format, s.created_by
        FROM report_definitions d WHERE d.id = s.report_definition_id;
        UPDATE report_schedules
        SET next_run_at = report_next_run(cron_expression, now()), last_run_at = now(), version = version + 1
        WHERE id = s.id;
        RETURN NEXT finish_report(execution_id);
    END LOOP;
END $$;

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['report_definitions', 'report_schedules', 'report_executions'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_setting(''inventory.tenant_id'', true)) WITH CHECK (tenant_id = current_setting(''inventory.tenant_id'', true))',
            table_name
        );
    END LOOP;
END $$;
