from django.db import migrations

from exercises.services import seed_base_muscles_and_equipment


def forwards(apps, schema_editor):
    seed_base_muscles_and_equipment(apps)


class Migration(migrations.Migration):

    dependencies = [
        ("exercises", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
