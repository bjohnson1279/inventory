-- Report rows sorted text by the database's own collation, so one server exported different bytes
-- than another for the same data, and a report over the row limit could be cut differently.
-- build_report is 0008's, with every text sort key pinned to byte order. Nothing else changes, and
-- finished executions keep the result they stored.
CREATE OR REPLACE FUNCTION build_report(p_type text, p_filters jsonb, p_now timestamptz) RETURNS jsonb LANGUAGE sql STABLE
BEGIN ATOMIC
    WITH balances AS (
        SELECT s.variant_id, s.location_id, v.sku, v.base_unit, v.currency, s.quantity, s.allocated, s.in_transit, s.version
        FROM stock s JOIN variants v ON v.tenant_id = s.tenant_id AND v.id = s.variant_id
        WHERE p_type IN ('STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING')
          AND (p_filters ->> 'sku' IS NULL OR v.sku = p_filters ->> 'sku')
          AND (p_filters ->> 'locationId' IS NULL OR s.location_id = p_filters ->> 'locationId')
        ORDER BY v.sku COLLATE "C", s.location_id COLLATE "C" LIMIT 10001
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
        SELECT row_number() OVER (ORDER BY sku COLLATE "C", location_id COLLATE "C"), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'allocated', trim_scale(allocated)::text,
            'available', trim_scale(quantity - allocated)::text, 'inTransit', trim_scale(in_transit)::text,
            'baseUnit', base_unit, 'stockVersion', version), true
        FROM balances WHERE p_type = 'STOCK'
        UNION ALL
        SELECT row_number() OVER (ORDER BY sku COLLATE "C", location_id COLLATE "C"), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'baseUnit', base_unit,
            'valueCents', CASE WHEN matched AND one_currency THEN value_cents END,
            'currency', CASE WHEN one_currency THEN currency END,
            'complete', matched AND one_currency), matched AND one_currency
        FROM layered WHERE p_type = 'INVENTORY_VALUATION'
        UNION ALL
        SELECT row_number() OVER (ORDER BY sku COLLATE "C", location_id COLLATE "C"), jsonb_build_object(
            'sku', sku, 'locationId', location_id, 'quantity', trim_scale(quantity)::text, 'baseUnit', base_unit,
            'age0To30', trim_scale(age_30)::text, 'age31To60', trim_scale(age_60)::text, 'age61To90', trim_scale(age_90)::text,
            'ageOver90', trim_scale(age_over)::text, 'ageUnknown', trim_scale(GREATEST(quantity - layer_quantity, 0))::text,
            'complete', matched), matched
        FROM layered WHERE p_type = 'INVENTORY_AGING'
        UNION ALL
        SELECT row_number() OVER (ORDER BY m.occurred_at, m.id COLLATE "C"), jsonb_build_object(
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
            ORDER BY sm.occurred_at, sm.id COLLATE "C" LIMIT 10001
        ) m
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, account_code COLLATE "C", category COLLATE "C"), jsonb_build_object(
            'accountingMethod', accounting_method, 'currency', currency, 'accountCode', account_code, 'accountName', account_name,
            'accountCategory', category, 'debitCents', GREATEST(net_debit, 0), 'creditCents', GREATEST(-net_debit, 0)), true
        FROM ledger WHERE p_type = 'TRIAL_BALANCE'
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, category DESC, account_code COLLATE "C"), jsonb_build_object(
            'accountingMethod', accounting_method, 'currency', currency, 'accountCode', account_code, 'accountName', account_name,
            'accountCategory', category, 'amountCents', CASE category WHEN 'REVENUE' THEN -net_debit ELSE net_debit END), true
        FROM ledger WHERE p_type = 'INCOME_STATEMENT' AND category IN ('REVENUE', 'EXPENSE')
        UNION ALL
        SELECT row_number() OVER (ORDER BY accounting_method, currency, category, account_code COLLATE "C" NULLS LAST), jsonb_build_object(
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
