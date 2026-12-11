from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response


from ai_engine.huggingface_service import get_hf_status
from marketplace.mpesa_service import daraja_is_configured


@api_view(["GET"])
@permission_classes([AllowAny])
def api_root(request):
    base = request.build_absolute_uri("/").rstrip("/")
    return Response(
        {
            "service": "PwaniEco Backend API",
            "stack": ["Django 5", "Django REST Framework", "SimpleJWT", "Hugging Face Hub", "Google OR-Tools", "Safaricom Daraja M-Pesa"],
            "huggingface_token_configured": bool(getattr(settings, "HUGGINGFACE_API_TOKEN", "")),
            "huggingface_status": get_hf_status(),
            "huggingface_model": getattr(settings, "HUGGINGFACE_MODEL", ""),
            "huggingface_embed_model": getattr(settings, "HUGGINGFACE_EMBED_MODEL", ""),
            "mpesa_daraja_configured": daraja_is_configured(),
            "mpesa_env": getattr(settings, "MPESA_ENV", "sandbox"),
            "mpesa_short_code": getattr(settings, "MPESA_SHORT_CODE", "174379"),
            "docs": {
                "swagger_ui": f"{base}/api/docs/",
                "redoc": f"{base}/api/redoc/",
                "openapi_schema": f"{base}/api/schema/",
                "django_admin": f"{base}/django-admin/",
                "health": f"{base}/api/health/",
            },
            "endpoints": {
                "auth_register": f"{base}/api/auth/register/",
                "auth_login": f"{base}/api/auth/login/",
                "auth_token_refresh": f"{base}/api/auth/token/refresh/",
                "auth_me": f"{base}/api/auth/me/",
                "kyc_submit": f"{base}/api/kyc/",
                "auth_admin_bootstrap": f"{base}/api/auth/admin-bootstrap/",
                "coastal_hubs": f"{base}/api/hubs/",
                "providers": f"{base}/api/providers/",
                "provider_me": f"{base}/api/providers/me/",
                "experiences": f"{base}/api/experiences/",
                "bookings": f"{base}/api/bookings/",
                "mpesa_callback": f"{base}/api/mpesa/callback/",
                "ai_demand_heatmap": f"{base}/api/ai/heatmap/",
                "ai_huggingface_nlp_search": f"{base}/api/ai/nlp-search/",
                "ai_dispatches": f"{base}/api/ai/dispatches/",
                "complaints": f"{base}/api/complaints/",
                "admin_users": f"{base}/api/admin/users/",
                "admin_stats": f"{base}/api/admin/stats/",
            },
        }
    )


from django.http import HttpResponse


@api_view(["GET"])
@permission_classes([AllowAny])
def health_check(request):
    return Response({"status": "ok", "service": "pwanieco-django-api"})


def favicon_view(request):
    return HttpResponse(status=204)


urlpatterns = [
    path("", api_root, name="api-root"),
    path("favicon.ico", favicon_view, name="favicon"),
    path("django-admin/", admin.site.urls),
    path("api/health/", health_check, name="health-check"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    path("api/", include("core.urls")),
    path("api/", include("marketplace.urls")),
    path("api/ai/", include("ai_engine.urls")),
]
