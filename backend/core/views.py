import secrets
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import FileResponse
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from .constants import COASTAL_HUBS
from .kyc_utils import (
    required_docs_for_role,
    resolve_confined_kyc_path,
    validate_and_store_kyc_file,
)
from .models import AdminBootstrapLock, AdminVerificationAudit, KYCDocument, normalize_whatsapp_number
from .permissions import IsAdminRole
from .serializers import (
    AdminBootstrapSerializer,
    KYCDocumentSerializer,
    RegisterSerializer,
    UserSerializer,
)
from .tokens import PwaniEcoTokenObtainPairSerializer

User = get_user_model()

UPLOAD_FIELD_TO_DOCTYPE = {
    "national_id_document": KYCDocument.DocType.NATIONAL_ID_PASSPORT,
    "kma_captain_certificate": KYCDocument.DocType.KMA_CAPTAIN_CERT,
    "tra_license_document": KYCDocument.DocType.TRA_GUIDE_LICENSE,
    "bmu_endorsement_document": KYCDocument.DocType.BMU_ENDORSEMENT,
}


def _tokens_for_user(user):
    refresh = PwaniEcoTokenObtainPairSerializer.get_token(user)
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
    }


def _build_kyc_summary(user):
    docs = KYCDocument.objects.filter(user=user)
    uploaded_types = {doc.doc_type for doc in docs}
    required = required_docs_for_role(user.role)
    profile = getattr(user, "provider_profile", None)
    return {
        "user_id": user.id,
        "username": user.username,
        "role": user.role,
        "is_verified": user.is_verified,
        "kyc_required": user.is_provider,
        "kyc_status": user.kyc_status,
        "kyc_rejection_reason": user.kyc_rejection_reason,
        "kyc_submitted_at": user.kyc_submitted_at,
        "national_id_or_passport": user.national_id_or_passport,
        "provider_credentials": (
            {
                "kma_certificate_number": profile.kma_certificate_number,
                "guiding_license": profile.guiding_license,
                "vessel_registration": profile.vessel_registration,
                "bmu_endorsement_ref": profile.bmu_endorsement_ref,
                "safety_gear_certified": profile.safety_gear_certified,
            }
            if profile
            else None
        ),
        "required_documents": required,
        "missing_documents": [dt for dt in required if dt not in uploaded_types],
        "documents": KYCDocumentSerializer(docs, many=True).data,
    }


class CoastalHubListView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(list(COASTAL_HUBS.values()))


class RevenueSplitConfigView(APIView):
    """Public revenue-split percentages (single source: settings.REVENUE_SPLIT)."""

    permission_classes = [AllowAny]

    def get(self, request):
        from django.conf import settings

        split = settings.REVENUE_SPLIT
        provider = int(split["provider_percent"])
        bmu = int(split["bmu_percent"])
        cfa = int(split["cfa_percent"])
        platform = int(split["platform_percent"])
        return Response(
            {
                "provider_percent": provider,
                "bmu_percent": bmu,
                "cfa_percent": cfa,
                "platform_percent": platform,
                "community_percent": bmu + cfa,
                "total_percent": provider + bmu + cfa + platform,
            }
        )

    def patch(self, request):
        if not request.user.is_authenticated or not request.user.is_admin_role:
            return Response({"detail": "Administrator access required."}, status=status.HTTP_403_FORBIDDEN)
        from decimal import Decimal, InvalidOperation

        fields = {
            "provider_percent": "provider_percent",
            "bmu_percent": "bmu_percent",
            "cfa_percent": "cfa_percent",
            "platform_percent": "platform_percent",
        }
        try:
            values = {key: Decimal(str(request.data.get(key))) for key in fields}
        except (InvalidOperation, TypeError):
            return Response({"detail": "Enter all four revenue split percentages."}, status=status.HTTP_400_BAD_REQUEST)
        if any(value < 0 or value > 100 for value in values.values()) or sum(values.values()) != Decimal("100"):
            return Response({"detail": "Split percentages must be between 0 and 100 and total exactly 100."}, status=status.HTTP_400_BAD_REQUEST)
        settings.REVENUE_SPLIT.update(values)
        return Response({
            "provider_percent": int(values["provider_percent"]),
            "bmu_percent": int(values["bmu_percent"]),
            "cfa_percent": int(values["cfa_percent"]),
            "platform_percent": int(values["platform_percent"]),
            "community_percent": int(values["bmu_percent"] + values["cfa_percent"]),
            "total_percent": 100,
        })


