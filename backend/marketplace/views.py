import secrets
import uuid
from decimal import Decimal
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import FileResponse
from django.db import transaction
from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_engine.huggingface_service import generate_whatsapp_briefing
from ai_engine.optimizer import recompute_demand_heatmap, run_ortools_provider_allocation
from core.constants import COASTAL_HUBS
from core.permissions import IsAdminRole, IsProviderRole, IsVerifiedProviderRole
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
from .profile_photos import provider_photo_content_type, validate_provider_photo
from .unsplash_service import is_configured as unsplash_is_configured
from .unsplash_service import search_photos as unsplash_search_photos
from .serializers import (
    BookingSerializer,
    ComplaintReportSerializer,
    ExperienceSerializer,
    ProviderProfileSerializer,
    PublicProviderProfileSerializer,
    ReviewSerializer,
)


class ProviderProfileMeView(APIView):
    permission_classes = [IsProviderRole]

    def get(self, request):
        profile = request.user.provider_profile
        return Response(ProviderProfileSerializer(profile, context={"request": request}).data)

    def patch(self, request):
        profile = request.user.provider_profile
        editable = ("coastal_hub", "vessel_name", "vessel_registration", "guiding_license", "max_capacity", "is_available", "bio")
        for field in editable:
            if field in request.data:
                setattr(profile, field, request.data[field])
        if "coastal_hub" in request.data and request.data["coastal_hub"] in COASTAL_HUBS:
            hub = COASTAL_HUBS[request.data["coastal_hub"]]
            profile.latitude, profile.longitude = hub["lat"], hub["lng"]
            profile.bmu_name, profile.cfa_name = hub["bmu"], hub["cfa"]
        uploaded_photo = request.FILES.get("profile_photo")
        old_photo_name = profile.profile_photo.name if profile.profile_photo else ""
        if uploaded_photo:
            try:
                validate_provider_photo(uploaded_photo)
            except DjangoValidationError as exc:
                return Response({"detail": exc.message}, status=status.HTTP_400_BAD_REQUEST)
            profile.profile_photo.save(uploaded_photo.name, uploaded_photo, save=False)
        profile.save()
        if uploaded_photo and old_photo_name and old_photo_name != profile.profile_photo.name:
            profile.profile_photo.storage.delete(old_photo_name)
        recompute_demand_heatmap()
        return Response(ProviderProfileSerializer(profile, context={"request": request}).data)


