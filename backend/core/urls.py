from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from .views import (
    AdminBootstrapStatusView,
    AdminBootstrapView,
    AdminUserListView,
    AdminVerificationAuditListView,
    AdminVerifyUserView,
    CoastalHubListView,
    KYCDocumentDownloadView,
    KYCSubmitDetailView,
    LoginView,
    LogoutView,
    MeView,
    RegisterView,
    RevenueSplitConfigView,
)

urlpatterns = [
    path("hubs/", CoastalHubListView.as_view(), name="coastal-hubs"),
    path("revenue-split/", RevenueSplitConfigView.as_view(), name="revenue-split"),
    path("auth/register/", RegisterView.as_view(), name="auth-register"),
    path("auth/login/", LoginView.as_view(), name="auth-login"),
    path("auth/logout/", LogoutView.as_view(), name="auth-logout"),
    path("auth/token/", TokenObtainPairView.as_view(), name="token-obtain-pair"),
    path("auth/token/refresh/", TokenRefreshView.as_view(), name="token-refresh"),
    path("auth/me/", MeView.as_view(), name="auth-me"),
    path("kyc/", KYCSubmitDetailView.as_view(), name="kyc-submit-detail"),
    path("kyc/documents/<int:user_id>/<str:doc_type>/", KYCDocumentDownloadView.as_view(), name="kyc-document-download"),
    path("auth/admin-status/", AdminBootstrapStatusView.as_view(), name="admin-bootstrap-status"),
    path("auth/admin-bootstrap/", AdminBootstrapView.as_view(), name="admin-bootstrap"),
    path("admin/users/", AdminUserListView.as_view(), name="admin-users"),
    path("admin/verification-audit/", AdminVerificationAuditListView.as_view(), name="admin-verification-audit"),
    path("admin/users/<int:user_id>/verify/", AdminVerifyUserView.as_view(), name="admin-verify-user"),
]
