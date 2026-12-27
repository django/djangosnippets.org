from django.conf import settings


def static_export(request):
    return {"static_export": getattr(settings, "STATIC_EXPORT", False)}
