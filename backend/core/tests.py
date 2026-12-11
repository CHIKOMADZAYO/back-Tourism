import shutil
import tempfile
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from .models import KYCDocument

User = get_user_model()

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"
VALID_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"


class CustomJWTAndKYCWorkflowTests(APITestCase):
    def setUp(self):
        self.kyc_dir = tempfile.mkdtemp(prefix="pwanieco_test_kyc_")
        self.override = override_settings(
            PRIVATE_KYC_ROOT=self.kyc_dir,
            PWANIECO_ADMIN_PASSCODE="test-admin-passcode",
        )
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.kyc_dir, ignore_errors=True)

    def test_custom_jwt_claims_and_kyc_upload_verification_lifecycle(self):
        # 1. Claim Admin
        admin_res = self.client.post(
            "/api/auth/admin-bootstrap/",
            {
                "username": "coastal_admin",
                "email": "admin@pwanieco.ke",
                "password": "AdminPassword2026!",
                "passcode": "test-admin-passcode",
            },
            format="json",
        )
        self.assertEqual(admin_res.status_code, status.HTTP_201_CREATED)
        admin_access = admin_res.data["tokens"]["access"]
        decoded_admin = AccessToken(admin_access)
        self.assertEqual(decoded_admin["role"], User.Role.ADMIN)
        self.assertTrue(decoded_admin["is_verified"])
        self.assertEqual(decoded_admin["coastal_hub"], "MOMBASA")

        # 2. Register Boat Captain with initial KYC numbers
        capt_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "capt_juma",
                "email": "juma@pwanieco.ke",
                "password": "CaptainPassword2026!",
                "first_name": "Juma",
                "last_name": "Bakari",
                "role": User.Role.BOAT_CAPTAIN,
                "phone_number": "+254722999111",
                "coastal_hub": "WATAMU",
                "national_id_or_passport": "29481722",
                "vessel_name": "MV Watamu Star",
                "vessel_registration": "KMA-WT-551",
                "kma_certificate_number": "KMA-CAP-8812",
                "bmu_endorsement_ref": "WATAMU-BMU-2026-09",
                "max_capacity": 10,
            },
            format="json",
        )
        self.assertEqual(capt_res.status_code, status.HTTP_201_CREATED)
        capt_id = capt_res.data["user"]["id"]
        capt_access = capt_res.data["tokens"]["access"]
        capt_refresh = capt_res.data["tokens"]["refresh"]

        decoded_capt = AccessToken(capt_access)
        self.assertEqual(decoded_capt["role"], User.Role.BOAT_CAPTAIN)
        self.assertFalse(decoded_capt["is_verified"])
        self.assertEqual(decoded_capt["coastal_hub"], "WATAMU")
        self.assertEqual(decoded_capt["kyc_status"], User.KYCStatus.PENDING_REVIEW)

        # 3. Admin cannot verify Boat Captain before required KYC documents are uploaded
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin_access}")
        premature_verify = self.client.patch(
            f"/api/admin/users/{capt_id}/verify/",
            {"is_verified": True},
            format="json",
        )
        self.assertEqual(premature_verify.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("missing_documents", premature_verify.data)
        self.assertEqual(
            set(premature_verify.data["missing_documents"]),
            {
                KYCDocument.DocType.NATIONAL_ID_PASSPORT,
                KYCDocument.DocType.KMA_CAPTAIN_CERT,
                KYCDocument.DocType.BMU_ENDORSEMENT,
            },
        )

        # 4. Upload KYC documents (National ID PNG, KMA Captain Cert PDF, BMU Endorsement JPEG)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {capt_access}")
        kyc_upload = self.client.post(
            "/api/kyc/",
            {
                "national_id_or_passport": "29481722",
                "kma_certificate_number": "KMA-CAP-8812",
                "bmu_endorsement_ref": "WATAMU-BMU-2026-09",
                "national_id_document": SimpleUploadedFile("id.png", VALID_PNG, content_type="image/png"),
                "kma_captain_certificate": SimpleUploadedFile("kma_cert.pdf", VALID_PDF, content_type="application/pdf"),
                "bmu_endorsement_document": SimpleUploadedFile("bmu.jpg", VALID_JPEG, content_type="image/jpeg"),
            },
            format="multipart",
        )
        self.assertEqual(kyc_upload.status_code, status.HTTP_200_OK)
        self.assertEqual(kyc_upload.data["kyc_status"], User.KYCStatus.PENDING_REVIEW)
        self.assertEqual(kyc_upload.data["missing_documents"], [])
        self.assertEqual(len(kyc_upload.data["documents"]), 3)

        # 5. Reject spoofed file signature (.pdf with non-PDF bytes)
        spoof_res = self.client.post(
            "/api/kyc/",
            {
                "doc_type": KYCDocument.DocType.TRA_GUIDE_LICENSE,
                "file": SimpleUploadedFile("fake.pdf", b"NOT_A_REAL_PDF", content_type="application/pdf"),
            },
            format="multipart",
        )
        self.assertEqual(spoof_res.status_code, status.HTTP_400_BAD_REQUEST)

        # 6. Owner can download their uploaded document
        owner_dl = self.client.get(f"/api/kyc/documents/{capt_id}/{KYCDocument.DocType.KMA_CAPTAIN_CERT}/")
        self.assertEqual(owner_dl.status_code, status.HTTP_200_OK)
        self.assertEqual(owner_dl["X-Content-Type-Options"], "nosniff")

        # 7. Tourist registers normal way with home UK WhatsApp number (no KYC documents required)
        self.client.credentials()
        tourist_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "oliver_uk_tourist",
                "email": "oliver@example.co.uk",
                "password": "TouristPassword2026!",
                "role": User.Role.TOURIST,
                "whatsapp_number": "+44 7700 900123",
                "coastal_hub": "DIANI",
            },
            format="json",
        )
        self.assertEqual(tourist_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(tourist_res.data["user"]["phone_number"], "+447700900123")
        self.assertEqual(tourist_res.data["user"]["whatsapp_number"], "+447700900123")
        self.assertEqual(tourist_res.data["user"]["whatsapp_wa_me_digits"], "447700900123")
        self.assertFalse(tourist_res.data["user"]["kyc_required"])
        self.assertEqual(tourist_res.data["user"]["kyc_status"], User.KYCStatus.NOT_REQUIRED)
        self.assertEqual(tourist_res.data["user"]["required_kyc_documents"], [])

        tourist_access = tourist_res.data["tokens"]["access"]
        decoded_tourist = AccessToken(tourist_access)
        self.assertEqual(decoded_tourist["role"], User.Role.TOURIST)
        self.assertTrue(decoded_tourist["is_verified"])
        self.assertEqual(decoded_tourist["coastal_hub"], "DIANI")
        self.assertEqual(decoded_tourist["kyc_status"], User.KYCStatus.NOT_REQUIRED)

        # Tourist cannot upload KYC documents (only Captain & Tour Guide do)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tourist_access}")
        tourist_kyc_post = self.client.post(
            "/api/kyc/",
            {
                "national_id_document": SimpleUploadedFile("id.png", VALID_PNG, content_type="image/png"),
            },
            format="multipart",
        )
        self.assertEqual(tourist_kyc_post.status_code, status.HTTP_403_FORBIDDEN)

        # Tourist CANNOT download Captain's KYC document (403)
        forbidden_dl = self.client.get(f"/api/kyc/documents/{capt_id}/{KYCDocument.DocType.KMA_CAPTAIN_CERT}/")
        self.assertEqual(forbidden_dl.status_code, status.HTTP_403_FORBIDDEN)

        # Ensure public providers listing does not leak national_id_or_passport
        pub_providers = self.client.get("/api/providers/")
        self.assertEqual(pub_providers.status_code, status.HTTP_200_OK)
        for p in pub_providers.data:
            self.assertNotIn("national_id_or_passport", p)

        # 8. Admin downloads Captain's KYC document & approves verification
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin_access}")
        admin_dl = self.client.get(f"/api/kyc/documents/{capt_id}/{KYCDocument.DocType.KMA_CAPTAIN_CERT}/")
        self.assertEqual(admin_dl.status_code, status.HTTP_200_OK)

        verify_res = self.client.patch(
            f"/api/admin/users/{capt_id}/verify/",
            {"is_verified": True, "safety_gear_certified": True},
            format="json",
        )
        self.assertEqual(verify_res.status_code, status.HTTP_200_OK)
        self.assertTrue(verify_res.data["is_verified"])
        self.assertEqual(verify_res.data["kyc_status"], User.KYCStatus.VERIFIED)

        # 9. Refreshing Captain's JWT updates is_verified and kyc_status inside the token payload
        self.client.credentials()
        refresh_res = self.client.post(
            "/api/auth/token/refresh/",
            {"refresh": capt_refresh},
            format="json",
        )
        self.assertEqual(refresh_res.status_code, status.HTTP_200_OK)
        refreshed_access = AccessToken(refresh_res.data["access"])
        self.assertTrue(refreshed_access["is_verified"])
        self.assertEqual(refreshed_access["kyc_status"], User.KYCStatus.VERIFIED)
        self.assertEqual(refreshed_access["role"], User.Role.BOAT_CAPTAIN)
        self.assertEqual(refreshed_access["coastal_hub"], "WATAMU")

    def test_international_whatsapp_numbers_and_tourist_login(self):
        # Supports US (+1), German (0049...), and Kenyan local (07...) formats
        us_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "maya_us",
                "email": "maya@example.com",
                "password": "TouristPassword2026!",
                "whatsapp_number": "+1 (415) 555-2671",
            },
            format="json",
        )
        self.assertEqual(us_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(us_res.data["user"]["phone_number"], "+14155552671")
        self.assertEqual(us_res.data["user"]["whatsapp_wa_me_digits"], "14155552671")

        de_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "lukas_de",
                "email": "lukas@example.de",
                "password": "TouristPassword2026!",
                "whatsapp_number": "0049 171 1234567",
            },
            format="json",
        )
        self.assertEqual(de_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(de_res.data["user"]["phone_number"], "+491711234567")
        self.assertEqual(de_res.data["user"]["whatsapp_wa_me_digits"], "491711234567")

        # Non-Kenyan local number starting with 0 without country code asks for country code
        bad_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "bad_local",
                "email": "bad@example.co.uk",
                "password": "TouristPassword2026!",
                "whatsapp_number": "07700900123",
            },
            format="json",
        )
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("whatsapp_number", bad_res.data)

        # Normal Tourist login works immediately without KYC
        login_res = self.client.post(
            "/api/auth/login/",
            {"username": "maya_us", "password": "TouristPassword2026!"},
            format="json",
        )
        self.assertEqual(login_res.status_code, status.HTTP_200_OK)
        self.assertTrue(login_res.data["user"]["is_verified"])
        self.assertEqual(login_res.data["user"]["kyc_status"], User.KYCStatus.NOT_REQUIRED)

        # Login form asks for an email address, so email must work even when
        # the account username differs from the email (seed/admin accounts).
        email_login_res = self.client.post(
            "/api/auth/login/",
            {"username": "MAYA@example.com", "password": "TouristPassword2026!"},
            format="json",
        )
        self.assertEqual(email_login_res.status_code, status.HTTP_200_OK)
        self.assertEqual(email_login_res.data["user"]["username"], "maya_us")

        # Wrong password still returns a clean 401 detail (no path prefixing server-side)
        bad_login_res = self.client.post(
            "/api/auth/login/",
            {"username": "maya@example.com", "password": "WrongPassword2026!"},
            format="json",
        )
        self.assertEqual(bad_login_res.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(bad_login_res.data["detail"], "Invalid credentials.")

    def test_tour_guide_tra_license_upload_and_rejection(self):
        admin = User.objects.create_user(
            username="admin_main",
            email="admin2@pwanieco.ke",
            password="AdminPassword2026!",
            role=User.Role.ADMIN,
            is_verified=True,
            kyc_status=User.KYCStatus.VERIFIED,
            coastal_hub="MOMBASA",
        )
        guide_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "guide_mwangi",
                "email": "mwangi@pwanieco.ke",
                "password": "GuidePassword2026!",
                "role": User.Role.TOUR_GUIDE,
                "phone_number": "+254711000222",
                "coastal_hub": "LAMU",
                "guiding_license": "TRA-LM-102",
            },
            format="json",
        )
        self.assertEqual(guide_res.status_code, status.HTTP_201_CREATED)
        guide_id = guide_res.data["user"]["id"]
        guide_access = guide_res.data["tokens"]["access"]

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {guide_access}")
        tra_res = self.client.post(
            "/api/kyc/",
            {
                "tra_license_document": SimpleUploadedFile("tra_license.pdf", VALID_PDF, content_type="application/pdf"),
            },
            format="multipart",
        )
        self.assertEqual(tra_res.status_code, status.HTTP_200_OK)
        self.assertEqual(tra_res.data["documents"][0]["doc_type"], KYCDocument.DocType.TRA_GUIDE_LICENSE)

        self.client.force_authenticate(user=admin)
        reject_res = self.client.patch(
            f"/api/admin/users/{guide_id}/verify/",
            {
                "kyc_status": User.KYCStatus.REJECTED,
                "kyc_rejection_reason": "TRA license image is expired.",
            },
            format="json",
        )
        self.assertEqual(reject_res.status_code, status.HTTP_200_OK)
        self.assertFalse(reject_res.data["is_verified"])
        self.assertEqual(reject_res.data["kyc_status"], User.KYCStatus.REJECTED)
        self.assertEqual(reject_res.data["kyc_rejection_reason"], "TRA license image is expired.")

    def test_revenue_split_config_matches_settings(self):
        res = self.client.get("/api/revenue-split/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        split = settings.REVENUE_SPLIT
        self.assertEqual(res.data["provider_percent"], split["provider_percent"])
        self.assertEqual(res.data["bmu_percent"], split["bmu_percent"])
        self.assertEqual(res.data["cfa_percent"], split["cfa_percent"])
        self.assertEqual(res.data["platform_percent"], split["platform_percent"])
        self.assertEqual(res.data["community_percent"], split["bmu_percent"] + split["cfa_percent"])
        self.assertEqual(res.data["total_percent"], 100)