class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            {
                "user": UserSerializer(user).data,
                "tokens": _tokens_for_user(user),
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        username = (request.data.get("username") or "").strip()
        password = request.data.get("password") or ""
        if not username or not password:
            return Response(
                {"detail": "Username and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = authenticate(request, username=username, password=password)
        if not user and "@" in username:
            # The login form asks for an email address, but older/seed/admin
            # accounts may have a username that differs from their email.
            account = User.objects.filter(email__iexact=username).first()
            if account:
                user = authenticate(request, username=account.username, password=password)
        if not user:
            return Response(
                {"detail": "Invalid credentials."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        return Response(
            {
                "user": UserSerializer(user).data,
                "tokens": _tokens_for_user(user),
            }
        )


class LogoutView(APIView):
    """Invalidate the submitted refresh token so it cannot be used again."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        raw_refresh = request.data.get("refresh")
        if not raw_refresh:
            return Response({"detail": "Refresh token is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            token = RefreshToken(raw_refresh)
            if str(token.get("user_id")) != str(request.user.id):
                return Response({"detail": "Refresh token does not belong to this user."}, status=status.HTTP_403_FORBIDDEN)
            token.blacklist()
        except TokenError:
            return Response({"detail": "Refresh token is invalid or already revoked."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"detail": "Logged out successfully."}, status=status.HTTP_200_OK)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data)

    def patch(self, request):
        user = request.user
        allowed_fields = ("first_name", "last_name", "coastal_hub")
        for field in allowed_fields:
            if field in request.data:
                setattr(user, field, request.data[field])
        if "whatsapp_number" in request.data or "phone_number" in request.data:
            raw_whatsapp = (
                request.data.get("whatsapp_number")
                or request.data.get("phone_number")
                or ""
            ).strip()
            try:
                user.phone_number = normalize_whatsapp_number(raw_whatsapp)
            except DjangoValidationError as exc:
                return Response({"whatsapp_number": exc.message}, status=status.HTTP_400_BAD_REQUEST)
        user.save()
        return Response(UserSerializer(user).data)


class KYCSubmitDetailView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        return Response(_build_kyc_summary(request.user))

    def post(self, request):
        user = request.user
        if not user.is_provider:
            return Response(
                {
                    "detail": (
                        "Only Boat Captains and Tour Guides are required to upload KYC documents. "
                        "Tourist accounts use standard signup and login."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        data = request.data
        profile = getattr(user, "provider_profile", None)
        changed = False

        if "national_id_or_passport" in data:
            user.national_id_or_passport = str(data.get("national_id_or_passport") or "").strip()
            changed = True

        if profile:
            for field in (
                "kma_certificate_number",
                "guiding_license",
                "vessel_registration",
                "bmu_endorsement_ref",
            ):
                if field in data:
                    setattr(profile, field, str(data.get(field) or "").strip())
                    changed = True

        # Map file uploads either by dedicated field names or generic (doc_type + file)
        uploads_to_process = []
        for field_name, doc_type in UPLOAD_FIELD_TO_DOCTYPE.items():
            if field_name in request.FILES:
                doc_num = ""
                if doc_type == KYCDocument.DocType.NATIONAL_ID_PASSPORT:
                    doc_num = data.get("national_id_or_passport", user.national_id_or_passport)
                elif doc_type == KYCDocument.DocType.KMA_CAPTAIN_CERT and profile:
                    doc_num = data.get("kma_certificate_number", profile.kma_certificate_number)
                elif doc_type == KYCDocument.DocType.TRA_GUIDE_LICENSE and profile:
                    doc_num = data.get("guiding_license", profile.guiding_license)
                elif doc_type == KYCDocument.DocType.BMU_ENDORSEMENT and profile:
                    doc_num = data.get("bmu_endorsement_ref", profile.bmu_endorsement_ref)
                uploads_to_process.append((doc_type, request.FILES[field_name], doc_num))

        if "file" in request.FILES:
            doc_type = str(data.get("doc_type") or "").strip()
            valid_types = {choice[0] for choice in KYCDocument.DocType.choices}
            if doc_type not in valid_types:
                return Response(
                    {"detail": f"Invalid doc_type. Choose from: {', '.join(sorted(valid_types))}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            doc_num = str(data.get("document_number") or "").strip()
            uploads_to_process.append((doc_type, request.FILES["file"], doc_num))

        if not changed and not uploads_to_process:
            return Response(
                {
                    "detail": (
                        "Provide KYC identity/license numbers and/or files "
                        "(national_id_document, kma_captain_certificate, tra_license_document, "
                        "bmu_endorsement_document, or doc_type + file)."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        for doc_type, uploaded_file, doc_num in uploads_to_process:
            try:
                validate_and_store_kyc_file(user, doc_type, uploaded_file, doc_num)
                changed = True
            except DjangoValidationError as exc:
                return Response(
                    {"detail": exc.message, "doc_type": doc_type},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if profile:
            profile.save()

        if changed:
            user.kyc_status = User.KYCStatus.PENDING_REVIEW
            user.kyc_rejection_reason = ""
            user.kyc_submitted_at = timezone.now()
            user.save(
                update_fields=[
                    "national_id_or_passport",
                    "kyc_status",
                    "kyc_rejection_reason",
                    "kyc_submitted_at",
                ]
            )

        return Response(_build_kyc_summary(user), status=status.HTTP_200_OK)


class KYCDocumentDownloadView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id, doc_type):
        if request.user.id != user_id and not request.user.is_admin_role:
            return Response(
                {"detail": "You do not have permission to access this KYC document."},
                status=status.HTTP_403_FORBIDDEN,
            )

        doc = KYCDocument.objects.filter(user_id=user_id, doc_type=doc_type).first()
        if not doc:
            return Response({"detail": "KYC document not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            file_path = resolve_confined_kyc_path(doc.file_path)
        except DjangoValidationError:
            return Response({"detail": "Invalid document path."}, status=status.HTTP_400_BAD_REQUEST)

        if not file_path.exists() or not file_path.is_file():
            return Response({"detail": "KYC document file missing from storage."}, status=status.HTTP_404_NOT_FOUND)

        safe_name = doc.original_filename.replace('"', "").replace("\r", "").replace("\n", "")
        response = FileResponse(open(file_path, "rb"), content_type=doc.content_type)
        response["Content-Disposition"] = f'inline; filename="{safe_name}"'
        response["X-Content-Type-Options"] = "nosniff"
        return response


class AdminBootstrapStatusView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        has_admin = User.objects.filter(role=User.Role.ADMIN).exists()
        passcode_required = bool(settings.PWANIECO_ADMIN_PASSCODE)
        return Response(
            {
                "admin_claimed": has_admin,
                "passcode_configured": passcode_required,
            }
        )


class AdminBootstrapView(APIView):
    """
    Allows claiming the first Administrator account when no ADMIN exists yet,
    or authenticating via PWANIECO_ADMIN_PASSCODE when configured.
    """
    permission_classes = [AllowAny]

    @transaction.atomic
    def post(self, request):
        serializer = AdminBootstrapSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        configured_passcode = settings.PWANIECO_ADMIN_PASSCODE
        if not configured_passcode:
            return Response(
                {"detail": "Administrator bootstrap is disabled until PWANIECO_ADMIN_PASSCODE is configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        AdminBootstrapLock.objects.select_for_update().get(pk=1)
        admin_exists = User.objects.filter(role=User.Role.ADMIN).exists()
        if admin_exists:
            return Response(
                {"detail": "Administrator account has already been claimed. Please sign in."},
                status=status.HTTP_403_FORBIDDEN,
            )

        provided = data.get("passcode") or ""
        if not secrets.compare_digest(provided, configured_passcode):
            return Response(
                {"detail": "Invalid administrator passcode."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if User.objects.filter(username__iexact=data["username"]).exists():
            return Response(
                {"detail": "Username already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = User.objects.create_user(
            username=data["username"],
            email=data["email"],
            password=data["password"],
            role=User.Role.ADMIN,
            is_verified=True,
            kyc_status=User.KYCStatus.VERIFIED,
            is_staff=True,
            coastal_hub="MOMBASA",
            phone_number="+254700000000",
        )
        return Response(
            {
                "user": UserSerializer(user).data,
                "tokens": _tokens_for_user(user),
            },
            status=status.HTTP_201_CREATED,
        )


class AdminUserListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        users = User.objects.prefetch_related("kyc_documents").select_related("provider_profile").order_by("-created_at")
        role_filter = request.query_params.get("role")
        kyc_filter = request.query_params.get("kyc_status")
        if role_filter:
            users = users.filter(role=role_filter)
        if kyc_filter:
            users = users.filter(kyc_status=kyc_filter)
        return Response(UserSerializer(users, many=True).data)


class AdminVerificationAuditListView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        records = AdminVerificationAudit.objects.select_related("admin", "provider").all()[:50]
        return Response([
            {
                "id": item.id,
                "admin_username": item.admin_username,
                "provider_username": item.provider_username,
                "provider_role": item.provider_role,
                "decision": item.decision,
                "previous_kyc_status": item.previous_kyc_status,
                "new_kyc_status": item.new_kyc_status,
                "reason": item.reason,
                "created_at": item.created_at,
            }
            for item in records
        ])


class AdminVerifyUserView(APIView):
    permission_classes = [IsAdminRole]

    @transaction.atomic
    def patch(self, request, user_id):
        try:
            target = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        previous_kyc_status = target.kyc_status
        requested_kyc_status = str(request.data.get("kyc_status") or "").strip().upper()
        if requested_kyc_status == User.KYCStatus.REJECTED:
            is_verified = False
        else:
            is_verified = bool(request.data.get("is_verified", True))

        force_verify = bool(request.data.get("force_verify", False))
        if not target.is_provider:
            return Response({"detail": "Only provider accounts can be verified here."}, status=status.HTTP_400_BAD_REQUEST)
        if is_verified and request.data.get("safety_gear_certified") is not True:
            return Response({"detail": "Explicit safety gear confirmation is required before verification."}, status=status.HTTP_400_BAD_REQUEST)
        if is_verified and target.is_provider and not force_verify:
            required = required_docs_for_role(target.role)
            uploaded = set(
                KYCDocument.objects.filter(user=target).values_list("doc_type", flat=True)
            )
            missing = [dt for dt in required if dt not in uploaded]
            if missing:
                return Response(
                    {
                        "detail": (
                            "Boat Captains and Tour Guides must upload all required KYC "
                            "documents before verification."
                        ),
                        "missing_documents": missing,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        target.is_verified = is_verified
        if requested_kyc_status in {
            User.KYCStatus.VERIFIED,
            User.KYCStatus.REJECTED,
            User.KYCStatus.PENDING_REVIEW,
        }:
            target.kyc_status = requested_kyc_status
        else:
            target.kyc_status = (
                User.KYCStatus.VERIFIED if is_verified else User.KYCStatus.REJECTED
            )

        if target.kyc_status == User.KYCStatus.REJECTED:
            target.kyc_rejection_reason = str(
                request.data.get("kyc_rejection_reason") or "Documents did not pass verification."
            ).strip()
        else:
            target.kyc_rejection_reason = ""

        target.save(update_fields=["is_verified", "kyc_status", "kyc_rejection_reason"])

        if hasattr(target, "provider_profile"):
            profile = target.provider_profile
            profile.safety_gear_certified = bool(request.data.get("safety_gear_certified", False))
            profile.save(update_fields=["safety_gear_certified"])

        AdminVerificationAudit.objects.create(
            admin=request.user,
            admin_username=request.user.username,
            provider=target,
            provider_username=target.username,
            provider_role=target.role,
            decision=(
                AdminVerificationAudit.Decision.VERIFIED if target.is_verified
                else AdminVerificationAudit.Decision.REJECTED if target.kyc_status == User.KYCStatus.REJECTED
                else AdminVerificationAudit.Decision.PENDING
            ),
            previous_kyc_status=previous_kyc_status,
            new_kyc_status=target.kyc_status,
            reason=target.kyc_rejection_reason,
        )
        return Response(UserSerializer(target).data)
