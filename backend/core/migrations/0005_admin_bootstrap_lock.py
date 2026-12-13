from django.db import migrations, models


def create_lock_row(apps, schema_editor):
    apps.get_model("core", "AdminBootstrapLock").objects.using(schema_editor.connection.alias).get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("core", "0004_admin_verification_audit")]

    operations = [
        migrations.CreateModel(
            name="AdminBootstrapLock",
            fields=[("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False))],
        ),
        migrations.RunPython(create_lock_row, migrations.RunPython.noop),
    ]
