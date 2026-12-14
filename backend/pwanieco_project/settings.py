import os
import secrets
from datetime import timedelta
from pathlib import Path
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(path):
    """Load KEY=VALUE pairs from a local .env file without overriding real env vars."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


# Local dev configuration: backend/.env and server/.env (real process env still wins)._load_env_file(BASE_DIR / ".env")
_load_env_file(BASE_DIR.parent / ".env")

# Read secret key from environment; generate an ephemeral runtime fallback for local dev
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(32)

DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() == "true"

_raw_hosts = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")
_ng_host = os.environ.get("NG_ALLOWED_HOSTS", "").strip()
# Render automatically sets RENDER_EXTERNAL_HOSTNAME (e.g. back-tourism.onrender.com)
# on every service instance; allow it so manual (non-Blueprint) services work too.
_render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
ALLOWED_HOSTS = list(
    {
        *[h.strip() for h in _raw_hosts.split(",") if h.strip()],
        *([_ng_host] if _ng_host else []),
        *([_render_host] if _render_host else []),
        "127.0.0.1",
        "localhost",
        ".run.app",
    }
)

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "corsheaders",
    "core",
    "marketplace",
    "ai_engine",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "pwanieco_project.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "pwanieco_project.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

if os.environ.get("DATABASE_URL"):
    DATABASES["default"] = dj_database_url.config(
        conn_max_age=600,
        conn_health_checks=True,
        ssl_require=not DEBUG,
    )

AUTH_USER_MODEL = "core.User"

# The deposit unlocks the booking; the outstanding balance is due after service completion.
BOOKING_DEPOSIT_PERCENT = int(os.environ.get("BOOKING_DEPOSIT_PERCENT", "20"))

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticatedOrReadOnly",
    ),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "PwaniEco API (Django REST Framework + Hugging Face)",
    "DESCRIPTION": (
        "Backend API for PwaniEco Coastal Tourism & Provider Allocation: "
        "Role-based JWT auth, Hugging Face demand & semantic search, "
        "Google OR-Tools geospatial matchmaking, M-Pesa BMU/CFA revenue splits, "
        "and post-booking WhatsApp coordination."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=12),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "TOKEN_OBTAIN_SERIALIZER": "core.tokens.PwaniEcoTokenObtainPairSerializer",
    "TOKEN_REFRESH_SERIALIZER": "core.tokens.PwaniEcoTokenRefreshSerializer",
}

PRIVATE_KYC_ROOT = BASE_DIR / "private_kyc"
MEDIA_ROOT = BASE_DIR / "media"
if os.environ.get("RENDER_DISK_PATH"):
    _render_disk = Path(os.environ["RENDER_DISK_PATH"])
    MEDIA_ROOT = _render_disk / "media"
    PRIVATE_KYC_ROOT = _render_disk / "private_kyc"
MAX_PROVIDER_PHOTO_BYTES = 5 * 1024 * 1024
MAX_KYC_UPLOAD_BYTES = 5 * 1024 * 1024

CORS_ALLOW_ALL_ORIGINS = False
_cors_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://front-tourism-lake.vercel.app",
]
_app_url = os.environ.get("APP_URL", "").strip()
if _app_url:
    _cors_origins.append(_app_url.rstrip("/"))
_cors_origins.extend(
    origin.strip().rstrip("/")
    for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
)
CORS_ALLOWED_ORIGINS = _cors_origins
CORS_ALLOW_CREDENTIALS = True

CSRF_TRUSTED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://front-tourism-lake.vercel.app",
    "https://*.run.app",
]
if _app_url:
    CSRF_TRUSTED_ORIGINS.append(_app_url.rstrip("/"))
if _ng_host:
    CSRF_TRUSTED_ORIGINS.append(f"https://{_ng_host}")
CSRF_TRUSTED_ORIGINS.extend(
    origin.strip().rstrip("/")
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
)

# Hugging Face configuration
HUGGINGFACE_API_TOKEN = os.environ.get("HUGGINGFACE_API_TOKEN", "").strip()
UNSPLASH_ACCESS_KEY = os.environ.get("UNSPLASH_ACCESS_KEY", "").strip()
HUGGINGFACE_MODEL = (
    os.environ.get("HUGGINGFACE_MODEL", "").strip() or "Qwen/Qwen2.5-7B-Instruct"
)
HUGGINGFACE_EMBED_MODEL = (
    os.environ.get("HUGGINGFACE_EMBED_MODEL", "").strip()
    or "sentence-transformers/all-MiniLM-L6-v2"
)
# Local ONNX fallback: runs HUGGINGFACE_EMBED_MODEL offline when the Inference
# API is unconfigured or out of credits. Downloads once into the cache dir.
HUGGINGFACE_LOCAL_FALLBACK = os.environ.get("HUGGINGFACE_LOCAL_FALLBACK", "true").strip().lower() not in ("0", "false", "no", "off")
HUGGINGFACE_LOCAL_CACHE_DIR = os.environ.get("HUGGINGFACE_LOCAL_CACHE_DIR", "").strip()
PWANIECO_ADMIN_PASSCODE = os.environ.get("PWANIECO_ADMIN_PASSCODE", "").strip()

# Safaricom Daraja M-Pesa configuration (read from server-side secrets/env)
APP_URL_CLEAN = _app_url if (_app_url and _app_url != "MY_APP_URL") else ""
MPESA_ENV = (os.environ.get("MPESA_ENV", "").strip() or "sandbox").lower()
MPESA_SHORT_CODE = os.environ.get("MPESA_SHORT_CODE", "").strip() or "174379"
MPESA_CONSUMER_KEY = os.environ.get("MPESA_CONSUMER_KEY", "").strip()
MPESA_CONSUMER_SECRET = os.environ.get("MPESA_CONSUMER_SECRET", "").strip()
MPESA_PASSKEY = os.environ.get("MPESA_PASSKEY", "").strip()
MPESA_CALLBACK_URL = os.environ.get("MPESA_CALLBACK_URL", "").strip()
MPESA_CALLBACK_TOKEN = os.environ.get("MPESA_CALLBACK_TOKEN", "").strip()

# Canonical revenue split for every confirmed M-Pesa booking (percentages, must sum to 100).
# Single source of truth: RevenueSplit.create_for_payment uses this, and the frontend
# renders all payout figures from GET /api/revenue-split/.
REVENUE_SPLIT = {
    "provider_percent": 80,
    "bmu_percent": 10,
    "cfa_percent": 5,
    "platform_percent": 5,
}
