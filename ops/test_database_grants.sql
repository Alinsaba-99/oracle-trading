-- Run as oracle_migrator after schema.sql and versioned migrations.
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA public TO oracle_paper_writer, oracle_reader;
GRANT SELECT ON public.schema_migrations TO oracle_paper_writer;
GRANT SELECT, INSERT ON public.orders, public.fills, public.positions,
    public.paper_cash_entries, public.outbox TO oracle_paper_writer;
GRANT UPDATE ON public.positions, public.outbox TO oracle_paper_writer;
GRANT DELETE ON public.positions TO oracle_paper_writer;
GRANT SELECT, UPDATE ON public.accounts TO oracle_paper_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO oracle_reader;
GRANT USAGE ON SCHEMA intel_shadow TO oracle_intel_writer, oracle_reader;
GRANT SELECT, INSERT ON intel_shadow.decisions, intel_shadow.quarantine TO oracle_intel_writer;
GRANT USAGE ON SEQUENCE intel_shadow.quarantine_quarantine_id_seq TO oracle_intel_writer;
GRANT SELECT ON intel_shadow.decisions, intel_shadow.quarantine TO oracle_reader;
