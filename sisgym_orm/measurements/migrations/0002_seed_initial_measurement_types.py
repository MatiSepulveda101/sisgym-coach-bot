from django.db import migrations

from measurements.services import seed_initial_measurement_types


def forwards(apps, schema_editor):
    seed_initial_measurement_types(apps)


class Migration(migrations.Migration):

    dependencies = [
        ("measurements", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
