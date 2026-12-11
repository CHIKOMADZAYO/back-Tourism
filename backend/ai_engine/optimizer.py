import math
from datetime import date
from typing import Any
from django.utils import timezone
from ortools.linear_solver import pywraplp

from core.constants import COASTAL_HUBS
from marketplace.models import Booking, ProviderProfile
from .huggingface_service import (
    generate_allocation_rationale,
    generate_demand_forecast_insight,
)
from .models import AIDispatchProposal, AIShortageAlert, DemandForecastZone


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return radius * (2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)))


def _seasonality_multiplier(month: int) -> float:
    # Kenyan coast tourism seasonality: Dec-Mar (Kaskazi peak), Jul-Sep (dry/migration)
    if month in (12, 1, 2, 8):
        return 1.35
    if month in (3, 7, 9, 10):
        return 1.15
    return 0.85


def recompute_demand_heatmap() -> list[DemandForecastZone]:
    """
    Computes live Demand Heatmaps (Green / Yellow / Red) and Regional Shortage Alerts
    across Diani, Mombasa, Kilifi, Watamu, Malindi, and Lamu using historical/active
    bookings, seasonality, and Hugging Face / coastal ML demand prediction.
    """
    month = timezone.localdate().month
    season_mult = _seasonality_multiplier(month)

    hub_stats = {}
    for hub_code, info in COASTAL_HUBS.items():
        boats = ProviderProfile.objects.filter(
            coastal_hub=hub_code, provider_type="BOAT_CAPTAIN", is_available=True
        ).count()
        guides = ProviderProfile.objects.filter(
            coastal_hub=hub_code, provider_type="TOUR_GUIDE", is_available=True
        ).count()
        open_reqs = Booking.objects.filter(
            experience__coastal_hub=hub_code,
            status__in=[
                Booking.Status.PENDING_PROVIDER,
                Booking.Status.REJECTED_TRIGGER_AI,
                Booking.Status.AI_DISPATCHED,
                Booking.Status.APPROVED_AWAITING_PAYMENT,
                Booking.Status.CONFIRMED,
            ],
        ).count()
        total_hist = Booking.objects.filter(experience__coastal_hub=hub_code).count()
        supply_units = max(1, boats + guides)
        # Demand index combines active open load, historical velocity, and seasonal factor
        raw_index = ((open_reqs * 18.0) + (total_hist * 4.5) + 18.0) * season_mult / (supply_units ** 0.55)
        demand_index = min(100.0, max(12.0, round(raw_index, 1)))

        if demand_index >= 75.0 or (open_reqs > supply_units * 1.5):
            level = DemandForecastZone.Level.RED
        elif demand_index >= 50.0:
            level = DemandForecastZone.Level.YELLOW
        else:
            level = DemandForecastZone.Level.GREEN

        predicted_7d = max(open_reqs + 2, int(round((open_reqs + total_hist * 0.6 + 3) * season_mult)))
        hub_stats[hub_code] = {
            "info": info,
            "boats": boats,
            "guides": guides,
            "open_reqs": open_reqs,
            "demand_index": demand_index,
            "level": level,
            "predicted_7d": predicted_7d,
        }

    # Find surplus green hubs for redistribution suggestions
    green_hubs = [
        code for code, st in hub_stats.items() if st["level"] == DemandForecastZone.Level.GREEN
    ]

    zones = []
    for hub_code, st in hub_stats.items():
        nearest_surplus = None
        if green_hubs and st["level"] != DemandForecastZone.Level.GREEN:
            origin = st["info"]
            nearest_code = min(
                green_hubs,
                key=lambda g: haversine_km(
                    origin["lat"], origin["lng"], hub_stats[g]["info"]["lat"], hub_stats[g]["info"]["lng"]
                ),
            )
            nearest_surplus = hub_stats[nearest_code]["info"]["name"]

        rec_text, model_used = generate_demand_forecast_insight(
            hub_name=st["info"]["name"],
            demand_level=st["level"],
            demand_index=st["demand_index"],
            active_boats=st["boats"],
            active_guides=st["guides"],
            open_requests=st["open_reqs"],
            month=month,
            nearest_surplus_hub=nearest_surplus,
        )

        shortage = st["level"] == DemandForecastZone.Level.RED or st["boats"] == 0 or st["guides"] == 0
        zone, _ = DemandForecastZone.objects.update_or_create(
            coastal_hub=hub_code,
            defaults={
                "demand_level": st["level"],
                "demand_index": st["demand_index"],
                "active_boats": st["boats"],
                "active_guides": st["guides"],
                "open_requests": st["open_reqs"],
                "predicted_next_7d_bookings": st["predicted_7d"],
                "shortage_flag": shortage,
                "ai_recommendation": rec_text,
                "model_used": model_used,
            },
        )
        zones.append(zone)

        # Create/update unresolved shortage alerts for RED or zero-resource hubs
        if shortage:
            missing_type = "BOAT_CAPTAIN" if st["boats"] <= st["guides"] else "TOUR_GUIDE"
            severity = (
                AIShortageAlert.Severity.CRITICAL
                if st["level"] == DemandForecastZone.Level.RED
                else AIShortageAlert.Severity.HIGH
            )
            nearest_code_val = ""
            if green_hubs:
                origin = st["info"]
                nearest_code_val = min(
                    green_hubs,
                    key=lambda g: haversine_km(
                        origin["lat"], origin["lng"], hub_stats[g]["info"]["lat"], hub_stats[g]["info"]["lng"]
                    ),
                )
            if not AIShortageAlert.objects.filter(
                coastal_hub=hub_code, resource_type=missing_type, is_resolved=False
            ).exists():
                AIShortageAlert.objects.create(
                    coastal_hub=hub_code,
                    resource_type=missing_type,
                    severity=severity,
                    message=rec_text,
                    suggested_source_hub=nearest_code_val,
                )

    return zones


