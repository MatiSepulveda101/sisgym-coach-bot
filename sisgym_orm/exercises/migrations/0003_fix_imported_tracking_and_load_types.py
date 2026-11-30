from django.db import migrations

from exercises.services import (
    default_load_convention_note,
    infer_external_equipment_and_tracking,
    seed_base_muscles_and_equipment,
)


def forwards(apps, schema_editor):
    seed_base_muscles_and_equipment(apps)
    Exercise = apps.get_model("exercises", "Exercise")
    Equipment = apps.get_model("exercises", "Equipment")
    ExerciseEquipment = apps.get_model("exercises", "ExerciseEquipment")

    equip_by_code = {eq.code: eq for eq in Equipment.objects.all()}

    for ex in Exercise.objects.filter(tracking_type="reps_only").iterator():
        new_track, new_load, inferred_eq_code = infer_external_equipment_and_tracking(
            ex.name,
            ex.tracking_type,
            ex.load_type,
        )
        if new_track == ex.tracking_type and new_load == ex.load_type:
            continue

        ex.tracking_type = new_track
        ex.load_type = new_load
        ex.load_convention_note = default_load_convention_note(
            tracking_type=new_track,
            load_type=new_load,
            is_unilateral=ex.is_unilateral,
        )
        ex.save(update_fields=["tracking_type", "load_type", "load_convention_note", "updated_at"])

        if inferred_eq_code and inferred_eq_code in equip_by_code:
            eq_obj = equip_by_code[inferred_eq_code]
            ExerciseEquipment.objects.get_or_create(
                exercise=ex,
                equipment=eq_obj,
                defaults={"quantity": 1, "is_optional": False},
            )
            # Retirar bodyweight_floor solo si era el marcador por defecto al importar sin equipo
            ExerciseEquipment.objects.filter(
                exercise=ex,
                equipment__code="bodyweight_floor",
            ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("exercises", "0002_seed_base_catalog"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
