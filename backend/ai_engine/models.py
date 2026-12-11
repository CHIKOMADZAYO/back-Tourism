from django.db import models
from core.constants import HUB_CHOICES
from marketplace.models import Booking, ProviderProfile


class DemandForecastZone(models.Model):
    class Level(models.TextChoices):
        GREEN = "GREEN", "Balanced Supply (Green)"
        YELLOW = "YELLOW", "Rising Demand (Yellow)"
        RED = "RED", "High Demand / Shortage (Red)"

    coastal_hub = models.CharField(max_length=20, choices=HUB_CHOICES, unique=True)
    demand_level = models.CharField(max_length=10, choices=Level.choices, default=Level.GREEN)
    demand_index = models.FloatField(default=35.0)
    active_boats = models.PositiveIntegerField(default=0)
    active_guides = models.PositiveIntegerField(default=0)
    open_requests = models.PositiveIntegerField(default=0)
    predicted_next_7d_bookings = models.PositiveIntegerField(default=0)
    shortage_flag = models.BooleanField(default=False)
    ai_recommendation = models.TextField(blank=True)
    model_used = models.CharField(max_length=120, default="local_coastal_ml_fallback")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.coastal_hub}: {self.demand_level} ({self.demand_index:.1f})"


class AIDispatchProposal(models.Model):
    class Status(models.TextChoices):
        PENDING_PROVIDER = "PENDING_PROVIDER", "Pending Provider Acceptance"
        ACCEPTED = "ACCEPTED", "Accepted by Provider"
        DECLINED = "DECLINED", "Declined by Provider"
        EXPIRED = "EXPIRED", "Superseded / Expired"

    booking = models.ForeignKey(
        Booking,
        on_delete=models.CASCADE,
        related_name="ai_dispatches",
    )
    candidate_provider = models.ForeignKey(
        ProviderProfile,
        on_delete=models.CASCADE,
        related_name="dispatch_proposals",
    )
    distance_km = models.FloatField(default=0.0)
    optimization_score = models.FloatField(default=0.0)
    ortools_objective_val = models.FloatField(default=0.0)
    hf_rationale = models.TextField(blank=True)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.PENDING_PROVIDER,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"Dispatch #{self.id} -> {self.candidate_provider.user.username} ({self.status})"


class AIShortageAlert(models.Model):
    class Severity(models.TextChoices):
        MEDIUM = "MEDIUM", "Medium"
        HIGH = "HIGH", "High"
        CRITICAL = "CRITICAL", "Critical"

    coastal_hub = models.CharField(max_length=20, choices=HUB_CHOICES)
    resource_type = models.CharField(max_length=24)  # BOAT_CAPTAIN or TOUR_GUIDE
    severity = models.CharField(max_length=16, choices=Severity.choices, default=Severity.HIGH)
    message = models.TextField()
    suggested_source_hub = models.CharField(max_length=20, choices=HUB_CHOICES, blank=True)
    is_resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
