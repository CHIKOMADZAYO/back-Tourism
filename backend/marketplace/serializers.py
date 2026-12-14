from urllib.parse import quote
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from rest_framework import serializers
from core.constants import COASTAL_HUBS
from .models import (
    Booking,
    ComplaintReport,
    Experience,
    MPesaPayment,
    ProviderProfile,
    RevenueSplit,
    Review,
    WhatsAppCoordination,
)


def _provider_photo_url(profile, request):
    if not profile.profile_photo:
        return ""
    url = f"/api/providers/{profile.id}/photo/?v={int(profile.updated_at.timestamp())}"
    return request.build_absolute_uri(url) if request else url


class ProviderProfileSerializer(serializers.ModelSerializer):
    profile_photo_url = serializers.SerializerMethodField()
    username = serializers.CharField(source="user.username", read_only=True)
    full_name = serializers.SerializerMethodField()
    is_verified = serializers.BooleanField(source="user.is_verified", read_only=True)
    kyc_status = serializers.CharField(source="user.kyc_status", read_only=True)
    hub_name = serializers.SerializerMethodField()

    class Meta:
        model = ProviderProfile
        fields = [
            "id",
            "user",
            "username",
            "full_name",
            "is_verified",
            "kyc_status",
            "provider_type",
            "coastal_hub",
            "hub_name",
            "latitude",
            "longitude",
            "vessel_name",
            "vessel_registration",
            "guiding_license",
            "kma_certificate_number",
            "bmu_endorsement_ref",
            "safety_gear_certified",
            "safety_score",
            "max_capacity",
            "is_available",
            "bmu_name",
            "cfa_name",
            "bio",
            "profile_photo_url",
            "rating_avg",
            "completed_trips",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "user",
            "provider_type",
            "safety_gear_certified",
            "safety_score",
            "rating_avg",
            "completed_trips",
        ]

    def get_profile_photo_url(self, obj) -> str:
        return _provider_photo_url(obj, self.context.get("request"))

    def get_full_name(self, obj) -> str:
        full = f"{obj.user.first_name} {obj.user.last_name}".strip()
        return full or obj.user.username

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)


class PublicProviderProfileSerializer(serializers.ModelSerializer):
    profile_photo_url = serializers.SerializerMethodField()
    username = serializers.CharField(source="user.username", read_only=True)
    full_name = serializers.SerializerMethodField()
    hub_name = serializers.SerializerMethodField()

    class Meta:
        model = ProviderProfile
        fields = [
            "id", "username", "full_name", "provider_type", "coastal_hub", "hub_name",
            "latitude", "longitude", "vessel_name", "safety_score", "max_capacity",
            "is_available", "bmu_name", "cfa_name", "bio", "profile_photo_url", "rating_avg", "completed_trips",
        ]

    def get_profile_photo_url(self, obj) -> str:
        return _provider_photo_url(obj, self.context.get("request"))

    def get_full_name(self, obj) -> str:
        full = f"{obj.user.first_name} {obj.user.last_name}".strip()
        return full or obj.user.username

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)


class ExperienceSerializer(serializers.ModelSerializer):
    provider_name = serializers.SerializerMethodField()
    provider_photo_url = serializers.SerializerMethodField()
    provider_type = serializers.CharField(source="provider.provider_type", read_only=True)
    provider_verified = serializers.BooleanField(source="provider.user.is_verified", read_only=True)
    provider_rating = serializers.FloatField(source="provider.rating_avg", read_only=True)
    provider_available = serializers.BooleanField(source="provider.is_available", read_only=True)
    vessel_name = serializers.CharField(source="provider.vessel_name", read_only=True)
    bmu_name = serializers.CharField(source="provider.bmu_name", read_only=True)
    cfa_name = serializers.CharField(source="provider.cfa_name", read_only=True)
    hub_name = serializers.SerializerMethodField()
    seats_remaining = serializers.IntegerField(read_only=True)
    is_bookable_in_location = serializers.BooleanField(read_only=True)

    class Meta:
        model = Experience
        fields = [
            "id",
            "provider",
            "provider_name",
            "provider_photo_url",
            "provider_type",
            "provider_verified",
            "provider_rating",
            "provider_available",
            "vessel_name",
            "bmu_name",
            "cfa_name",
            "title",
            "category",
            "coastal_hub",
            "hub_name",
            "description",
            "price_kes",
            "duration_hours",
            "max_guests",
            "eco_daily_limit",
            "current_daily_bookings",
            "seats_remaining",
            "is_bookable_in_location",
            "jetty_meeting_point",
            "safety_gear_included",
            "image_url",
            "is_active",
            "is_approved_by_admin",
            "created_at",
        ]
        read_only_fields = ["id", "provider", "current_daily_bookings", "is_approved_by_admin", "created_at"]

    def get_provider_photo_url(self, obj) -> str:
        return _provider_photo_url(obj.provider, self.context.get("request"))

    def get_provider_name(self, obj) -> str:
        full = f"{obj.provider.user.first_name} {obj.provider.user.last_name}".strip()
        return full or obj.provider.user.username

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)


class RevenueSplitSerializer(serializers.ModelSerializer):
    class Meta:
        model = RevenueSplit
        fields = [
            "provider_share_kes",
            "bmu_conservation_kes",
            "cfa_community_kes",
            "platform_fee_kes",
            "bmu_recipient",
            "cfa_recipient",
            "settled_at",
        ]


