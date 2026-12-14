import uuid
from decimal import Decimal
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from core.constants import HUB_CHOICES


class ProviderProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="provider_profile",
    )
    provider_type = models.CharField(max_length=20)  # TOUR_GUIDE or BOAT_CAPTAIN
    coastal_hub = models.CharField(max_length=20, choices=HUB_CHOICES, default="DIANI")
    latitude = models.FloatField(default=-4.2798)
    longitude = models.FloatField(default=39.5947)
    vessel_name = models.CharField(max_length=120, blank=True)
    vessel_registration = models.CharField(max_length=80, blank=True)
    guiding_license = models.CharField(max_length=80, blank=True)
    kma_certificate_number = models.CharField(
        max_length=80,
        blank=True,
        help_text="Kenya Maritime Authority (KMA) Captain Certificate number",
    )
    bmu_endorsement_ref = models.CharField(
        max_length=100,
        blank=True,
        help_text="Beach Management Unit (BMU) endorsement reference",
    )
    safety_gear_certified = models.BooleanField(default=False)
    safety_score = models.FloatField(
        default=4.6,
        validators=[MinValueValidator(1.0), MaxValueValidator(5.0)],
    )
    max_capacity = models.PositiveIntegerField(default=8)
    is_available = models.BooleanField(default=True)
    bmu_name = models.CharField(max_length=140, blank=True)
    cfa_name = models.CharField(max_length=140, blank=True)
    bio = models.TextField(blank=True)
    profile_photo = models.FileField(upload_to="provider_photos/", blank=True, null=True)
    rating_avg = models.FloatField(default=4.8)
    completed_trips = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user.username} ({self.provider_type} @ {self.coastal_hub})"


class Experience(models.Model):
    class Category(models.TextChoices):
        BOAT_CHARTER = "BOAT_CHARTER", "Boat Charter"
        GUIDED_TOUR = "GUIDED_TOUR", "Guided Eco-Tour"
        REEF_SNORKEL = "REEF_SNORKEL", "Coral Reef Snorkel"
        MANGROVE_ECO = "MANGROVE_ECO", "Mangrove Canoe Trail"

    provider = models.ForeignKey(
        ProviderProfile,
        on_delete=models.CASCADE,
        related_name="experiences",
    )
    title = models.CharField(max_length=160)
    category = models.CharField(max_length=24, choices=Category.choices)
    coastal_hub = models.CharField(max_length=20, choices=HUB_CHOICES)
    description = models.TextField()
    price_kes = models.DecimalField(max_digits=10, decimal_places=2)
    duration_hours = models.FloatField(default=3.0)
    max_guests = models.PositiveIntegerField(default=8)
    eco_daily_limit = models.PositiveIntegerField(
        default=16,
        help_text="Marine/mangrove carrying capacity limit per day.",
    )
    current_daily_bookings = models.PositiveIntegerField(default=0)
    jetty_meeting_point = models.CharField(max_length=160)
    safety_gear_included = models.CharField(
        max_length=240,
        default="Life jackets, reef-safe briefing, VHF marine radio, first-aid kit",
    )
    image_url = models.CharField(max_length=280, blank=True)
    is_active = models.BooleanField(default=True)
    is_approved_by_admin = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def seats_remaining(self) -> int:
        return max(0, self.eco_daily_limit - self.current_daily_bookings)

    @property
    def is_bookable_in_location(self) -> bool:
        return (
            self.is_active
            and self.is_approved_by_admin
            and self.provider.is_available
            and self.seats_remaining > 0
        )

    def __str__(self) -> str:
        return f"{self.title} ({self.coastal_hub})"


def _gen_booking_ref() -> str:
    return f"PWE-{uuid.uuid4().hex[:6].upper()}"


class Booking(models.Model):
    class Status(models.TextChoices):
        PENDING_PROVIDER = "PENDING_PROVIDER", "Pending Provider Review"
        REJECTED_TRIGGER_AI = "REJECTED_TRIGGER_AI", "Provider Unavailable (AI Re-Routing)"
        AI_DISPATCHED = "AI_DISPATCHED", "AI Match Dispatched"
        APPROVED_AWAITING_PAYMENT = "APPROVED_AWAITING_PAYMENT", "Approved — Pay via M-Pesa"
        CONFIRMED = "CONFIRMED", "Confirmed — WhatsApp Unlocked"
        CHECKED_IN = "CHECKED_IN", "QR Checked In"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    booking_ref = models.CharField(max_length=16, unique=True, default=_gen_booking_ref)
    tourist = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tourist_bookings",
    )
    experience = models.ForeignKey(
        Experience,
        on_delete=models.CASCADE,
        related_name="bookings",
    )
    assigned_provider = models.ForeignKey(
        ProviderProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_bookings",
    )
    scheduled_date = models.DateField()
    time_slot = models.CharField(max_length=40, default="08:30 EAT (Morning Tide)")
    guest_count = models.PositiveIntegerField(default=2)
    total_amount_kes = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.PENDING_PROVIDER,
    )
    is_ai_allocated = models.BooleanField(default=False)
    qr_checkin_code = models.CharField(max_length=64, blank=True)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    special_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.booking_ref} ({self.status})"


