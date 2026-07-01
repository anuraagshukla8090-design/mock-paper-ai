DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN
        SELECT conname, conrelid::regclass AS tbl
        FROM pg_constraint
        WHERE contype = 'c'
          AND conrelid IN (
            'questions'::regclass,
            'question_metadata'::regclass,
            'question_sources'::regclass,
            'answer_keys'::regclass,
            'diagrams'::regclass,
            'review_queue'::regclass,
            'ingestion_jobs'::regclass,
            'ingestion_sets'::regclass
          )
    LOOP
        RAISE NOTICE 'Dropping % on %', r.conname, r.tbl;
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I', r.tbl, r.conname);
    END LOOP;
END$$;
