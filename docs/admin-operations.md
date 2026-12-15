# StudyPilot Admin Operations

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

## Administration workspace

After password or Google sign-in, or when restoring a session, the frontend
checks `/users/me`. Administrators land on `/admin`, students on `/dashboard`.
Direct links to the other workspace redirect to the correct home. Account,
theme and sign-out are shared. FastAPI independently checks the active role
on every admin or learning route. Admin responses are private, no-store.
No admin view exposes study content, credentials, or individual quiz scores.

- **Dashboard and Platform Analytics:** `GET /admin/stats?timezone=Asia%2FBangkok&days=30`
  returns current totals and 7, 30 (default) or 90 local calendar days
  through today, oldest first. Missing days
  have zero counts. Registration counts use current student accounts (including
  inactive students); uploads count documents; quiz attempts count submissions
  from document quizzes and guided practice, including retries. These are
  aggregates of existing student rows, so deleting records or promoting an
  account changes the totals. Administrator activity is excluded. The
  `active_students` field counts enabled accounts. `active_learners` counts
  distinct students who submitted a quiz or practice attempt in the period,
  not the sum of the daily learner counts.
- **Students:** `GET /admin/students` accepts `q` (name or email) and optional
  `status=active|inactive`, `sort=registered|name|status` and `order=asc|desc`.
  Confirm a status change to call
  `PATCH /admin/students/{student_id}/status` with `{"is_active": false}` or
  `true`. Each actual change invalidates previous sessions and logs one event.
  Repeating the same status does neither. Admin accounts cannot be changed here.
- **Activity log:** `GET /admin/actions` accepts `q` (current name or exact
  account ID), `action=student_deactivated|student_reactivated`, inclusive
  `from_date` and `to_date` (YYYY-MM-DD), and `timezone`. Only the actor ID,
  action, target ID, and time are stored. Names are looked up on read. Deleted
  users have no saved name. This log does not track out-of-app promotions.
- **AI Monitoring:** `/admin/stats` includes counts, failures and average latency
  by operation over the selected calendar days. Success rate is successful calls
  divided by all calls, or unavailable when there are no calls. The existing
  provider wrapper records only operation, success and elapsed time; disabling
  AI telemetry does not disable generation. A telemetry failure never replaces
  the original provider result. The time window is not a data retention rule.
- **System Health:** `GET /admin/health` checks the current API request and a
  database query. Supabase Storage, Gemini and Brevo use real requests only,
  without sending test messages or generating content. A recent success is
  Healthy; a recent failure is Degraded. Missing, disabled or stale (over
  24 hours) evidence is Unknown. A failed database check is Unavailable.
  A full outage can also prevent authorization or the response itself;
  this is not an external uptime monitor.

Both lists use `limit` (default 20, maximum 100) and `offset` (default 0)
and return `items` and `has_more`. Time zones default to UTC and use IANA
names. The app sends the browser time zone. Invalid time zones and reversed
date ranges return HTTP 422.

## PDF storage

`GET /admin/storage?days=30` measures registered PDF bytes across the
application, not overall Supabase billing or untracked objects. Uploads use
the actual byte count. If any file is unmeasured, the response gives coverage
and a measured subtotal instead of guessing the total, average or percentage. The optional
`PDF_STORAGE_QUOTA_BYTES` must be a verified positive byte budget for this
PDF collection. Leave it unset when unknown. Warnings start at 80% and 90%.

Check the database and bucket targets before running these operator commands
from `backend`. They write to the configured database. The backfill requests
object metadata for missing sizes only and checks file sizes in the legacy
`uploads/documents` directory. It does not download or modify PDFs.

```sh
python -m app.domains.admin.storage --apply --backfill
python -m app.domains.admin.storage --apply
```

The second command takes a snapshot only, for example from a daily scheduler.
Uploads and deletions also trigger samples. Incomplete measurements do not
create snapshots and the CLI returns a nonzero status. History shows the last
complete observation per UTC day; unobserved days are not zeroes.

## Upgrade

Use the regular Alembic chain; do not stamp over intermediate revisions.
Revision `c91a7eb2f064` follows `b7e3c1245fa9`. It permanently deletes
retired conversations, issue submissions and their associated telemetry and
decision events. Downgrading recreates the empty tables only. It preserves
student work, existing account actions and metrics for active operations.

Revision `1d35ba892c76` follows `c91a7eb2f064` and adds nullable
`documents.file_size_bytes`, `storage_snapshots` and `service_health_events`.
Existing documents start unmeasured. No provider requests run in the migration.

For a coordinated release, stop traffic to the previous API while applying
the migration, deploy the updated backend and verify its revision before
releasing the frontend. Check the admin page, a normal student denial and
the student dashboard after deployment.
