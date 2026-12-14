from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsAdminRole, IsVerifiedProviderRole
from marketplace.models import Booking, Experience, WhatsAppCoordination
from marketplace.serializers import BookingSerializer, ExperienceSerializer
from .huggingface_service import semantic_rank_experiences
from .models import AIDispatchProposal, AIShortageAlert, DemandForecastZone
from .optimizer import recompute_demand_heatmap, run_ortools_provider_allocation
from .serializers import (
    AIDispatchProposalSerializer,
    AIShortageAlertSerializer,
    DemandForecastZoneSerializer,
)


class DemandHeatmapView(APIView):
    """
    GET /api/ai/heatmap/ -> Returns live Green/Yellow/Red Coastal Hub demand heatmap.
    POST /api/ai/heatmap/ -> Recomputes demand predictions with Hugging Face + seasonality.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        zones = DemandForecastZone.objects.all().order_by("-demand_index")
        if not zones.exists():
            zones = recompute_demand_heatmap()
        alerts = AIShortageAlert.objects.filter(is_resolved=False).order_by("-created_at")
        return Response(
            {
                "zones": DemandForecastZoneSerializer(zones, many=True).data,
                "shortage_alerts": AIShortageAlertSerializer(alerts, many=True).data,
            }
        )

    def post(self, request):
        if not (request.user.is_authenticated and request.user.is_admin_role):
            return Response({"detail": "Only administrators can refresh the AI demand heatmap."}, status=status.HTTP_403_FORBIDDEN)
        zones = recompute_demand_heatmap()
        alerts = AIShortageAlert.objects.filter(is_resolved=False).order_by("-created_at")
        return Response(
            {
                "zones": DemandForecastZoneSerializer(zones, many=True).data,
                "shortage_alerts": AIShortageAlertSerializer(alerts, many=True).data,
            }
        )


class NLPSearchExperiencesView(APIView):
    """
    POST /api/ai/nlp-search/
    Semantic search over coastal experiences using Hugging Face feature-extraction embeddings.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        query = (request.data.get("query") or "").strip()
        qs = Experience.objects.select_related("provider", "provider__user").filter(
            is_active=True, is_approved_by_admin=True
        )
        hub = request.data.get("coastal_hub")
        if hub:
            qs = qs.filter(coastal_hub=hub)

        experiences = list(qs)
        ranking = semantic_rank_experiences(query, experiences)
        score_map = {item["experience_id"]: item["score"] for item in ranking["results"]}
        experiences.sort(key=lambda e: score_map.get(e.id, 0.0), reverse=True)

        serialized = ExperienceSerializer(experiences, many=True, context={"request": request}).data
        for item in serialized:
            item["ai_match_score"] = score_map.get(item["id"], 0.0)

        return Response(
            {
                "query": query,
                "model_used": ranking["model_used"],
                "results": serialized,
            }
        )


class TriggerBookingAllocationView(APIView):
    """
    POST /api/ai/allocate/<booking_id>/
    Manually or automatically runs PwaniEco AI Smart Allocation Engine (OR-Tools + Haversine + HF).
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, booking_id):
        try:
            booking = Booking.objects.select_related("experience", "experience__provider").get(
                id=booking_id
            )
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        if request.user != booking.tourist and not request.user.is_admin_role:
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        declined_ids = list(
            AIDispatchProposal.objects.filter(
                booking=booking, status=AIDispatchProposal.Status.DECLINED
            ).values_list("candidate_provider_id", flat=True)
        )
        proposals = run_ortools_provider_allocation(booking, excluded_provider_ids=declined_ids)
        if not proposals:
            return Response(
                {
                    "matched": False,
                    "detail": "No alternative verified boat captains or guides available right now. Please select an alternative tour or reschedule.",
                    "booking": BookingSerializer(booking, context={"request": request}).data,
                },
                status=status.HTTP_200_OK,
            )

        return Response(
            {
                "matched": True,
                "proposals": AIDispatchProposalSerializer(proposals, many=True).data,
                "booking": BookingSerializer(booking, context={"request": request}).data,
            }
        )


class ProviderDispatchListView(APIView):
    """
    GET /api/ai/dispatches/ -> Lists AI Allocation proposals for the logged-in Provider (or all for Admin).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.is_provider and not request.user.is_verified:
            return Response({"detail": "Provider verification is required to access dispatches."}, status=status.HTTP_403_FORBIDDEN)
        if request.user.is_admin_role:
            qs = AIDispatchProposal.objects.select_related(
                "booking", "booking__experience", "candidate_provider", "candidate_provider__user"
            ).order_by("-created_at")
        elif request.user.is_provider and hasattr(request.user, "provider_profile"):
            qs = AIDispatchProposal.objects.select_related(
                "booking", "booking__experience", "candidate_provider", "candidate_provider__user"
            ).filter(candidate_provider=request.user.provider_profile).order_by("-created_at")
        else:
            qs = AIDispatchProposal.objects.select_related(
                "booking", "booking__experience", "candidate_provider", "candidate_provider__user"
            ).filter(booking__tourist=request.user).order_by("-created_at")
        return Response(AIDispatchProposalSerializer(qs, many=True).data)


