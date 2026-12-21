import os
from pathlib import Path
from urllib.parse import unquote, urlparse

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
ON_VERCEL = bool(os.environ.get("VERCEL"))

# Debug is ON for local development and OFF on Vercel unless explicitly enabled.
DEBUG = os.environ.get("DJANGO_DEBUG", "0" if ON_VERCEL else "1") == "1"

# Missing production settings must not crash the *build* (Vercel imports settings while building).
# Instead they are listed here and ErpConfigGuard answers every request with a clear 503 until fixed.
CONFIG_ERRORS = []

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "dev-only-insecure-key-change-me"
    else:
        import secrets
        SECRET_KEY = secrets.token_urlsafe(50)  # throwaway: the site is blocked until a real key is set
        CONFIG_ERRORS.append("DJANGO_SECRET_KEY is not set (use any long random string).")

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]
if ON_VERCEL:
    ALLOWED_HOSTS += [".vercel.app"]  # production and preview deployments
    CSRF_TRUSTED_ORIGINS += ["https://*.vercel.app"]
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "erp",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "erp.audit.CurrentUserMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
# Self-setup on first request (migrate, admin user, starter data). On by default on Vercel only.
AUTO_SETUP = os.environ.get("AUTO_SETUP", "1" if ON_VERCEL else "0") == "1"
if AUTO_SETUP:
    MIDDLEWARE.insert(0, "erp.bootstrap.AutoSetupMiddleware")
MIDDLEWARE.insert(0, "erp.bootstrap.ConfigGuardMiddleware")  # must run first

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"

def _database_from_url(url):
    u = urlparse(url)
    if u.scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured("DATABASE_URL must start with postgres:// or postgresql://")
    return {"ENGINE": "django.db.backends.postgresql", "NAME": u.path.lstrip("/"), "USER": unquote(u.username or ""),
            "PASSWORD": unquote(u.password or ""), "HOST": u.hostname or "", "PORT": str(u.port or 5432),
            "CONN_MAX_AGE": 0, "DISABLE_SERVER_SIDE_CURSORS": True,  # safe behind pgbouncer / Neon pooler
            "OPTIONS": {"sslmode": os.environ.get("DB_SSLMODE", "require")}}


# Production: set DATABASE_URL (Neon / Vercel Postgres / any PostgreSQL). Development: SQLite by default.
_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or ""
if _url:
    DATABASES = {"default": _database_from_url(_url.split("?")[0])}
elif os.environ.get("DB_ENGINE") == "postgres":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["DB_NAME"], "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""), "HOST": os.environ.get("DB_HOST", "localhost"),
        "PORT": os.environ.get("DB_PORT", "5432"),
    }}
elif ON_VERCEL:
    CONFIG_ERRORS.append("DATABASE_URL is not set (a PostgreSQL connection string; SQLite cannot persist on Vercel).")
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}  # never used while blocked
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
try:
    STATIC_ROOT.mkdir(exist_ok=True)  # avoids a WhiteNoise warning; ignored on read-only filesystems
except OSError:
    pass
WHITENOISE_USE_FINDERS = True  # serve admin assets without a separate collectstatic step
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# Shared secret for the Tally connector agent. Leave empty to disable the agent API.
TALLY_AGENT_TOKEN = os.environ.get("TALLY_AGENT_TOKEN", "")
