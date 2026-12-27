"""
Settings used only to render the read-only static copy of the site.

    python manage.py export_static --settings=djangosnippets.settings.static_export
"""

from .base import *  # noqa: F403

STATIC_EXPORT = True
DEBUG = False
SECRET_KEY = "only-used-to-render-static-pages"
ALLOWED_HOSTS = ["*"]

# No caching, so that every page is rendered from the data as it is now.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}

TEMPLATES[0]["OPTIONS"]["context_processors"].append(  # noqa: F405
    "cab.context_processors.static_export",
)

# No forms are rendered, so the reCAPTCHA test keys do not matter.
SILENCED_SYSTEM_CHECKS = ["django_recaptcha.recaptcha_test_key_error"]