class MPesaPaymentSerializer(serializers.ModelSerializer):
    revenue_split = RevenueSplitSerializer(read_only=True)

    class Meta:
        model = MPesaPayment
        fields = [
            "id",
            "stage",
            "phone_number",
            "amount_kes",
            "merchant_request_id",
            "checkout_request_id",
            "mpesa_receipt",
            "status",
            "failure_reason",
            "paid_at",
            "revenue_split",
        ]


class WhatsAppCoordinationSerializer(serializers.ModelSerializer):
    wa_me_url = serializers.SerializerMethodField()
    counterparty_name = serializers.SerializerMethodField()
    counterparty_phone = serializers.SerializerMethodField()

    class Meta:
        model = WhatsAppCoordination
        fields = [
            "unlocked",
            "jetty_pin",
            "tide_adjusted_time",
            "safety_gear_checklist",
            "ai_briefing_note",
            "unlocked_at",
            "wa_me_url",
            "counterparty_name",
            "counterparty_phone",
        ]

    def _counterparty(self, obj):
        request = self.context.get("request")
        booking = obj.booking
        provider_user = (
            booking.assigned_provider.user
            if booking.assigned_provider
            else booking.experience.provider.user
        )
        if request and request.user == booking.tourist:
            return provider_user
        return booking.tourist

    def get_counterparty_name(self, obj) -> str:
        if not obj.unlocked:
            return "Locked until M-Pesa confirmation"
        cp = self._counterparty(obj)
        full = f"{cp.first_name} {cp.last_name}".strip()
        return full or cp.username

    def get_counterparty_phone(self, obj) -> str:
        if not obj.unlocked:
            return ""
        return self._counterparty(obj).phone_number

    def get_wa_me_url(self, obj) -> str:
        if not obj.unlocked:
            return ""
        cp = self._counterparty(obj)
        digits = cp.clean_whatsapp_digits()
        if not digits:
            return ""
        booking = obj.booking
        msg = (
            f"Jambo! PwaniEco Booking {booking.booking_ref} confirmed for "
            f"{booking.experience.title} on {booking.scheduled_date} ({obj.tide_adjusted_time}). "
            f"Meeting Jetty: {obj.jetty_pin}. Gear: {obj.safety_gear_checklist}."
        )
        return f"https://wa.me/{digits}?text={quote(msg)}"


class ReviewSerializer(serializers.ModelSerializer):
    tourist_username = serializers.CharField(source="tourist.username", read_only=True)

    class Meta:
        model = Review
        fields = ["id", "booking", "tourist_username", "rating", "comment", "created_at"]
        read_only_fields = ["id", "booking", "tourist_username", "created_at"]


class BookingSerializer(serializers.ModelSerializer):
    tourist_username = serializers.CharField(source="tourist.username", read_only=True)
    experience_title = serializers.CharField(source="experience.title", read_only=True)
    coastal_hub = serializers.CharField(source="experience.coastal_hub", read_only=True)
    assigned_provider_name = serializers.SerializerMethodField()
    mpesa_payments = MPesaPaymentSerializer(many=True, read_only=True)
    deposit_due_kes = serializers.SerializerMethodField()
    paid_total_kes = serializers.SerializerMethodField()
    balance_due_kes = serializers.SerializerMethodField()
    whatsapp_coordination = WhatsAppCoordinationSerializer(read_only=True)
    review = ReviewSerializer(read_only=True)

    class Meta:
        model = Booking
        fields = [
            "id",
            "booking_ref",
            "tourist",
            "tourist_username",
            "experience",
            "experience_title",
            "coastal_hub",
            "assigned_provider",
            "assigned_provider_name",
            "scheduled_date",
            "time_slot",
            "guest_count",
            "total_amount_kes",
            "status",
            "is_ai_allocated",
            "qr_checkin_code",
            "checked_in_at",
            "special_notes",
            "mpesa_payments",
            "deposit_due_kes",
            "paid_total_kes",
            "balance_due_kes",
            "whatsapp_coordination",
            "review",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "booking_ref",
            "tourist",
            "total_amount_kes",
            "status",
            "is_ai_allocated",
            "qr_checkin_code",
            "checked_in_at",
            "created_at",
        ]

    def get_assigned_provider_name(self, obj) -> str:
        prov = obj.assigned_provider or obj.experience.provider
        full = f"{prov.user.first_name} {prov.user.last_name}".strip()
        return full or prov.user.username

    def get_deposit_due_kes(self, obj) -> float:
        percent = max(1, min(99, int(getattr(settings, "BOOKING_DEPOSIT_PERCENT", 20))))
        amount = min(obj.total_amount_kes, max(Decimal("0.01"), (obj.total_amount_kes * Decimal(percent) / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
        return float(amount)

    def get_paid_total_kes(self, obj) -> float:
        payments = getattr(obj, "mpesa_payments", None)
        if payments is None:
            return 0.0
        return float(sum((p.amount_kes for p in payments.all() if p.status == MPesaPayment.Status.SUCCESS), Decimal("0.00")))

    def get_balance_due_kes(self, obj) -> float:
        return max(0.0, float(obj.total_amount_kes) - self.get_paid_total_kes(obj))


class ComplaintReportSerializer(serializers.ModelSerializer):
    reporter_username = serializers.CharField(source="reporter.username", read_only=True)

    class Meta:
        model = ComplaintReport
        fields = [
            "id",
            "reporter",
            "reporter_username",
            "booking",
            "subject",
            "description",
            "status",
            "admin_notes",
            "created_at",
        ]
        read_only_fields = ["id", "reporter", "reporter_username", "created_at"]
