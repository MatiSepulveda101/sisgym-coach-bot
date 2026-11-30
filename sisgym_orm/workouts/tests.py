from datetime import date, timedelta
from decimal import Decimal
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import DataAccessGrant
from coaching.services import accept_relationship, create_relationship_invitation, revoke_category_grant, set_category_grant
from exercises.models import Exercise
from exercises.services import seed_default_exercises_for_operator
from training.services import (
    add_exercise_to_template_session,
    add_session_to_template,
    assign_template_to_athlete,
    build_ibon_suberbiola_sets,
    create_routine_template,
)

from .models import WorkoutExercise, WorkoutSession, WorkoutSet, WorkoutSetCorrection
from .services import (
    add_spontaneous_exercise,
    build_exercise_top_set_progression,
    build_workout_comparison_card,
    correct_workout_set,
    detect_session_pr_set_ids,
    finish_workout_session,
    get_previous_exercise_logbook,
    record_workout_set,
    start_workout_session,
    substitute_workout_exercise,
)


class WorkoutExecutionAndLogbookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_superuser("admin@example.com", "Pass-12345")
        seed_default_exercises_for_operator(cls.staff)

        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Ibon")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Lucas")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.other_athlete_user = User.objects.create_user("other_ath@example.com", "Pass-12345")
        cls.other_athlete = AthleteProfile.objects.create(user=cls.other_athlete_user)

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
        cls.close_bench = Exercise.objects.get(name="Press de banca con agarre estrecho")
        cls.bulgarian = Exercise.objects.get(name="Zancada búlgara con mancuernas")
        cls.plank = Exercise.objects.get(name="Plancha abdominal frontal")

    def test_opening_planned_session_is_in_progress_and_idempotent_on_double_tap(self):
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Empuje Top Set"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Empuje A"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(
                exercise=self.bench,
                warmup_sets=1,
                top_load_kg=Decimal("100"),
                backoff_count=1,
            ),
        )
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 16),
        )
        psess = plan.current_published_revision.sessions.get()

        req_key = uuid.uuid4()
        ws_first = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            planned_session=psess,
            request_key=req_key,
        )
        # Abrir una sesión no la marca como completada
        self.assertEqual(ws_first.status, WorkoutSession.Status.IN_PROGRESS)
        self.assertIsNone(ws_first.ended_at)

        # Reintento / doble toque con la misma clave o misma planned_session devuelve la existente
        ws_dup = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            planned_session=psess,
            request_key=req_key,
        )
        self.assertEqual(ws_first.pk, ws_dup.pk)
        self.assertEqual(WorkoutSession.objects.filter(planned_session=psess).count(), 1)

        wex = ws_first.exercises.get()
        top_set = wex.sets.get(set_type="top_set")
        backoff_set = wex.sets.get(set_type="backoff")

        # Registrar Top Set de 100 kg x 7 reps a RIR 1
        set_key = uuid.uuid4()
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            existing_set=top_set,
            request_key=set_key,
            set_data={
                "actual_load_kg": Decimal("100"),
                "actual_reps": 7,
                "actual_rir": 1,
                "rest_seconds_recorded": 210,
            },
        )
        # Logbook sugiere -12.5% para Back-off (87.5 kg)
        logbook = get_previous_exercise_logbook(self.athlete, self.bench, exclude_session_id=ws_first.pk)
        self.assertEqual(logbook["suggested_backoff_kg"], Decimal("87.5"))

        # Registrar Back-off
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            existing_set=backoff_set,
            set_data={"actual_load_kg": Decimal("87.5"), "actual_reps": 10, "actual_rir": 1},
        )

        # Añadir serie extra con idempotencia por request_key
        extra_key = uuid.uuid4()
        extra1 = record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            request_key=extra_key,
            set_data={"set_type": "backoff", "actual_load_kg": Decimal("87.5"), "actual_reps": 9, "actual_rir": 0},
        )
        extra2 = record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            request_key=extra_key,
            set_data={"set_type": "backoff", "actual_load_kg": Decimal("87.5"), "actual_reps": 9, "actual_rir": 0},
        )
        self.assertEqual(extra1.pk, extra2.pk)
        self.assertIsNone(extra1.planned_set)

        # Si el mismo request_key se reutiliza con otra carga, informa conflicto
        with self.assertRaises(ValidationError):
            record_workout_set(
                actor=self.athlete_user,
                workout_exercise=wex,
                request_key=extra_key,
                set_data={"set_type": "backoff", "actual_load_kg": Decimal("95"), "actual_reps": 9},
            )

        # Corregir serie conserva original en WorkoutSetCorrection
        correct_workout_set(
            actor=self.athlete_user,
            workout_set=extra1,
            updated_data={"actual_load_kg": Decimal("85"), "actual_reps": 10, "actual_rir": 1},
            correction_reason="Se colocó disco de 10 en lugar de 12.5",
        )
        extra1.refresh_from_db()
        self.assertEqual(extra1.actual_load_kg, Decimal("85"))
        self.assertEqual(extra1.correction_version, 2)
        corr = WorkoutSetCorrection.objects.get(workout_set=extra1, version=1)
        self.assertEqual(corr.previous_load_kg, Decimal("87.5"))
        self.assertEqual(corr.previous_reps, 9)

        finish_workout_session(actor=self.athlete_user, workout_session=ws_first, session_rpe=Decimal("8.5"))
        ws_first.refresh_from_db()
        self.assertEqual(ws_first.status, WorkoutSession.Status.COMPLETED)
        self.assertIsNotNone(ws_first.ended_at)

        # En una sesión posterior del mismo ejercicio, el logbook muestra el último Top Set anterior
        ws2 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Sesión 2")
        prev_logbook = get_previous_exercise_logbook(self.athlete, self.bench, exclude_session_id=ws2.pk)
        self.assertEqual(prev_logbook["last_top_set"].actual_load_kg, Decimal("100"))
        self.assertEqual(prev_logbook["last_top_set"].actual_reps, 7)

    def test_substitution_preserves_planned_exercise_and_unilateral_validation(self):
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Base"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Sesión 1"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=[{"set_type": "working", "target_reps_min": 8, "target_reps_max": 10}],
        )
        plan = assign_template_to_athlete(actor=self.coach_user, template=tmpl, athlete_profile=self.athlete)
        psess = plan.current_published_revision.sessions.get()
        ws = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        wex = ws.exercises.get()

        # Sustituir sin motivo se rechaza
        with self.assertRaises(ValidationError):
            substitute_workout_exercise(
                actor=self.athlete_user,
                workout_exercise=wex,
                new_exercise=self.close_bench,
                substitution_reason="",
            )

        substitute_workout_exercise(
            actor=self.athlete_user,
            workout_exercise=wex,
            new_exercise=self.close_bench,
            substitution_reason="Banca ancha ocupada",
        )
        wex.refresh_from_db()
        self.assertEqual(wex.actual_exercise_id, self.close_bench.pk)
        self.assertEqual(wex.planned_exercise.exercise_id, self.bench.pk)
        self.assertEqual(wex.substitution_reason, "Banca ancha ocupada")

        # Agregar ejercicio unilateral espontáneo exige indicar lado válido
        uni_ex = add_spontaneous_exercise(actor=self.athlete_user, workout_session=ws, exercise=self.bulgarian)
        with self.assertRaises(ValidationError):
            record_workout_set(
                actor=self.athlete_user,
                workout_exercise=uni_ex,
                set_data={"actual_load_kg": Decimal("32"), "actual_reps": 10, "side": WorkoutSet.Side.NOT_APPLICABLE},
            )
        wset = record_workout_set(
            actor=self.athlete_user,
            workout_exercise=uni_ex,
            set_data={"actual_load_kg": Decimal("32"), "actual_reps": 10, "side": WorkoutSet.Side.LEFT},
        )
        self.assertEqual(wset.side, WorkoutSet.Side.LEFT)

        # Agregar plancha (duration) rechaza repeticiones o carga
        plank_ex = add_spontaneous_exercise(actor=self.athlete_user, workout_session=ws, exercise=self.plank)
        with self.assertRaises(ValidationError):
            record_workout_set(
                actor=self.athlete_user,
                workout_exercise=plank_ex,
                set_data={"actual_reps": 10, "actual_load_kg": Decimal("10")},
            )

    def test_cross_athlete_isolation_and_coach_revocation_on_workouts(self):
        ws = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Sesión privada")
        self.client.force_login(self.other_athlete_user)
        self.assertEqual(self.client.get(reverse("workouts:session_detail", args=[ws.pk])).status_code, 403)

        self.client.force_login(self.coach_user)
        self.assertEqual(self.client.get(reverse("workouts:session_detail", args=[ws.pk])).status_code, 200)

        revoke_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
        )
        self.assertEqual(self.client.get(reverse("workouts:session_detail", args=[ws.pk])).status_code, 403)

    def test_repeat_planned_and_completed_sessions_across_days_plus_hevy_ui(self):
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Push Hevy"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Push Día"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(
                exercise=self.bench,
                warmup_sets=1,
                top_load_kg=Decimal("100"),
                backoff_count=1,
            ),
        )
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 16),
        )
        psess = plan.current_published_revision.sessions.get()

        # Día 1: inicia, registra Top Set (100x8) y finaliza
        day1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        wex1 = day1.exercises.get()
        top1 = wex1.sets.get(set_type="top_set")
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex1,
            existing_set=top1,
            set_data={"actual_load_kg": Decimal("100"), "actual_reps": 8, "actual_rir": 1},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=day1, session_rpe=Decimal("8.5"))

        # Día 2: volver a iniciar la MISMA sesión planificada crea una nueva WorkoutSession independiente
        day2 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        self.assertNotEqual(day1.pk, day2.pk)
        self.assertEqual(WorkoutSession.objects.filter(planned_session=psess).count(), 2)

        # Mientras Day 2 está IN_PROGRESS, otro intento devuelve la misma Day 2 (idempotente)
        day2_dup = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        self.assertEqual(day2.pk, day2_dup.pk)

        # En Day 2, la vista muestra estilo Hevy, columna ANTERIOR (100x8) y navegación inferior de atleta
        self.client.force_login(self.athlete_user)
        detail_res = self.client.get(reverse("workouts:session_detail", args=[day2.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "hevy-topbar")
        self.assertContains(detail_res, "hevy-bottom-nav")
        self.assertContains(detail_res, "100")

        my_plan_res = self.client.get(reverse("training:my_plan"))
        self.assertEqual(my_plan_res.status_code, 200)
        self.assertContains(my_plan_res, "Continuar entrenamiento")

        home_res = self.client.get(reverse("dashboard:athlete"))
        self.assertEqual(home_res.status_code, 200)
        self.assertContains(home_res, "Volumen")

        # Repetir una sesión libre completada crea otra sesión con sus ejercicios
        free_ws = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Brazo Libre")
        add_spontaneous_exercise(actor=self.athlete_user, workout_session=free_ws, exercise=self.close_bench)
        finish_workout_session(actor=self.athlete_user, workout_session=free_ws)

        repeat_res = self.client.post(reverse("workouts:repeat_session", args=[free_ws.pk]))
        repeated_ws = WorkoutSession.objects.filter(athlete=self.athlete, title="Brazo Libre").order_by("-created_at").first()
        self.assertNotEqual(repeated_ws.pk, free_ws.pk)
        self.assertRedirects(repeat_res, reverse("workouts:session_detail", args=[repeated_ws.pk]))
        self.assertEqual(repeated_ws.exercises.count(), 1)
        self.assertEqual(repeated_ws.exercises.first().actual_exercise_id, self.close_bench.pk)

    def test_coach_analytics_comparison_progression_and_athlete_detail_tabs(self):
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Progresión Empuje"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Push Fuerza"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=self.bench,
            sets_data=build_ibon_suberbiola_sets(
                exercise=self.bench,
                warmup_sets=1,
                top_load_kg=Decimal("90"),
                backoff_count=1,
            ),
        )
        plan = assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=date(2026, 11, 10),
        )
        psess = plan.current_published_revision.sessions.get()

        # Sesión 1 completada: Top Set 90 kg x 7, Back-off 79 kg x 10
        ws1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        wex1 = ws1.exercises.get()
        top1 = wex1.sets.get(set_type="top_set")
        back1 = wex1.sets.get(set_type="backoff")
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex1,
            existing_set=top1,
            set_data={"actual_load_kg": Decimal("90"), "actual_reps": 7, "actual_rir": 1},
        )
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex1,
            existing_set=back1,
            set_data={"actual_load_kg": Decimal("79"), "actual_reps": 10, "actual_rir": 1},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws1, session_rpe=Decimal("8.5"))

        # Sesión 2 completada: sube a Top Set 95 kg x 7 (+5 kg sobre lo prescrito)
        ws2 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, planned_session=psess)
        wex2 = ws2.exercises.get()
        top2 = wex2.sets.get(set_type="top_set")
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex2,
            existing_set=top2,
            set_data={"actual_load_kg": Decimal("95"), "actual_reps": 7, "actual_rir": 1},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws2, session_rpe=Decimal("9.0"))

        comp_card = build_workout_comparison_card(ws2)
        top_cmp = next(sr for sr in comp_card["exercise_rows"][0]["set_rows"] if sr["set"].set_type == "top_set")
        self.assertIn("90 kg", top_cmp["prescribed_text"])
        self.assertIn("95 kg", top_cmp["actual_text"])
        self.assertIn("+5 kg", top_cmp["badge_text"])

        prog = build_exercise_top_set_progression(self.athlete)
        self.assertEqual(len(prog), 1)
        self.assertEqual(prog[0]["exercise"].pk, self.bench.pk)
        self.assertEqual(prog[0]["sessions_count"], 2)
        self.assertEqual(prog[0]["best_top_load_kg"], Decimal("95"))
        self.assertEqual(prog[0]["load_delta_kg"], Decimal("5"))

        # Vistas de entrenador: athlete_detail con sus pestañas y coach_list con filtro y comparativa
        self.client.force_login(self.coach_user)
        detail_res = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]) + "?tab=progress")
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "1. Rutina y Calendario")
        self.assertContains(detail_res, "2. Historial: Prescrito vs. Realizado")
        self.assertContains(detail_res, "3. Progreso Top Set y Volumen")
        self.assertContains(detail_res, "+5 kg")

        coach_workouts_res = self.client.get(
            reverse("workouts:coach_list") + f"?athlete={self.athlete.pk}&status=completed"
        )
        self.assertEqual(coach_workouts_res.status_code, 200)
        self.assertContains(coach_workouts_res, "Prescrito")
        self.assertContains(coach_workouts_res, "95 kg")

        # Si el atleta revoca TRAINING, la ficha del entrenador oculta sus entrenamientos inmediatamente
        revoke_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
        )
        detail_revoked = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]))
        self.assertEqual(detail_revoked.status_code, 200)
        self.assertContains(detail_revoked, "Acceso a Entrenamiento no autorizado")
        self.assertNotContains(detail_revoked, "Push Fuerza")

    def test_pr_badges_technique_video_and_plate_calculator_in_session_detail(self):
        self.bench.instructions = "Escápulas retraídas y control en bajada."
        self.bench.coaching_cues = "Empuje estable desde el pecho."
        self.bench.video_url = "https://example.com/bench-demo"
        self.bench.save()

        # Sesión 1 (hace 3 días): línea base 90 kg x 5
        ws1 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Base S1")
        ws1.started_at = timezone.now() - timedelta(days=3)
        ws1.save(update_fields=["started_at"])
        wex1 = add_spontaneous_exercise(actor=self.athlete_user, workout_session=ws1, exercise=self.bench)
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex1,
            set_data={"actual_load_kg": Decimal("90"), "actual_reps": 5},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws1)

        # Sesión 2 (hoy): supera carga -> PR Carga (95 kg x 5)
        ws2 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="PR Carga S2")
        wex2 = add_spontaneous_exercise(actor=self.athlete_user, workout_session=ws2, exercise=self.bench)
        set_pr_load = record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex2,
            set_data={"actual_load_kg": Decimal("95"), "actual_reps": 5},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws2)
        pr_map_s2 = detect_session_pr_set_ids(ws2)
        self.assertEqual(pr_map_s2.get(set_pr_load.pk), "PR Carga")

        # Sesión 3 (mañana): misma carga 95 kg pero 8 reps -> supera e1RM -> PR e1RM
        ws3 = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="PR e1RM S3")
        ws3.started_at = timezone.now() + timedelta(days=1)
        ws3.save(update_fields=["started_at"])
        wex3 = add_spontaneous_exercise(actor=self.athlete_user, workout_session=ws3, exercise=self.bench)
        set_pr_e1rm = record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex3,
            set_data={"actual_load_kg": Decimal("95"), "actual_reps": 8},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws3)
        pr_map_s3 = detect_session_pr_set_ids(ws3)
        self.assertEqual(pr_map_s3.get(set_pr_e1rm.pk), "PR e1RM")

        self.client.force_login(self.athlete_user)
        res = self.client.get(reverse("workouts:session_detail", args=[ws2.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "PR Carga")
        self.assertContains(res, "Técnica y video demostrativo")
        self.assertContains(res, "https://example.com/bench-demo")
        self.assertContains(res, 'id="plate-calc-modal"')

    def test_service_worker_and_offline_workout_queue_sync_idempotency(self):
        sw_res = self.client.get("/sw.js")
        self.assertEqual(sw_res.status_code, 200)
        self.assertIn("javascript", sw_res["Content-Type"])
        self.assertEqual(sw_res["Service-Worker-Allowed"], "/")
        self.assertIn("sisgym-workout-pages-v1", sw_res.content.decode("utf-8"))

        ws = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            title="Sesión Offline",
        )
        wex = add_spontaneous_exercise(
            actor=self.athlete_user,
            workout_session=ws,
            exercise=self.bench,
        )

        self.client.force_login(self.athlete_user)
        detail_res = self.client.get(reverse("workouts:session_detail", args=[ws.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "data-workout-offline-root")
        self.assertContains(detail_res, 'id="workout-offline-bar"')
        self.assertContains(detail_res, "workout-offline.js")

        # Simula sincronización tardía de una serie encolada con el mismo request_key
        req_key = str(uuid.uuid4())
        url = reverse("workouts:session_detail", args=[ws.pk])
        payload = {
            "action": "record_set",
            "workout_exercise_id": str(wex.pk),
            "request_key": req_key,
            "set_type": "working",
            "actual_load_kg": "80",
            "actual_reps": "8",
            "actual_rir": "2",
            "side": WorkoutSet.Side.NOT_APPLICABLE,
            "technique_quality": WorkoutSet.TechniqueQuality.STRICT,
        }
        first_post = self.client.post(url, payload)
        self.assertEqual(first_post.status_code, 302)
        second_post = self.client.post(url, payload)
        self.assertEqual(second_post.status_code, 302)
        self.assertEqual(wex.sets.filter(request_key=req_key).count(), 1)

    def test_muscle_volume_date_range_body_map_for_athlete_and_coach(self):
        today = timezone.localdate()
        ws = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            title="Sesión Pecho",
        )
        wex = add_spontaneous_exercise(
            actor=self.athlete_user,
            workout_session=ws,
            exercise=self.bench,
        )
        # 1 warmup (no cuenta) + 2 efectivas (cuentan)
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            set_data={"set_type": "warmup", "actual_load_kg": Decimal("60"), "actual_reps": 8},
        )
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            set_data={"set_type": "top_set", "actual_load_kg": Decimal("100"), "actual_reps": 6},
        )
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            set_data={"set_type": "backoff", "actual_load_kg": Decimal("87.5"), "actual_reps": 9},
        )
        finish_workout_session(actor=self.athlete_user, workout_session=ws)

        self.client.force_login(self.athlete_user)
        q = f"?from={today.isoformat()}&to={today.isoformat()}&mode=completed"
        res = self.client.get(reverse("workouts:muscle_volume") + q)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "data-muscle-map-root")
        self.assertContains(res, "2 series")

        # Entrenador autorizado ve el mismo mapa de volumen muscular
        self.client.force_login(self.coach_user)
        coach_res = self.client.get(
            reverse("workouts:coach_athlete_muscle_volume", args=[self.athlete.pk]) + q
        )
        self.assertEqual(coach_res.status_code, 200)
        self.assertContains(coach_res, "2 series")

        # Otro atleta recibe 403
        self.client.force_login(self.other_athlete_user)
        other_res = self.client.get(
            reverse("workouts:coach_athlete_muscle_volume", args=[self.athlete.pk]) + q
        )
        self.assertEqual(other_res.status_code, 403)

    def test_soft_delete_workout_session_hides_from_list_and_volume_map(self):
        ws = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            title="Sesión Para Borrar",
        )
        wex = add_spontaneous_exercise(
            actor=self.athlete_user,
            workout_session=ws,
            exercise=self.bench,
        )
        record_workout_set(
            actor=self.athlete_user,
            workout_exercise=wex,
            set_data={"set_type": "working", "actual_load_kg": Decimal("80"), "actual_reps": 10},
        )
        self.client.force_login(self.athlete_user)
        del_res = self.client.post(
            reverse("workouts:session_detail", args=[ws.pk]),
            {"action": "delete_session"},
        )
        self.assertRedirects(del_res, reverse("workouts:list"))
        ws.refresh_from_db()
        self.assertIsNotNone(ws.deleted_at)
        self.assertEqual(ws.deleted_by_id, self.athlete_user.pk)
        self.assertEqual(self.client.get(reverse("workouts:session_detail", args=[ws.pk])).status_code, 404)
        list_res = self.client.get(reverse("workouts:list"))
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list(list_res.context["sessions"]), [])

    def test_muscle_volume_indirect_secondary_and_mev_mrv_zones(self):
        from exercises.models import ExerciseSecondaryMuscle, MuscleGroup
        from .volume_map import build_muscle_volume_for_range

        triceps_mg = MuscleGroup.objects.get(code="triceps")
        ExerciseSecondaryMuscle.objects.get_or_create(
            exercise=self.bench,
            muscle_group=triceps_mg,
        )
        today = timezone.localdate()
        ws = start_workout_session(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            title="Push Indirecto",
        )
        wex = add_spontaneous_exercise(
            actor=self.athlete_user,
            workout_session=ws,
            exercise=self.bench,
        )
        for _ in range(3):
            record_workout_set(
                actor=self.athlete_user,
                workout_exercise=wex,
                set_data={"set_type": "working", "actual_load_kg": Decimal("80"), "actual_reps": 8},
            )
        finish_workout_session(actor=self.athlete_user, workout_session=ws)

        vol = build_muscle_volume_for_range(
            self.athlete,
            date_from=today - timedelta(days=6),
            date_to=today,
            mode="completed",
            include_indirect=True,
        )
        self.assertEqual(vol["by_code"]["chest"]["completed_sets"], 3)
        self.assertEqual(vol["by_code"]["triceps"]["completed_sets"], 1.5)
        self.assertIn("Bajo MEV", vol["by_code"]["chest"]["volume_zone_label"])

        self.client.force_login(self.athlete_user)
        res = self.client.get(reverse("workouts:muscle_volume") + "?preset=7&indirect=1")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Zona (MEV/MRV)")
        self.assertContains(res, "1.5")
