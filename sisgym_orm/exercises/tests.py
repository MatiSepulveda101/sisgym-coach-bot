from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.urls import reverse

from accounts.models import AthleteProfile, CoachProfile, User

from .models import Equipment, Exercise, ExerciseEquipment, ExerciseSecondaryMuscle, MuscleGroup
from .services import (
    create_or_update_exercise,
    get_visible_exercises_for_user,
    import_exercises_catalog_from_json,
    seed_default_exercises_for_operator,
)


class ExerciseCatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff_user = User.objects.create_superuser("admin@example.com", "Pass-12345")
        cls.coach1_user = User.objects.create_user("coach1@example.com", "Pass-12345")
        cls.coach1 = CoachProfile.objects.create(user=cls.coach1_user, display_name="Coach Uno")

        cls.coach2_user = User.objects.create_user("coach2@example.com", "Pass-12345")
        cls.coach2 = CoachProfile.objects.create(user=cls.coach2_user, display_name="Coach Dos")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

    def test_seed_migration_populated_muscles_and_equipment_and_catalog_seeds_exercises(self):
        self.assertGreaterEqual(MuscleGroup.objects.count(), 10)
        self.assertGreaterEqual(Equipment.objects.count(), 10)
        seeded = seed_default_exercises_for_operator(self.staff_user)
        self.assertGreaterEqual(len(seeded), 8)

        # Atleta sin perfil de entrenador recibe 403 en el catálogo completo del sistema
        self.client.force_login(self.athlete_user)
        self.assertEqual(self.client.get(reverse("exercises:catalog")).status_code, 403)
        self.assertEqual(self.client.get(reverse("exercises:create")).status_code, 403)

        # Entrenador accede al catálogo completo
        self.client.force_login(self.coach1_user)
        res = self.client.get(reverse("exercises:catalog"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Press de banca con barra")
        self.assertContains(res, "Zancada búlgara con mancuernas")

    def test_exercise_database_constraints_and_variant_cycle_prevention(self):
        chest = MuscleGroup.objects.get(code="chest")
        triceps = MuscleGroup.objects.get(code="triceps")

        # Compatibilidad tracking_type / load_type en BD
        with self.assertRaises(IntegrityError), transaction.atomic():
            Exercise.objects.create(
                name="Inválido carga",
                primary_muscle_group=chest,
                tracking_type=Exercise.TrackingType.REPS_LOAD,
                load_type=Exercise.LoadType.NONE,
                created_by=self.coach1_user,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Exercise.objects.create(
                name="Inválido solo reps",
                primary_muscle_group=chest,
                tracking_type=Exercise.TrackingType.REPS_ONLY,
                load_type=Exercise.LoadType.EXTERNAL_WEIGHT,
                created_by=self.coach1_user,
            )

        ex1 = create_or_update_exercise(
            actor=self.coach1_user,
            data={
                "name": "Fondos en paralelas",
                "primary_muscle_group": chest,
                "tracking_type": Exercise.TrackingType.REPS_LOAD,
                "load_type": Exercise.LoadType.BODYWEIGHT,
                "visibility": Exercise.Visibility.PRIVATE,
            },
            secondary_muscles=[triceps],
        )
        # No permite repetir el músculo primario como secundario
        with self.assertRaises(ValidationError):
            create_or_update_exercise(
                actor=self.coach1_user,
                data={
                    "name": "Músculo repetido",
                    "primary_muscle_group": chest,
                    "tracking_type": Exercise.TrackingType.REPS_LOAD,
                    "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
                    "visibility": Exercise.Visibility.PRIVATE,
                },
                secondary_muscles=[chest],
            )

        # Auto-variante y ciclo en cadena rechazados
        with self.assertRaises(IntegrityError), transaction.atomic():
            Exercise.objects.filter(pk=ex1.pk).update(parent_variant=ex1)

        ex2 = create_or_update_exercise(
            actor=self.coach1_user,
            data={
                "name": "Fondos inclinados",
                "parent_variant": ex1,
                "primary_muscle_group": chest,
                "tracking_type": Exercise.TrackingType.REPS_LOAD,
                "load_type": Exercise.LoadType.BODYWEIGHT,
                "visibility": Exercise.Visibility.PRIVATE,
            },
        )
        with self.assertRaises(ValidationError):
            create_or_update_exercise(
                actor=self.coach1_user,
                instance=ex1,
                data={
                    "name": "Fondos en paralelas",
                    "parent_variant": ex2,
                    "primary_muscle_group": chest,
                    "tracking_type": Exercise.TrackingType.REPS_LOAD,
                    "load_type": Exercise.LoadType.BODYWEIGHT,
                    "visibility": Exercise.Visibility.PRIVATE,
                },
            )

        with self.assertRaises(ProtectedError):
            chest.delete()

    def test_private_visibility_isolation_and_coach_creation_via_http(self):
        seed_default_exercises_for_operator(self.staff_user)
        chest = MuscleGroup.objects.get(code="chest")
        dumbbell = Equipment.objects.get(code="dumbbell")

        # Coach 1 crea ejercicio privado (no puede publicar global)
        with self.assertRaises(PermissionDenied):
            create_or_update_exercise(
                actor=self.coach1_user,
                data={
                    "name": "Intento global",
                    "primary_muscle_group": chest,
                    "tracking_type": Exercise.TrackingType.REPS_LOAD,
                    "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
                    "visibility": Exercise.Visibility.GLOBAL,
                },
            )

        self.client.force_login(self.coach1_user)
        create_res = self.client.post(
            reverse("exercises:create"),
            {
                "name": "Press con mancuernas tempo lento",
                "primary_muscle_group": str(chest.pk),
                "equipment": [str(dumbbell.pk)],
                "tracking_type": Exercise.TrackingType.REPS_LOAD,
                "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
                "movement_pattern": Exercise.MovementPattern.HORIZONTAL_PUSH,
                "mechanic_type": Exercise.MechanicType.COMPOUND,
                "force_type": Exercise.ForceType.PUSH,
                "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
                "is_unilateral": "on",
                "recommended_tempo": "4-1-1-0",
                "coaching_cues": "Controlar descenso sin rebote",
                "visibility": Exercise.Visibility.PRIVATE,
            },
        )
        private_ex = Exercise.objects.get(name="Press con mancuernas tempo lento")
        self.assertRedirects(create_res, reverse("exercises:detail", args=[private_ex.pk]))
        self.assertIn("unilateral", private_ex.load_convention_note.lower())

        # Coach 1 lo ve; Coach 2 y Atleta reciben 403 al verlo o editarlo
        self.assertIn(private_ex, get_visible_exercises_for_user(self.coach1_user))
        self.assertNotIn(private_ex, get_visible_exercises_for_user(self.coach2_user))

        self.client.force_login(self.coach2_user)
        self.assertEqual(self.client.get(reverse("exercises:detail", args=[private_ex.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("exercises:edit", args=[private_ex.pk])).status_code, 403)
        # Tampoco puede editar un ejercicio global del sistema
        global_ex = Exercise.objects.filter(visibility=Exercise.Visibility.GLOBAL).first()
        self.assertEqual(self.client.get(reverse("exercises:edit", args=[global_ex.pk])).status_code, 403)

    def test_catalog_filters_and_sidebar_rendering(self):
        seed_default_exercises_for_operator(self.staff_user)
        self.client.force_login(self.coach1_user)
        res = self.client.get(
            reverse("exercises:catalog"),
            {"tracking_type": Exercise.TrackingType.DURATION},
        )
        self.assertContains(res, 'id="app-sidebar"')
        self.assertContains(res, "Plancha abdominal frontal")
        self.assertNotContains(res, "Remo en ergómetro")

    def test_bulk_json_catalog_import_and_video_links(self):
        summary = import_exercises_catalog_from_json(actor=self.staff_user, limit=75)
        self.assertEqual(summary["total_in_json"], 75)
        self.assertEqual(summary["created"], 75)
        self.assertEqual(Exercise.objects.filter(visibility=Exercise.Visibility.GLOBAL).count(), 75)
        self.assertEqual(
            Exercise.objects.filter(visibility=Exercise.Visibility.GLOBAL).exclude(video_url="").count(),
            75,
        )

        # Idempotencia al reimportar
        rescan = import_exercises_catalog_from_json(actor=self.staff_user, limit=25)
        self.assertEqual(rescan["created"], 0)
        self.assertEqual(rescan["updated"], 25)

        # Paginación (60 por página) y botón directo de video en catálogo
        self.client.force_login(self.coach1_user)
        p1 = self.client.get(reverse("exercises:catalog"))
        self.assertEqual(p1.status_code, 200)
        self.assertContains(p1, "Página 1 de 2")
        self.assertContains(p1, "▶ Video ↗")

        p2 = self.client.get(reverse("exercises:catalog") + "?page=2")
        self.assertEqual(p2.status_code, 200)
        self.assertContains(p2, "Página 2 de 2")

    def test_picker_api_filters_by_muscle_equipment_pattern_and_isolation(self):
        seed_default_exercises_for_operator(self.staff_user)
        chest = MuscleGroup.objects.get(code="chest")
        barbell = Equipment.objects.get(code="barbell")
        create_or_update_exercise(
            actor=self.coach2_user,
            data={
                "name": "Press secreto privado",
                "primary_muscle_group": chest,
                "tracking_type": Exercise.TrackingType.REPS_LOAD,
                "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
                "movement_pattern": Exercise.MovementPattern.HORIZONTAL_PUSH,
                "visibility": Exercise.Visibility.PRIVATE,
            },
        )

        # Entrenador 1 con include_meta y filtros combinados
        self.client.force_login(self.coach1_user)
        meta_res = self.client.get(reverse("exercises:picker_api"), {"include_meta": "1"})
        self.assertEqual(meta_res.status_code, 200)
        meta_data = meta_res.json()
        self.assertGreaterEqual(len(meta_data["muscle_groups"]), 11)
        self.assertGreaterEqual(len(meta_data["equipments"]), 11)
        names_all = [r["name"] for r in meta_data["results"]]
        self.assertNotIn("Press secreto privado", names_all)

        filtered_res = self.client.get(
            reverse("exercises:picker_api"),
            {
                "muscle_group": str(chest.pk),
                "equipment": str(barbell.pk),
                "movement_pattern": Exercise.MovementPattern.HORIZONTAL_PUSH,
                "q": "banca",
            },
        )
        self.assertEqual(filtered_res.status_code, 200)
        filtered = filtered_res.json()
        self.assertGreaterEqual(filtered["total_count"], 1)
        self.assertIn("Press de banca con barra", [r["name"] for r in filtered["results"]])

        # Atleta autenticado usa el mismo modal selector en sesiones sin ver privados ajenos
        self.client.force_login(self.athlete_user)
        ath_res = self.client.get(reverse("exercises:picker_api"), {"q": "secreto"})
        self.assertEqual(ath_res.status_code, 200)
        self.assertEqual(ath_res.json()["total_count"], 0)
