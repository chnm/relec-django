import importlib.util
import mimetypes
import os
from pathlib import Path

import environ
from dotenv import load_dotenv

load_dotenv(verbose=True, override=True)

# Ensure JavaScript files are served with correct MIME type
mimetypes.add_type("application/javascript", ".js", strict=True)
mimetypes.add_type("application/json", ".json", strict=True)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve(strict=True).parent.parent
env = environ.Env()
READ_DOT_ENV_FILE = env.bool("DJANGO_READ_DOT_ENV_FILE", default=True)
if READ_DOT_ENV_FILE:
    # OS environment variables take precedence over variables from .env
    env.read_env(str(BASE_DIR / ".env"))

env = environ.FileAwareEnv(
    DEBUG=(bool, False),
)

# GENERAL
# ------------------------------------------------------------------------------

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="django-insecure-wu9#po37gfc6e$9bg#qt&fqk42+flc8zp^4xj)(=etm@_lg%#8",
)

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env("DEBUG")

# Only the trusted Gateway supplies this header; pods are not publicly exposed.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_REDIRECT_EXEMPT = [r"^health/$"]
SECURE_HSTS_SECONDS = 0 if DEBUG else 3600
# Subdomain and preload scope belong to the parent domain owner; the site
# frames its own pages, so X_FRAME_OPTIONS stays SAMEORIGIN (below).
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W019", "security.W021"]

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost"])
CSRF_TRUSTED_ORIGINS = env.list(
    "DJANGO_CSRF_TRUSTED_ORIGINS", default=["http://localhost"]
)

# Claude batch transcription is opt-in. Secrets remain in the environment; the
# database and admin record only whether the provider is configured.
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", default="")
ANTHROPIC_API_BASE_URL = env(
    "ANTHROPIC_API_BASE_URL", default="https://api.anthropic.com"
)
CLAUDE_TRANSCRIPTION_ENABLED = env.bool("CLAUDE_TRANSCRIPTION_ENABLED", default=False)
# Allowed models and their pricing live in the TranscriptionModel admin table.
CLAUDE_TRANSCRIPTION_MAX_TOKENS = env.int(
    "CLAUDE_TRANSCRIPTION_MAX_TOKENS", default=8192
)
CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS = env.int(
    "CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS", default=10000
)
CLAUDE_TRANSCRIPTION_LARGE_RUN_THRESHOLD = env.int(
    "CLAUDE_TRANSCRIPTION_LARGE_RUN_THRESHOLD", default=100
)
CLAUDE_TRANSCRIPTION_BATCH_SIZE = env.int("CLAUDE_TRANSCRIPTION_BATCH_SIZE", default=25)
CLAUDE_TRANSCRIPTION_MAX_ACTIVE_BATCHES = env.int(
    "CLAUDE_TRANSCRIPTION_MAX_ACTIVE_BATCHES", default=1
)
# The worker holds a batch about three times over while serializing and sending
# it, so this is sized to its pod memory limit (k8s/transcription-worker.yaml),
# not to the provider's 256 MB request limit.
DEFAULT_CLAUDE_TRANSCRIPTION_MAX_BATCH_BYTES = 64 * 1024 * 1024
CLAUDE_TRANSCRIPTION_MAX_BATCH_BYTES = env.int(
    "CLAUDE_TRANSCRIPTION_MAX_BATCH_BYTES",
    default=DEFAULT_CLAUDE_TRANSCRIPTION_MAX_BATCH_BYTES,
)
CLAUDE_TRANSCRIPTION_MAX_IMAGE_BYTES = env.int(
    "CLAUDE_TRANSCRIPTION_MAX_IMAGE_BYTES", default=10 * 1024 * 1024
)
CLAUDE_TRANSCRIPTION_LEASE_SECONDS = env.int(
    "CLAUDE_TRANSCRIPTION_LEASE_SECONDS", default=300
)
CLAUDE_TRANSCRIPTION_POLL_SECONDS = env.int(
    "CLAUDE_TRANSCRIPTION_POLL_SECONDS", default=60
)
CLAUDE_TRANSCRIPTION_REQUEST_TIMEOUT = env.int(
    "CLAUDE_TRANSCRIPTION_REQUEST_TIMEOUT", default=120
)
APPLICATION_REVISION = env("APPLICATION_REVISION", default="").strip()

