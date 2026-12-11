from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0003_alter_user_kyc_status_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="AdminVerificationAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("admin_username", models.CharField(max_length=150)),
                ("provider_username", models.CharField(max_length=150)),
                ("provider_role", models.CharField(max_length=20)),
                ("decision", models.CharField(choices=[("VERIFIED", "Verified"), ("REJECTED", "Rejected"), ("PENDING", "Returned to pending")], max_length=20)),
                ("previous_kyc_status", models.CharField(max_length=20)),
                ("new_kyc_status", models.CharField(max_length=20)),
                ("reason", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("admin", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="verification_audit_actions", to=settings.AUTH_USER_MODEL)),
                ("provider", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="verification_audit_events", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]
