from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("marketplace", "0003_providerprofile_profile_photo")]

    operations = [
        migrations.AlterField(
            model_name="mpesapayment",
            name="booking",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="mpesa_payments", to="marketplace.booking"),
        ),
        migrations.AddField(
            model_name="mpesapayment",
            name="stage",
            field=models.CharField(choices=[("DEPOSIT", "Booking deposit"), ("BALANCE", "Remaining balance")], default="DEPOSIT", max_length=12),
        ),
    ]

