-- Idempotent stock mutations. Every movement is keyed by the caller's idempotency key
-- (stock_movements.mutation_id, already unique per tenant since 0001). A retry with the same
-- key must return the original outcome, not apply the change twice, so each movement now
-- records the stock row as it stood right after the change. A key reused for a different
-- variant, location or quantity is refused by the backends before anything is written.
--
-- Rows written before 0007 keep NULL in the new columns; a replay of such a key returns the
-- current stock row instead. The checks are NOT VALID so existing rows never block the
-- migration, but every new or updated row must satisfy them.
ALTER TABLE stock_movements ADD COLUMN IF NOT EXISTS quantity_after numeric(20,6);
ALTER TABLE stock_movements ADD COLUMN IF NOT EXISTS version_after bigint;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_movements_mutation_id_present'
                   AND conrelid = 'stock_movements'::regclass) THEN
        ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_mutation_id_present
            CHECK (length(btrim(mutation_id)) > 0) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_movements_nonzero_delta'
                   AND conrelid = 'stock_movements'::regclass) THEN
        ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_nonzero_delta
            CHECK (quantity_delta <> 0) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_movements_outcome_recorded'
                   AND conrelid = 'stock_movements'::regclass) THEN
        -- The outcome is recorded whole or not at all.
        ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_outcome_recorded
            CHECK ((quantity_after IS NULL) = (version_after IS NULL)
                   AND (quantity_after IS NULL OR quantity_after >= 0)
                   AND (version_after IS NULL OR version_after > 0)) NOT VALID;
    END IF;
END $$;