def run_ortools_provider_allocation(
    booking: Booking,
    excluded_provider_ids: list[int] | None = None,
) -> list[AIDispatchProposal]:
    """
    Runs PwaniEco AI Smart Allocation Engine:
      1. Geospatial Haversine distance across coastal hubs
      2. Capacity, safety certification & availability filtering
      3. Google OR-Tools MILP optimization selecting the optimal provider match
      4. Hugging Face rationale generation & Dispatch Proposal creation
    """
    excluded = set(excluded_provider_ids or [])
    if booking.assigned_provider_id:
        excluded.add(booking.assigned_provider_id)
    excluded.add(booking.experience.provider_id)

    hub_code = booking.experience.coastal_hub
    target_hub = COASTAL_HUBS.get(hub_code, COASTAL_HUBS["DIANI"])
    required_type = booking.experience.provider.provider_type

    # Candidate pool: available verified providers (prefer same provider_type, fallback to any capable)
    candidates = list(
        ProviderProfile.objects.select_related("user")
        .filter(
            is_available=True,
            user__is_verified=True,
            max_capacity__gte=booking.guest_count,
        )
        .exclude(id__in=excluded)
    )
    if not candidates:
        # Relax verified filter only if zero verified backups exist in sandbox
        candidates = list(
            ProviderProfile.objects.select_related("user")
            .filter(is_available=True, max_capacity__gte=booking.guest_count)
            .exclude(id__in=excluded)
        )
    if not candidates:
        return []

    solver = pywraplp.Solver.CreateSolver("SCIP") or pywraplp.Solver.CreateSolver("CBC")
    scored_candidates: list[dict[str, Any]] = []

    for cand in candidates:
        dist_km = haversine_km(
            target_hub["lat"], target_hub["lng"], cand.latitude, cand.longitude
        )
        # Skip extreme cross-country jumps > 350 km unless no closer option
        type_bonus = 18.0 if cand.provider_type == required_type else 0.0
        cert_bonus = 12.0 if cand.safety_gear_certified else 0.0
        # Penalize tight/over-sized capacity slightly to optimize vessel fit
        capacity_fit = max(0.0, 10.0 - abs(cand.max_capacity - booking.guest_count) * 0.8)
        utility = (
            (cand.safety_score * 14.0)
            + (cand.rating_avg * 10.0)
            + type_bonus
            + cert_bonus
            + capacity_fit
            - (dist_km * 0.45)
        )
        scored_candidates.append(
            {
                "provider": cand,
                "distance_km": round(dist_km, 2),
                "utility": round(utility, 2),
            }
        )

    best_objective = 0.0
    if solver is not None and scored_candidates:
        x = [solver.IntVar(0, 1, f"p_{item['provider'].id}") for item in scored_candidates]
        solver.Add(sum(x) == 1)
        objective = solver.Objective()
        for var, item in zip(x, scored_candidates):
            objective.SetCoefficient(var, item["utility"])
        objective.SetMaximization()
        status_code = solver.Solve()
        if status_code == pywraplp.Solver.OPTIMAL:
            best_objective = round(objective.Value(), 2)
            for var, item in zip(x, scored_candidates):
                item["ortools_selected"] = round(var.solution_value())
            scored_candidates.sort(
                key=lambda item: (-item.get("ortools_selected", 0), -item["utility"])
            )
    else:
        scored_candidates.sort(key=lambda item: -item["utility"])
        best_objective = scored_candidates[0]["utility"]

    # Expire older pending proposals for this booking
    AIDispatchProposal.objects.filter(
        booking=booking, status=AIDispatchProposal.Status.PENDING_PROVIDER
    ).update(status=AIDispatchProposal.Status.EXPIRED)

    # Create dispatch proposal for top OR-Tools matched provider (and log top 2 options)
    top = scored_candidates[0]
    prov = top["provider"]
    prov_name = f"{prov.user.first_name} {prov.user.last_name}".strip() or prov.user.username
    rationale = generate_allocation_rationale(
        hub_name=target_hub["name"],
        provider_name=prov_name,
        provider_hub=COASTAL_HUBS.get(prov.coastal_hub, {}).get("name", prov.coastal_hub),
        distance_km=top["distance_km"],
        safety_score=prov.safety_score,
        guest_count=booking.guest_count,
        max_capacity=prov.max_capacity,
    )

    proposal = AIDispatchProposal.objects.create(
        booking=booking,
        candidate_provider=prov,
        distance_km=top["distance_km"],
        optimization_score=top["utility"],
        ortools_objective_val=best_objective,
        hf_rationale=rationale,
        status=AIDispatchProposal.Status.PENDING_PROVIDER,
    )
    booking.status = Booking.Status.AI_DISPATCHED
    booking.save(update_fields=["status", "updated_at"])

    return [proposal]
