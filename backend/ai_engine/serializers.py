from rest_framework import serializers
from core.constants import COASTAL_HUBS
from .models import AIDispatchProposal, AIShortageAlert, DemandForecastZone


class DemandForecastZoneSerializer(serializers.ModelSerializer):
    hub_name = serializers.SerializerMethodField()
    lat = serializers.SerializerMethodField()
    lng = serializers.SerializerMethodField()

    class Meta:
        model = DemandForecastZone
        fields = [
            "id",
            "coastal_hub",
            "hub_name",
            "lat",
            "lng",
            "demand_level",
            "demand_index",
            "active_boats",
            "active_guides",
            "open_requests",
            "predicted_next_7d_bookings",
            "shortage_flag",
            "ai_recommendation",
            "model_used",
            "updated_at",
        ]

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)

    def get_lat(self, obj) -> float:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("lat", -4.0435)

    def get_lng(self, obj) -> float:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("lng", 39.6682)


class AIDispatchProposalSerializer(serializers.ModelSerializer):
    booking_ref = serializers.CharField(source="booking.booking_ref", read_only=True)
    experience_title = serializers.CharField(source="booking.experience.title", read_only=True)
    booking_hub = serializers.CharField(source="booking.experience.coastal_hub", read_only=True)
    scheduled_date = serializers.DateField(source="booking.scheduled_date", read_only=True)
    guest_count = serializers.IntegerField(source="booking.guest_count", read_only=True)
    total_amount_kes = serializers.DecimalField(
        source="booking.total_amount_kes", max_digits=10, decimal_places=2, read_only=True
    )
    provider_name = serializers.SerializerMethodField()
    provider_hub = serializers.CharField(source="candidate_provider.coastal_hub", read_only=True)
    provider_type = serializers.CharField(source="candidate_provider.provider_type", read_only=True)

    class Meta:
        model = AIDispatchProposal
        fields = [
            "id",
            "booking",
            "booking_ref",
            "experience_title",
            "booking_hub",
            "scheduled_date",
            "guest_count",
            "total_amount_kes",
            "candidate_provider",
            "provider_name",
            "provider_hub",
            "provider_type",
            "distance_km",
            "optimization_score",
            "ortools_objective_val",
            "hf_rationale",
            "status",
            "created_at",
            "responded_at",
        ]

    def get_provider_name(self, obj) -> str:
        u = obj.candidate_provider.user
        full = f"{u.first_name} {u.last_name}".strip()
        return full or u.username


class AIShortageAlertSerializer(serializers.ModelSerializer):
    hub_name = serializers.SerializerMethodField()
    suggested_source_name = serializers.SerializerMethodField()

    class Meta:
        model = AIShortageAlert
        fields = [
            "id",
            "coastal_hub",
            "hub_name",
            "resource_type",
            "severity",
            "message",
            "suggested_source_hub",
            "suggested_source_name",
            "is_resolved",
            "created_at",
        ]

    def get_hub_name(self, obj) -> str:
        return COASTAL_HUBS.get(obj.coastal_hub, {}).get("name", obj.coastal_hub)

    def get_suggested_source_name(self, obj) -> str:
        if not obj.suggested_source_hub:
            return ""
        return COASTAL_HUBS.get(obj.suggested_source_hub, {}).get(
            "name", obj.suggested_source_hub
        )
