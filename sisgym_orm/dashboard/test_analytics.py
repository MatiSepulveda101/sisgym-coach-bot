import json
from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import DataAccessGrant
from coaching.services import accept_relationship, create_relationship_invitation, revoke_category_grant, set_category_grant
from exercises.models import Exercise, MuscleGroup
from measurements.models import BodyAssessment, MeasurementReading, MeasurementType
from measurements.services import build_athlete_measurements_overview
from nutrition.analytics import build_nutrition_charts
from nutrition.models import DailyNutritionLog, NutritionGoal
from training.models import SetType
from wellness.analytics import build_wellness_charts
from wellness.models import DailyCheckIn
from workouts.analytics import build_workout_charts
from workouts.models import WorkoutExercise, WorkoutSession, WorkoutSet

from .analytics import build_progress_summary
from .charts import bundle, chart, series


class ChartDataTests(SimpleTestCase):
    def test_daily_gaps_zero_and_single_point_are_distinct(self):
        data = series("Sueño", [(date(2026, 1, 1), 0), (date(2026, 1, 4), None)], daily=True)
        self.assertEqual([p["y"] for p in data["data"]], [0, None, None])
        self.assertTrue(data["data"][1]["gap"])
        result = chart("sleep", "Sueño", "h", [data])
        self.assertTrue(result["has_data"])
        self.assertEqual(len(result["rows"]), 2)
        one = chart("sleep", "Sueño", "h", [series("Sueño", [(date(2026, 1, 1), 0)])])
        self.assertTrue(one["has_data"])

    def test_historical_nutrition_targets_and_estimates_do_not_replace_direct_values(self):
        goals = [NutritionGoal(valid_from=date(2026, 1, 1), valid_to=date(2026, 1, 2), calories_kcal=2000,
                               protein_g=100, carbohydrate_g=200, fat_g=50),
                 NutritionGoal(valid_from=date(2026, 1, 3), calories_kcal=2500, protein_g=150, carbohydrate_g=200, fat_g=60)]
        logs = [DailyNutritionLog(date=date(2026, 1, 1), calories_kcal=0, water_ml=0),
                DailyNutritionLog(date=date(2026, 1, 3), calories_kcal=None, protein_g=100, carbohydrate_g=200, fat_g=50)]
        charts = {c["key"]: c for c in build_nutrition_charts(logs, goals)["charts"]}
        calories = charts["calories"]
        self.assertEqual(calories["rows"][0]["values"], [None, 2500, 1650])
        self.assertEqual(calories["rows"][1]["values"], [0, 2000, None])
        self.assertIsNone(charts["calorie-gap"]["rows"][0]["values"][0])
        self.assertEqual(charts["calorie-gap"]["rows"][1]["values"][0], -2000)
        self.assertEqual(charts["water"]["rows"][1]["values"][0], 0)

    def test_local_date_and_json_escape(self):
        with timezone.override(ZoneInfo("America/Santiago")):
            data = series("Serie", [(datetime(2026, 11, 18, 1, tzinfo=dt_timezone.utc), Decimal("1.5"))])
        self.assertEqual(data["data"][0]["date"], "2026-11-17")
        self.assertEqual(data["time_zone"], "America/Santiago")
        self.assertEqual(series("Diario", [(date(2026, 11, 18), 5)])["time_zone"], "UTC")
        result = bundle([chart("test", "</script><script>untrusted()</script>", "kg", [data])])
        html = render_to_string("dashboard/_chart_panel.html", {"chart_data": result, "chart_id": "test-data"})
        self.assertNotIn("<script>untrusted()", html)
        self.assertIn("\\u003C/script\\u003E", html)
        self.assertIn('data-order="1.5"', html)
        json.dumps(result)  # All chart values are serializable numbers, not localized strings.

    def test_wellness_scales_and_missing_values(self):
        data = build_wellness_charts([DailyCheckIn(date=date(2026, 1, 1), sleep_hours=0, stress_level=5)], [])
        charts = {c["key"]: c for c in data["charts"]}
        self.assertEqual(charts["sleep"]["rows"][0]["values"], [0])
        self.assertEqual(charts["stress"]["maximum"], 5)
        self.assertFalse(charts["energy"]["has_data"])
        self.assertFalse(charts["discomfort"]["has_data"])


class ProgressIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("charts-athlete@example.test")
        cls.athlete = AthleteProfile.objects.create(user=cls.user)
        cls.coach_user = User.objects.create_user("charts-coach@example.test")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Entrenador")
        cls.other = User.objects.create_user("charts-other@example.test")
        cls.other_athlete = AthleteProfile.objects.create(user=cls.other)
        cls.relationship = create_relationship_invitation(actor=cls.coach_user, coach_profile=cls.coach, athlete_profile=cls.athlete)
        accept_relationship(relationship_id=cls.relationship.pk, actor=cls.user)
        cls.muscle = MuscleGroup.objects.create(code="charts-muscle", name="Grupo de pruebas", body_region="upper_body")
        cls.exercise = Exercise.objects.create(name="Ejercicio de prueba", primary_muscle_group=cls.muscle,
                                               created_by=cls.coach_user, tracking_type="reps_load", load_type="external_weight")

    def grant(self, category):
        set_category_grant(relationship_id=self.relationship.pk, actor=self.user, category=category, can_view=True, can_edit=False)

    def test_workout_aggregates_exclude_warmups_assistance_and_open_sessions(self):
        now = timezone.now()
        session = WorkoutSession.objects.create(athlete=self.athlete, created_by=self.user, status="completed",
                                                 started_at=now - timedelta(hours=1), ended_at=now, session_rpe=0)
        first = WorkoutExercise.objects.create(workout_session=session, actual_exercise=self.exercise, position=1)
        second = WorkoutExercise.objects.create(workout_session=session, actual_exercise=self.exercise, position=2)
        for entry, position, kind, load, reps, rir in [(first, 1, SetType.WARMUP, 200, 20, None),
                                                     (first, 2, SetType.TOP_SET, 100, 5, 0),
                                                     (second, 1, SetType.BACKOFF, 50, 8, 2)]:
            WorkoutSet.objects.create(workout_exercise=entry, position=position, set_type=kind, actual_load_kg=load,
                                      actual_reps=reps, actual_rir=rir, rest_seconds_recorded=0, status="completed", completed_at=now)
        assisted = Exercise.objects.create(name="Asistencia de prueba", primary_muscle_group=self.muscle,
                                           created_by=self.coach_user, tracking_type="reps_load", load_type="assisted")
        entry = WorkoutExercise.objects.create(workout_session=session, actual_exercise=assisted, position=3)
        WorkoutSet.objects.create(workout_exercise=entry, position=1, actual_load_kg=90, actual_reps=5,
                                  status="completed", completed_at=now)
        WorkoutSession.objects.create(athlete=self.athlete, created_by=self.user, status="in_progress", started_at=now)
        charts = {c["key"]: c for c in build_workout_charts(self.athlete)["charts"]}
        self.assertEqual(charts["workout-volume"]["rows"][0]["values"], [900])
        self.assertEqual(charts["workout-sets"]["rows"][0]["values"], [3, 4])
        self.assertEqual(charts["workout-rir"]["rows"][0]["values"], [1])
        self.assertEqual(charts["workout-rpe"]["rows"][0]["values"], [0])
        self.assertEqual(charts["workout-duration"]["rows"][0]["values"], [60])
        self.assertEqual(charts["workout-rest"]["rows"][0]["values"], [0])
        self.assertEqual(charts[f"exercise-{self.exercise.pk}-reps"]["rows"][0]["values"], [13])
        self.assertAlmostEqual(charts[f"exercise-{self.exercise.pk}-e1rm"]["rows"][0]["values"][0], 116.67)
        self.assertNotIn(f"exercise-{assisted.pk}-e1rm", charts)
        self.assertEqual(len(charts["workout-volume"]["rows"]), 1)

    def test_measurement_protocols_stay_separate(self):
        weight = MeasurementType.objects.get(code="weight")
        for protocol, value in [("Ayunas", 70), ("Después de entrenar", 72)]:
            assessment = BodyAssessment.objects.create(athlete=self.athlete, recorded_by=self.user, protocol=protocol)
            MeasurementReading.objects.create(assessment=assessment, measurement_type=weight, value=value, unit="kg")
        charts = build_athlete_measurements_overview(self.athlete)["measurement_charts"]["charts"]
        self.assertEqual(len(charts), 2)
        self.assertEqual({c["rows"][0]["values"][0] for c in charts}, {70, 72})
        self.assertTrue(all(len(c["rows"]) == 1 for c in charts))

    def test_revocation_removes_chart_payload_and_other_athlete_is_never_included(self):
        self.grant(DataAccessGrant.Category.NUTRITION)
        DailyNutritionLog.objects.create(athlete=self.athlete, recorded_by=self.coach_user, calories_kcal=1234)
        DailyNutritionLog.objects.create(athlete=self.other_athlete, recorded_by=self.other, calories_kcal=9876)
        data = build_progress_summary(self.coach_user, self.athlete)
        self.assertEqual({c["key"] for c in data["charts"]}, {"calories", "water"})
        self.assertNotIn("9876", json.dumps(data))
        self.client.force_login(self.coach_user)
        url = reverse("coaching:athlete_detail", args=[self.athlete.pk])
        self.assertContains(self.client.get(url), 'id="nutrition-trends"')
        revoke_category_grant(relationship_id=self.relationship.pk, actor=self.user, category=DataAccessGrant.Category.NUTRITION)
        self.assertEqual(build_progress_summary(self.coach_user, self.athlete)["charts"], [])
        self.assertNotContains(self.client.get(url), 'id="nutrition-trends"')
        self.assertEqual(self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code, 403)

    def test_module_pages_render_charts_and_local_assets(self):
        self.client.force_login(self.user)
        for name, chart_id in [("dashboard:athlete", "dashboard-trends"), ("nutrition:my_nutrition", "nutrition-trends"),
                               ("wellness:my_wellness", "wellness-trends"), ("workouts:list", "workout-trends"),
                               ("measurements:my_measurements", "measurement-trends")]:
            response = self.client.get(reverse(name))
            self.assertContains(response, f'id="{chart_id}"')
            self.assertContains(response, '/static/vendor/dataTables-2.3.5.min.js')
            self.assertContains(response, '/static/js/charts.js')
