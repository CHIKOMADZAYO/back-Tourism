from django.contrib.auth import get_user_model
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings

from .constants import COASTAL_HUBS

User = get_user_model()


class PwaniEcoTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Embeds PwaniEco role, verification, KYC status, and coastal hub claims in JWT payloads."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["username"] = user.username
        token["role"] = user.role
        token["is_verified"] = bool(user.is_verified)
        token["coastal_hub"] = user.coastal_hub
        token["hub_name"] = COASTAL_HUBS.get(user.coastal_hub, {}).get("name", user.coastal_hub)
        token["kyc_status"] = getattr(user, "kyc_status", "NOT_SUBMITTED")
        return token


class PwaniEcoTokenRefreshSerializer(TokenRefreshSerializer):
    """Re-hydrates latest role, verification, KYC status, and coastal hub claims on token refresh."""

    def validate(self, attrs):
        data = super().validate(attrs)
        refresh = self.token_class(attrs["refresh"])
        user_id = refresh.get(api_settings.USER_ID_CLAIM)
        if user_id is not None:
            user = User.objects.filter(**{api_settings.USER_ID_FIELD: user_id}).first()
            if user:
                fresh_refresh = PwaniEcoTokenObtainPairSerializer.get_token(user)
                data["access"] = str(fresh_refresh.access_token)
        return data
