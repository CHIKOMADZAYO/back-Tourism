from getpass import getpass

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create an initial custom-dashboard administrator account."

    def handle(self, *args, **options):
        User = get_user_model()
        username = input("Admin username: ").strip()
        email = input("Admin email: ").strip().lower()
        password = getpass("Admin password (minimum 8 characters): ")
        if len(password) < 8:
            raise CommandError("Password must be at least 8 characters.")
        if User.objects.filter(username__iexact=username).exists():
            raise CommandError("That username already exists.")
        if User.objects.filter(email__iexact=email).exists():
            raise CommandError("That email address already exists.")
        admin = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            role=User.Role.ADMIN,
            is_verified=True,
            kyc_status=User.KYCStatus.VERIFIED,
            is_staff=False,
            coastal_hub="MOMBASA",
        )
        self.stdout.write(self.style.SUCCESS(f"Custom dashboard admin created: {admin.username}"))
