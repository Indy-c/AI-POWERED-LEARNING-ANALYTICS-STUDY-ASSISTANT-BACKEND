# Release 4 Admin Operations

## Bootstrap an administrator

There is no promotion endpoint, default admin, reset, or destructive admin API.
Use an approved database console as a separate operator. Confirm the person and
their exact StudyPilot account ID and email out of band. They must have created
the account through StudyPilot's inbox verification flow and signed in; a
Google-only account is not eligible for this bootstrap procedure. Do not inspect password hashes, tokens,
or OAuth secrets; do not mark an address verified by editing the database.

Run the following in one transaction with bound parameters (adapt placeholder
syntax to your console). Confirm the first statement identifies the intended,
active student and shows a non-null verification timestamp. The update must
return exactly one row. Roll back if either check fails; otherwise commit.

```sql
BEGIN;
SELECT id, email, role, is_active, email_verified_at
FROM users
WHERE id = :account_id AND lower(email) = lower(:verified_email)
FOR UPDATE;

UPDATE users
SET role = 'admin', session_version = session_version + 1, updated_at = CURRENT_TIMESTAMP
WHERE id = :account_id AND lower(email) = lower(:verified_email)
  AND role = 'student' AND is_active = TRUE AND email_verified_at IS NOT NULL
RETURNING id, role, is_active;
```

Record who authorized and performed this out-of-app role change in the operator
change log. Ask the administrator to sign in again, open `/admin`, and verify
that a regular student receives a denial from `/admin/stats`. The app reads
authorization from the current database user, not from JWT role claims.

## Integration and telemetry

- Register `app.domains.admin.router.router` once. Load
  `app.domains.admin.model` and `app.domains.tutor.model` in Alembic metadata.
  Revision `b7e3c1245fa9` follows tutor revision `a92b684df127`. Keep the
  historical tutor table for existing evidence references; it has no chat API.
- Centralize Gemini dispatch at the existing provider boundary shared across
  summary, flashcards, quizzes, roadmap and guided study. Move the direct
  `client.models.generate_content` calls behind one wrapper and give each caller
  a fixed operation label. Wrap one dispatched call, not both the router and
  provider. Do not wrap cache hits, local fallbacks, or calls skipped because the
  provider is not configured.
- Use `with track_ai_call("study_lesson"):` around a synchronous lesson dispatch, from
  `app.domains.admin.telemetry`. Provider exceptions must leave the context
  before fallback handling for failures to count. If the operation should also
  count malformed responses as failures, perform validation inside the measured
  block. No payload, identity, model output, or exception text is recorded.
- The sink uses its own short-lived DB session and fails open. Dispatch in a
  sync worker for async routes; on SQLite, release any outer write transaction
  before dispatch so telemetry can write. Alternatively, use
  `record_ai_call(operation, succeeded=..., elapsed_ms=...)` from a background
  sync worker after releasing the transaction. Do not use both helpers on the
  same attempt. SDK-internal retries are not counted separately.
- The admin API reports totals and averages over the previous rolling 30 days.
  Metrics start when the wrapper is wired; historical calls are not backfilled.
  The window limits the query, not retention; configure retention separately.

App-level account and report actions append only the actor ID, action, target
ID, and timestamp to the audit table. Review reasons stay on report rows; a
report and its consented evidence are removed by document, reporter, or linked
tutor-turn deletion.
