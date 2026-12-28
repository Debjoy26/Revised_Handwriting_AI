"""Minimal Django settings for new web backend (dev)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    "accounts",
    "documents",
    "spelling",
    "audit",
]

MIDDLEWARE = [
    "config.observability.ObservabilityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "config.admin_guard.AdminLockdownMiddleware",
    "config.idempotency.IdempotencyMiddleware",
    "config.rls.RlsMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
STATIC_URL = "static/"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

REST_FRAMEWORK = {
    "DEFAULT_THROTTLE_CLASSES": ["config.throttling.WriteThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "auth": os.environ.get("NBAI_AUTH_QUOTA", "10/min"),
        "uploads": os.environ.get("NBAI_UPLOAD_QUOTA", "60/hour"),
        "ocr": os.environ.get("NBAI_OCR_QUOTA", "30/min"),
        "spelling": os.environ.get("NBAI_SPELLING_QUOTA", "60/min"),
    },
    # Behind reverse proxies so rate limiting keys on real client IP, not proxy IP.
    "NUM_PROXIES": int(os.environ.get("NBAI_NUM_PROXIES", "1") or 1),
}
# AllowAllUsers: authenticate() must RETURN inactive users so the login view
# can tell "wrong password" (401) apart from "email not verified" (403).
# is_active is still enforced — just by our code, with a clear message.
AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.AllowAllUsersModelBackend"]
TEMPLATES = [    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
        ]},
    }
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # Single-file DB + background OCR thread: wait on write locks
        # instead of failing fast under brief contention.
        "OPTIONS": {"timeout": 30},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

PASSWORD_HASHERS = [
    "accounts.hashers.Argon2idPasswordHasher",
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "accounts.validators.StrengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Email: console backend in dev (prints to stdout); SMTP in prod via env.
# Provider selection is still OPEN — set these when the provider is chosen.
EMAIL_BACKEND = os.environ.get("DJANGO_EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
# External SMTP timeout (Django default None = infinite hang on stalled connection!).
EMAIL_TIMEOUT = int(os.environ.get("NBAI_EMAIL_TIMEOUT", "10") or 10)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Handwriting AI <noreply@example.com>")

OCR_SERVICE_URL = os.environ.get("OCR_SERVICE_URL", "http://127.0.0.1:8001")
MAX_IMAGE_BYTES = int(os.environ.get("NBAI_MAX_IMAGE_BYTES", 15 * 1024 * 1024))
MAX_IMAGE_SIDE = int(os.environ.get("NBAI_MAX_SIDE", 8192))
MAX_IMAGE_PIXELS = int(os.environ.get("NBAI_MAX_PIXELS", 100_000_000))
# Stored working size: the detector never sees more than 4000px per side,
# so normalizing originals to this loses no OCR information while bounding
# disk and RAM on a small server.
MAX_WORKING_SIDE = int(os.environ.get("NBAI_MAX_WORKING_SIDE", 4096))
MAX_PDF_BYTES = 32 * 1024 * 1024
MAX_PDF_PAGES = 50

# Split deploy: frontend on Hostinger cloud, backend on VPS.
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:5173")
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("CSRF_TRUSTED_ORIGINS", FRONTEND_URL).split(",") if o]
CORS_ALLOWED_ORIGINS = [o for o in os.environ.get("CORS_ALLOWED_ORIGINS", FRONTEND_URL).split(",") if o]
CORS_ALLOW_CREDENTIALS = True
# Secure cookies & session expiration (env-overridable for local HTTP dev only).
_COOKIE_SECURE_DEFAULT = "1" if (not DEBUG or FRONTEND_URL.startswith("https://")) else "0"
_cs_raw = os.environ.get("NBAI_COOKIE_SECURE", "").strip().lower()
SESSION_COOKIE_SECURE = (_cs_raw in ("1", "true", "yes")) if _cs_raw else _COOKIE_SECURE_DEFAULT
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_SAMESITE = os.environ.get("NBAI_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SAMESITE = SESSION_COOKIE_SAMESITE
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # frontend JS reads csrftoken cookie to send X-CSRFToken header
# Session expiry: 14 days idle timeout with rolling refresh; "remember me" off sets expiry=0 at login.
SESSION_COOKIE_AGE = int(os.environ.get("NBAI_SESSION_COOKIE_AGE", str(14 * 24 * 3600)) or 14 * 24 * 3600)
SESSION_SAVE_EVERY_REQUEST = True
SESSION_ENGINE = "django.contrib.sessions.backends.db"  # DB sessions -> stateless web servers

# Redis shared cache (rate limits, breaker state, identity/spelling caches).
# Without REDIS_URL (dev/tests), Django default local-memory cache is used.
_REDIS_URL = os.environ.get("REDIS_URL", "").strip()
if _REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "config.cache.ResilientRedisCache",
            "LOCATION": _REDIS_URL,
            "TIMEOUT": 300,
            "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
        }
    }
# Behind the TLS-terminating proxy (Caddy, or Cloudflare -> Caddy), Django
# must trust X-Forwarded-Proto to know the outer request was HTTPS.
# Only correct because the proxy strips/sets this header and direct
# non-proxy traffic is firewalled off (see infra/Caddyfile, docs/DEPLOY.md).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

# --- deployment overrides (env-guarded; dev behaviour unchanged when absent) ---
# DATABASE_URL: production DB hook (SQLite or Postgres via dj-database-url).
_db = None
try:
    import dj_database_url
    _db = dj_database_url.config(default="")
except Exception:
    _db = None
if _db:
    DATABASES["default"].update(_db)
    if DATABASES["default"].get("ENGINE", "").endswith("sqlite3"):
        # Production SQLite (single-writer): WAL lets readers run during writes,
        # busy_timeout absorbs short lock contention from gunicorn threads +
        # the OCR worker; IMMEDIATE takes the write lock at BEGIN so claims
        # queue instead of failing late. (Django >= 5.1 OPTIONS.)
        DATABASES["default"]["OPTIONS"] = {
            "timeout": 30,
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            "transaction_mode": "IMMEDIATE",
        }
    else:
        # Postgres: never carry over SQLite's OPTIONS={'timeout': ...} (psycopg
        # rejects `timeout` — its parameter is `connect_timeout`). Also reuse
        # connections briefly and verify liveness on checkout.
        DATABASES["default"]["OPTIONS"] = {"connect_timeout": 5}
        DATABASES["default"]["CONN_MAX_AGE"] = int(os.environ.get("NBAI_DB_CONN_MAX_AGE", "60") or 60)
        DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
MEDIA_ROOT = Path(os.environ.get("NBAI_MEDIA_ROOT", str(BASE_DIR / "media")))
STATIC_ROOT = Path(os.environ.get("NBAI_STATIC_ROOT", str(BASE_DIR / "static")))
# Activity-triggered backup dirty marker (host cron checks it every minute).
BACKUP_TRIGGER_FILE = os.environ.get("NBAI_BACKUP_TRIGGER_FILE", "")
P95_TARGET_MS = float(os.environ.get("NBAI_P95_TARGET_MS", "1000") or 1000)
# Public /admin lockdown: off in local dev/tests by default, enabled on VPS via compose.
ADMIN_LOCKDOWN = os.environ.get("NBAI_ADMIN_LOCKDOWN", "0") == "1"
ADMIN_ALLOWED_IPS = os.environ.get("NBAI_ADMIN_ALLOWED_IPS", "")

_media_bucket = os.environ.get("NBAI_MEDIA_S3_BUCKET", "").strip()
if _media_bucket:
    STORAGES = {
        "default": {
            "BACKEND": "config.storage.DurableMediaStorage",
            "OPTIONS": {
                "bucket_name": _media_bucket,
                "region_name": os.environ.get("AWS_DEFAULT_REGION") or None,
                "file_overwrite": False,
                "default_acl": None,
                "querystring_auth": True,
            },
        },
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


# Structured JSON logging with UTC timestamps + trace_id on every line.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'json': {'()': 'config.observability.JsonLogFormatter'},
    },
    'handlers': {
        'console_json': {'class': 'logging.StreamHandler', 'formatter': 'json'},
    },
    'root': {
        'handlers': ['console_json'],
        'level': os.environ.get('NBAI_LOG_LEVEL', 'INFO'),
    },
    'loggers': {
        'django.db.backends': {'level': 'WARNING', 'propagate': True},
        'django.server': {'level': 'WARNING', 'propagate': True},
    },
}
