from datetime import date, datetime
from decimal import Decimal
import json
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import DataAccessGrant
from coaching.services import (
    accept_relationship,
    create_relationship_invitation,
    get_authorized_athletes_for_coach,
    revoke_category_grant,
    set_category_grant,
)
from exercises.models import Exercise, MuscleGroup
from exercises.services import seed_default_exercises_for_operator
from workouts.models import WorkoutSession
from workouts.services import add_spontaneous_exercise, finish_workout_session, record_workout_set, start_workout_session

from .models import MesocyclePhase, PlannedExercise, PlannedSession, PlannedSet, PlanRevision, RoutineTemplate, SetType, TemplateSession, TrainingPlan
from .services import (
    add_exercise_to_planned_session,
    add_exercise_to_template_session,
    add_session_to_revision,
    add_session_to_template,
    assign_template_to_athlete,
    build_ibon_suberbiola_sets,
    build_revision_publish_review,
    compute_muscle_volume_summary,
    create_blank_plan,
    create_new_plan_revision,
    create_routine_template,
    delete_planned_session,
    get_athlete_active_plans_with_sessions,
    project_draft_week_mesocycle,
    publish_plan_revision,
    save_planned_session_bundle,
    save_template_session_bundle,
    summarize_exercise_sets,
    update_planned_session,
)


class TrainingPlanAndTemplateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_superuser("admin@example.com", "Pass-12345")
        seed_default_exercises_for_operator(cls.staff)

        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Ibon")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Elena")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.rel = create_relationship_invitation(
            actor=cls.coach_user,
            coach_profile=cls.coach,
            athlete_profile=cls.athlete,
        )
        accept_relationship(relationship_id=cls.rel.pk, actor=cls.athlete_user)
        set_category_grant(
            relationship_id=cls.rel.pk,
            actor=cls.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )

        cls.bench = Exercise.objects.get(name="Press de banca con barra")
        cls.plank = Exercise.objects.get(name="Plancha abdominal frontal")
        cls.rower = Exercise.objects.get(name="Remo en ergómetro")

    def test_ibon_suberbiola_top_set_and_backoff_generation_and_tracking_validation(self):
        sets = build_ibon_suberbiola_sets(
            exercise=self.bench,
            warmup_sets=2,
            top_reps_min=6,
            top_reps_max=8,
            top_load_kg=Decimal("100"),
            top_rir=1,
            top_rest_seconds=210,
            backoff_count=2,
            backoff_reps_min=9,
            backoff_reps_max=12,
            backoff_drop_pct=Decimal("-12.50"),
            backoff_rir=1,
            backoff_rest_seconds=150,
        )
        self.assertEqual(len(sets), 5)
        self.assertEqual(sets[0]["set_type"], SetType.WARMUP)
        self.assertEqual(sets[0]["target_load_kg"], Decimal("50.0"))
        self.assertEqual(sets[2]["set_type"], SetType.TOP_SET)
        self.assertEqual(sets[2]["target_load_kg"], Decimal("100"))
        self.assertEqual(sets[2]["target_rir"], 1)
        self.assertEqual(sets[3]["set_type"], SetType.BACKOFF)
        self.assertEqual(sets[3]["target_load_kg"], Decimal("87.5"))

        # Validación por tracking_type rechaza duración en reps_load o carga en duration
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Torso/Pierna"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Torso A"})
        with self.assertRaises(ValidationError):
            add_exercise_to_template_session(
                actor=self.coach_user,
                template_session=tsess,
                exercise=self.bench,
                sets_data=[{"set_type": SetType.TOP_SET, "target_duration_seconds": 60}],
            )
        with self.assertRaises(ValidationError):
            add_exercise_to_template_session(
                actor=self.coach_user,
                template_session=tsess,
                exercise=self.plank,
                sets_data=[{"set_type": SetType.WORKING, "target_reps_min": 10, "target_load_kg": Decimal("20")}],
            )
        with self.assertRaises(ValidationError):
            add_exercise_to_template_session(
                actor=self.coach_user,
                template_session=tsess,
                exercise=self.rower,
                sets_data=[{"set_type": SetType.WORKING, "target_reps_min": 12}],
            )

    def test_template_deep_copy_and_revision_immutability_with_pending_substitution(self):
        tmpl = create_routine_template(
            actor=self.coach_user,
            data={"name": "Bloque Hipertrofia", "objective": "Progresión Torso"},
        )
        tsess1 = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Torso A"})
        tsess2 = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Pierna A"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess1,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(exercise=self.bench, top_load_kg=Decimal("90")),
        )
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess2,
            exercise=self.plank,
            sets_data=build_ibon_suberbiola_sets(exercise=self.plank, duration_seconds=50),
        )

        # Asignar plantilla a atleta mediante copia profunda
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 16),
            publish=True,
        )
        rev1 = plan.current_published_revision
        self.assertEqual(rev1.version, 1)
        self.assertEqual(rev1.sessions.count(), 2)

        # Modificar la plantilla después NO altera el plan ya asignado
        tsess3 = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Torso B"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess3,
            exercise=self.plank,
            sets_data=[{"set_type": SetType.WORKING, "target_duration_seconds": 30}],
        )
        self.assertEqual(rev1.sessions.count(), 2)

        # Intentar editar directamente una revisión publicada falla
        with self.assertRaises(ValidationError):
            add_session_to_revision(actor=self.coach_user, revision=rev1, data={"name": "No permitido"})

        # El atleta inicia Sesión 1 (Torso A), mientras Sesión 2 (Pierna A) sigue pendiente
        psess1 = rev1.sessions.get(name="Torso A")
        psess2 = rev1.sessions.get(name="Pierna A")
        ws1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess1)

        # El entrenador crea una revisión v2 y la publica: sustituye Pierna A (pendiente), pero Torso A (ya iniciada) conserva su prescripción
        rev2 = create_new_plan_revision(
            actor=self.coach_user,
            plan=plan,
            change_reason="Ajuste de volumen en pierna",
        )
        self.assertEqual(rev2.version, 2)
        self.assertEqual(rev2.sessions.count(), 1)
        self.assertEqual(rev2.sessions.first().supersedes_id, psess2.pk)

        publish_plan_revision(actor=self.coach_user, revision=rev2, replace_pending_sessions=True)
        psess1.refresh_from_db()
        psess2.refresh_from_db()
        self.assertIsNone(psess1.superseded_at)
        self.assertIsNotNone(psess2.superseded_at)
        self.assertEqual(ws1.planned_session_id, psess1.pk)

        # Al consultar sus planes activos, el atleta ve la sesión nueva de v2 + su sesión iniciada de v1 sin duplicar Pierna A
        plans_data = get_athlete_active_plans_with_sessions(self.athlete)
        session_names = [row["planned_session"].name for row in plans_data[0]["sessions"]]
        self.assertEqual(sorted(session_names), ["Pierna A", "Torso A"])

    def test_permissions_and_role_isolation_on_templates_and_plans(self):
        # Un atleta no puede acceder a vistas de plantillas/planes de entrenador
        self.client.force_login(self.athlete_user)
        self.assertEqual(self.client.get(reverse("training:template_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("training:plan_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("training:my_plan")).status_code, 200)

        # El entrenador no puede asignar un plan si el atleta revoca permiso de training
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Prueba permisos"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Sesión 1"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.plank,
            sets_data=[{"set_type": SetType.WORKING, "target_duration_seconds": 40}],
        )
        revoke_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
        )
        with self.assertRaises(PermissionDenied):
            assign_template_to_athlete(
                actor=self.coach_user,
                template=tmpl,
                athlete_profile=self.athlete,
            )

    def test_coach_can_self_train_assign_template_and_edit_own_plan(self):
        # Un usuario solo entrenador inicialmente no tiene AthleteProfile
        solo_coach_user = User.objects.create_user("selfcoach@example.com", "Pass-12345", first_name="Mateo")
        CoachProfile.objects.create(user=solo_coach_user, display_name="Mateo Coach")
        self.assertFalse(get_authorized_athletes_for_coach(solo_coach_user, category=DataAccessGrant.Category.TRAINING, require_edit=True).exists())

        self.client.force_login(solo_coach_user)
        plans_page = self.client.get(reverse("training:plan_list"))
        self.assertContains(plans_page, "Activar mi perfil de atleta para autoentrenarme")

        # Activar autoentrenamiento en 1 clic desde /training/plans/
        enable_res = self.client.post(reverse("training:plan_list"), {"action": "enable_self_training"})
        self.assertRedirects(enable_res, reverse("training:plan_list"))
        solo_coach_user.refresh_from_db()
        self.assertTrue(AthleteProfile.objects.filter(pk=solo_coach_user.pk).exists())

        authorized = get_authorized_athletes_for_coach(
            solo_coach_user,
            category=DataAccessGrant.Category.TRAINING,
            require_edit=True,
        )
        self.assertIn(solo_coach_user.athlete_profile, authorized)

        # Ahora el selector muestra al propio entrenador como Yo mismo · Autoentrenamiento
        plans_page_after = self.client.get(reverse("training:plan_list"))
        self.assertContains(plans_page_after, "Yo mismo · Autoentrenamiento")
        self.assertNotContains(plans_page_after, "Activar mi perfil de atleta para autoentrenarme")

        # Crear plan en borrador para sí mismo desde la vista de entrenador y editar sesiones
        create_res = self.client.post(
            reverse("training:plan_list"),
            {
                "athlete": str(solo_coach_user.pk),
                "name": "Mi bloque de fuerza",
                "objective": "Progresión personal",
                "mesocycle_phase": MesocyclePhase.INTENSIFICATION,
                "starts_on": "2026-11-16",
            },
        )
        own_plan = TrainingPlan.objects.get(athlete=solo_coach_user.athlete_profile, name="Mi bloque de fuerza")
        self.assertRedirects(create_res, reverse("training:plan_detail", args=[own_plan.pk]))

        detail_res = self.client.get(reverse("training:plan_detail", args=[own_plan.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "AUTOENTRENAMIENTO")
        self.assertContains(detail_res, "Agregar sesión al borrador")

        draft_rev = own_plan.revisions.get(status=PlanRevision.Status.DRAFT)
        self.client.post(
            reverse("training:plan_detail", args=[own_plan.pk]),
            {"action": "add_session", "revision_id": draft_rev.pk, "name": "Torso propio"},
        )
        psess = draft_rev.sessions.get(name="Torso propio")
        self.client.post(
            reverse("training:plan_detail", args=[own_plan.pk]),
            {
                "action": "add_exercise",
                "planned_session_id": psess.pk,
                "exercise": self.bench.pk,
                "prescription_mode": "ibon_top_backoff",
                "warmup_sets": "1",
                "top_reps_min": "6",
                "top_reps_max": "8",
                "top_load_kg": "95",
                "top_rir": "1",
                "top_rest_seconds": "180",
                "backoff_count": "1",
                "backoff_reps_min": "9",
                "backoff_reps_max": "12",
                "backoff_drop_pct": "-12.50",
                "backoff_rir": "1",
                "backoff_rest_seconds": "120",
            },
        )
        self.assertEqual(psess.exercises.count(), 1)
        self.client.post(
            reverse("training:plan_detail", args=[own_plan.pk]),
            {"action": "publish_revision", "revision_id": draft_rev.pk},
        )

        # Asignar también una plantilla propia hacia sí mismo mediante copia profunda
        tmpl = create_routine_template(actor=solo_coach_user, data={"name": "Plantilla personal"})
        tsess = add_session_to_template(actor=solo_coach_user, template=tmpl, data={"name": "Día 1"})
        add_exercise_to_template_session(
            actor=solo_coach_user,
            template_session=tsess,
            exercise=self.plank,
            sets_data=[{"set_type": SetType.WORKING, "target_duration_seconds": 45}],
        )
        assign_res = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "assign",
                "athlete": str(solo_coach_user.pk),
                "name": "Copia personal",
                "starts_on": "2026-11-17",
                "publish_immediately": "on",
            },
        )
        copied_plan = TrainingPlan.objects.get(athlete=solo_coach_user.athlete_profile, name="Copia personal")
        self.assertRedirects(assign_res, reverse("training:plan_detail", args=[copied_plan.pk]))

        # Desde su vista de atleta ve sus planes e inicia su propia sesión
        my_plan_res = self.client.get(reverse("training:my_plan"))
        self.assertEqual(my_plan_res.status_code, 200)
        self.assertContains(my_plan_res, "Mi bloque de fuerza")
        start_res = self.client.post(reverse("workouts:start_planned", args=[psess.pk]))
        ws = WorkoutSession.objects.get(planned_session=psess)
        self.assertRedirects(start_res, reverse("workouts:session_detail", args=[ws.pk]))

        # Y aparece también en sus listados de entrenador (/workouts/coach/ y /training/plans/)
        self.assertContains(self.client.get(reverse("training:plan_list")), "Mi bloque de fuerza")
        coach_workouts = self.client.get(reverse("workouts:coach_list"))
        self.assertContains(coach_workouts, "Autoentrenamiento")
        self.assertContains(coach_workouts, "Torso propio")

    def test_linear_prescription_mode_creates_uniform_working_sets_and_my_plan_shows_draft_hint(self):
        CoachProfile.objects.create(user=self.athlete_user, display_name="Elena Coach")
        self.client.force_login(self.athlete_user)

        # Crear un plan en borrador y verificar aviso en Mis rutinas mientras siga sin publicar
        self.client.post(
            reverse("training:plan_list"),
            {
                "athlete": str(self.athlete_user.pk),
                "name": "Rutina Lineal Borrador",
                "mesocycle_phase": MesocyclePhase.ACCUMULATION,
                "starts_on": "2026-11-16",
            },
        )
        draft_plan = TrainingPlan.objects.get(athlete=self.athlete, name="Rutina Lineal Borrador")
        my_plan_draft_res = self.client.get(reverse("training:my_plan"))
        self.assertContains(my_plan_draft_res, "borrador")
        self.assertContains(my_plan_draft_res, "Rutina Lineal Borrador")

        draft_rev = draft_plan.revisions.get(status=PlanRevision.Status.DRAFT)
        self.client.post(
            reverse("training:plan_detail", args=[draft_plan.pk]),
            {"action": "add_session", "revision_id": draft_rev.pk, "name": "Push A"},
        )
        psess = draft_rev.sessions.get(name="Push A")

        # Enviar modo lineal SIN enviar campos de Back-off: debe crear 4 series WORKING uniformes
        detail_before = self.client.get(reverse("training:plan_detail", args=[draft_plan.pk]))
        self.assertContains(detail_before, "data-exercise-builder")
        self.assertContains(detail_before, "quick-add-bar")
        self.assertContains(detail_before, "data-session-toggle")
        self.assertContains(detail_before, "session-modal")

        add_res = self.client.post(
            reverse("training:plan_detail", args=[draft_plan.pk]),
            {
                "action": "add_exercise",
                "planned_session_id": psess.pk,
                "exercise": self.bench.pk,
                "prescription_mode": "linear",
                "working_sets": "4",
                "warmup_sets": "0",
                "top_reps_min": "8",
                "top_reps_max": "10",
                "top_load_kg": "85",
                "top_rir": "2",
                "top_rest_seconds": "150",
            },
        )
        self.assertRedirects(add_res, reverse("training:plan_detail", args=[draft_plan.pk]))

        pex = psess.exercises.get(exercise=self.bench)
        sets = list(pex.sets.order_by("position"))
        self.assertEqual(len(sets), 4)
        self.assertTrue(all(s.set_type == SetType.WORKING for s in sets))
        self.assertTrue(all(s.target_load_kg == Decimal("85") for s in sets))
        self.assertTrue(all(s.target_reps_min == 8 and s.target_reps_max == 10 for s in sets))
        self.assertTrue(all(s.target_rir == 2 and s.rest_seconds == 150 for s in sets))

    def test_custom_per_series_weights_and_reps_plus_inline_update_move_and_delete(self):
        self.client.force_login(self.coach_user)
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plantilla Editable"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Push A"})

        custom_sets = [
            {"set_type": "working", "target_load_kg": "80", "target_reps_min": 6, "target_reps_max": 8, "target_rir": 1, "rest_seconds": 180},
            {"set_type": "working", "target_load_kg": "80", "target_reps_min": 6, "target_reps_max": 8, "target_rir": 1, "rest_seconds": 180},
            {"set_type": "backoff", "target_load_kg": "65", "target_reps_min": 10, "target_reps_max": 12, "target_rir": 2, "rest_seconds": 120},
            {"set_type": "backoff", "target_load_kg": "65", "target_reps_min": 10, "target_reps_max": 12, "target_rir": 2, "rest_seconds": 120},
        ]
        self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "add_exercise",
                "template_session_id": tsess.pk,
                "exercise": self.bench.pk,
                "prescription_mode": "linear",
                "instructions": "Codos a 45 grados",
                "sets_json": json.dumps(custom_sets),
            },
        )
        tex1 = tsess.exercises.get(exercise=self.bench)
        saved_sets = list(tex1.sets.order_by("position"))
        self.assertEqual([s.target_load_kg for s in saved_sets], [Decimal("80"), Decimal("80"), Decimal("65"), Decimal("65")])
        self.assertEqual([s.target_reps_min for s in saved_sets], [6, 6, 10, 10])
        self.assertEqual([s.rest_seconds for s in saved_sets], [180, 180, 120, 120])

        # Ahora en un plan asignado en borrador: agregar 2 ejercicios, editar series, mover y eliminar
        CoachProfile.objects.filter(pk=self.coach_user.pk).update(display_name="Coach Ibon")
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            publish=False,
        )
        rev = plan.revisions.get()
        psess = rev.sessions.get()
        pex_bench = psess.exercises.get(exercise=self.bench)

        self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "add_exercise",
                "planned_session_id": psess.pk,
                "exercise": self.plank.pk,
                "sets_json": json.dumps([
                    {"set_type": "working", "target_duration_seconds": 45, "target_rir": 2, "rest_seconds": 60},
                    {"set_type": "working", "target_duration_seconds": 60, "target_rir": 1, "rest_seconds": 60},
                ]),
            },
        )
        pex_plank = psess.exercises.get(exercise=self.plank)
        self.assertEqual((pex_bench.position, pex_plank.position), (1, 2))

        # Mover plancha arriba (swap)
        self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {"action": "move_exercise", "exercise_entry_id": pex_plank.pk, "direction": "up"},
        )
        pex_bench.refresh_from_db()
        pex_plank.refresh_from_db()
        self.assertEqual((pex_plank.position, pex_bench.position), (1, 2))

        # Modificar series manualmente del press banca (update_exercise)
        updated_sets = [
            {"set_type": "top_set", "target_load_kg": "90", "target_reps_min": 5, "target_reps_max": 6, "target_rir": 1, "rest_seconds": 240},
            {"set_type": "backoff", "target_load_kg": "72.5", "target_reps_min": 10, "target_reps_max": 12, "target_rir": 2, "rest_seconds": 150},
        ]
        self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "update_exercise",
                "exercise_entry_id": pex_bench.pk,
                "instructions": "Pausa de 1 segundo",
                "target_tempo": "3-1-1-0",
                "sets_json": json.dumps(updated_sets),
            },
        )
        pex_bench.refresh_from_db()
        self.assertEqual(pex_bench.instructions, "Pausa de 1 segundo")
        self.assertEqual(pex_bench.target_tempo, "3-1-1-0")
        self.assertEqual([s.target_load_kg for s in pex_bench.sets.order_by("position")], [Decimal("90"), Decimal("72.5")])

        # Eliminar la plancha (1) y verificar que press banca se reordena a posición 1
        self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {"action": "delete_exercise", "exercise_entry_id": pex_plank.pk},
        )
        self.assertFalse(psess.exercises.filter(pk=pex_plank.pk).exists())
        pex_bench.refresh_from_db()
        self.assertEqual(pex_bench.position, 1)

    def test_duplicate_session_clones_exercises_and_sets_for_another_day(self):
        self.client.force_login(self.coach_user)
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plantilla Duplicable"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Push A"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(exercise=self.bench, top_load_kg=Decimal("100")),
        )

        # Duplicar sesión dentro de la plantilla
        dup_tmpl_res = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "duplicate_session",
                "template_session_id": tsess.pk,
                "new_name": "Push B",
            },
        )
        self.assertRedirects(dup_tmpl_res, reverse("training:template_detail", args=[tmpl.pk]))
        tsess2 = tmpl.sessions.get(name="Push B")
        self.assertEqual(tsess2.position, 2)
        self.assertEqual(tsess2.exercises.count(), 1)
        self.assertEqual(tsess2.exercises.first().sets.count(), 5)

        # Duplicar sesión dentro de un plan en borrador con fecha programada distinta
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            publish=False,
        )
        rev = plan.revisions.get()
        psess = rev.sessions.get(name="Push A")
        dup_plan_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "duplicate_session",
                "planned_session_id": psess.pk,
                "new_name": "Push A (Jueves)",
                "scheduled_date": "2026-11-19",
            },
        )
        self.assertRedirects(dup_plan_res, reverse("training:plan_detail", args=[plan.pk]))
        psess_clone = rev.sessions.get(name="Push A (Jueves)")
        self.assertEqual(psess_clone.scheduled_date, date(2026, 11, 19))
        self.assertEqual(psess_clone.exercises.count(), 1)
        self.assertEqual(psess_clone.exercises.first().sets.count(), 5)

    def test_calendar_view_reschedule_and_repeat_published_session_across_days(self):
        self.client.force_login(self.coach_user)
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plan Calendario"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "push A"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(exercise=self.bench, top_load_kg=Decimal("85")),
        )
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 16),
            publish=True,
        )
        rev1 = plan.current_published_revision
        psess_v1 = rev1.sessions.get(name="push A")
        self.assertEqual(psess_v1.scheduled_date, date(2026, 11, 16))

        # Atleta inicia una sesión en esa fecha (simulando 2026-11-16)
        ws1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess_v1)
        ws1.started_at = timezone.make_aware(datetime(2026, 11, 16, 10, 0))
        ws1.save(update_fields=["started_at"])

        # Entrenador repite directamente la sesión publicada (con sus ejercicios) para el 23/11/2026
        self.client.force_login(self.coach_user)
        dup_pub_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "duplicate_session",
                "planned_session_id": psess_v1.pk,
                "new_name": "push A (Día 2)",
                "scheduled_date": "2026-11-23",
            },
        )
        self.assertRedirects(dup_pub_res, reverse("training:plan_detail", args=[plan.pk]))

        rev2 = plan.revisions.get(status=PlanRevision.Status.DRAFT)
        psess_v2 = rev2.sessions.get(name="push A (Día 2)")
        self.assertEqual(psess_v2.scheduled_date, date(2026, 11, 23))
        self.assertEqual(psess_v2.exercises.count(), 1)
        self.assertEqual(psess_v2.exercises.first().sets.count(), 5)

        # Reprogramar sesión del borrador al 24/11/2026
        resched_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "reschedule_session",
                "planned_session_id": psess_v2.pk,
                "scheduled_date": "2026-11-24",
            },
        )
        self.assertRedirects(resched_res, f"{reverse('training:plan_detail', args=[plan.pk])}?month=2026-11")
        psess_v2.refresh_from_db()
        self.assertEqual(psess_v2.scheduled_date, date(2026, 11, 24))

        # Verificar renderizado del calendario en plan_detail y manejo seguro de ?month= inválido
        plan_cal_res = self.client.get(reverse("training:plan_detail", args=[plan.pk]) + "?month=2026-11")
        self.assertContains(plan_cal_res, "Noviembre 2026")
        self.assertContains(plan_cal_res, 'data-cal-day="2026-11-16"')
        self.assertContains(plan_cal_res, 'data-cal-day="2026-11-24"')
        self.assertContains(plan_cal_res, "push A (Día 2)")

        bad_month_res = self.client.get(reverse("training:plan_detail", args=[plan.pk]) + "?month=invalid")
        self.assertEqual(bad_month_res.status_code, 200)

        # Publicar v2 y verificar calendario en interfaz del atleta (my_plan y workouts:list)
        publish_plan_revision(actor=self.coach_user, revision=rev2, replace_pending_sessions=True)
        self.client.force_login(self.athlete_user)

        my_plan_res = self.client.get(reverse("training:my_plan") + "?month=2026-11")
        self.assertEqual(my_plan_res.status_code, 200)
        self.assertContains(my_plan_res, "Noviembre 2026")
        self.assertContains(my_plan_res, "push A (Día 2)")

        workouts_res = self.client.get(reverse("workouts:list") + "?month=2026-11")
        self.assertEqual(workouts_res.status_code, 200)
        self.assertContains(workouts_res, "Noviembre 2026")
        self.assertContains(workouts_res, 'data-cal-day="2026-11-16"')

    def test_muscle_volume_summary_excludes_warmup_sets_and_renders_coach_plan_views(self):
        self.client.force_login(self.coach_user)
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Volumen Mesociclo"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Torso Completo"})
        # 2 warmup + 1 top_set + 2 backoff = 3 series efectivas + 2 aproximación
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(
                exercise=self.bench,
                warmup_sets=2,
                top_load_kg=Decimal("95"),
                backoff_count=2,
            ),
        )
        summary = compute_muscle_volume_summary(planned_sessions=[tsess])
        self.assertEqual(len(summary), 1)
        pectoral_row = summary[0]
        self.assertEqual(pectoral_row["effective_sets"], 3)
        self.assertEqual(pectoral_row["top_sets"], 1)
        self.assertEqual(pectoral_row["backoff_sets"], 2)
        self.assertEqual(pectoral_row["warmup_sets"], 2)

        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 16),
            publish=True,
        )

        # Verificar tablas y modales profesionales en coach dashboard, plan_list, template_list y plan_detail
        coach_dash = self.client.get(reverse("dashboard:coach"))
        self.assertEqual(coach_dash.status_code, 200)
        self.assertContains(coach_dash, "Listado de atletas")
        self.assertContains(coach_dash, "invite-athlete-modal")
        self.assertContains(coach_dash, "Volumen Mesociclo")

        plan_list_res = self.client.get(reverse("training:plan_list"))
        self.assertContains(plan_list_res, "create-plan-modal")
        self.assertContains(plan_list_res, "Volumen Mesociclo")

        tmpl_list_res = self.client.get(reverse("training:template_list"))
        self.assertContains(tmpl_list_res, "create-template-modal")

        plan_detail_res = self.client.get(reverse("training:plan_detail", args=[plan.pk]))
        self.assertContains(plan_detail_res, "Series efectivas por grupo muscular")
        self.assertContains(plan_detail_res, pectoral_row["muscle"])

    def test_edit_and_delete_planned_and_template_sessions(self):
        self.client.force_login(self.coach_user)

        # 1. Plan en borrador con 2 sesiones (la primera con ejercicio/series)
        plan, rev = create_blank_plan(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            data={"name": "Plan Edición Sesiones", "starts_on": date(2026, 11, 16)},
        )
        s1 = add_session_to_revision(
            actor=self.coach_user,
            revision=rev,
            data={"name": "Push A", "scheduled_date": date(2026, 11, 16)},
        )
        s2 = add_session_to_revision(
            actor=self.coach_user,
            revision=rev,
            data={"name": "Pull A", "scheduled_date": date(2026, 11, 18)},
        )
        add_exercise_to_planned_session(
            actor=self.coach_user,
            planned_session=s1,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(exercise=self.bench, warmup_sets=1, top_load_kg=Decimal("90"), backoff_count=1),
        )

        # Verificar renderizado de botones Editar y Eliminar + modal
        detail_res = self.client.get(reverse("training:plan_detail", args=[plan.pk]))
        self.assertContains(detail_res, "data-open-edit-session-modal")
        self.assertContains(detail_res, "edit-session-modal")
        self.assertContains(detail_res, "Eliminar")

        # Editar s2 vía POST
        edit_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "update_session",
                "planned_session_id": str(s2.pk),
                "name": "Pull A Modificada",
                "scheduled_date": "2026-11-19",
                "focus_note": "Espalda alta y densidad",
                "estimated_duration_minutes": "75",
                "instructions": "Control excéntrico en remos.",
            },
        )
        self.assertRedirects(edit_res, reverse("training:plan_detail", args=[plan.pk]))
        s2.refresh_from_db()
        self.assertEqual(s2.name, "Pull A Modificada")
        self.assertEqual(s2.scheduled_date, date(2026, 11, 19))
        self.assertEqual(s2.focus_note, "Espalda alta y densidad")
        self.assertEqual(s2.estimated_duration_minutes, 75)
        self.assertEqual(s2.instructions, "Control excéntrico en remos.")

        # Eliminar s1 (con ejercicios y series) vía POST y verificar reindexación de s2 -> position=1
        del_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {"action": "delete_session", "planned_session_id": str(s1.pk)},
        )
        self.assertRedirects(del_res, reverse("training:plan_detail", args=[plan.pk]))
        self.assertFalse(PlannedSession.objects.filter(pk=s1.pk).exists())
        s2.refresh_from_db()
        self.assertEqual(s2.position, 1)

        # Publicar revisión y comprobar que ya no se puede editar ni eliminar
        publish_plan_revision(actor=self.coach_user, revision=rev)
        with self.assertRaises(ValidationError):
            update_planned_session(actor=self.coach_user, planned_session=s2, data={"name": "No permitido"})
        with self.assertRaises(ValidationError):
            delete_planned_session(actor=self.coach_user, planned_session=s2)

        # 2. Plantilla con 2 sesiones (la primera con ejercicio/series)
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plantilla Editable"})
        ts1 = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Día 1"})
        ts2 = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Día 2"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=ts1,
            exercise=self.plank,
            sets_data=[{"set_type": SetType.WORKING, "target_duration_seconds": 45}],
        )

        tmpl_edit_res = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "update_session",
                "template_session_id": str(ts2.pk),
                "name": "Día 2 — Pierna",
                "focus_note": "Cuádriceps",
                "estimated_duration_minutes": "60",
                "instructions": "Pausa en sentadilla.",
            },
        )
        self.assertRedirects(tmpl_edit_res, reverse("training:template_detail", args=[tmpl.pk]))
        ts2.refresh_from_db()
        self.assertEqual(ts2.name, "Día 2 — Pierna")
        self.assertEqual(ts2.focus_note, "Cuádriceps")

        tmpl_del_res = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {"action": "delete_session", "template_session_id": str(ts1.pk)},
        )
        self.assertRedirects(tmpl_del_res, reverse("training:template_detail", args=[tmpl.pk]))
        self.assertFalse(TemplateSession.objects.filter(pk=ts1.pk).exists())
        ts2.refresh_from_db()
        self.assertEqual(ts2.position, 1)

    def test_mesocycle_projection_superset_blocks_and_logbook_reference(self):
        # Historial real previo del atleta en Press de banca
        prev_ws = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Previo")
        prev_wex = add_spontaneous_exercise(actor=self.athlete_user, workout_session=prev_ws, exercise=self.bench)
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=prev_wex,
            set_data={
                "set_type": SetType.TOP_SET,
                "actual_load_kg": Decimal("90"),
                "actual_reps": 6,
                "actual_rir": 1,
            },
        )
        finish_workout_session(actor=self.athlete_user, workout_session=prev_ws)

        self.client.force_login(self.coach_user)
        plan, rev = create_blank_plan(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            data={"name": "Mesociclo Hipertrofia", "starts_on": date(2026, 11, 2)},
        )
        base_sess = add_session_to_revision(
            actor=self.coach_user,
            revision=rev,
            data={"name": "Torso Base", "scheduled_date": date(2026, 11, 2)},
        )
        add_exercise_to_planned_session(
            actor=self.coach_user,
            planned_session=base_sess,
            exercise=self.bench,
            sets_data=[
                {"set_type": SetType.WARMUP, "target_reps_min": 8, "target_reps_max": 8, "target_load_kg": Decimal("50"), "target_rir": 4},
                {"set_type": SetType.TOP_SET, "target_reps_min": 6, "target_reps_max": 8, "target_load_kg": Decimal("92.5"), "target_rir": 3},
            ],
            exercise_meta={"block_label": "A1"},
        )

        # Vista del plan muestra insignia de superserie A1 y referencia del último logbook
        detail_res = self.client.get(reverse("training:plan_detail", args=[plan.pk]))
        self.assertContains(detail_res, "superset-badge")
        self.assertContains(detail_res, "A1")
        self.assertContains(detail_res, "Último registro del atleta")
        self.assertContains(detail_res, "90 kg")

        # Proyectar a 3 semanas vía POST bajando 1 RIR por semana en series efectivas (warmup intacto)
        proj_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {"action": "project_mesocycle", "weeks_count": "3", "apply_rir_progression": "on"},
        )
        self.assertRedirects(proj_res, reverse("training:plan_detail", args=[plan.pk]))

        sessions = list(rev.sessions.order_by("position"))
        self.assertEqual(len(sessions), 3)
        self.assertEqual(sessions[1].name, "Torso Base (Sem. 2)")
        self.assertEqual(sessions[1].scheduled_date, date(2026, 11, 9))
        self.assertEqual(sessions[2].name, "Torso Base (Sem. 3)")
        self.assertEqual(sessions[2].scheduled_date, date(2026, 11, 16))

        w2_sets = {s.set_type: s for s in sessions[1].exercises.get().sets.all()}
        w3_sets = {s.set_type: s for s in sessions[2].exercises.get().sets.all()}
        self.assertEqual(w2_sets[SetType.TOP_SET].target_rir, 2)
        self.assertEqual(w3_sets[SetType.TOP_SET].target_rir, 1)
        self.assertEqual(w2_sets[SetType.WARMUP].target_rir, 4)
        self.assertEqual(w3_sets[SetType.WARMUP].target_rir, 4)

    def test_batch_session_bundle_save_atomicity_concurrency_and_mixed_sets_preservation(self):
        # 1. Guardar múltiples ejercicios en plantilla con preservación de series mixtas
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plantilla Lote"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Torso Mixto"})
        op1 = str(uuid.uuid4())
        mixed_sets = [
            {"set_type": SetType.WARMUP, "target_reps_min": 10, "target_reps_max": 12, "target_load_kg": "50", "target_rir": 4, "rest_seconds": 60},
            {"set_type": SetType.TOP_SET, "target_reps_min": 6, "target_reps_max": 8, "target_load_kg": "100", "target_rir": 1, "rest_seconds": 210},
            {"set_type": SetType.BACKOFF, "target_reps_min": 9, "target_reps_max": 12, "target_load_kg": "87.5", "load_adjustment_pct": "-12.50", "target_rir": 1, "rest_seconds": 150},
        ]
        res = save_template_session_bundle(
            actor=self.coach_user,
            template_session=tsess,
            bundle_data={
                "operation_key": op1,
                "edit_version": tsess.edit_version,
                "exercises": [
                    {"exercise_id": str(self.bench.pk), "block_label": "A1", "sets": mixed_sets},
                    {"exercise_id": str(self.plank.pk), "sets": [{"set_type": SetType.WORKING, "target_duration_seconds": 45, "rest_seconds": 60}]},
                ],
            },
        )
        self.assertFalse(res["idempotent_replay"])
        self.assertEqual(res["edit_version"], 2)
        self.assertEqual(tsess.exercises.count(), 2)

        # Reintento idempotente con mismo operation_key no duplica
        replay_res = save_template_session_bundle(
            actor=self.coach_user,
            template_session=tsess,
            bundle_data={"operation_key": op1, "edit_version": 1, "exercises": []},
        )
        self.assertTrue(replay_res["idempotent_replay"])
        self.assertEqual(tsess.exercises.count(), 2)

        # Resumen fiel detecta prescripción mixta sin homogeneizar
        tex_bench = tsess.exercises.get(exercise=self.bench)
        summary = summarize_exercise_sets(tex_bench.sets.all(), tracking_type=self.bench.tracking_type, load_type=self.bench.load_type)
        self.assertTrue(summary["is_mixed"])
        self.assertIn("Varias", summary["mixed_label"])
        self.assertEqual(summary["load_display"], "Varias")
        self.assertEqual(summary["reps_display"], "Varias")

        # Guardar nuevamente con los mismos datos conservados mantiene intactas las 3 series mixtas
        self.client.force_login(self.coach_user)
        post_ok = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(tsess.pk),
                "edit_version": str(res["edit_version"]),
                "operation_key": str(uuid.uuid4()),
                "session_bundle_json": json.dumps({
                    "exercises": [
                        {"entry_id": str(tex_bench.pk), "exercise_id": str(self.bench.pk), "block_label": "A1", "sets": summary["sets_payload"]},
                    ]
                }),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(post_ok.status_code, 200)
        json_ok = post_ok.json()
        self.assertTrue(json_ok["ok"])
        self.assertEqual(tsess.exercises.count(), 1)
        self.assertEqual(list(tex_bench.sets.order_by("position").values_list("set_type", flat=True)), [SetType.WARMUP, SetType.TOP_SET, SetType.BACKOFF])

        # Control de concurrencia: guardado con edit_version obsoleto responde 409 y no sobrescribe
        stale_res = self.client.post(
            reverse("training:template_detail", args=[tmpl.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(tsess.pk),
                "edit_version": "1",
                "operation_key": str(uuid.uuid4()),
                "session_bundle_json": json.dumps({"exercises": []}),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(stale_res.status_code, 409)
        self.assertTrue(stale_res.json()["is_conflict"])
        self.assertEqual(tsess.exercises.count(), 1)

    def test_batch_session_bundle_validation_atomicity_and_security_boundaries(self):
        # Crear plan en borrador con 2 sesiones
        plan, rev = create_blank_plan(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            data={"name": "Plan Validación Lote", "starts_on": date(2026, 11, 16)},
        )
        sess_a = add_session_to_revision(actor=self.coach_user, revision=rev, data={"name": "Sesión A"})
        sess_b = add_session_to_revision(actor=self.coach_user, revision=rev, data={"name": "Sesión B"})
        pex_b = add_exercise_to_planned_session(
            actor=self.coach_user,
            planned_session=sess_b,
            exercise=self.bench,
            sets_data=[{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 10}],
        )

        # Otro entrenador con ejercicio privado
        other_coach_user = User.objects.create_user("othercoach@example.com", "Pass-12345")
        CoachProfile.objects.create(user=other_coach_user, display_name="Otro Coach")
        mg = MuscleGroup.objects.first()
        private_ex = Exercise.objects.create(
            name="Press Secreto Privado",
            primary_muscle_group=mg,
            tracking_type=Exercise.TrackingType.REPS_LOAD,
            load_type=Exercise.LoadType.EXTERNAL_WEIGHT,
            visibility=Exercise.Visibility.PRIVATE,
            created_by=other_coach_user,
        )

        self.client.force_login(self.coach_user)
        # 1. Atomicidad ante dato inválido en el 2do ejercicio (duración en ejercicio reps_load + RIR > 10):
        # no debe guardar tampoco el 1er ejercicio y debe identificar ejercicio, serie y campo.
        bad_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(sess_a.pk),
                "edit_version": str(sess_a.edit_version),
                "operation_key": str(uuid.uuid4()),
                "session_bundle_json": json.dumps({
                    "exercises": [
                        {"exercise_id": str(self.plank.pk), "sets": [{"set_type": SetType.WORKING, "target_duration_seconds": 45}]},
                        {"exercise_id": str(self.bench.pk), "sets": [{"set_type": SetType.WORKING, "target_duration_seconds": 60, "target_rir": 15}]},
                    ]
                }),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(bad_res.status_code, 400)
        bad_json = bad_res.json()
        self.assertFalse(bad_json["ok"])
        self.assertEqual(sess_a.exercises.count(), 0)
        fields_reported = {e["field"] for e in bad_json["field_errors"]}
        self.assertIn("target_duration_seconds", fields_reported)
        self.assertIn("target_rir", fields_reported)
        self.assertTrue(all(e["exercise_index"] == 1 and e["set_index"] == 1 for e in bad_json["field_errors"]))

        # 2. Límite máximo de 30 series por ejercicio
        too_many_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(sess_a.pk),
                "edit_version": str(sess_a.edit_version),
                "session_bundle_json": json.dumps({
                    "exercises": [
                        {"exercise_id": str(self.bench.pk), "sets": [{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 10}] * 31}
                    ]
                }),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(too_many_res.status_code, 400)
        self.assertEqual(sess_a.exercises.count(), 0)

        # 3. Rechazar entry_id ajeno perteneciente a otra sesión (sess_b)
        with self.assertRaises(ValidationError):
            save_planned_session_bundle(
                actor=self.coach_user,
                planned_session=sess_a,
                bundle_data={
                    "exercises": [{"entry_id": str(pex_b.pk), "exercise_id": str(self.bench.pk), "sets": [{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 10}]}]
                },
            )

        # 4. Rechazar ejercicio privado de otro entrenador (403)
        priv_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(sess_a.pk),
                "edit_version": str(sess_a.edit_version),
                "session_bundle_json": json.dumps({
                    "exercises": [{"exercise_id": str(private_ex.pk), "sets": [{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 10}]}]
                }),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(priv_res.status_code, 403)

        # 5. Revocar permiso training mientras el entrenador tiene la pantalla abierta -> rechazo inmediato 403
        revoke_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
        )
        revoked_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "save_session_bundle",
                "session_id": str(sess_a.pk),
                "edit_version": str(sess_a.edit_version),
                "session_bundle_json": json.dumps({
                    "exercises": [{"exercise_id": str(self.plank.pk), "sets": [{"set_type": SetType.WORKING, "target_duration_seconds": 45}]}]
                }),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(revoked_res.status_code, 403)

    def test_acceptance_three_day_routine_batch_add_distribution_four_weeks_and_v2_preservation(self):
        # Escenario completo de aceptación: 3 días × 6 ejercicios, copia, distribución Lun/Mié/Vie × 4 semanas = 12 sesiones
        all_exercises = list(Exercise.objects.filter(visibility=Exercise.Visibility.GLOBAL)[:6])
        self.assertEqual(len(all_exercises), 6)

        self.client.force_login(self.coach_user)
        plan, rev1 = create_blank_plan(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            data={"name": "Rutina 3 Días Aceptación", "starts_on": date(2026, 11, 16)},
        )
        d1 = add_session_to_revision(actor=self.coach_user, revision=rev1, data={"name": "Día 1 — Torso"})
        d2 = add_session_to_revision(actor=self.coach_user, revision=rev1, data={"name": "Día 2 — Pierna"})
        d3 = add_session_to_revision(actor=self.coach_user, revision=rev1, data={"name": "Día 3 — Full Body"})

        def _default_set_for(ex_obj):
            if ex_obj.tracking_type == Exercise.TrackingType.DURATION:
                return [{"set_type": SetType.WORKING, "target_duration_seconds": 45, "rest_seconds": 60}] * 3
            if ex_obj.tracking_type == Exercise.TrackingType.DISTANCE_DURATION:
                return [{"set_type": SetType.WORKING, "target_duration_seconds": 180, "target_distance_meters": "500", "rest_seconds": 90}] * 3
            if ex_obj.tracking_type == Exercise.TrackingType.REPS_ONLY:
                return [{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 12, "target_rir": 2, "rest_seconds": 120}] * 3
            return [{"set_type": SetType.WORKING, "target_reps_min": 8, "target_reps_max": 10, "target_load_kg": "60", "target_rir": 2, "rest_seconds": 150}] * 3

        for sess in (d1, d2, d3):
            batch_payload = [{"exercise_id": str(ex.pk), "sets": _default_set_for(ex)} for ex in all_exercises]
            save_planned_session_bundle(
                actor=self.coach_user,
                planned_session=sess,
                bundle_data={"operation_key": str(uuid.uuid4()), "edit_version": sess.edit_version, "exercises": batch_payload},
            )
            self.assertEqual(sess.exercises.count(), 6)

        # Verificar que el picker API incluye load_type y recommended_tempo para inserción directa en lote
        picker_res = self.client.get(reverse("exercises:picker_api"), {"limit": "5"})
        self.assertEqual(picker_res.status_code, 200)
        first_picker_item = picker_res.json()["results"][0]
        self.assertIn("load_type", first_picker_item)
        self.assertIn("recommended_tempo", first_picker_item)

        # Distribuir explícitamente en Lunes (0), Miércoles (2), Viernes (4) y proyectar 4 semanas (sin cambiar RIR ni carga por defecto)
        proj_op_key = str(uuid.uuid4())
        proj_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "project_mesocycle",
                "weeks_count": "4",
                "operation_key": proj_op_key,
                "session_weekdays_json": json.dumps({str(d1.pk): 0, str(d2.pk): 2, str(d3.pk): 4}),
            },
        )
        self.assertRedirects(proj_res, reverse("training:plan_detail", args=[plan.pk]))
        self.assertEqual(rev1.sessions.count(), 12)

        # Reintento con mismo operation_key no duplica las 12 sesiones
        self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {
                "action": "project_mesocycle",
                "weeks_count": "4",
                "operation_key": proj_op_key,
                "session_weekdays_json": json.dumps({str(d1.pk): 0, str(d2.pk): 2, str(d3.pk): 4}),
            },
        )
        self.assertEqual(rev1.sessions.count(), 12)

        # Un segundo envío con otro operation_key sobre fechas ya ocupadas debe ser rechazado por conflicto
        with self.assertRaises(ValidationError):
            project_draft_week_mesocycle(
                actor=self.coach_user,
                plan=plan,
                weeks_count=4,
                session_weekdays={str(d1.pk): 0, str(d2.pk): 2, str(d3.pk): 4},
                operation_key=str(uuid.uuid4()),
            )

        # Verificar fechas exactas de Semana 1 (Lun 16, Mié 18, Vie 20) y RIR/carga intactos en Semana 4
        d1.refresh_from_db()
        d2.refresh_from_db()
        d3.refresh_from_db()
        self.assertEqual((d1.scheduled_date, d2.scheduled_date, d3.scheduled_date), (date(2026, 11, 16), date(2026, 11, 18), date(2026, 11, 20)))
        sem4_d1 = rev1.sessions.get(name="Día 1 — Torso (Sem. 4)")
        self.assertEqual(sem4_d1.scheduled_date, date(2026, 12, 7))
        base_bench_set = d1.exercises.get(exercise=self.bench).sets.first()
        sem4_bench_set = sem4_d1.exercises.get(exercise=self.bench).sets.first()
        self.assertEqual(sem4_bench_set.target_rir, base_bench_set.target_rir)
        self.assertEqual(sem4_bench_set.target_load_kg, base_bench_set.target_load_kg)

        # Revisión previa y activación de la rutina
        review = build_revision_publish_review(rev1)
        self.assertEqual(review["sessions_count"], 12)
        self.assertEqual(review["exercises_count"], 72)
        self.assertTrue(review["can_publish"])

        pub_res = self.client.post(
            reverse("training:plan_detail", args=[plan.pk]),
            {"action": "publish_revision", "revision_id": str(rev1.pk)},
        )
        self.assertRedirects(pub_res, reverse("training:plan_detail", args=[plan.pk]))

        # Comprobar presentación en el espacio del atleta
        self.client.force_login(self.athlete_user)
        my_plan_res = self.client.get(reverse("training:my_plan"))
        self.assertEqual(my_plan_res.status_code, 200)
        self.assertContains(my_plan_res, "Rutina 3 Días Aceptación")
        self.assertContains(my_plan_res, "Día 1 — Torso")

        # Atleta inicia Día 1 en v1; luego entrenador abre v2, edita Día 2 pendiente y publica: Día 1 iniciado permanece intacto
        ws_d1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=d1)
        rev2 = create_new_plan_revision(actor=self.coach_user, plan=plan, change_reason="Ajuste en Día 2")
        review_v2 = build_revision_publish_review(rev2)
        self.assertEqual(review_v2["preserved_started_count"], 1)
        self.assertEqual(review_v2["pending_to_supersede_count"], 11)
        publish_plan_revision(actor=self.coach_user, revision=rev2)
        d1.refresh_from_db()
        ws_d1.refresh_from_db()
        self.assertIsNone(d1.superseded_at)
        self.assertEqual(ws_d1.planned_session_id, d1.pk)

    def test_soft_delete_template_and_plan_preserves_rows_and_hides_from_lists(self):
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Plantilla Temporal"})
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            name="Plan Temporal",
        )
        self.client.force_login(self.coach_user)
        del_plan = self.client.post(
            reverse("training:plan_list"),
            {"action": "delete_plan", "plan_id": str(plan.pk)},
        )
        self.assertRedirects(del_plan, reverse("training:plan_list"))
        plan.refresh_from_db()
        self.assertIsNotNone(plan.deleted_at)
        self.assertEqual(plan.deleted_by_id, self.coach_user.pk)
        self.assertNotContains(self.client.get(reverse("training:plan_list")), "Plan Temporal")

        del_tmpl = self.client.post(
            reverse("training:template_list"),
            {"action": "delete_template", "template_id": str(tmpl.pk)},
        )
        self.assertRedirects(del_tmpl, reverse("training:template_list"))
        tmpl.refresh_from_db()
        self.assertIsNotNone(tmpl.deleted_at)
        self.assertNotContains(self.client.get(reverse("training:template_list")), "Plantilla Temporal")

    def test_mesocycle_projection_auto_deload_halves_sets_and_sets_rir_4(self):
        from .services import create_blank_plan, project_draft_week_mesocycle

        plan, rev = create_blank_plan(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            data={"name": "Plan Con Descarga", "starts_on": date(2026, 11, 23)},
        )
        sess = add_session_to_revision(
            actor=self.coach_user,
            revision=rev,
            data={"name": "Push Base", "scheduled_date": date(2026, 11, 23)},
        )
        add_exercise_to_planned_session(
            actor=self.coach_user,
            planned_session=sess,
            exercise=self.bench,
            sets_data=[
                {"set_type": SetType.WARMUP, "target_reps_min": 8, "target_reps_max": 10},
                {"set_type": SetType.WORKING, "target_reps_min": 6, "target_reps_max": 8, "target_rir": 2},
                {"set_type": SetType.WORKING, "target_reps_min": 6, "target_reps_max": 8, "target_rir": 2},
                {"set_type": SetType.WORKING, "target_reps_min": 6, "target_reps_max": 8, "target_rir": 2},
                {"set_type": SetType.WORKING, "target_reps_min": 6, "target_reps_max": 8, "target_rir": 2},
            ],
        )
        projected = project_draft_week_mesocycle(
            actor=self.coach_user,
            plan=plan,
            weeks_count=5,
            include_deload=True,
        )
        self.assertEqual(len(projected), 4)
        deload_sess = projected[-1]
        self.assertIn("Descarga", deload_sess.name)
        deload_ex = deload_sess.exercises.get()
        eff_sets = list(deload_ex.sets.exclude(set_type=SetType.WARMUP))
        self.assertEqual(len(eff_sets), 2)
        self.assertTrue(all(st.target_rir == 4 for st in eff_sets))