# Application definition

INSTALLED_APPS = [
    # django-unfold
    "unfold",
    "unfold.contrib.forms",
    "unfold.contrib.inlines",
    "unfold.contrib.simple_history",
    "unfold.contrib.import_export",
    # simple history
    "simple_history",
    # django defaults
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sitemaps",
    "django.forms",
    # model viz
    "django_dbml",
    # tailwind
    "tailwind",
    "theme",
    # rest framework
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    # django-tables2
    "django_tables2",
    # cors headers
    "corsheaders",
    # obj storage
    "storages",
    # image processing
    "easy_thumbnails",
    # import/export
    "import_export",
    # local apps
    "religious_ecologies",
    "census",
    "location",
    "pages",
    "analytics",
    "datalayers",
    "visualizations",
]

MIDDLEWARE = [
    "religious_ecologies.middleware.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

X_FRAME_OPTIONS = "SAMEORIGIN"

# DEBUG
# ------------------------------------------------------------------------------
# django-debug-toolbar
# https://django-debug-toolbar.readthedocs.io/en/latest/installation.html#prerequisites
# The image installs no dev dependencies, so DEBUG=True there runs without it.
DEBUG_TOOLBAR = DEBUG and importlib.util.find_spec("debug_toolbar") is not None
if DEBUG_TOOLBAR:
    INSTALLED_APPS += ["debug_toolbar"]
    # https://django-debug-toolbar.readthedocs.io/en/latest/installation.html#middleware
    MIDDLEWARE += ["debug_toolbar.middleware.DebugToolbarMiddleware"]
# https://django-debug-toolbar.readthedocs.io/en/latest/configuration.html#debug-toolbar-config
DEBUG_TOOLBAR_CONFIG = {
    "DISABLE_PANELS": [
        "debug_toolbar.panels.redirects.RedirectsPanel",
        # The toolbar's default. cProfile allows one active profiler per
        # process, so threaded runserver requests collide; toggle it on in
        # the toolbar for a single request instead.
        "debug_toolbar.panels.profiling.ProfilingPanel",
    ],
    "SHOW_TEMPLATE_CONTEXT": True,
}

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # pages context processor for navigation
                "pages.context_processors.navigation_pages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Database
# https://docs.djangoproject.com/en/5.1/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env("DB_HOST", default="localhost"),
        "PORT": env("DB_PORT", default="5432"),
        "NAME": env("DB_NAME", default="religious_ecologies"),
        "USER": env("DB_USER", default="religious_ecologies"),
        "PASSWORD": env("DB_PASS", default="password"),
        # Safe because Gunicorn's threads are long-lived: at most
        # workers x threads connections per pod (Dockerfile CMD). Under ASGI
        # these leaked one per thread and exhausted Postgres (#205).
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}
# Per-connection Postgres limits, each off unless its variable is set.
# The migrate Job sets DB_LOCK_TIMEOUT so a migration blocked behind the
# nightly pg_dump fails and retries instead of holding the app's queries
# behind its lock. The web pod sets DB_STATEMENT_TIMEOUT so a query nobody is
# waiting for any more is cancelled instead of holding a Gunicorn thread;
# never set it for the migrate Job, whose statements legitimately run long.
_pg_limits = {
    "lock_timeout": env("DB_LOCK_TIMEOUT", default=""),
    "statement_timeout": env("DB_STATEMENT_TIMEOUT", default=""),
}
if _pg_options := " ".join(f"-c {k}={v}" for k, v in _pg_limits.items() if v):
    DATABASES["default"]["OPTIONS"] = {"options": _pg_options}


