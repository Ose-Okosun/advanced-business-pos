# POS database migrations

Use four-digit, increasing names such as `0002_add_supplier_notes.sql` and
`0003_add_product_flags.sql`. The Windows installer runs unapplied migrations
in filename order and records each filename in `schema_migrations` only after
the SQL succeeds. Fresh installs import `db/01-schema.sql` and mark all shipped
migrations as already represented by that complete schema.

For updates, the updater makes and verifies a full database dump before setup
runs migrations. If the update fails health checks, the detached runner
reinstalls the saved installer and restores the dump.
