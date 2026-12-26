"""Environment-based configuration; no credential defaults."""
import os
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv()


def required(name, alternate=None):
    value = os.getenv(name) or (os.getenv(alternate) if alternate else None)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


POSTGRES_URI = required("SUPABASE_DB_URL", "POSTGRES_URI")
# Explicitly select the installed psycopg2 driver: SQLAlchemy 2.1 defaults
# to psycopg (v3) for unqualified PostgreSQL URLs.
if POSTGRES_URI.startswith(("postgres://", "postgresql://")):
    POSTGRES_URI = "postgresql+psycopg2://" + POSTGRES_URI.split("://", 1)[1]
SUPABASE_URL = required("SUPABASE_URL")
SUPABASE_KEY = required("SUPABASE_KEY")
SECRET_KEY = required("FLASK_SECRET_KEY")
if len(SECRET_KEY) < 32:
    raise RuntimeError("FLASK_SECRET_KEY must be at least 32 characters")

SUPABASE_LOSTFOUND_BUCKET = os.getenv("SUPABASE_LOSTFOUND_BUCKET", "lostfound-images")
SUPABASE_MARKETPLACE_BUCKET = os.getenv("SUPABASE_MARKETPLACE_BUCKET", "marketplace-images")

MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
MAIL_PORT = int(os.getenv("MAIL_PORT", "587"))
MAIL_USERNAME = os.getenv("MAIL_USERNAME")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
MAIL_USE_TLS = True
MAIL_USE_SSL = False

# Public URL is configuration, not an untrusted request Host header.
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL")
if not PUBLIC_BASE_URL and os.getenv("VERCEL_PROJECT_PRODUCTION_URL"):
    PUBLIC_BASE_URL = "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]
COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "true").lower() == "true"
if not PUBLIC_BASE_URL and COOKIE_SECURE:
    raise RuntimeError("Set PUBLIC_BASE_URL to the application's HTTPS URL")
PUBLIC_BASE_URL = (PUBLIC_BASE_URL or "http://127.0.0.1:5000").rstrip("/")
parsed_url = urlsplit(PUBLIC_BASE_URL)
if (parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc or
        parsed_url.username or parsed_url.password or parsed_url.path or parsed_url.query or parsed_url.fragment or
        (COOKIE_SECURE and parsed_url.scheme != "https")):
    raise RuntimeError("PUBLIC_BASE_URL must be a canonical web origin (HTTPS in production)")
MAX_UPLOAD_BYTES = 4 * 1024 * 1024
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg",  "webp"}
MAX_IMAGE_SIZE = (1280, 720)