# Password validation
# https://docs.djangoproject.com/en/5.1/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]


# Internationalization
# https://docs.djangoproject.com/en/5.1/topics/i18n/

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"

USE_I18N = True
USE_TZ = True
# Theme
TAILWIND_APP_NAME = "theme"
INTERNAL_IPS = [
    "127.0.0.1",
]

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.1/howto/static-files/
STATIC_URL = "/static/"
STATICFILES_DIRS = [
    BASE_DIR / "static",
]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Storage backend configuration for both default and staticfiles storage
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    # Published bulk downloads (export_congregations_csv --publish).
    "downloads": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Media files
MEDIA_URL = "/media/"
OBJ_STORAGE = env.bool("OBJ_STORAGE", default=False)
if OBJ_STORAGE:
    AWS_ACCESS_KEY_ID = env("OBJ_STORAGE_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("OBJ_STORAGE_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("OBJ_STORAGE_BUCKET_NAME")
    AWS_S3_ENDPOINT_URL = env("OBJ_STORAGE_ENDPOINT_URL")
    # Garage signs requests with its own region name and serves dotted bucket
    # names only with path-style addressing.
    AWS_S3_REGION_NAME = env("OBJ_STORAGE_REGION", default=None)
    AWS_S3_ADDRESSING_STYLE = "path"
    # Browsers never see the bucket: the pod's Caddy sidecar proxies
    # https://<APP_FQDN>/media/<key> to Garage's internal web endpoint, so
    # URLs are unsigned and same-origin.
    AWS_QUERYSTRING_AUTH = False
    AWS_S3_CUSTOM_DOMAIN = f"{env('APP_FQDN', default='localhost')}/media"

    # Keep the stock class here: easy-thumbnails keys its cache rows by the
    # md5 of the default storage's dotted class path, so changing it hides
    # every existing thumbnail. Storage tweaks get their own alias instead.
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
    }
    STORAGES["downloads"] = {
        "BACKEND": "config.storage.MediaStorage",
    }
else:
    MEDIA_ROOT = os.path.join(BASE_DIR, "mediafiles")

# Default primary key field type
# https://docs.djangoproject.com/en/5.1/ref/settings/#default-auto-field
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Easy Thumbnails Configuration
# Only aliases that templates actually render — every alias here is
# generated for every uploaded image (saved_file signal +
# generate_thumbnails command), and adding one later means re-downloading
# every original to backfill it.
THUMBNAIL_ALIASES = {
    "": {
        "medium": {"size": (400, 300), "crop": False},  # census browser list
        "large": {"size": (800, 600), "crop": False},  # record detail page
    },
}


# Django Unfold Configuration
def can_view_ai_transcription(request):
    """Keep paid AI workflow navigation limited to reviewers."""
    return (
        request.user.is_superuser
        or request.user.groups.filter(name="Reviewers").exists()
    )


