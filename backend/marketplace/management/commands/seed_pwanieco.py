import os
from datetime import date, timedelta
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from ai_engine.optimizer import recompute_demand_heatmap
from core.constants import COASTAL_HUBS
from marketplace.models import Booking, Experience, ProviderProfile
from marketplace.unsplash_service import fill_missing_experience_images, photo_url_for_experience

User = get_user_model()


class Command(BaseCommand):
    help = "Seeds coastal Kenya providers, experiences, and initial demand heatmap for PwaniEco."

    def handle(self, *args, **options):
        demo_password = os.environ.get("PWANIECO_DEMO_PASSWORD", "").strip()
        if not demo_password:
            demo_password = "PwaniTourist2026!"
            self.stdout.write(
                self.style.WARNING(
                    "PWANIECO_DEMO_PASSWORD is not set; using the built-in demo passwords. "
                    "Set PWANIECO_DEMO_PASSWORD before seeding a public deployment."
                )
            )
        if Experience.objects.exists():
            fill_missing_experience_images(log=self.stdout.write)
            recompute_demand_heatmap()
            self.stdout.write(self.style.SUCCESS("PwaniEco database already seeded; backfilled images and refreshed AI heatmap."))
            return

        # Demo Tourist (can sign in or register fresh)
        tourist, _ = User.objects.get_or_create(
            username="amina_tourist",
            defaults={
                "email": "amina@example.com",
                "first_name": "Amina",
                "last_name": "Wanjiku",
                "role": User.Role.TOURIST,
                "phone_number": "+254712345601",
                "coastal_hub": "DIANI",
                "is_verified": True,
                "kyc_status": User.KYCStatus.NOT_REQUIRED,
            },
        )
        tourist.set_password(demo_password)
        tourist.save()

        providers_spec = [
            {
                "username": "capt_hamisi",
                "first_name": "Hamisi",
                "last_name": "Juma",
                "role": User.Role.BOAT_CAPTAIN,
                "hub": "DIANI",
                "phone": "+254722100201",
                "vessel": "MV Kaskazi Dhow",
                "reg": "KMA-KW-402",
                "cap": 10,
                "safety": 4.9,
                "available": True,
                "exp": {
                    "title": "Diani Coral Reef Glass-Bottom Dhow Charter",
                    "category": Experience.Category.BOAT_CHARTER,
                    "price": Decimal("6500.00"),
                    "duration": 3.5,
                    "eco_limit": 16,
                    "current_bookings": 4,
                    "jetty": "Kongo River Sandbar Jetty, Diani",
                    "image": "",
                    "desc": "Traditional Swahili wooden dhow excursion across Diani outer reef with marine biologist commentary, life jackets, and reef-safe snorkel stops.",
                },
            },
            {
                "username": "capt_bakari",
                "first_name": "Bakari",
                "last_name": "Mwangi",
                "role": User.Role.BOAT_CAPTAIN,
                "hub": "WATAMU",
                "phone": "+254722100202",
                "vessel": "Watamu Eco-Safari I",
                "reg": "KMA-KL-118",
                "cap": 12,
                "safety": 4.8,
                "available": True,
                "exp": {
                    "title": "Watamu Marine Park Coral Garden Snorkel",
                    "category": Experience.Category.REEF_SNORKEL,
                    "price": Decimal("5200.00"),
                    "duration": 3.0,
                    "eco_limit": 14,
                    "current_bookings": 2,
                    "jetty": "Blue Bay Marine Park Jetty, Watamu",
                    "image": "",
                    "desc": "Low-wake marine park boat charter to Turtle Bay coral gardens in partnership with Watamu BMU reef monitors.",
                },
            },
            {
                "username": "guide_fatuma",
                "first_name": "Fatuma",
                "last_name": "Omar",
                "role": User.Role.TOUR_GUIDE,
                "hub": "LAMU",
                "phone": "+254722100203",
                "vessel": "Shela Mangrove Canoe",
                "reg": "TRA-LM-884",
                "cap": 6,
                "safety": 4.95,
                "available": True,
                "exp": {
                    "title": "Lamu Mangrove Conservation Canoe Trail",
                    "category": Experience.Category.MANGROVE_ECO,
                    "price": Decimal("4400.00"),
                    "duration": 2.5,
                    "eco_limit": 10,
                    "current_bookings": 2,
                    "jetty": "Shela Seafront Mangrove Dock, Lamu",
                    "image": "",
                    "desc": "Silent paddle-canoe expedition through Pate and Lamu mangrove nurseries led by a certified CFA eco-guide.",
                },
            },
            {
                "username": "capt_salim",
                "first_name": "Salim",
                "last_name": "Kassim",
                "role": User.Role.BOAT_CAPTAIN,
                "hub": "KILIFI",
                "phone": "+254722100204",
                "vessel": "Kilifi Creek Jahazi",
                "reg": "KMA-KL-290",
                "cap": 10,
                "safety": 4.85,
                "available": True,
                "exp": {
                    "title": "Kilifi Creek Bioluminescent Sunset Dhow",
                    "category": Experience.Category.BOAT_CHARTER,
                    "price": Decimal("5800.00"),
                    "duration": 3.0,
                    "eco_limit": 12,
                    "current_bookings": 3,
                    "jetty": "Kilifi Boatyard Jetty, Kilifi Creek",
                    "image": "",
                    "desc": "Golden-hour sailing up Kilifi Creek past mangrove roosts and bioluminescent coves with full VHF safety gear.",
                },
            },
            {
                "username": "guide_asha",
                "first_name": "Asha",
                "last_name": "Said",
                "role": User.Role.TOUR_GUIDE,
                "hub": "MOMBASA",
                "phone": "+254722100205",
                "vessel": "",
                "reg": "TRA-MB-519",
                "cap": 8,
                "safety": 4.75,
                "available": False,  # Unavailable in Mombasa so tourists can immediately test AI fallback matching!
                "exp": {
                    "title": "Mombasa Old Port & Tudor Mangrove Heritage Walk",
                    "category": Experience.Category.GUIDED_TOUR,
                    "price": Decimal("3800.00"),
                    "duration": 2.5,
                    "eco_limit": 12,
                    "current_bookings": 12,
                    "jetty": "Old Port Customs Jetty, Mombasa",
                    "image": "",
                    "desc": "Coastal heritage & Tudor Creek mangrove restoration tour (currently at daily eco-capacity — triggers PwaniEco AI Allocation!).",
                },
            },
        ]

        created_exps = []
        for spec in providers_spec:
            u, _ = User.objects.get_or_create(
                username=spec["username"],
                defaults={
                    "email": f"{spec['username']}@pwanieco.ke",
                    "first_name": spec["first_name"],
                    "last_name": spec["last_name"],
                    "role": spec["role"],
                    "phone_number": spec["phone"],
                    "coastal_hub": spec["hub"],
                    "is_verified": True,
                    "kyc_status": User.KYCStatus.VERIFIED,
                },
            )
            u.set_password(demo_password)
            u.save()

            hub_info = COASTAL_HUBS[spec["hub"]]
            prof, _ = ProviderProfile.objects.get_or_create(
                user=u,
                defaults={
                    "provider_type": spec["role"],
                    "coastal_hub": spec["hub"],
                    "latitude": hub_info["lat"],
                    "longitude": hub_info["lng"],
                    "vessel_name": spec["vessel"],
                    "vessel_registration": spec["reg"] if spec["role"] == User.Role.BOAT_CAPTAIN else "",
                    "guiding_license": spec["reg"] if spec["role"] == User.Role.TOUR_GUIDE else "",
                    "kma_certificate_number": f"KMA-CERT-{spec['reg']}" if spec["role"] == User.Role.BOAT_CAPTAIN else "",
                    "bmu_endorsement_ref": f"BMU-{spec['hub']}-{u.id:03d}",
                    "safety_gear_certified": True,
                    "safety_score": spec["safety"],
                    "max_capacity": spec["cap"],
                    "is_available": spec["available"],
                    "bmu_name": hub_info["bmu"],
                    "cfa_name": hub_info["cfa"],
                    "rating_avg": spec["safety"],
                    "completed_trips": 14,
                },
            )

            e = spec["exp"]
            exp, _ = Experience.objects.get_or_create(
                provider=prof,
                title=e["title"],
                defaults={
                    "category": e["category"],
                    "coastal_hub": spec["hub"],
                    "description": e["desc"],
                    "price_kes": e["price"],
                    "duration_hours": e["duration"],
                    "max_guests": spec["cap"],
                    "eco_daily_limit": e["eco_limit"],
                    "current_daily_bookings": e["current_bookings"],
                    "jetty_meeting_point": e["jetty"],
                    "image_url": photo_url_for_experience(spec["hub"], e["category"], e["title"]) or e["image"],
                    "is_active": True,
                    "is_approved_by_admin": True,
                },
            )
            created_exps.append(exp)

        # Create realistic bookings across hubs so the AI demand heatmap displays Red / Yellow / Green variation
        tomorrow = date.today() + timedelta(days=1)
        for idx in range(4):
            Booking.objects.create(
                tourist=tourist,
                experience=created_exps[0],
                assigned_provider=created_exps[0].provider,
                scheduled_date=tomorrow + timedelta(days=idx),
                guest_count=2,
                total_amount_kes=Decimal("13000.00"),
                status=Booking.Status.PENDING_PROVIDER,
            )

        recompute_demand_heatmap()
        self.stdout.write(self.style.SUCCESS("Seeded PwaniEco providers, experiences, bookings, and AI heatmap."))
