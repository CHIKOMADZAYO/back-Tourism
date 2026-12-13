import re
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from .constants import HUB_CHOICES


def normalize_whatsapp_number(raw: str) -> str:
    """
    Validates and normalizes an international WhatsApp phone number to E.164 (+<country><number>).
    Accepts any country code (e.g. +447700900123, +1 (415) 555-2671, 00491711234567)
    as well as Kenyan local 07XXXXXXXX / 01XXXXXXXX formats.
    """
    cleaned = re.sub(r"[\s\-().]", "", (raw or "").strip())
    if not cleaned:
        raise ValidationError(
            "Enter a valid WhatsApp number with country code (e.g. +447700900123, +14155552671, +254712345678)."
        )

    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]

    if cleaned.startswith("+"):
        digits = re.sub(r"\D", "", cleaned[1:])
        if len(digits) < 8 or len(digits) > 15 or digits.startswith("0"):
            raise ValidationError(
                "Enter a valid international WhatsApp number with country code (e.g. +447700900123, +14155552671, +254712345678)."
            )
        return f"+{digits}"

    digits = re.sub(r"\D", "", cleaned)
    # Kenyan local 07XXXXXXXX / 01XXXXXXXX shorthand
    if len(digits) == 10 and (digits.startswith("07") or digits.startswith("01")):
        return f"+254{digits[1:]}"

    if digits.startswith("0"):
        raise ValidationError(
            "Please include your country code (e.g. +447700900123, +14155552671, or +254712345678) so WhatsApp works internationally."
        )

    if len(digits) < 8 or len(digits) > 15:
        raise ValidationError(
            "Enter a valid international WhatsApp number with country code (e.g. +447700900123, +14155552671, +254712345678)."
        )
    return f"+{digits}"


class User(AbstractUser):
    class Role(models.TextChoices):
        TOURIST = "TOURIST", "Tourist"
        TOUR_GUIDE = "TOUR_GUIDE", "Tour Guide"
        BOAT_CAPTAIN = "BOAT_CAPTAIN", "Boat Captain"
        ADMIN = "ADMIN", "Administrator"

    class KYCStatus(models.TextChoices):
        NOT_REQUIRED = "NOT_REQUIRED", "Not Required"
        NOT_SUBMITTED = "NOT_SUBMITTED", "Not Submitted"
        PENDING_REVIEW = "PENDING_REVIEW", "Pending Admin Review"
        VERIFIED = "VERIFIED", "Verified"
        REJECTED = "REJECTED", "Rejected"

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.TOURIST,
    )
    phone_number = models.CharField(
        max_length=24,
        blank=True,
        help_text="International WhatsApp number in E.164 format (e.g. +447700900123, +14155552671, +254712345678)",
    )
    coastal_hub = models.CharField(
        max_length=20,
        choices=HUB_CHOICES,
        default="DIANI",
    )
    is_verified = models.BooleanField(
        default=False,
        help_text="Verified by PwaniEco Administrator (required for Tour Guides & Boat Captains).",
    )
    national_id_or_passport = models.CharField(
        max_length=64,
        blank=True,
        help_text="Kenyan National ID or Passport number (required for Captains & Tour Guides)",
    )
    kyc_status = models.CharField(
        max_length=20,
        choices=KYCStatus.choices,
        default=KYCStatus.NOT_SUBMITTED,
    )
    kyc_rejection_reason = models.TextField(blank=True)
    kyc_submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_provider(self) -> bool:
        return self.role in (self.Role.TOUR_GUIDE, self.Role.BOAT_CAPTAIN)

    @property
    def is_admin_role(self) -> bool:
        return self.role == self.Role.ADMIN or self.is_superuser

    def clean_whatsapp_digits(self) -> str:
        digits = re.sub(r"\D", "", self.phone_number or "")
        if digits.startswith("00"):
            digits = digits[2:]
        elif len(digits) == 10 and (digits.startswith("07") or digits.startswith("01")):
            digits = "254" + digits[1:]
        return digits

    def __str__(self) -> str:
        return f"{self.username} ({self.role})"


class KYCDocument(models.Model):
    class DocType(models.TextChoices):
        NATIONAL_ID_PASSPORT = "NATIONAL_ID_PASSPORT", "National ID / Passport"
        KMA_CAPTAIN_CERT = "KMA_CAPTAIN_CERT", "KMA Captain Certificate"
        TRA_GUIDE_LICENSE = "TRA_GUIDE_LICENSE", "TRA Guide License"
        BMU_ENDORSEMENT = "BMU_ENDORSEMENT", "BMU Endorsement"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="kyc_documents",
    )
    doc_type = models.CharField(max_length=32, choices=DocType.choices)
    document_number = models.CharField(max_length=100, blank=True)
    file_path = models.CharField(max_length=255)
    original_filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)
    file_size = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "doc_type")
        ordering = ["doc_type"]

    def __str__(self) -> str:
        return f"{self.user.username} - {self.doc_type}"


class AdminVerificationAudit(models.Model):
    class Decision(models.TextChoices):
        VERIFIED = "VERIFIED", "Verified"
        REJECTED = "REJECTED", "Rejected"
        PENDING = "PENDING", "Returned to pending"

    admin = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="verification_audit_actions")
    admin_username = models.CharField(max_length=150)
    provider = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="verification_audit_events")
    provider_username = models.CharField(max_length=150)
    provider_role = models.CharField(max_length=20)
    decision = models.CharField(max_length=20, choices=Decision.choices)
    previous_kyc_status = models.CharField(max_length=20)
    new_kyc_status = models.CharField(max_length=20)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.admin_username} {self.decision.lower()} {self.provider_username}"


class AdminBootstrapLock(models.Model):
    """Singleton database row used to serialize first-admin claims across workers."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