class ProviderPhotoView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, provider_id):
        profile = ProviderProfile.objects.select_related("user").filter(id=provider_id).first()
        if not profile or not profile.profile_photo:
            return Response({"detail": "Provider photo not found."}, status=status.HTTP_404_NOT_FOUND)
        is_owner = request.user.is_authenticated and request.user.id == profile.user_id
        if not profile.user.is_verified and not is_owner:
            return Response({"detail": "Provider photo not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            photo = profile.profile_photo.open("rb")
        except (FileNotFoundError, OSError):
            return Response({"detail": "Provider photo not found."}, status=status.HTTP_404_NOT_FOUND)
        response = FileResponse(photo, content_type=provider_photo_content_type(profile.profile_photo.name))
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "public, max-age=3600"
        return response


class ProviderDirectoryView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        qs = ProviderProfile.objects.select_related("user").filter(
            user__is_verified=True, is_available=True
        ).order_by("-safety_score")
        hub = request.query_params.get("coastal_hub")
        if hub:
            qs = qs.filter(coastal_hub=hub)
        return Response(PublicProviderProfileSerializer(qs, many=True, context={"request": request}).data)


class UnsplashSearchView(APIView):
    """Provider-only photo search proxy so the Unsplash key stays server-side."""

    permission_classes = [IsProviderRole]

    def get(self, request):
        if not unsplash_is_configured():
            return Response(
                {"detail": "Unsplash photo search is not configured on the server yet."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        query = (request.query_params.get("q") or "").strip()
        if not query:
            return Response(
                {"detail": "Pass ?q=<search terms>."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        orientation = request.query_params.get("orientation", "landscape")
        if orientation not in {"landscape", "portrait", "squarish"}:
            orientation = "landscape"
        return Response({"results": unsplash_search_photos(query, per_page=8, orientation=orientation)})


class ExperienceListCreateView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        qs = Experience.objects.select_related("provider", "provider__user").all().order_by("-created_at")
        if request.user.is_authenticated and request.user.is_admin_role:
            pass
        elif request.user.is_authenticated and request.user.is_provider:
            qs = qs.filter(
                Q(is_active=True, is_approved_by_admin=True) | Q(provider__user=request.user)
            )
        else:
            qs = qs.filter(is_active=True, is_approved_by_admin=True)

        hub = request.query_params.get("coastal_hub")
        category = request.query_params.get("category")
        search = request.query_params.get("search")
        mine = request.query_params.get("mine")

        if mine == "true" and request.user.is_authenticated and request.user.is_provider:
            qs = qs.filter(provider=request.user.provider_profile)
        if hub:
            qs = qs.filter(coastal_hub=hub)
        if category:
            qs = qs.filter(category=category)
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(jetty_meeting_point__icontains=search)
            )
        return Response(ExperienceSerializer(qs, many=True, context={"request": request}).data)

    def post(self, request):
        if not (request.user.is_authenticated and request.user.is_provider and request.user.is_verified):
            return Response(
                {"detail": "Only verified Tour Guides or Boat Captains can create experiences."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = ExperienceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        exp = serializer.save(
            provider=request.user.provider_profile,
            is_approved_by_admin=request.user.is_verified,
        )
        return Response(ExperienceSerializer(exp, context={"request": request}).data, status=status.HTTP_201_CREATED)


class ExperienceDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, exp_id):
        try:
            exp = Experience.objects.select_related("provider", "provider__user").get(id=exp_id)
        except Experience.DoesNotExist:
            return Response({"detail": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
        if not (exp.is_active and exp.is_approved_by_admin) and not (
            request.user.is_authenticated
            and (request.user.is_admin_role or exp.provider.user_id == request.user.id)
        ):
            return Response({"detail": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(ExperienceSerializer(exp, context={"request": request}).data)

    def patch(self, request, exp_id):
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        try:
            exp = Experience.objects.get(id=exp_id)
        except Experience.DoesNotExist:
            return Response({"detail": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        if not (request.user.is_admin_role or exp.provider.user == request.user):
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        approve = request.data.get("is_approved_by_admin")
        serializer = ExperienceSerializer(exp, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        exp = serializer.save()
        if request.user.is_admin_role and approve is not None:
            exp.is_approved_by_admin = bool(approve)
            exp.save(update_fields=["is_approved_by_admin"])
        return Response(ExperienceSerializer(exp, context={"request": request}).data)

    def delete(self, request, exp_id):
        if not request.user.is_authenticated:
            return Response({"detail": "Authentication credentials were not provided."}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            exp = Experience.objects.get(id=exp_id)
        except Experience.DoesNotExist:
            return Response({"detail": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        is_owner = request.user.is_provider and exp.provider.user_id == request.user.id
        if not (request.user.is_admin_role or is_owner):
            return Response({"detail": "You can only delete your own experiences."}, status=status.HTTP_403_FORBIDDEN)
        if exp.bookings.exists():
            return Response(
                {"detail": "This experience has bookings and cannot be deleted. Deactivate it instead to preserve booking history."},
                status=status.HTTP_409_CONFLICT,
            )
        exp.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class BookingListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = Booking.objects.select_related(
            "tourist",
            "experience",
            "experience__provider",
            "experience__provider__user",
            "assigned_provider",
            "assigned_provider__user",
            "whatsapp_coordination",
            "review",
        ).prefetch_related("mpesa_payments__revenue_split").order_by("-created_at")

        if user.is_admin_role:
            pass
        elif user.is_provider:
            if not user.is_verified:
                return Response({"detail": "Provider verification is required to access booking records."}, status=status.HTTP_403_FORBIDDEN)
            qs = qs.filter(
                Q(assigned_provider=user.provider_profile)
                | Q(experience__provider=user.provider_profile)
            )
        else:
            qs = qs.filter(tourist=user)

        approved_without_coordination = qs.filter(
            status__in=[
                Booking.Status.APPROVED_AWAITING_PAYMENT,
                Booking.Status.CONFIRMED,
                Booking.Status.CHECKED_IN,
                Booking.Status.COMPLETED,
            ],
            whatsapp_coordination__isnull=True,
        )
        for booking in approved_without_coordination.select_related("experience"):
            experience = booking.experience
            WhatsAppCoordination.objects.get_or_create(
                booking=booking,
                defaults={
                    "unlocked": True,
                    "jetty_pin": experience.jetty_meeting_point,
                    "tide_adjusted_time": booking.time_slot,
                    "safety_gear_checklist": experience.safety_gear_included,
                    "unlocked_at": timezone.now(),
                },
            )

        return Response(BookingSerializer(qs, many=True, context={"request": request}).data)

    @transaction.atomic
    def post(self, request):
        if request.user.role != "TOURIST":
            return Response({"detail": "Only tourist accounts can create bookings."}, status=status.HTTP_403_FORBIDDEN)
        exp_id = request.data.get("experience")
        scheduled_date = request.data.get("scheduled_date")
        time_slot = request.data.get("time_slot") or "08:30 EAT (Morning Tide)"
        try:
            guest_count = int(request.data.get("guest_count", 2))
        except (TypeError, ValueError):
            return Response({"detail": "Invalid guest_count."}, status=status.HTTP_400_BAD_REQUEST)

        if not exp_id or not scheduled_date:
            return Response(
                {"detail": "experience and scheduled_date are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            exp = Experience.objects.select_related("provider").get(id=exp_id)
        except Experience.DoesNotExist:
            return Response({"detail": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        if guest_count < 1 or guest_count > exp.max_guests:
            return Response(
                {"detail": f"Guest count must be between 1 and {exp.max_guests}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        total_amount = (Decimal(exp.price_kes) * Decimal(guest_count)).quantize(Decimal("0.01"))
        booking = Booking.objects.create(
            tourist=request.user,
            experience=exp,
            assigned_provider=exp.provider if exp.is_bookable_in_location else None,
            scheduled_date=scheduled_date,
            time_slot=time_slot,
            guest_count=guest_count,
            total_amount_kes=total_amount,
            special_notes=request.data.get("special_notes", ""),
            status=(
                Booking.Status.PENDING_PROVIDER
                if exp.is_bookable_in_location
                else Booking.Status.REJECTED_TRIGGER_AI
            ),
        )

        # Workflow branch: If Experience is NOT available in location, immediately trigger PwaniEco AI Allocation Engine!
        proposals = []
        if not exp.is_bookable_in_location:
            proposals = run_ortools_provider_allocation(booking)

        recompute_demand_heatmap()

        return Response(
            {
                "booking": BookingSerializer(booking, context={"request": request}).data,
                "ai_triggered": not exp.is_bookable_in_location,
                "ai_proposals_count": len(proposals),
            },
            status=status.HTTP_201_CREATED,
        )


class BookingProviderDecisionView(APIView):
    """
    POST /api/bookings/<booking_id>/decision/
    Provider reviews direct booking request:
      - APPROVE -> APPROVED_AWAITING_PAYMENT (Notify Tourist to pay via M-Pesa)
      - REJECT -> REJECTED_TRIGGER_AI -> triggers OR-Tools AI Smart Allocation Engine!
    """
    permission_classes = [IsVerifiedProviderRole]

    def post(self, request, booking_id):
        try:
            booking = Booking.objects.select_related(
                "experience", "experience__provider", "assigned_provider"
            ).get(id=booking_id)
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        owner_provider = booking.assigned_provider or booking.experience.provider
        if owner_provider.user != request.user:
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)
        if booking.status != Booking.Status.PENDING_PROVIDER:
            return Response({"detail": "This booking is no longer awaiting provider review."}, status=status.HTTP_409_CONFLICT)

        decision = (request.data.get("decision") or "").upper()
        if decision not in ("APPROVE", "REJECT"):
            return Response(
                {"detail": "decision must be APPROVE or REJECT."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if decision == "APPROVE":
            booking.assigned_provider = owner_provider
            booking.status = Booking.Status.APPROVED_AWAITING_PAYMENT
            booking.save(update_fields=["assigned_provider", "status", "updated_at"])
            experience = booking.experience
            briefing = generate_whatsapp_briefing(
                experience_title=experience.title,
                coastal_hub=experience.coastal_hub,
                jetty_pin=experience.jetty_meeting_point,
                time_slot=booking.time_slot,
                safety_gear=experience.safety_gear_included,
            )
            WhatsAppCoordination.objects.update_or_create(
                booking=booking,
                defaults={
                    "unlocked": True,
                    "jetty_pin": experience.jetty_meeting_point,
                    "tide_adjusted_time": booking.time_slot,
                    "safety_gear_checklist": experience.safety_gear_included,
                    "ai_briefing_note": briefing,
                    "unlocked_at": timezone.now(),
                },
            )
            return Response(
                {
                    "status": booking.status,
                    "booking": BookingSerializer(booking, context={"request": request}).data,
                }
            )

        booking.mpesa_payments.filter(status=MPesaPayment.Status.INITIATED).update(
            status=MPesaPayment.Status.FAILED,
            failure_reason="Booking declined by provider before payment confirmation.",
        )
        booking.status = Booking.Status.REJECTED_TRIGGER_AI
        booking.save(update_fields=["status", "updated_at"])
        proposals = run_ortools_provider_allocation(
            booking, excluded_provider_ids=[owner_provider.id]
        )
        return Response(
            {
                "status": booking.status,
                "ai_reallocated": bool(proposals),
                "booking": BookingSerializer(booking, context={"request": request}).data,
            }
        )


class BookingCancelView(APIView):
    """Allow a tourist to cancel their own booking before check-in."""
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, booking_id):
        try:
            booking = Booking.objects.select_for_update().get(id=booking_id, tourist=request.user)
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        if booking.status in (Booking.Status.CHECKED_IN, Booking.Status.COMPLETED):
            return Response({"detail": "A booking cannot be cancelled after check-in or completion."}, status=status.HTTP_409_CONFLICT)
        if booking.status == Booking.Status.CANCELLED:
            return Response(BookingSerializer(booking, context={"request": request}).data)

        booking.status = Booking.Status.CANCELLED
        booking.save(update_fields=["status", "updated_at"])
        booking.mpesa_payments.filter(status=MPesaPayment.Status.INITIATED).update(
            status=MPesaPayment.Status.FAILED,
            failure_reason="Booking cancelled by tourist before payment confirmation.",
        )
        return Response(BookingSerializer(booking, context={"request": request}).data)


def _finalize_mpesa_success(booking: Booking, payment: MPesaPayment, receipt: str) -> None:
    """
    Idempotently marks an M-Pesa payment as SUCCESS, creates the 80/10/5/5 community
    RevenueSplit (Provider / BMU / CFA / Platform), confirms the Booking, generates
    the Jetty QR Check-In token, and unlocks Post-Booking WhatsApp Coordination.
    """
    if booking.status == Booking.Status.CANCELLED:
        payment.status = MPesaPayment.Status.FAILED
        payment.failure_reason = "Payment received after the booking was cancelled; contact support about the charge."
        payment.save(update_fields=["status", "failure_reason"])
        return
    already_success = payment.status == MPesaPayment.Status.SUCCESS
    payment.status = MPesaPayment.Status.SUCCESS
    if receipt:
        payment.mpesa_receipt = receipt
    elif not payment.mpesa_receipt:
        payment.mpesa_receipt = f"PWE{secrets.token_hex(4).upper()}"
    if not payment.paid_at:
        payment.paid_at = timezone.now()
    payment.save()

    if not hasattr(payment, "revenue_split"):
        RevenueSplit.create_for_payment(payment)

    if payment.stage == MPesaPayment.Stage.DEPOSIT:
        booking.status = Booking.Status.CONFIRMED
        if not booking.assigned_provider:
            booking.assigned_provider = booking.experience.provider
        if not booking.qr_checkin_code:
            booking.qr_checkin_code = f"QR-{booking.booking_ref}-{secrets.token_hex(3).upper()}"
        booking.save()

    if not already_success and payment.stage == MPesaPayment.Stage.DEPOSIT:
        exp = booking.experience
        exp.current_daily_bookings = min(
            exp.eco_daily_limit, exp.current_daily_bookings + booking.guest_count
        )
        exp.save(update_fields=["current_daily_bookings"])

    if not hasattr(booking, "whatsapp_coordination"):
        exp = booking.experience
        briefing = generate_whatsapp_briefing(
            experience_title=exp.title,
            coastal_hub=exp.coastal_hub,
            jetty_pin=exp.jetty_meeting_point,
            time_slot=booking.time_slot,
            safety_gear=exp.safety_gear_included,
        )
        WhatsAppCoordination.objects.update_or_create(
            booking=booking,
            defaults={
                "unlocked": True,
                "jetty_pin": exp.jetty_meeting_point,
                "tide_adjusted_time": booking.time_slot,
                "safety_gear_checklist": exp.safety_gear_included,
                "ai_briefing_note": briefing,
                "unlocked_at": timezone.now(),
            },
        )
        recompute_demand_heatmap()


class BookingMPesaPayView(APIView):
    """
    POST /api/bookings/<booking_id>/pay-mpesa/
    Initiates Safaricom Daraja Lipa Na M-Pesa Online STK Push when MPESA_CONSUMER_KEY,
    MPESA_CONSUMER_SECRET, and MPESA_PASSKEY are configured (or `mode="daraja"`).
    Supports explicit `simulate_outcome="SUCCESS"|"FAIL"` for local sandbox/test flows.
    """
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, booking_id):
        from .mpesa_service import (
            daraja_is_configured,
            format_kenyan_phone,
            initiate_daraja_stk_push,
            resolve_callback_url,
        )
        from django.conf import settings

        try:
            booking = Booking.objects.select_for_update().select_related(
                "experience", "experience__provider", "assigned_provider", "tourist"
            ).get(id=booking_id)
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        if booking.tourist != request.user and not request.user.is_admin_role:
            return Response(
                {"detail": "Only the booking tourist can complete M-Pesa payment."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if booking.status == Booking.Status.CANCELLED:
            return Response({"detail": "This booking has been cancelled; payment is no longer available."}, status=status.HTTP_409_CONFLICT)

        successful_payments = list(booking.mpesa_payments.filter(status=MPesaPayment.Status.SUCCESS))
        paid_total = sum((payment.amount_kes for payment in successful_payments), Decimal("0.00"))
        deposit_percent = max(1, min(99, int(getattr(settings, "BOOKING_DEPOSIT_PERCENT", 20))))
        deposit_due = min(booking.total_amount_kes, max(Decimal("0.01"), (booking.total_amount_kes * Decimal(deposit_percent) / Decimal("100")).quantize(Decimal("1"))))
        if booking.status == Booking.Status.APPROVED_AWAITING_PAYMENT and paid_total < deposit_due:
            stage = MPesaPayment.Stage.DEPOSIT
            amount_due = deposit_due - paid_total
        elif booking.status == Booking.Status.COMPLETED and paid_total < booking.total_amount_kes:
            stage = MPesaPayment.Stage.BALANCE
            amount_due = booking.total_amount_kes - paid_total
        else:
            return Response({"detail": "A deposit is due after provider approval; the remaining balance is due after the experience is completed."}, status=status.HTTP_400_BAD_REQUEST)

        pending_payment = booking.mpesa_payments.filter(status=MPesaPayment.Status.INITIATED).order_by("-created_at").first()
        if pending_payment:
            return Response({"detail": "A payment request is already pending. Check its status before starting another."}, status=status.HTTP_409_CONFLICT)

        raw_phone = (request.data.get("phone_number") or request.user.phone_number or "+254712345678").strip()
        try:
            msisdn = format_kenyan_phone(raw_phone)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        explicit_sim = (request.data.get("simulate_outcome") or "").upper()
        requested_mode = (request.data.get("mode") or "").lower()
        if explicit_sim and not settings.DEBUG:
            return Response({"detail": "M-Pesa simulation is disabled outside DEBUG mode."}, status=status.HTTP_403_FORBIDDEN)
        use_daraja = (requested_mode == "daraja") or (daraja_is_configured() and not explicit_sim)

        if use_daraja:
            if not daraja_is_configured():
                return Response(
                    {
                        "detail": "M-Pesa Daraja credentials (MPESA_CONSUMER_KEY, MPESA_CONSUMER_SECRET, MPESA_PASSKEY) are not configured on the server."
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            try:
                callback_url = resolve_callback_url(request)
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            try:
                daraja_resp = initiate_daraja_stk_push(
                    phone_number=msisdn,
                    amount_kes=float(amount_due),
                    account_reference=booking.booking_ref,
                    transaction_desc=f"PwaniEco {booking.booking_ref}",
                    callback_url=callback_url,
                )
            except Exception as exc:
                return Response(
                    {"payment_successful": False, "detail": str(exc)},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

            payment = MPesaPayment.objects.create(
                booking=booking,
                stage=stage,
                **{
                    "phone_number": msisdn,
                    "amount_kes": amount_due,
                    "merchant_request_id": daraja_resp.get("MerchantRequestID", ""),
                    "checkout_request_id": daraja_resp.get("CheckoutRequestID", ""),
                    "status": MPesaPayment.Status.INITIATED,
                    "failure_reason": "",
                },
            )
            return Response(
                {
                    "mode": "daraja_stk_push",
                    "status": payment.status,
                    "merchant_request_id": payment.merchant_request_id,
                    "checkout_request_id": payment.checkout_request_id,
                    "customer_message": daraja_resp.get(
                        "CustomerMessage", "Success. Request accepted for processing."
                    ),
                    "callback_url": callback_url,
                    "booking": BookingSerializer(booking, context={"request": request}).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        if not settings.DEBUG:
            return Response(
                {"detail": "M-Pesa Daraja is not configured; payments cannot be completed."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # Simulated sandbox checkout fallback
        outcome = explicit_sim or "SUCCESS"
        payment = MPesaPayment.objects.create(
            booking=booking,
            stage=stage,
            **{
                "phone_number": msisdn,
                "amount_kes": amount_due,
                "merchant_request_id": f"MR-{uuid.uuid4().hex[:10].upper()}",
                "checkout_request_id": f"ws_CO_{uuid.uuid4().hex[:12].upper()}",
                "status": MPesaPayment.Status.INITIATED,
                "failure_reason": "",
            },
        )

        if outcome == "FAIL":
            payment.status = MPesaPayment.Status.FAILED
            payment.failure_reason = "M-Pesa STK push cancelled or insufficient balance."
            payment.save(update_fields=["status", "failure_reason"])
            return Response(
                {
                    "payment_successful": False,
                    "detail": payment.failure_reason,
                    "booking": BookingSerializer(booking, context={"request": request}).data,
                },
                status=status.HTTP_402_PAYMENT_REQUIRED,
            )

        _finalize_mpesa_success(booking, payment, receipt=f"PWE{secrets.token_hex(4).upper()}")
        return Response(
            {
                "payment_successful": True,
                "mpesa_receipt": payment.mpesa_receipt,
                "booking": BookingSerializer(booking, context={"request": request}).data,
            }
        )


class BookingMPesaStatusView(APIView):
    """
    GET /api/bookings/<booking_id>/mpesa-status/
    Queries Safaricom Daraja STK Push status for an initiated payment and syncs confirmation.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, booking_id):
        from .mpesa_service import daraja_is_configured, query_daraja_stk_status

        try:
            booking = Booking.objects.prefetch_related("mpesa_payments").select_related("tourist").get(id=booking_id)
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        if booking.tourist != request.user and not request.user.is_admin_role:
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        payment = (
            booking.mpesa_payments.filter(status=MPesaPayment.Status.INITIATED).order_by("-created_at").first()
            or booking.mpesa_payments.order_by("-created_at").first()
        )
        query_result = {}
        if not payment:
            booking_data = BookingSerializer(booking, context={"request": request}).data
            booking_data["mpesa_status"] = None
            return Response(booking_data)

        if payment.status == MPesaPayment.Status.INITIATED and daraja_is_configured() and payment.checkout_request_id:
            try:
                q_resp = query_daraja_stk_status(payment.checkout_request_id)
                result_code = str(q_resp.get("ResultCode", q_resp.get("errorCode", "")))
                result_desc = str(q_resp.get("ResultDesc") or q_resp.get("errorMessage") or q_resp.get("ResponseDescription") or "")
                query_result = {"code": result_code, "description": result_desc}
                if result_code == "0":
                    if booking.status == Booking.Status.CANCELLED:
                        payment.status = MPesaPayment.Status.FAILED
                        payment.failure_reason = "Booking was cancelled before payment confirmation."
                        payment.save(update_fields=["status", "failure_reason"])
                    else:
                        _finalize_mpesa_success(booking, payment, receipt=payment.mpesa_receipt)
                elif result_code:
                    # Daraja returns a non-zero code while the STK push is still in
                    # flight (e.g. 500.001.1001 / "still under processing") â€” keep the
                    # payment INITIATED so frontend polling can continue.
                    if result_code != "500.001.1001" and "processing" not in result_desc.lower():
                        payment.status = MPesaPayment.Status.FAILED
                        payment.failure_reason = result_desc or "STK Push failed or cancelled."
                        payment.save(update_fields=["status", "failure_reason"])
            except Exception as exc:
                return Response(
                    {"detail": f"Unable to query Daraja STK status: {exc}"},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

        booking_data = BookingSerializer(booking, context={"request": request}).data
        booking_data["mpesa_status"] = {
            "stage": payment.stage,
            "status": payment.status,
            "amount_kes": payment.amount_kes,
            "failure_reason": payment.failure_reason,
            "daraja_query": query_result,
        }
        return Response(booking_data)


class MPesaCallbackView(APIView):
    """
    POST /api/mpesa/callback/
    Safaricom Daraja Lipa Na M-Pesa Online STK Push webhook callback.
    """
    permission_classes = [AllowAny]

    @transaction.atomic
    def post(self, request):
        from django.conf import settings

        expected_token = getattr(settings, "MPESA_CALLBACK_TOKEN", "")
        if expected_token:
            provided = request.query_params.get("token") or request.headers.get("X-Mpesa-Callback-Token", "")
            if not secrets.compare_digest(provided, expected_token):
                return Response({"detail": "Invalid callback token."}, status=status.HTTP_403_FORBIDDEN)

        stk_callback = (request.data or {}).get("Body", {}).get("stkCallback")
        if not isinstance(stk_callback, dict):
            return Response({"detail": "Invalid Safaricom stkCallback payload."}, status=status.HTTP_400_BAD_REQUEST)

        checkout_id = stk_callback.get("CheckoutRequestID", "")
        merchant_id = stk_callback.get("MerchantRequestID", "")
        result_code = stk_callback.get("ResultCode")
        result_desc = stk_callback.get("ResultDesc", "")

        try:
            payment = MPesaPayment.objects.select_related(
                "booking", "booking__experience", "booking__experience__provider", "booking__assigned_provider"
            ).get(checkout_request_id=checkout_id)
        except MPesaPayment.DoesNotExist:
            return Response({"ResultCode": 0, "ResultDesc": "Callback acknowledged (unknown checkout ID)."})

        if merchant_id and payment.merchant_request_id and payment.merchant_request_id != merchant_id:
            return Response({"detail": "MerchantRequestID mismatch."}, status=status.HTTP_400_BAD_REQUEST)

        if result_code == 0:
            items = stk_callback.get("CallbackMetadata", {}).get("Item", [])
            receipt = ""
            for item in items:
                if item.get("Name") == "MpesaReceiptNumber":
                    receipt = str(item.get("Value", ""))
                    break
            if payment.booking.status == Booking.Status.CANCELLED:
                payment.status = MPesaPayment.Status.FAILED
                payment.failure_reason = "Payment received after the booking was cancelled; contact support about the charge."
                payment.save(update_fields=["status", "failure_reason"])
            else:
                _finalize_mpesa_success(payment.booking, payment, receipt=receipt)
            return Response({"ResultCode": 0, "ResultDesc": "Accepted"})

        if payment.status != MPesaPayment.Status.SUCCESS:
            payment.status = MPesaPayment.Status.FAILED
            payment.failure_reason = str(result_desc)[:200]
            payment.save(update_fields=["status", "failure_reason"])

        return Response({"ResultCode": 0, "ResultDesc": "Failure recorded"})


class BookingWhatsAppUpdateView(APIView):
    """
    PATCH /api/bookings/<booking_id>/whatsapp/
    Allows Tourist or Assigned Provider to update jetty pin, tide-adjusted meeting time,
    or safety gear requirements after provider approval.
    """
    permission_classes = [IsAuthenticated]

    def patch(self, request, booking_id):
        try:
            booking = Booking.objects.select_related("whatsapp_coordination", "assigned_provider").get(
                id=booking_id
            )
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        prov_user = (booking.assigned_provider or booking.experience.provider).user
        is_provider_owner = request.user == prov_user and request.user.is_provider and request.user.is_verified
        if request.user != booking.tourist and not is_provider_owner and not request.user.is_admin_role:
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        wa = getattr(booking, "whatsapp_coordination", None)
        if booking.status not in (Booking.Status.APPROVED_AWAITING_PAYMENT, Booking.Status.CONFIRMED, Booking.Status.CHECKED_IN, Booking.Status.COMPLETED) or not wa:
            return Response(
                {"detail": "WhatsApp coordination opens after the provider approves the booking."},
                status=status.HTTP_403_FORBIDDEN,
            )

        for field in ("jetty_pin", "tide_adjusted_time", "safety_gear_checklist"):
            if field in request.data:
                setattr(wa, field, request.data[field])
        wa.save()
        return Response(BookingSerializer(booking, context={"request": request}).data)


class BookingQRCheckInView(APIView):
    """
    POST /api/bookings/<booking_id>/checkin/
    Verifies QR code at the coastal jetty and marks experience CHECKED_IN or COMPLETED.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, booking_id):
        try:
            booking = Booking.objects.select_related("assigned_provider", "experience__provider").get(
                id=booking_id
            )
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        prov = booking.assigned_provider or booking.experience.provider
        if not request.user.is_admin_role and not (
            request.user == prov.user and request.user.is_provider and request.user.is_verified
        ):
            return Response({"detail": "Forbidden."}, status=status.HTTP_403_FORBIDDEN)

        action = (request.data.get("action") or "CHECK_IN").upper()
        provided_code = (request.data.get("qr_code") or "").strip()

        if action == "CHECK_IN":
            if booking.status != Booking.Status.CONFIRMED:
                return Response(
                    {"detail": "Booking must be CONFIRMED before QR check-in."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not provided_code or not secrets.compare_digest(provided_code, booking.qr_checkin_code):
                return Response({"detail": "Invalid QR check-in code."}, status=status.HTTP_400_BAD_REQUEST)
            booking.status = Booking.Status.CHECKED_IN
            booking.checked_in_at = timezone.now()
            booking.save(update_fields=["status", "checked_in_at", "updated_at"])
        elif action == "COMPLETE":
            if booking.status not in (Booking.Status.CONFIRMED, Booking.Status.CHECKED_IN):
                return Response(
                    {"detail": "Booking must be confirmed or checked in to complete."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if booking.mpesa_payments.filter(stage=MPesaPayment.Stage.DEPOSIT, status=MPesaPayment.Status.SUCCESS).count() == 0:
                return Response({"detail": "A successful deposit is required before completing this booking."}, status=status.HTTP_400_BAD_REQUEST)
            booking.status = Booking.Status.COMPLETED
            booking.save(update_fields=["status", "updated_at"])
            prov.completed_trips += 1
            prov.save(update_fields=["completed_trips"])
        else:
            return Response({"detail": "Invalid action."}, status=status.HTTP_400_BAD_REQUEST)

        return Response(BookingSerializer(booking, context={"request": request}).data)


class BookingReviewView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, booking_id):
        try:
            booking = Booking.objects.select_related("assigned_provider", "experience__provider").get(
                id=booking_id
            )
        except Booking.DoesNotExist:
            return Response({"detail": "Booking not found."}, status=status.HTTP_404_NOT_FOUND)

        if booking.tourist != request.user:
            return Response({"detail": "Only the booking tourist can submit a review."}, status=status.HTTP_403_FORBIDDEN)
        if booking.status != Booking.Status.COMPLETED:
            return Response(
                {"detail": "You can submit a review after the experience is completed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        provider = booking.assigned_provider or booking.experience.provider
        serializer = ReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review, _ = Review.objects.update_or_create(
            booking=booking,
            defaults={
                "tourist": request.user,
                "provider": provider,
                "rating": serializer.validated_data["rating"],
                "comment": serializer.validated_data.get("comment", ""),
            },
        )
        avg = Review.objects.filter(provider=provider).aggregate(avg=Avg("rating"))["avg"]
        if avg is not None:
            provider.rating_avg = round(float(avg), 2)
            provider.save(update_fields=["rating_avg"])

        return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED)


class ComplaintReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.is_admin_role:
            qs = ComplaintReport.objects.all().order_by("-created_at")
        else:
            qs = ComplaintReport.objects.filter(reporter=request.user).order_by("-created_at")
        return Response(ComplaintReportSerializer(qs, many=True).data)

    def post(self, request):
        serializer = ComplaintReportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        report = serializer.save(reporter=request.user)
        return Response(ComplaintReportSerializer(report).data, status=status.HTTP_201_CREATED)


class ComplaintResolveView(APIView):
    permission_classes = [IsAdminRole]

    def patch(self, request, complaint_id):
        try:
            report = ComplaintReport.objects.get(id=complaint_id)
        except ComplaintReport.DoesNotExist:
            return Response({"detail": "Complaint not found."}, status=status.HTTP_404_NOT_FOUND)

        if "status" in request.data:
            report.status = request.data["status"]
        if "admin_notes" in request.data:
            report.admin_notes = request.data["admin_notes"]
        report.save()
        return Response(ComplaintReportSerializer(report).data)


class AdminPlatformStatsView(APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        payments = MPesaPayment.objects.filter(status=MPesaPayment.Status.SUCCESS)
        splits = RevenueSplit.objects.all()
        total_gmv = sum(float(p.amount_kes) for p in payments)
        total_bmu = sum(float(s.bmu_conservation_kes) for s in splits)
        total_cfa = sum(float(s.cfa_community_kes) for s in splits)
        total_provider = sum(float(s.provider_share_kes) for s in splits)
        from ai_engine.models import AIDispatchProposal

        decided_proposals = AIDispatchProposal.objects.filter(
            status__in=[AIDispatchProposal.Status.ACCEPTED, AIDispatchProposal.Status.DECLINED]
        )
        decided_count = decided_proposals.count()
        accepted_count = decided_proposals.filter(status=AIDispatchProposal.Status.ACCEPTED).count()
        accepted_with_response = AIDispatchProposal.objects.filter(
            status=AIDispatchProposal.Status.ACCEPTED,
            responded_at__isnull=False,
        )
        average_assignment_time = accepted_with_response.annotate(
            assignment_duration=ExpressionWrapper(
                F("responded_at") - F("booking__created_at"),
                output_field=DurationField(),
            )
        ).aggregate(average=Avg("assignment_duration"))["average"]
        from datetime import timedelta

        today = timezone.localdate()
        start_date = today - timedelta(days=13)
        bookings_map = {
            row["day"]: row["bookings"]
            for row in Booking.objects.filter(created_at__date__gte=start_date)
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(bookings=Count("id"))
        }
        gmv_map = {
            row["day"]: float(row["gmv_kes"] or 0)
            for row in MPesaPayment.objects.filter(
                status=MPesaPayment.Status.SUCCESS, created_at__date__gte=start_date
            )
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(gmv_kes=Sum("amount_kes"))
        }
        daily_series = [
            {
                "date": (start_date + timedelta(days=offset)).isoformat(),
                "bookings": bookings_map.get(start_date + timedelta(days=offset), 0),
                "gmv_kes": round(gmv_map.get(start_date + timedelta(days=offset), 0), 2),
            }
            for offset in range(14)
        ]
        return Response(
            {
                "bookings_by_day": daily_series,
                "total_bookings": Booking.objects.count(),
                "ai_dispatch_acceptance_rate_pct": (
                    round(accepted_count * 100 / decided_count, 1) if decided_count else None
                ),
                "ai_dispatch_accepted_count": accepted_count,
                "ai_dispatch_decided_count": decided_count,
                "average_ai_time_to_assign_seconds": (
                    round(average_assignment_time.total_seconds(), 1)
                    if average_assignment_time is not None else None
                ),
                "confirmed_or_completed": Booking.objects.filter(
                    status__in=[
                        Booking.Status.CONFIRMED,
                        Booking.Status.CHECKED_IN,
                        Booking.Status.COMPLETED,
                    ]
                ).count(),
                "ai_allocated_bookings": Booking.objects.filter(is_ai_allocated=True).count(),
                "total_gmv_kes": round(total_gmv, 2),
                "provider_payouts_kes": round(total_provider, 2),
                "bmu_conservation_kes": round(total_bmu, 2),
                "cfa_community_kes": round(total_cfa, 2),
                "open_complaints": ComplaintReport.objects.exclude(
                    status=ComplaintReport.Status.RESOLVED
                ).count(),
            }
        )


