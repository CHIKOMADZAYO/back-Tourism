from decimal import Decimal
from unittest.mock import MagicMock
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from ai_engine.huggingface_service import _hf_generate_text
from core.constants import COASTAL_HUBS
from marketplace.models import Experience, ProviderProfile

User = get_user_model()


class AIEngineTests(APITestCase):
    def setUp(self):
        self.guide = User.objects.create_user(
            username="lamu_guide",
            email="lamu@example.com",
            password="Password123!",
            role=User.Role.TOUR_GUIDE,
            phone_number="+254722888999",
            coastal_hub="LAMU",
            is_verified=True,
        )
        self.profile = ProviderProfile.objects.create(
            user=self.guide,
            provider_type=User.Role.TOUR_GUIDE,
            coastal_hub="LAMU",
            latitude=COASTAL_HUBS["LAMU"]["lat"],
            longitude=COASTAL_HUBS["LAMU"]["lng"],
            safety_gear_certified=True,
            safety_score=4.9,
            max_capacity=6,
            is_available=True,
        )
        Experience.objects.create(
            provider=self.profile,
            title="Lamu Mangrove Canoe Trail",
            category=Experience.Category.MANGROVE_ECO,
            coastal_hub="LAMU",
            description="Silent paddle-canoe expedition through Lamu mangrove nurseries",
            price_kes=Decimal("4400.00"),
            max_guests=6,
            eco_daily_limit=10,
            jetty_meeting_point="Shela Dock",
        )

    def test_heatmap_and_nlp_search(self):
        heat = self.client.get("/api/ai/heatmap/")
        self.assertEqual(heat.status_code, status.HTTP_200_OK)
        self.assertEqual(len(heat.data["zones"]), 6)

        nlp = self.client.post(
            "/api/ai/nlp-search/",
            {"query": "quiet mangrove canoe in Lamu"},
            format="json",
        )
        self.assertEqual(nlp.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(nlp.data["results"]), 1)
        self.assertEqual(nlp.data["results"][0]["coastal_hub"], "LAMU")

    def test_non_chat_model_falls_back_gracefully(self):
        mock_client = MagicMock()
        mock_client.chat_completion.side_effect = [
            Exception(
                "The requested model 'google/medgemma-2-E4B-it' is not a chat model. model_not_supported"
            ),
            MagicMock(
                choices=[MagicMock(message=MagicMock(content="Redistribute 1 dhow to Diani."))]
            ),
        ]
        mock_client.text_generation.side_effect = Exception("Not available as text_generation")

        import ai_engine.huggingface_service as hf_svc
        hf_svc._hf_cooldown_until = 0.0
        hf_svc._unsupported_models.clear()

        text, model_used = _hf_generate_text(
            mock_client,
            "google/medgemma-2-E4B-it",
            "Forecast coastal demand",
        )
        self.assertEqual(text, "Redistribute 1 dhow to Diani.")
        self.assertEqual(model_used, "huggingface:Qwen/Qwen2.5-7B-Instruct")

    def test_402_payment_required_trips_circuit_breaker(self):
        import ai_engine.huggingface_service as hf_svc
        hf_svc._hf_cooldown_until = 0.0
        hf_svc._unsupported_models.clear()

        mock_client = MagicMock()
        mock_client.chat_completion.side_effect = Exception(
            "Client error '402 Payment Required' for url 'https://router.huggingface.co/v1/chat/completions'"
        )
        text, model_used = _hf_generate_text(
            mock_client,
            "meta-llama/Llama-3.1-8B-Instruct",
            "Forecast coastal demand",
        )
        self.assertIsNone(text)
        self.assertIsNone(model_used)
        self.assertGreater(hf_svc._hf_cooldown_until, 0.0)
        hf_svc._hf_cooldown_until = 0.0
