from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('marketplace', '0002_providerprofile_bmu_endorsement_ref_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='providerprofile',
            name='profile_photo',
            field=models.FileField(blank=True, null=True, upload_to='provider_photos/'),
        ),
    ]