UNFOLD = {
    "SITE_TITLE": "Religious Ecologies",
    "SITE_HEADER": "Religious Ecologies",
    "SITE_URL": "/",
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": False,
        "navigation": [
            {
                "title": "Dashboard",
                "separator": True,
                "items": [
                    {
                        "title": "Overview",
                        "icon": "dashboard",
                        "link": lambda request: "/admin/",
                    },
                ],
            },
            {
                "title": "Analytics & Reporting",
                "separator": True,
                "items": [
                    {
                        "title": "Analytics Home",
                        "icon": "analytics",
                        "link": lambda request: "/analytics/",
                    },
                    {
                        "title": "Query Builder",
                        "icon": "search",
                        "link": lambda request: "/analytics/query/",
                    },
                    {
                        "title": "Denomination Analysis",
                        "icon": "bar_chart",
                        "link": lambda request: "/analytics/analysis/denominations/",
                    },
                    {
                        "title": "Location Analysis",
                        "icon": "map",
                        "link": lambda request: "/analytics/analysis/locations/",
                    },
                    {
                        "title": "Data Completeness",
                        "icon": "checklist",
                        "link": lambda request: "/analytics/analysis/completeness/",
                    },
                    {
                        "title": "Export by Location",
                        "icon": "download",
                        "link": lambda request: "/admin/census/censusschedule/location-export/",
                    },
                ],
            },
            {
                "title": "Project Management",
                "separator": True,
                "items": [
                    {
                        "title": "Review Queue",
                        "icon": "rate_review",
                        "link": lambda request: "/admin/census/censusschedule/?workflow_view=review_queue",
                    },
                    {
                        "title": "Needs Review",
                        "icon": "fact_check",
                        "link": lambda request: "/admin/census/censusschedule/?workflow_view=needs_review",
                    },
                    {
                        "title": "Ready for Review",
                        "icon": "assignment_turned_in",
                        "link": lambda request: "/admin/census/censusschedule/?workflow_view=completed",
                    },
                    {
                        "title": "AI Transcriptions - Ready for Review",
                        "icon": "smart_toy",
                        "link": lambda request: "/admin/census/censusschedule/?ai_status=transcribed",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Assigned to Me",
                        "icon": "assignment_ind",
                        "link": lambda request: "/admin/census/censusschedule/?workflow_view=assigned_to_me",
                    },
                ],
            },
            {
                "title": "Transcriptions",
                "separator": True,
                "items": [
                    {
                        "title": "Census Schedules",
                        "icon": "description",
                        "link": lambda request: "/admin/census/censusschedule/",
                    },
                    {
                        "title": "Religious Bodies",
                        "icon": "account_balance",
                        "link": lambda request: "/admin/census/religiousbody/",
                    },
                    {
                        "title": "Denominations",
                        "icon": "category",
                        "link": lambda request: "/admin/census/denomination/",
                    },
                    {
                        "title": "Membership Data",
                        "icon": "people",
                        "link": lambda request: "/admin/census/membership/",
                    },
                    {
                        "title": "Clergy Information",
                        "icon": "person",
                        "link": lambda request: "/admin/census/clergy/",
                    },
                    {
                        "title": "Reconciliation History",
                        "icon": "verified",
                        "link": lambda request: "/admin/census/schedulereconciliation/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Missing Location",
                        "icon": "wrong_location",
                        "link": lambda request: "/admin/census/censusschedule/?schedule_location_status=missing_location",
                    },
                ],
            },
            {
                "title": "AI Transcription",
                "separator": True,
                "items": [
                    {
                        "title": "Usage & Costs",
                        "icon": "payments",
                        "link": lambda request: "/admin/census/transcriptionrun/usage/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Transcription Models",
                        "icon": "smart_toy",
                        "link": lambda request: "/admin/census/transcriptionmodel/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Transcription Runs",
                        "icon": "history",
                        "link": lambda request: "/admin/census/transcriptionrun/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Run Publications",
                        "icon": "publish",
                        "link": lambda request: "/admin/census/runpublication/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Batches",
                        "icon": "stacks",
                        "link": lambda request: "/admin/census/transcriptionbatch/",
                        "permission": can_view_ai_transcription,
                    },
                    {
                        "title": "Jobs",
                        "icon": "checklist",
                        "link": lambda request: "/admin/census/transcriptionjob/",
                        "permission": can_view_ai_transcription,
                    },
                ],
            },
            {
                "title": "Location Data",
                "separator": True,
                "items": [
                    {
                        "title": "States",
                        "icon": "flag",
                        "link": lambda request: "/admin/location/state/",
                    },
                    {
                        "title": "Counties",
                        "icon": "map",
                        "link": lambda request: "/admin/location/county/",
                    },
                    {
                        "title": "Populated Places",
                        "icon": "location_city",
                        "link": lambda request: "/admin/location/populatedplace/",
                    },
                ],
            },
            {
                "title": "Content Management",
                "separator": True,
                "items": [
                    {
                        "title": "Blog Posts",
                        "icon": "article",
                        "link": lambda request: "/admin/pages/blogpost/",
                    },
                    {
                        "title": "Pages",
                        "icon": "article",
                        "link": lambda request: "/admin/pages/page/",
                    },
                    {
                        "title": "Visualizations",
                        "icon": "article",
                        "link": lambda request: "/admin/visualizations/visualization/",
                    },
                    {
                        "title": "Data Layer Points",
                        "icon": "layers",
                        "link": lambda request: "/admin/datalayers/datalayer/",
                    },
                ],
            },
            {
                "title": "System Administration",
                "separator": True,
                "items": [
                    {
                        "title": "Users",
                        "icon": "person",
                        "link": lambda request: "/admin/auth/user/",
                    },
                    {
                        "title": "Groups",
                        "icon": "group",
                        "link": lambda request: "/admin/auth/group/",
                    },
                    {
                        "title": "User Sessions",
                        "icon": "vpn_key",
                        "link": lambda request: "/admin/sessions/session/",
                    },
                ],
            },
        ],
    },
    "TABS": [
        {
            "models": [
                "census.censusschedule",
                "census.religiousbody",
                "census.membership",
                "census.clergy",
            ],
            "items": [
                {
                    "title": "Census Schedules",
                    "link": lambda request: "/admin/census/censusschedule/",
                },
                {
                    "title": "Religious Bodies",
                    "link": lambda request: "/admin/census/religiousbody/",
                },
                {
                    "title": "Membership",
                    "link": lambda request: "/admin/census/membership/",
                },
                {
                    "title": "Clergy",
                    "link": lambda request: "/admin/census/clergy/",
                },
            ],
        }
    ],
    "COLORS": {
        "primary": {
            "50": "#eff6ff",
            "100": "#dbeafe",
            "200": "#bfdbfe",
            "300": "#93c5fd",
            "400": "#60a5fa",
            "500": "#0060b1",  # RelEco blue
            "600": "#0052a3",
            "700": "#004494",
            "800": "#003685",
            "900": "#002876",
            "950": "#001a5e",
        }
    },
    "STYLES": [
        lambda request: "/static/css/custom_unfold.css",
    ],
}

