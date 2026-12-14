from datetime import date, timedelta
from decimal import Decimal
from django.conf import settings
from django.test import override_settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from ai_engine.models import AIDispatchProposal
from core.constants import COASTAL_HUBS
from marketplace.models import Booking, Experience, ProviderProfile, RevenueSplit, WhatsAppCoordination

User = get_user_model()


class PwaniEcoWorkflowTests(APITestCase):
    def setUp(self):
        self.tourist = User.objects.create_user(
            username="test_tourist",
            email="tourist@example.com",
            password="Password123!",
            role=User.Role.TOURIST,
            phone_number="+254711000111",
            coastal_hub="DIANI",
            is_verified=True,
        )
        self.captain1 = User.objects.create_user(
            username="capt_one",
            email="capt1@example.com",
            password="Password123!",
            role=User.Role.BOAT_CAPTAIN,
            phone_number="+254722000111",
            coastal_hub="DIANI",
            is_verified=True,
        )
        self.prof1 = ProviderProfile.objects.create(
            user=self.captain1,
            provider_type=User.Role.BOAT_CAPTAIN,
            coastal_hub="DIANI",
            latitude=COASTAL_HUBS["DIANI"]["lat"],
            longitude=COASTAL_HUBS["DIANI"]["lng"],
            vessel_name="Diani Reef I",
            safety_gear_certified=True,
            safety_score=4.8,
            max_capacity=8,
            is_available=True,
            bmu_name="Diani BMU",
            cfa_name="Gazi CFA",
        )
        self.captain2 = User.objects.create_user(
            username="capt_two",
            email="capt2@example.com",
            password="Password123!",
            role=User.Role.BOAT_CAPTAIN,
            phone_number="+254733000222",
            coastal_hub="MOMBASA",
            is_verified=True,
        )
        self.prof2 = ProviderProfile.objects.create(
            user=self.captain2,
            provider_type=User.Role.BOAT_CAPTAIN,
            coastal_hub="MOMBASA",
            latitude=COASTAL_HUBS["MOMBASA"]["lat"],
            longitude=COASTAL_HUBS["MOMBASA"]["lng"],
            vessel_name="Mombasa Dhow II",
            safety_gear_certified=True,
            safety_score=4.9,
            max_capacity=10,
            is_available=True,
            bmu_name="Mombasa BMU",
            cfa_name="Tudor CFA",
        )
        self.experience = Experience.objects.create(
            provider=self.prof1,
            title="Diani Snorkel Charter",
            category=Experience.Category.BOAT_CHARTER,
            coastal_hub="DIANI",
            description="Coral reef dhow snorkel",
            price_kes=Decimal("5000.00"),
            max_guests=8,
            eco_daily_limit=12,
            jetty_meeting_point="Kongo River Jetty",
        )

    @override_settings(DEBUG=True)
    def test_end_to_end_ai_fallback_mpesa_and_whatsapp_unlock(self):
        # 1. Tourist books Diani Charter
        self.client.force_authenticate(user=self.tourist)
        resp = self.client.post(
            "/api/bookings/",
            {
                "experience": self.experience.id,
                "scheduled_date": str(date.today() + timedelta(days=2)),
                "guest_count": 2,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        booking_id = resp.data["booking"]["id"]
        self.assertEqual(resp.data["booking"]["status"], Booking.Status.PENDING_PROVIDER)

        # 2. Primary captain rejects -> triggers OR-Tools AI Allocation Engine!
        self.client.force_authenticate(user=self.captain1)
        dec_resp = self.client.post(
            f"/api/bookings/{booking_id}/decision/",
            {"decision": "REJECT"},
            format="json",
        )
        self.assertEqual(dec_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(dec_resp.data["ai_reallocated"])
        proposal = AIDispatchProposal.objects.get(booking_id=booking_id)
        self.assertEqual(proposal.candidate_provider, self.prof2)

        # 3. Matched backup captain2 accepts AI assignment proposal
        self.client.force_authenticate(user=self.captain2)
        acc_resp = self.client.post(
            f"/api/ai/dispatches/{proposal.id}/respond/",
            {"decision": "ACCEPT"},
            format="json",
        )
        self.assertEqual(acc_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(acc_resp.data["booking"]["status"], Booking.Status.APPROVED_AWAITING_PAYMENT)

        # Contact coordination opens after provider approval, before any deposit payment.
        self.client.force_authenticate(user=self.tourist)
        approved_resp = self.client.get("/api/bookings/")
        self.assertEqual(approved_resp.status_code, status.HTTP_200_OK)
        approved_booking = approved_resp.data[0]
        self.assertTrue(approved_booking["whatsapp_coordination"]["unlocked"])
        self.assertIn("https://wa.me/254733000222", approved_booking["whatsapp_coordination"]["wa_me_url"])

        # 4. Tourist tests M-Pesa payment failure; this must not lock coordination again.
        fail_resp = self.client.post(
            f"/api/bookings/{booking_id}/pay-mpesa/",
            {"phone_number": "+254711000111", "simulate_outcome": "FAIL"},
            format="json",
        )
        self.assertEqual(fail_resp.status_code, status.HTTP_402_PAYMENT_REQUIRED)
        self.assertTrue(WhatsAppCoordination.objects.filter(booking_id=booking_id, unlocked=True).exists())

        # 5. Tourist completes M-Pesa payment -> Confirms Reservation, Splits Revenue, Unlocks wa.me!
        ok_resp = self.client.post(
            f"/api/bookings/{booking_id}/pay-mpesa/",
            {"phone_number": "+254711000111", "simulate_outcome": "SUCCESS"},
            format="json",
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        booking_data = ok_resp.data["booking"]
        self.assertEqual(booking_data["status"], Booking.Status.CONFIRMED)
        self.assertTrue(booking_data["whatsapp_coordination"]["unlocked"])
        self.assertIn("https://wa.me/254733000222", booking_data["whatsapp_coordination"]["wa_me_url"])
        self.assertTrue(booking_data["qr_checkin_code"].startswith("QR-PWE-"))

        deposit_split = RevenueSplit.objects.get(payment__booking_id=booking_id)
        self.assertEqual(deposit_split.payment.amount_kes, Decimal("2000"))
        self.assertEqual(deposit_split.provider_share_kes, Decimal("1600.00"))
        self.assertEqual(deposit_split.bmu_conservation_kes, Decimal("200.00"))
        self.assertEqual(deposit_split.cfa_community_kes, Decimal("100.00"))

        # 6. QR Check-In & Complete; balance becomes due after service delivery.
        qr_resp = self.client.post(
            f"/api/bookings/{booking_id}/checkin/",
            {"action": "CHECK_IN", "qr_code": booking_data["qr_checkin_code"]},
            format="json",
        )
        self.assertEqual(qr_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(qr_resp.data["status"], Booking.Status.CHECKED_IN)

        comp_resp = self.client.post(
            f"/api/bookings/{booking_id}/checkin/",
            {"action": "COMPLETE"},
            format="json",
        )
        self.assertEqual(comp_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(comp_resp.data["status"], Booking.Status.COMPLETED)


        self.client.force_authenticate(user=self.tourist)
        balance_resp = self.client.post(
            f"/api/bookings/{booking_id}/pay-mpesa/",
            {"phone_number": "+254711000111", "simulate_outcome": "SUCCESS"},
            format="json",
        )
        self.assertEqual(balance_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(balance_resp.data["booking"]["paid_total_kes"], 5000.0)
        self.assertEqual(balance_resp.data["booking"]["balance_due_kes"], 0.0)
        self.assertEqual(RevenueSplit.objects.filter(payment__booking_id=booking_id).count(), 2)
        self.client.force_authenticate(user=self.tourist)
        rev_resp = self.client.post(
            f"/api/bookings/{booking_id}/review/",
            {"rating": 5, "comment": "Fantastic reef & safety briefing!"},
            format="json",
        )
        self.assertEqual(rev_resp.status_code, status.HTTP_201_CREATED)

    def test_daraja_stk_push_and_callback_webhook(self):
        from unittest.mock import MagicMock, patch
        from django.test import override_settings
        import marketplace.mpesa_service as mpesa_svc

        mpesa_svc._token_cache["token"] = ""
        mpesa_svc._token_cache["expires_at"] = 0.0

        self.assertEqual(mpesa_svc.format_kenyan_phone("0712345678"), "254712345678")
        self.assertEqual(mpesa_svc.format_kenyan_phone("+254712345678"), "254712345678")

        self.client.force_authenticate(user=self.tourist)
        resp = self.client.post(
            "/api/bookings/",
            {
                "experience": self.experience.id,
                "scheduled_date": str(date.today() + timedelta(days=3)),
                "guest_count": 1,
            },
            format="json",
        )
        booking_id = resp.data["booking"]["id"]

        oauth_resp = MagicMock()
        oauth_resp.json.return_value = {"access_token": "daraja_tok_123", "expires_in": "3599"}
        oauth_resp.raise_for_status.return_value = None

        stk_resp = MagicMock()
        stk_resp.ok = True
        stk_resp.status_code = 200
        stk_resp.json.return_value = {
            "MerchantRequestID": "29115-34620561-1",
            "CheckoutRequestID": "ws_CO_191220261020363925",
            "ResponseCode": "0",
            "ResponseDescription": "Success. Request accepted for processing",
            "CustomerMessage": "Success. Request accepted for processing",
        }

        with override_settings(
            MPESA_SHORT_CODE="174379",
            MPESA_CONSUMER_KEY="test_key",
            MPESA_CONSUMER_SECRET="test_secret",
            MPESA_PASSKEY="test_passkey",
            MPESA_CALLBACK_URL="https://example.com/api/mpesa/callback/",
        ):
            with patch("marketplace.mpesa_service.requests.get", return_value=oauth_resp), patch(
                "marketplace.mpesa_service.requests.post", return_value=stk_resp
            ) as mock_post:
                pay_resp = self.client.post(
                    f"/api/bookings/{booking_id}/pay-mpesa/",
                    {"phone_number": "0712345678", "mode": "daraja"},
                    format="json",
                )
                self.assertEqual(pay_resp.status_code, status.HTTP_202_ACCEPTED)
                self.assertEqual(pay_resp.data["checkout_request_id"], "ws_CO_191220261020363925")
                sent_payload = mock_post.call_args.kwargs["json"]
                self.assertEqual(sent_payload["BusinessShortCode"], "174379")
                self.assertEqual(sent_payload["PartyA"], "254712345678")

        # Simulate Safaricom Daraja async callback webhook
        self.client.force_authenticate(user=None)
        callback_kwargs = {}
        if settings.MPESA_CALLBACK_TOKEN:
            callback_kwargs["HTTP_X_MPESA_CALLBACK_TOKEN"] = settings.MPESA_CALLBACK_TOKEN
        cb_resp = self.client.post(
            "/api/mpesa/callback/",
            {
                "Body": {
                    "stkCallback": {
                        "MerchantRequestID": "29115-34620561-1",
                        "CheckoutRequestID": "ws_CO_191220261020363925",
                        "ResultCode": 0,
                        "ResultDesc": "The service request is processed successfully.",
                        "CallbackMetadata": {
                            "Item": [
                                {"Name": "Amount", "Value": 5000.00},
                                {"Name": "MpesaReceiptNumber", "Value": "NLJ7RT61SV"},
                                {"Name": "PhoneNumber", "Value": 254712345678},
                            ]
                        },
                    }
                }
            },
            format="json",
            **callback_kwargs,
        )
        self.assertEqual(cb_resp.status_code, status.HTTP_200_OK)
        booking = Booking.objects.get(id=booking_id)
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(booking.mpesa_payments.get(stage="DEPOSIT").mpesa_receipt, "NLJ7RT61SV")
        self.assertTrue(booking.whatsapp_coordination.unlocked)