class RespondDispatchProposalView(APIView):
    """
    POST /api/ai/dispatches/<proposal_id>/respond/
    Provider Retains Control: Accept or Decline AI assignment proposal.
    - ACCEPT -> Match Confirmed -> Booking moves to APPROVED_AWAITING_PAYMENT (M-Pesa ready!)
    - DECLINE -> Re-runs OR-Tools to find next provider or flags reschedule options
    """
    permission_classes = [IsVerifiedProviderRole]

    def post(self, request, proposal_id):
        try:
            proposal = AIDispatchProposal.objects.select_related(
                "booking", "booking__experience", "candidate_provider"
            ).get(id=proposal_id)
        except AIDispatchProposal.DoesNotExist:
            return Response({"detail": "Dispatch proposal not found."}, status=status.HTTP_404_NOT_FOUND)

        if proposal.candidate_provider.user != request.user:
            return Response({"detail": "Not your assignment proposal."}, status=status.HTTP_403_FORBIDDEN)
        if proposal.status != AIDispatchProposal.Status.PENDING_PROVIDER:
            return Response({"detail": "This dispatch proposal has already been answered."}, status=status.HTTP_409_CONFLICT)

        decision = (request.data.get("decision") or "").upper()
        if decision not in ("ACCEPT", "DECLINE"):
            return Response(
                {"detail": "Decision must be ACCEPT or DECLINE."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        proposal.responded_at = timezone.now()
        booking = proposal.booking

        if booking.status == Booking.Status.CANCELLED:
            return Response({"detail": "This booking was cancelled by the tourist."}, status=status.HTTP_409_CONFLICT)

        if decision == "ACCEPT":
            proposal.status = AIDispatchProposal.Status.ACCEPTED
            proposal.save(update_fields=["status", "responded_at"])
            booking.assigned_provider = proposal.candidate_provider
            booking.is_ai_allocated = True
            booking.status = Booking.Status.APPROVED_AWAITING_PAYMENT
            booking.save(update_fields=["assigned_provider", "is_ai_allocated", "status", "updated_at"])
            experience = booking.experience
            WhatsAppCoordination.objects.update_or_create(
                booking=booking,
                defaults={
                    "unlocked": True,
                    "jetty_pin": experience.jetty_meeting_point,
                    "tide_adjusted_time": booking.time_slot,
                    "safety_gear_checklist": experience.safety_gear_included,
                    "unlocked_at": timezone.now(),
                },
            )
            return Response(
                {
                    "decision": "ACCEPTED",
                    "proposal": AIDispatchProposalSerializer(proposal).data,
                    "booking": BookingSerializer(booking, context={"request": request}).data,
                }
            )

        proposal.status = AIDispatchProposal.Status.DECLINED
        proposal.save(update_fields=["status", "responded_at"])
        declined_ids = list(
            AIDispatchProposal.objects.filter(
                booking=booking, status=AIDispatchProposal.Status.DECLINED
            ).values_list("candidate_provider_id", flat=True)
        )
        next_proposals = run_ortools_provider_allocation(booking, excluded_provider_ids=declined_ids)
        if not next_proposals:
            booking.status = Booking.Status.REJECTED_TRIGGER_AI
            booking.save(update_fields=["status", "updated_at"])
        return Response(
            {
                "decision": "DECLINED",
                "reassigned": bool(next_proposals),
                "next_proposals": AIDispatchProposalSerializer(next_proposals, many=True).data,
                "booking": BookingSerializer(booking, context={"request": request}).data,
            }
        )


class ResolveShortageAlertView(APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, alert_id):
        try:
            alert = AIShortageAlert.objects.get(id=alert_id)
        except AIShortageAlert.DoesNotExist:
            return Response({"detail": "Alert not found."}, status=status.HTTP_404_NOT_FOUND)
        alert.is_resolved = True
        alert.save(update_fields=["is_resolved"])
        return Response(AIShortageAlertSerializer(alert).data)