# Geocoding settings
# ------------------------------------------------------------------------------
GEOCODING_USER_AGENT = "ReligiousEcologies/1.0 (Django Historical Census Project)"

# CORS Configuration
# ------------------------------------------------------------------------------
# The API is read-only and public, so allow all origins.
CORS_ALLOW_ALL_ORIGINS = True
CORS_URLS_REGEX = r"^/census/api/.*$"

# Cache Configuration
# ------------------------------------------------------------------------------
# Uses Memcached in production (via MEMCACHED_URL env var).
# Falls back to in-memory cache for local development.
MEMCACHED_URL = env("MEMCACHED_URL", default="")

if MEMCACHED_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.memcached.PyMemcacheCache",
            "LOCATION": MEMCACHED_URL,
            "TIMEOUT": 900,  # Default 15-minute cache timeout
            "OPTIONS": {
                "no_delay": True,
                "ignore_exc": True,  # Return cache miss on errors, don't crash
                "connect_timeout": 3,
                "timeout": 3,
                "use_pooling": True,
            },
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "TIMEOUT": 900,
        }
    }

# Django REST Framework Configuration
# ------------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 100,  # Default page size
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",  # Make API publicly readable
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# OpenAPI schema for the census API, served at /census/api/schema/
SPECTACULAR_SETTINGS = {
    "TITLE": "Religious Ecologies Census API",
    "DESCRIPTION": (
        "Read-only access to the 1926 U.S. Census of Religious Bodies as "
        "transcribed by American Religious Ecologies: congregations "
        "(religious bodies) and denominations. Each field description starts "
        "with its provenance: Transcribed (read off the schedule), Derived, "
        "Linked (matched place, county, denomination, or transcription run), "
        "or Identifier. Human-readable docs: /census/api/docs/."
    ),
    "VERSION": "2.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "census.api_views.religious_body_views_any_of",
    ],
}
