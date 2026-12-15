# Account reset for disposable development environments

**Destructive operation.** Never run this against production. For routine setup, follow the [backend README](../README.md#local-setup).

The account reset is a separate, approval-gated operation, not an Alembic migration or a deployment
step. Explicitly allowlist the disposable target on Render and in the operator shell with
`ACCOUNT_RESET_PROJECT_REF`, `ACCOUNT_RESET_BUCKET`, and `ACCOUNT_RESET_MAINTENANCE=true`. Set
`ACCOUNT_RESET_API_ORIGIN` in the operator shell to the matching HTTPS Render backend origin.
Quiesce the deployed development API and confirm it returns 503 for sign-in and other protected
requests while `/healthz` stays healthy and returns the target marker. The reset command checks
that marker before deleting. Confirm the database and Supabase URL point to the intended
development project and that the bucket is the one referenced by its documents.

From `backend/`, using the *intended hosted environment configuration* in a trusted operator
shell, create a read-only preview:

```powershell
python -m app.shared.account_reset --project-ref "<development-project-ref>" --bucket "<development-bucket>"
```

Before execution, take an access-controlled PostgreSQL dump and separately back up the owned
objects in the listed bucket (database dumps don't contain the PDF bytes). Validate the database
backup by restoring a disposable copy and verify the object backup against its object inventory.
Stop if the preview reports unscoped document paths or if any backup or environment check fails.
Have the operator approve the exact preview and its confirmation hash. Only then rerun with
`--execute --confirm "<approved-preview-hash>" --backup-reference "<verified-backup-reference>"`.
Don't truncate tables or restart ID sequences. If any deletion fails, keep maintenance enabled,
preserve the backup, and reconcile the partial result before proceeding. Check that the post-reset
preview is empty and that old sessions no longer authenticate before opening registration.
