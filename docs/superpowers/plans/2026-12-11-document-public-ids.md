# Public Document IDs Implementation Plan

> Use test-driven development and verify both repos before integration.

**Goal:** Use UUIDs for new document links without breaking existing bookmarks, study history, or API clients.

**Approach:** Add an immutable, unique public UUID to each document. Keep the integer primary key and all foreign keys. Replacing the existing primary keys would have a much larger migration and would break clients that still send integer IDs. Keeping numeric IDs as a lookup option during rollout is deliberate; access control still comes from ownership.

**Tech stack:** FastAPI, SQLAlchemy, Alembic, PostgreSQL, SQLite tests, React.

- [x] Prove that the migration backfills existing rows, preserves file paths, and can roll back. Use a PostgreSQL server default so older app builds can still insert.
- [x] Add public IDs to document responses. Accept either ID for document-scoped routes, preserving owner checks and the existing integer response fields.
- [x] Prefer public UUIDs in Library, Dashboard, Study Plan, and attempt history links. Keep legacy numeric URLs, filters, and in-progress practice drafts functional.
- [x] Verify full backend and frontend suites, the production bundle, and the PostgreSQL migration locally. Do not apply the UUID migration to hosted data as part of this branch.

**Release:** Apply the PostgreSQL migration in a quiet window before deploying either app.
The migration backfills and builds its unique constraint in one transaction. It holds a table lock while doing so;
the lock and statement timeouts bound that work for this project's small documents table.
