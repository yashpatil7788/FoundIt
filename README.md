# FoundIt

A campus Lost & Found and Marketplace application. Students, faculty and staff can report items, browse listings, record finds and claims, and exchange seller contact details.

**Existing deployment:** https://found-it-mu.vercel.app/auth/login (the live version changes only after deployment).

## Architecture

- **Frontend:** Flask/Jinja templates, Bootstrap and JavaScript
- **Backend:** modular Flask blueprints, Flask-Login, Flask-WTF CSRF protection
- **Database:** SQLAlchemy ORM + PostgreSQL (Supabase)
- **Storage:** Supabase Storage, with validated, resized JPEG images
- **Email:** Flask-Mail and time-limited signed verification links
- **Deployment:** Vercel WSGI entry point or Gunicorn/Docker
- **CI:** GitHub Actions, Ruff and Pytest (isolated SQLite and PostgreSQL tests)

The signed Flask session cookie stores only session state, not account credentials. The configured secret must be identical across server instances. User permissions are checked against database records. Faculty/staff role labels are self-declared campus profile labels; only an administrator provisioned in the database has administrative privileges.

### Marketplace and Lost & Found flows

- A purchase is a contact exchange and listing status update, **not payment processing**. The purchase is a CSRF-protected POST with an atomic conditional database update and transaction record, so a listing cannot be purchased twice concurrently.
- Lost/found and claim actions also check their current status atomically. Owners and administrators can manage their own or authorized listings.
- Guest browsing is read-only; guests cannot edit the shared guest account or obtain personal contact details.
- Feedback can be submitted and updated on item detail pages.
- Account verification and email changes require a signed confirmation link. If email delivery fails, users can resend from the login page. Email changes require the current password.

## Local setup

Use Python 3.12 and create your own virtual environment (never commit it):

```bash
git clone https://github.com/yashpatil7788/FoundIt.git
cd FoundIt
python -m venv venv
# Linux / macOS
source venv/bin/activate
# Windows PowerShell: .\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and populate the configuration. Generate a new random secret:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

| Variable | Purpose |
| --- | --- |
| `FLASK_SECRET_KEY` | Unique secret, at least 32 characters |
| `SUPABASE_DB_URL` (or `POSTGRES_URI`) | PostgreSQL connection URI |
| `SUPABASE_URL`, `SUPABASE_KEY` | Server-side Supabase storage configuration |
| `SUPABASE_LOSTFOUND_BUCKET`, `SUPABASE_MARKETPLACE_BUCKET` | Public-readable image bucket names |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | SMTP credentials, required for email verification |
| `MAIL_SERVER`, `MAIL_PORT` | TLS SMTP server, defaults to Gmail on 587 |
| `PUBLIC_BASE_URL` | Canonical app URL used to generate confirmation links |
| `SESSION_COOKIE_SECURE` | `true` for production HTTPS, `false` only for local HTTP |

Create the storage buckets in Supabase and restrict upload/delete permissions to your server credential. Do not expose service-role or DB keys to browsers; remember that image URLs are public. Avoid uploading identity documents or other sensitive content.

After backing up your database, initialize missing tables and seed both category lists:

```bash
python init_db.py
python Main.py
```

Open http://127.0.0.1:5000. The initialization script creates missing tables and categories without dropping records; it is not a schema migration tool. Do not run the old reset script against production.

## Tests and linting

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check --select E4,E7,E9,F --ignore E402 .
python -m pytest -q
```

Tests override all production configuration with a temporary SQLite database and stubbed email/storage. GitHub Actions also exercises a dedicated PostgreSQL service. Tests never use the deployed database. To use the optional PostgreSQL test mode locally, start a **disposable** PostgreSQL instance on localhost:5432 with database `foundit_test`, user and password `postgres`, and set `FOUNDIT_TEST_POSTGRES=1`. Tests drop and recreate tables in that disposable database.

## Deployment

### Vercel

The existing `api/index.py` exports the WSGI app. Configure the environment variables under the Vercel project settings, set `SESSION_COOKIE_SECURE=true` and set `PUBLIC_BASE_URL` to the production HTTPS domain. Before deployment, initialize required tables/categories against the intended database using `init_db.py` after a backup. Configure Vercel's Git integration separately for automatic deployment; the GitHub Actions workflow is CI, not a Vercel deployment job.

### Docker

```bash
docker compose up --build
```

Gunicorn serves the Flask app without debug mode. Compose binds to localhost; use HTTPS via an appropriate reverse proxy in production. For local HTTP set `SESSION_COOKIE_SECURE=false`.

## Security and upgrade checklist

- **Rotate any previously exposed SMTP app password and Flask secret** in the relevant provider and Vercel before merging/deploying. Deleting a secret from working files does not erase it from Git history. Review Git history and coordinate any history rewrite with collaborators.
- Rotating the Flask secret invalidates existing sessions and confirmation links; users can sign in again or resend confirmation.
- Revoke any unused legacy guest/default administrator credentials. Do not use a shared default administrator password.
- SMTP configuration should use a dedicated credential; do not store secrets in source code or logs.
- Production database and Supabase image bucket permissions should be checked separately, and database backups maintained.
- Review platform rate limits and logs. The app stores hashed request/IP/identity throttle keys in its existing log table; PostgreSQL advisory locks serialize simultaneous attempts. A reverse proxy's IP handling may affect IP-based limits, so identity-based limits are also applied.
- No online payment processing or ownership verification of physical items is implemented.

## Project layout

```text
Main.py                     Flask application
config.py                   Environment-based config
models.py                   PostgreSQL ORM and image storage
services.py                 Validation, rate limiting, feedback
blueprints/                 Auth, Lost & Found, Marketplace
templates/                  Jinja pages
api/index.py                Vercel entry point
tests/                      Isolated application regression tests
.github/workflows/deploy.yml CI
```
