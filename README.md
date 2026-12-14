# AI-Powered Learning Analytics & Personalized Study Assistant Backend

Backend API for an AI-powered learning platform that supports PDF study material processing, AI-generated learning resources, quizzes, flashcards, analytics, and personalized study recommendations.

## Tech Stack

- Python
- FastAPI
- PostgreSQL
- SQLAlchemy
- Alembic
- JWT Authentication
- bcrypt Password Hashing
- SlowAPI Rate Limiting
- Pytest
- PyMuPDF
- Supabase Postgres
- Supabase Storage
- Gemini AI API
- LangChain
- Docker
- Render
- GitHub Actions

## Local Development

Create local environment files from the examples:

```bash
copy .env.example .env
copy backend\.env.example backend\.env
```

Local Docker uses:

- FastAPI backend container
- local PostgreSQL container
- Supabase Storage bucket, usually `documents-dev`

Start the backend and local PostgreSQL:

```bash
docker compose up --build
```

API documentation:

```text
http://127.0.0.1:8000/docs
```

Health check:

```text
http://127.0.0.1:8000/healthz
```

AI features use a basic fallback unless `GEMINI_API_KEY` is set.

Environment files:

- `.env` is used by Docker Compose from the project root.
- `backend/.env` is used when running backend commands directly from the `backend` folder.
- Real `.env` files are private and must not be committed.

Run database migrations from the backend folder:

```bash
cd backend
python -m alembic upgrade head
```

## Deployment

For the study materials update, apply Alembic revision `d1e4bc693fac` (or run
`python -m alembic upgrade head` from `backend`) before deploying the backend,
then deploy the updated frontend. This migration adds nullable columns and
preserves existing documents and quizzes.

Current deployment shape:

- Render Web Service deploys the FastAPI backend from the `development` branch.
- Supabase Postgres stores application data.
- Supabase Storage stores uploaded PDF files.

Required Render environment variables:

```env
DATABASE_URL=postgresql+psycopg://...
JWT_SECRET_KEY=change-this-to-a-long-secret
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
SUPABASE_URL=https://your-project-id.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
SUPABASE_STORAGE_BUCKET=documents
GEMINI_API_KEY=
```

Deployed API documentation:

```text
https://studypilot-mamn.onrender.com/docs
```

Deployed health check:

```text
https://studypilot-mamn.onrender.com/healthz
```

## Testing

Run backend tests from the `backend` folder:

```bash
cd backend
python -m pytest -v
```

## Guided Study

Guided study keeps page-linked outlines, lessons, quizzes, and attempts separate
from the original document tools. It prepares the original PDF on first use and
generates only the lesson or practice selected by the student. Guided practice
needs a configured Gemini API key; notes and scores already saved can be reopened
without generating again.

Roll out the backend first: apply `alembic upgrade head` from the backend folder,
then smoke-test `/documents/{id}/study` and `/analytics/study`. Deploy the frontend
with `VITE_GUIDED_STUDY_ENABLED=true` only after those routes are available. Leave
the flag off to keep the existing dashboard and default study tools.

Guided preparation accepts text-based PDFs up to 300 pages and 1 million extracted
characters, in addition to the existing upload limit. Oversized or scanned files
are reported without silently sampling their contents.

### Git Pre-Push Hook

This project includes a pre-push hook that runs backend tests before pushing.

Enable it once after cloning:

```bash
git config core.hooksPath .githooks
```

## Verified Email and First Launch

Password signups start by email; the registration API no longer accepts a password-only request.
Google remains available independently. The Render backend needs `PASSWORD_EMAIL_ENABLED=true`,
`BREVO_API_KEY`, `EMAIL_SENDER` (a verified Brevo sender), and `EMAIL_FRONTEND_ORIGIN` (the exact
frontend origin). Use the Brevo transactional HTTPS API, enable link delivery with tracking
disabled, and verify signup and recovery in two real mail providers before opening password
signup. For local automated tests, the email transport is mocked. Never reuse hosted credentials
in local test settings.
Keep `VITE_GUIDED_STUDY_ENABLED=true` on the deployed frontend for guided study links. For local
previews on another port, set `FRONTEND_CORS_ORIGINS` on the API to a JSON list of exact origins.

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

To bootstrap administration, create a fresh account through verified email signup, confirm the
intended administrator's identity, then change only that active account's `role` to `admin`
through the trusted database operator console. There's no public role-management endpoint.
See [admin operations](docs/admin-operations.md) for the verification and promotion steps.

## Development Status

Completed backend features:

- FastAPI project structure
- Docker and PostgreSQL setup
- Render deployment
- Supabase Postgres integration
- Supabase Storage integration
- Verified email registration and password recovery; JWT and Google sign-in
- Protected user profile route
- PDF upload and document management
- Document delete endpoint
- Automatic PDF text extraction on upload with PyMuPDF
- Alembic database migrations
- Saved summaries, generated flashcards, quizzes, and roadmaps per document
- Saved flashcards and flashcard delete endpoint
- Saved quiz attempts and scoring
- Analytics dashboard endpoint
- Basic and Gemini-ready study roadmap endpoint
- Personalized Study Plan from practice outcomes
- Private PDF tutor conversations with page citations
- Activity reports and attempt-level CSV exports
- Administrator account operations and consent-based content reports
- CORS middleware for local frontend integration
- Rate limiting for selected endpoints
- GitHub Actions backend test workflow

Possible next backend features:

- Signed private PDF download URLs
- More API integration tests