class MPesaPayment(models.Model):
    class Stage(models.TextChoices):
        DEPOSIT = "DEPOSIT", "Booking deposit"
        BALANCE = "BALANCE", "Remaining balance"

    class Status(models.TextChoices):
        INITIATED = "INITIATED", "STK Push Initiated"
        SUCCESS = "SUCCESS", "Payment Successful"
        FAILED = "FAILED", "Payment Failed"

    booking = models.OneToOneField(
        Booking,
        on_delete=models.CASCADE,
        related_name="mpesa_payments",
    )
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.DEPOSIT)
    phone_number = models.CharField(max_length=24)
    amount_kes = models.DecimalField(max_digits=10, decimal_places=2)
    merchant_request_id = models.CharField(max_length=64)
    checkout_request_id = models.CharField(max_length=64)
    mpesa_receipt = models.CharField(max_length=32, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.INITIATED)
    failure_reason = models.CharField(max_length=200, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class RevenueSplit(models.Model):
    payment = models.OneToOneField(
        MPesaPayment,
        on_delete=models.CASCADE,
        related_name="revenue_split",
    )
    provider_share_kes = models.DecimalField(max_digits=10, decimal_places=2)
    bmu_conservation_kes = models.DecimalField(max_digits=10, decimal_places=2)
    cfa_community_kes = models.DecimalField(max_digits=10, decimal_places=2)
    platform_fee_kes = models.DecimalField(max_digits=10, decimal_places=2)
    bmu_recipient = models.CharField(max_length=140)
    cfa_recipient = models.CharField(max_length=140)
    settled_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def create_for_payment(cls, payment: MPesaPayment):
        total = payment.amount_kes
        split = settings.REVENUE_SPLIT
        provider_share = (total * Decimal(str(split["provider_percent"])) / Decimal("100")).quantize(Decimal("0.01"))
        bmu_share = (total * Decimal(str(split["bmu_percent"])) / Decimal("100")).quantize(Decimal("0.01"))
        cfa_share = (total * Decimal(str(split["cfa_percent"])) / Decimal("100")).quantize(Decimal("0.01"))
        platform_fee = total - provider_share - bmu_share - cfa_share
        provider = payment.booking.assigned_provider or payment.booking.experience.provider
        return cls.objects.create(
            payment=payment,
            provider_share_kes=provider_share,
            bmu_conservation_kes=bmu_share,
            cfa_community_kes=cfa_share,
            platform_fee_kes=platform_fee,
            bmu_recipient=provider.bmu_name or f"{provider.coastal_hub} BMU",
            cfa_recipient=provider.cfa_name or f"{provider.coastal_hub} CFA",
        )


class WhatsAppCoordination(models.Model):
    booking = models.OneToOneField(
        Booking,
        on_delete=models.CASCADE,
        related_name="whatsapp_coordination",
    )
    unlocked = models.BooleanField(default=False)
    jetty_pin = models.CharField(max_length=160)
    tide_adjusted_time = models.CharField(max_length=120)
    safety_gear_checklist = models.TextField()
    ai_briefing_note = models.TextField(blank=True)
    unlocked_at = models.DateTimeField(null=True, blank=True)


class Review(models.Model):
    booking = models.OneToOneField(
        Booking,
        on_delete=models.CASCADE,
        related_name="review",
    )
    tourist = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reviews_given",
    )
    provider = models.ForeignKey(
        ProviderProfile,
        on_delete=models.CASCADE,
        related_name="reviews",
    )
    rating = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ComplaintReport(models.Model):
    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        INVESTIGATING = "INVESTIGATING", "Investigating"
        RESOLVED = "RESOLVED", "Resolved"

    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="complaints",
    )
    booking = models.ForeignKey(
        Booking,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="complaints",
    )
    subject = models.CharField(max_length=160)
    description = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    admin_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
