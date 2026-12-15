# StudyPilot | Backend API

[Live application](https://studypilot-ai-8ax3.onrender.com/) | [Interactive API reference](https://studypilot-mamn.onrender.com/docs) | [Frontend repository](https://github.com/itssugabooo-stack/AI-Study-Assistant-Platform-with-Learning-Analytics-Dashboard-Frontend) | [Local setup](#local-setup) | [Admin operations](docs/admin-operations.md)

StudyPilot helps students decide what to study next from their own PDFs. This FastAPI service turns a document into page-linked lessons, records practice attempts and recommends sections to revisit.

A student who misses a question about outer joins can check the explanation against the source page and try a different scenario. StudyPilot saves both attempts, so the student can see which concepts they recovered without losing their original result.

## Architecture

```mermaid
flowchart LR
    Web["StudyPilot web app"] --> API["FastAPI"]
    API -->|Accounts, lessons, attempts| DB[("PostgreSQL")]
    API -->|Private PDFs| Files["Supabase Storage"]
    API -->|Study material| AI["Gemini"]
    API -->|Sign-in| Google["Google OAuth"]
    API -->|Verification and recovery| Mail["Brevo"]
```

The API checks the current account and role in PostgreSQL on protected requests. Students can access their own learning materials. Administrators manage account access and see platform metrics, not private PDFs or individual answers.

## Tech Stack

### Backend

- Python (3.11 in Docker and CI)
- FastAPI
- Uvicorn
- Pydantic

### Database & Storage

- PostgreSQL (Supabase in production)
- SQLAlchemy ORM
- Alembic migrations
- Psycopg
- Supabase Storage

### Authentication & Security

- JWT authentication (python-jose)
- Google OAuth 2.0 / OpenID Connect
- bcrypt password hashing
- SlowAPI rate limiting

### AI & Document Processing

- Google Gemini API (Google Gen AI SDK)
- PyMuPDF

### Email & External Services

- Brevo Transactional Email API
- HTTPX

### Testing & Deployment

- pytest
- Docker
- Docker Compose
- GitHub Actions
- Render

## How guided study works

| Stage | API entry points | Behavior |
| --- | --- | --- |
| Upload | `POST /documents/upload` | Store the original PDF and extract selectable text automatically. |
| Outline | `POST /documents/{id}/study/prepare` | Build an editable outline from page ranges, using bookmarks or printed headings where available. |
| Lesson | `POST /study/sections/{id}/prepare`, `POST /study/parts/{id}/lesson` | Prepare the selected section and generate a lesson with objectives and page references. |
| Practice | `POST /study/parts/{id}/practice`, `POST /study/quizzes/{id}/submit` | Save the score and feedback, then target missed concepts on retries. |
| Progress | `GET /analytics/study`, `GET /study/attempts` | Return review priorities, section progress and attempt history. |

**Document limits:** Uploads support unlocked PDFs up to 10 MiB. Guided study accepts up to 300 pages and 1 million extracted characters. Short PDFs stay together. Longer documents without reliable headings fall back to page ranges. Image-only scans need text recognition before upload.

**Generation:** Guided lessons and practice require Gemini. Saved material can be reopened without generating it again. Whole-document summaries, flashcards, quizzes and roadmaps are separate tools and can use a basic fallback.

## Local setup

Use Docker with Compose v2. Run these commands from the repository root. Compose runs FastAPI on port `8000` and PostgreSQL 16 on host port `5434`. PDF storage still uses Supabase, so use a separate development bucket.

### 1. Configure the backend

In PowerShell, create the root environment file only if it does not already exist:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Edit `.env` using the [Compose example](.env.example). Replace the sample `JWT_SECRET_KEY` with a unique secret. Set `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` and `SUPABASE_STORAGE_BUCKET` for a private development bucket, and set `GEMINI_API_KEY` for guided generation.

Add at least one sign-in method to the same file for a new installation. The two methods work independently.

| Method | Settings |
| --- | --- |
| Email and password | Set `PASSWORD_EMAIL_ENABLED=true`, `BREVO_API_KEY`, `EMAIL_SENDER` (a verified Brevo sender) and `EMAIL_FRONTEND_ORIGIN=http://localhost:5173`. |
| Google | Set `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI=http://localhost:8000/auth/google/callback` and `GOOGLE_AUTH_FRONTEND_ORIGIN=http://localhost:5173`. Register that exact callback URI with Google. |

Keep service credentials on the server. Do not commit environment files. Compose supplies its own database URL. If running Python directly from `backend/` instead, use [backend/.env.example](backend/.env.example) as the template for `backend/.env`.

### 2. Start the local database

```sh
docker compose up -d db
docker compose exec db pg_isready -U postgres -d learning_assistant
```

Wait for `accepting connections` before continuing. The next commands apply migrations to the local Compose database and start the API.

```sh
docker compose build backend
docker compose run --rm --no-deps backend python -m alembic upgrade head
docker compose up -d backend
```

### 3. Connect the frontend

Open the local [health check](http://localhost:8000/healthz) and [API reference](http://localhost:8000/docs). Check [email availability](http://localhost:8000/auth/password-email/config) or [Google availability](http://localhost:8000/auth/google/config) for the method you configured. Then start the [frontend on port 5173](https://github.com/itssugabooo-stack/AI-Study-Assistant-Platform-with-Learning-Analytics-Dashboard-Frontend#local-setup).

## Accounts and administration

Public registration creates students. Password registration starts with an inbox verification link. Google sign-in can also be connected later from Account. Both workspaces use `GET /users/me` to restore a session.

- **Access:** Only a trusted operator can [bootstrap an administrator](docs/admin-operations.md#bootstrap-an-administrator). Deactivating a student invalidates existing sessions without deleting their work.
- **Analytics:** Enabled accounts and active learners are different counts. A learner is active if they submitted a quiz or guided practice attempt in the selected period. Administrator activity is excluded from student learning metrics.
- **Monitoring:** `GET /admin/health` checks the API and database. Storage, Gemini and Brevo use observed requests from the last 24 hours. Unknown means no recent evidence. The health page does not generate content or send test email.
- **Storage:** [PDF storage metrics](docs/admin-operations.md#pdf-storage) use measured bytes. Set `PDF_STORAGE_QUOTA_BYTES` only when a verified budget is available.

## Development checks

The [CI workflow](.github/workflows/backend-tests.yml) uses Python 3.11 and an isolated SQLite database. From the repository root in PowerShell, with a virtual environment active and no production credentials loaded:

```powershell
cd backend
python -m pip install -r requirements.txt
$env:DATABASE_URL = "sqlite:///./test.db"
$env:JWT_SECRET_KEY = "test-only-secret"
python -m pytest -q
```

To enable the optional [pre-push test hook](.githooks/pre-push), run `git config core.hooksPath .githooks` from the repository root.

## Deployment notes

Render runs the API from `development`. The hosted environment uses Supabase Postgres for application data and Supabase Storage for PDF files. The public [health endpoint](https://studypilot-mamn.onrender.com/healthz) checks API availability, not provider health.

- Review the [upgrade notes](docs/admin-operations.md#upgrade) before migrating an existing database. Back up the database and PDF objects separately. Apply the Alembic chain to the intended database before deploying the matching backend and frontend.
- Set `DATABASE_URL` and server credentials on the backend. Replace localhost origins and the Google callback with the deployed HTTPS addresses. Use the real web app origin for email links. Disable email link tracking and verify signup and recovery before enabling public registration.
- Build the matching frontend with `VITE_GUIDED_STUDY_ENABLED=true`.

An [account reset](docs/account-reset.md) is a destructive operation for a disposable development environment only. It is never part of setup, migration or deployment.
