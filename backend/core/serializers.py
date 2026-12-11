from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers
from .constants import COASTAL_HUBS
from .kyc_utils import required_docs_for_role
from .models import KYCDocument, normalize_whatsapp_number

User = get_user_model()


class KYCDocumentSerializer(serializers.ModelSerializer):
    doc_type_display = serializers.CharField(source="get_doc_type_display", read_only=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = KYCDocument
        fields = [
            "id",
            "doc_type",
            "doc_type_display",
            "document_number",
            "original_filename",
            "content_type",
            "file_size",
            "uploaded_at",
            "download_url",
        ]
        read_only_fields = fields

    def get_download_url(self, obj) -> str:
        return f"/api/kyc/documents/{obj.user_id}/{obj.doc_type}/"


class UserSerializer(serializers.ModelSerializer):
    hub_name = serializers.SerializerMethodField()
    whatsapp_number = serializers.CharField(source="phone_number", read_only=True)
    whatsapp_wa_me_digits = serializers.SerializerMethodField()
    kyc_required = serializers.SerializerMethodField()
    kyc_documents = KYCDocumentSerializer(many=True, read_only=True)
    provider_credentials = serializers.SerializerMethodField()
    required_kyc_documents = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "role",
            "phone_number",
            "whatsapp_number",
            "whatsapp_wa_me_digits",
            "coastal_hub",
            "hub_name",
            "is_verified",
            "kyc_required",
            "national_id_or_passport",
            "kyc_status",
            "kyc_rejection_reason",
            "kyc_submitted_at",
            "kyc_documents",
            "provider_credentials",
            "required_kyc_documents",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "role",
            "is_verified",
            "kyc_status",
            "kyc_rejection_reason",
            "kyc_submitted_at",
            "created_at",
        ]

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)

    def get_whatsapp_wa_me_digits(self, obj) -> str:
        return obj.clean_whatsapp_digits()

    def get_kyc_required(self, obj) -> bool:
        return obj.is_provider

    def get_provider_credentials(self, obj):
        profile = getattr(obj, "provider_profile", None)
        if not profile:
            return None
        return {
            "kma_certificate_number": profile.kma_certificate_number,
            "guiding_license": profile.guiding_license,
            "vessel_registration": profile.vessel_registration,
            "bmu_endorsement_ref": profile.bmu_endorsement_ref,
            "safety_gear_certified": profile.safety_gear_certified,
            "bmu_name": profile.bmu_name,
            "cfa_name": profile.cfa_name,
        }

    def get_required_kyc_documents(self, obj) -> list[str]:
        return required_docs_for_role(obj.role)


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    first_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    role = serializers.ChoiceField(
        choices=[
            User.Role.TOURIST,
            User.Role.TOUR_GUIDE,
            User.Role.BOAT_CAPTAIN,
        ],
        default=User.Role.TOURIST,
    )
    phone_number = serializers.CharField(max_length=24, required=False, allow_blank=True)
    whatsapp_number = serializers.CharField(
        max_length=24,
        required=False,
        allow_blank=True,
        help_text="Home WhatsApp number with country code (e.g. +447700900123, +14155552671, +254712345678).",
    )
    coastal_hub = serializers.ChoiceField(choices=list(COASTAL_HUBS.keys()), default="DIANI")
    # Provider-only KYC & credential numbers (Boat Captains & Tour Guides upload documents via /api/kyc/)
    national_id_or_passport = serializers.CharField(max_length=64, required=False, allow_blank=True)
    vessel_name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    vessel_registration = serializers.CharField(max_length=80, required=False, allow_blank=True)
    guiding_license = serializers.CharField(max_length=80, required=False, allow_blank=True)
    kma_certificate_number = serializers.CharField(max_length=80, required=False, allow_blank=True)
    bmu_endorsement_ref = serializers.CharField(max_length=100, required=False, allow_blank=True)
    max_capacity = serializers.IntegerField(min_value=1, max_value=40, required=False, default=8)

    def validate_username(self, value):
        cleaned = value.strip()
        if User.objects.filter(username__iexact=cleaned).exists():
            raise serializers.ValidationError("Username is already registered.")
        return cleaned

    def validate_email(self, value):
        cleaned = value.strip().lower()
        if User.objects.filter(email__iexact=cleaned).exists():
            raise serializers.ValidationError("Email is already registered.")
        return cleaned

    def validate(self, attrs):
        raw_whatsapp = (attrs.get("whatsapp_number") or attrs.get("phone_number") or "").strip()
        try:
            normalized = normalize_whatsapp_number(raw_whatsapp)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"whatsapp_number": exc.message})
        attrs["phone_number"] = normalized
        attrs.pop("whatsapp_number", None)
        return attrs

    def create(self, validated_data):
        from marketplace.models import ProviderProfile

        national_id_or_passport = validated_data.pop("national_id_or_passport", "").strip()
        vessel_name = validated_data.pop("vessel_name", "").strip()
        vessel_registration = validated_data.pop("vessel_registration", "").strip()
        guiding_license = validated_data.pop("guiding_license", "").strip()
        kma_certificate_number = validated_data.pop("kma_certificate_number", "").strip()
        bmu_endorsement_ref = validated_data.pop("bmu_endorsement_ref", "").strip()
        max_capacity = validated_data.pop("max_capacity", 8)
        password = validated_data.pop("password")

        role = validated_data["role"]
        is_provider = role in (User.Role.TOUR_GUIDE, User.Role.BOAT_CAPTAIN)

        if is_provider:
            is_verified = False
            has_initial_kyc = any(
                [national_id_or_passport, kma_certificate_number, guiding_license, bmu_endorsement_ref]
            )
            kyc_status = (
                User.KYCStatus.PENDING_REVIEW if has_initial_kyc else User.KYCStatus.NOT_SUBMITTED
            )
            kyc_submitted_at = timezone.now() if has_initial_kyc else None
        else:
            # Tourist signup uses normal flow with no KYC document requirement
            is_verified = True
            national_id_or_passport = ""
            kyc_status = User.KYCStatus.NOT_REQUIRED
            kyc_submitted_at = None

        user = User.objects.create_user(
            username=validated_data["username"],
            email=validated_data["email"],
            password=password,
            first_name=validated_data.get("first_name", ""),
            last_name=validated_data.get("last_name", ""),
            role=role,
            phone_number=validated_data["phone_number"],
            coastal_hub=validated_data["coastal_hub"],
            is_verified=is_verified,
            national_id_or_passport=national_id_or_passport,
            kyc_status=kyc_status,
            kyc_submitted_at=kyc_submitted_at,
        )

        if user.is_provider:
            hub_info = COASTAL_HUBS[user.coastal_hub]
            ProviderProfile.objects.create(
                user=user,
                provider_type=role,
                coastal_hub=user.coastal_hub,
                latitude=hub_info["lat"],
                longitude=hub_info["lng"],
                vessel_name=vessel_name or (f"{user.username} Vessel" if role == User.Role.BOAT_CAPTAIN else ""),
                vessel_registration=vessel_registration,
                guiding_license=guiding_license,
                kma_certificate_number=kma_certificate_number,
                bmu_endorsement_ref=bmu_endorsement_ref,
                max_capacity=max_capacity,
                bmu_name=hub_info["bmu"],
                cfa_name=hub_info["cfa"],
                safety_gear_certified=False,
                is_available=True,
            )

        return user


class AdminBootstrapSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    passcode = serializers.CharField(write_only=True, required=False, allow_blank=True)
