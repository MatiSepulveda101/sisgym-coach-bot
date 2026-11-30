import base64
from datetime import date
import json
import uuid

from django.test import TestCase
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import CoachingRelationship, DataAccessGrant
from exercises.models import Exercise, MuscleGroup
from training.models import SetType
from training.services import (
    add_exercise_to_planned_session,
    add_session_to_revision,
    build_ibon_suberbiola_sets,
    create_blank_plan,
    publish_plan_revision,
)
from workouts.models import WorkoutSet, WorkoutSetCorrection

# PNG válido 1x1 transparente para prueba real de subida privada y limpieza de metadatos
MINIMAL_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class MobileAthleteApiTests(TestCase):
    def setUp(self):
        self.password = "ClaveSeguraAtleta2026!"
        self.athlete_user = User.objects.create_user(
            email="atleta.movil@example.test",
            password=self.password,
            first_name="Matías",
            last_name="Móvil",
        )
        self.athlete = AthleteProfile.objects.create(user=self.athlete_user)

        self.coach_only_user = User.objects.create_user(
            email="solo.coach@example.test",
            password=self.password,
            first_name="Coach",
        )
        self.coach_profile = CoachProfile.objects.create(
            user=self.coach_only_user,
            display_name="Coach Solo",
        )
        now = timezone.now()
        rel = CoachingRelationship.objects.create(
            coach=self.coach_profile,
            athlete=self.athlete,
            status=CoachingRelationship.Status.ACTIVE,
            invited_by=self.coach_only_user,
            invited_at=now,
            responded_by=self.athlete_user,
            accepted_at=now,
        )
        DataAccessGrant.objects.create(
            relationship=rel,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
            granted_by=self.athlete_user,
            granted_at=now,
        )

        self.muscle = MuscleGroup.objects.create(
            code="upper_chest_test",
            name="Pectoral Superior Test",
            body_region=MuscleGroup.BodyRegion.UPPER_BODY,
        )
        self.exercise_a = Exercise.objects.create(
            name="Press Inclinado Multipower Test",
            primary_muscle_group=self.muscle,
            created_by=self.coach_only_user,
            visibility=Exercise.Visibility.GLOBAL,
        )
        self.exercise_b = Exercise.objects.create(
            name="Press Pecho Máquina Test",
            primary_muscle_group=self.muscle,
            created_by=self.coach_only_user,
            visibility=Exercise.Visibility.GLOBAL,
        )

        # Crear y publicar un plan activo con Top Set + Back-off para hoy
        plan, draft_rev = create_blank_plan(
            actor=self.coach_only_user,
            athlete_profile=self.athlete,
            data={
                "name": "Plan Móvil Test",
                "objective": "Hipertrofia en déficit",
                "mesocycle_phase": "intensification",
                "starts_on": date.today(),
                "ends_on": None,
                "progression_guidelines": "RIR 2",
            },
        )
        ps = add_session_to_revision(
            actor=self.coach_only_user,
            revision=draft_rev,
            data={
                "name": "Push A Móvil",
                "scheduled_date": date.today(),
                "focus_note": "Pecho superior",
                "estimated_duration_minutes": 65,
                "instructions": "",
            },
        )
        add_exercise_to_planned_session(
            actor=self.coach_only_user,
            planned_session=ps,
            exercise=self.exercise_a,
            sets_data=build_ibon_suberbiola_sets(
                exercise=self.exercise_a,
                warmup_sets=1,
                top_reps_min=6,
                top_reps_max=8,
                top_rir=2,
                backoff_count=2,
                backoff_reps_min=8,
                backoff_reps_max=12,
                backoff_rir=2,
            ),
            exercise_meta={
                "instructions": "",
                "technical_standard": "Pausa abajo",
                "progression_rule": "Doble progresión",
            },
        )
        publish_plan_revision(actor=self.coach_only_user, revision=draft_rev)
        self.planned_session = ps

    def _post_json(self, url, data, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.post(
            url,
            data=json.dumps(data),
            content_type="application/json",
            **headers,
        )

    def _get_json(self, url, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.get(url, **headers)

    def _login_athlete(self):
        resp = self._post_json(
            "/api/v1/auth/login/",
            {
                "email": "ATLETA.MOVIL@example.test",
                "password": self.password,
                "device_name": "iPhone Test",
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["token"].startswith("sg_live_"))
        return body["token"]

    def test_auth_login_profile_enforcement_and_logout_revocation(self):
        # Credenciales incorrectas -> 401
        bad = self._post_json(
            "/api/v1/auth/login/",
            {"email": "atleta.movil@example.test", "password": "wrong"},
        )
        self.assertEqual(bad.status_code, 401)

        # Cuenta solo entrenador sin AthleteProfile -> 403
        coach_resp = self._post_json(
            "/api/v1/auth/login/",
            {"email": "solo.coach@example.test", "password": self.password},
        )
        self.assertEqual(coach_resp.status_code, 403)

        # Login válido + revocación inmediata al hacer logout
        token = self._login_athlete()
        me_ok = self._get_json("/api/v1/athlete/today/", token=token)
        self.assertEqual(me_ok.status_code, 200)

        out = self._post_json("/api/v1/auth/logout/", {}, token=token)
        self.assertEqual(out.status_code, 200)

        after = self._get_json("/api/v1/athlete/today/", token=token)
        self.assertEqual(after.status_code, 401)

    def test_live_workout_flow_backoff_suggestion_correction_and_finish(self):
        token = self._login_athlete()
        today = self._get_json("/api/v1/athlete/today/", token=token).json()
        self.assertEqual(today["today_session"]["id"], str(self.planned_session.pk))

        # Iniciar sesión en vivo
        start_resp = self._post_json(
            "/api/v1/athlete/workouts/start/",
            {"planned_session_id": str(self.planned_session.pk), "request_key": str(uuid.uuid4())},
            token=token,
        )
        self.assertEqual(start_resp.status_code, 201)
        ws_data = start_resp.json()["workout"]
        wex = ws_data["exercises"][0]
        top_set = next(s for s in wex["sets"] if s["set_type"] == SetType.TOP_SET)

        # Completar Top Set con 100 kg x 7 @ RIR 2 -> debe calcular Back-off sugerido (-12.5% = 87.5 kg)
        set_resp = self._post_json(
            "/api/v1/athlete/workouts/set/",
            {
                "workout_exercise_id": wex["id"],
                "workout_set_id": top_set["id"],
                "actual_load_kg": 100,
                "actual_reps": 7,
                "actual_rir": 2,
                "request_key": str(uuid.uuid4()),
            },
            token=token,
        )
        self.assertEqual(set_resp.status_code, 200)
        updated_ex = set_resp.json()["workout"]["exercises"][0]
        self.assertEqual(updated_ex["logbook"]["suggested_backoff_kg"], 87.5)

        # Editar serie ya completada -> debe generar WorkoutSetCorrection auditada
        corr_resp = self._post_json(
            "/api/v1/athlete/workouts/set/",
            {
                "workout_exercise_id": wex["id"],
                "workout_set_id": top_set["id"],
                "actual_load_kg": 102.5,
                "actual_reps": 7,
                "actual_rir": 1,
                "request_key": str(uuid.uuid4()),
            },
            token=token,
        )
        self.assertEqual(corr_resp.status_code, 200)
        self.assertEqual(WorkoutSetCorrection.objects.filter(workout_set_id=top_set["id"]).count(), 1)

        # Sustituir ejercicio y finalizar
        sub_resp = self._post_json(
            "/api/v1/athlete/workouts/substitute/",
            {
                "workout_exercise_id": wex["id"],
                "new_exercise_id": str(self.exercise_b.pk),
                "substitution_reason": "Máquina ocupada",
            },
            token=token,
        )
        self.assertEqual(sub_resp.status_code, 200)
        self.assertTrue(sub_resp.json()["workout"]["exercises"][0]["is_substituted"])

        fin_resp = self._post_json(
            "/api/v1/athlete/workouts/finish/",
            {
                "workout_session_id": ws_data["id"],
                "status": "completed",
                "session_rpe": 8.5,
                "pump_sensation": 5,
                "joint_comfort": 4,
            },
            token=token,
        )
        self.assertEqual(fin_resp.status_code, 200)
        self.assertEqual(fin_resp.json()["workout"]["status"], "completed")

    def test_offline_workout_sync_idempotency(self):
        token = self._login_athlete()
        session_req_key = str(uuid.uuid4())
        set_req_key = str(uuid.uuid4())
        payload = {
            "request_key": session_req_key,
            "planned_session_id": None,
            "title": "Sesión Offline Sótano",
            "started_at": "2026-11-24T14:00:00Z",
            "ended_at": "2026-11-24T15:05:00Z",
            "status": "completed",
            "session_rpe": 8,
            "exercises": [
                {
                    "planned_exercise_id": None,
                    "actual_exercise_id": str(self.exercise_a.pk),
                    "sets": [
                        {
                            "planned_set_id": None,
                            "request_key": set_req_key,
                            "position": 1,
                            "set_type": "top_set",
                            "status": "completed",
                            "actual_load_kg": 90,
                            "actual_reps": 8,
                            "actual_rir": 2,
                        }
                    ],
                }
            ],
        }
        r1 = self._post_json("/api/v1/athlete/workouts/sync-offline/", payload, token=token)
        self.assertEqual(r1.status_code, 201)
        ws_id = r1.json()["workout"]["id"]

        # Reintento idempotente con la misma request_key no duplica series completadas
        r2 = self._post_json("/api/v1/athlete/workouts/sync-offline/", payload, token=token)
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r2.json()["workout"]["id"], ws_id)
        self.assertEqual(
            WorkoutSet.objects.filter(workout_exercise__workout_session_id=ws_id).count(),
            1,
        )

    def test_nutrition_barcode_copy_measurements_private_photo_and_wellness(self):
        token = self._login_athlete()

        # Crear alimento escaneado por código de barras
        f_resp = self._post_json(
            "/api/v1/athlete/nutrition/foods/",
            {
                "barcode": "7801234567890",
                "name": "Yogur Proteico Escaneado",
                "brand": "SisGymBrand",
                "calories_kcal": 78,
                "protein_g": 12,
                "carbohydrate_g": 5,
                "fat_g": 1,
            },
            token=token,
        )
        self.assertEqual(f_resp.status_code, 201)
        food_id = f_resp.json()["food"]["id"]

        # Registrar en fecha previa y luego copiar en 1 toque a hoy
        self._post_json(
            "/api/v1/athlete/nutrition/action/",
            {
                "action": "add_item",
                "date": "2026-11-20",
                "food_id": food_id,
                "quantity": 200,
                "meal_type": "breakfast",
            },
            token=token,
        )
        copy_resp = self._post_json(
            "/api/v1/athlete/nutrition/action/",
            {
                "action": "copy_day",
                "source_date": "2026-11-20",
                "date": date.today().isoformat(),
            },
            token=token,
        )
        self.assertEqual(copy_resp.status_code, 200)
        self.assertEqual(copy_resp.json()["summary"]["consumed_kcal"], 156.0)

        # Registrar peso + foto privada y verificar protección de imagen sin Bearer
        m_resp = self._post_json(
            "/api/v1/athlete/measurements/record/",
            {"readings": [{"code": "weight", "value": "78.4", "unit": "kg"}]},
            token=token,
        )
        self.assertEqual(m_resp.status_code, 201)

        ph_resp = self._post_json(
            "/api/v1/athlete/photos/upload/",
            {"image_base64": MINIMAL_PNG_B64, "view": "front"},
            token=token,
        )
        self.assertEqual(ph_resp.status_code, 201)
        img_path = ph_resp.json()["photo"]["image_path"]
        ph_id = ph_resp.json()["photo"]["id"]

        unauth_img = self.client.get(img_path)
        self.assertEqual(unauth_img.status_code, 401)
        auth_img = self._get_json(img_path, token=token)
        self.assertEqual(auth_img.status_code, 200)

        del_ph = self._post_json(f"/api/v1/athlete/photos/{ph_id}/delete/", {}, token=token)
        self.assertEqual(del_ph.status_code, 200)

        # Check-in de bienestar + feedback general
        ci_resp = self._post_json(
            "/api/v1/athlete/wellness/checkin/",
            {"sleep_hours": 7.5, "energy_level": 4, "steps_count": 9500, "cardio_minutes": 20},
            token=token,
        )
        self.assertEqual(ci_resp.status_code, 200)

        fb_resp = self._get_json("/api/v1/athlete/feedback/", token=token)
        self.assertEqual(fb_resp.status_code, 200)
        self.assertTrue(fb_resp.json()["ok"])

    def test_reorder_exercises_and_sets_persist_and_validate(self):
        token = self._login_athlete()

        # Iniciar sesión planificada y añadir un segundo ejercicio para poder reordenar ejercicios y series
        start_resp = self._post_json(
            "/api/v1/athlete/workouts/start/",
            {"planned_session_id": str(self.planned_session.pk), "request_key": str(uuid.uuid4())},
            token=token,
        )
        self.assertEqual(start_resp.status_code, 201)
        ws_id = start_resp.json()["workout"]["id"]

        add_resp = self._post_json(
            "/api/v1/athlete/workouts/add-exercise/",
            {"workout_session_id": ws_id, "exercise_id": str(self.exercise_b.pk), "sets_count": 2},
            token=token,
        )
        self.assertEqual(add_resp.status_code, 201)
        ws_data = add_resp.json()["workout"]
        self.assertEqual(len(ws_data["exercises"]), 2)
        ex1_id = ws_data["exercises"][0]["id"]
        ex2_id = ws_data["exercises"][1]["id"]

        # 1. Reordenar ejercicios invirtiendo el orden
        re_ex = self._post_json(
            "/api/v1/athlete/workouts/reorder/",
            {"workout_session_id": ws_id, "kind": "exercises", "ordered_ids": [ex2_id, ex1_id]},
            token=token,
        )
        self.assertEqual(re_ex.status_code, 200)
        reordered_exs = re_ex.json()["workout"]["exercises"]
        self.assertEqual([e["id"] for e in reordered_exs], [ex2_id, ex1_id])
        self.assertEqual([e["position"] for e in reordered_exs], [1, 2])

        # 2. Reordenar series del ejercicio original (ahora en índice 1) invirtiendo sus series
        orig_ex = reordered_exs[1]
        orig_set_ids = [s["id"] for s in orig_ex["sets"]]
        reversed_set_ids = list(reversed(orig_set_ids))
        re_sets = self._post_json(
            "/api/v1/athlete/workouts/reorder/",
            {
                "workout_session_id": ws_id,
                "workout_exercise_id": ex1_id,
                "kind": "sets",
                "ordered_ids": reversed_set_ids,
            },
            token=token,
        )
        self.assertEqual(re_sets.status_code, 200)
        updated_orig_ex = next(e for e in re_sets.json()["workout"]["exercises"] if e["id"] == ex1_id)
        self.assertEqual([s["id"] for s in updated_orig_ex["sets"]], reversed_set_ids)
        self.assertEqual(
            [s["position"] for s in updated_orig_ex["sets"]],
            list(range(1, len(reversed_set_ids) + 1)),
        )

        # 3. ordered_ids incompleto o con UUID ajeno -> 400
        bad_incomplete = self._post_json(
            "/api/v1/athlete/workouts/reorder/",
            {"workout_session_id": ws_id, "kind": "exercises", "ordered_ids": [ex1_id]},
            token=token,
        )
        self.assertEqual(bad_incomplete.status_code, 400)

        bad_foreign = self._post_json(
            "/api/v1/athlete/workouts/reorder/",
            {"workout_session_id": ws_id, "kind": "exercises", "ordered_ids": [ex1_id, str(uuid.uuid4())]},
            token=token,
        )
        self.assertEqual(bad_foreign.status_code, 400)

        # 4. Otro atleta no puede reordenar una sesión ajena -> 404
        other_user = User.objects.create_user(
            email="otro.atleta@example.test",
            password=self.password,
            first_name="Otro",
        )
        AthleteProfile.objects.create(user=other_user)
        other_token = self._post_json(
            "/api/v1/auth/login/",
            {"email": "otro.atleta@example.test", "password": self.password},
        ).json()["token"]
        cross_resp = self._post_json(
            "/api/v1/athlete/workouts/reorder/",
            {"workout_session_id": ws_id, "kind": "exercises", "ordered_ids": [ex1_id, ex2_id]},
            token=other_token,
        )
        self.assertEqual(cross_resp.status_code, 404)

        # 5. Añadir serie extra pendiente (status='pending', sin valores) -> queda pendiente
        pending_resp = self._post_json(
            "/api/v1/athlete/workouts/set/",
            {"workout_exercise_id": ex1_id, "status": "pending", "set_type": "working"},
            token=token,
        )
        self.assertEqual(pending_resp.status_code, 200)
        saved_id = pending_resp.json()["saved_set_id"]
        saved_obj = next(
            s
            for e in pending_resp.json()["workout"]["exercises"]
            if e["id"] == ex1_id
            for s in e["sets"]
            if s["id"] == saved_id
        )
        self.assertEqual(saved_obj["status"], "pending")

        # 6. Sincronización offline con 2 ejercicios en orden B, A conserva ese orden exacto
        offline_payload = {
            "request_key": str(uuid.uuid4()),
            "planned_session_id": None,
            "title": "Offline Orden Invertido",
            "started_at": "2026-11-25T10:00:00Z",
            "ended_at": "2026-11-25T10:45:00Z",
            "status": "completed",
            "exercises": [
                {
                    "planned_exercise_id": None,
                    "actual_exercise_id": str(self.exercise_b.pk),
                    "sets": [
                        {
                            "planned_set_id": None,
                            "request_key": str(uuid.uuid4()),
                            "position": 1,
                            "set_type": "working",
                            "status": "completed",
                            "actual_load_kg": 50,
                            "actual_reps": 12,
                        }
                    ],
                },
                {
                    "planned_exercise_id": None,
                    "actual_exercise_id": str(self.exercise_a.pk),
                    "sets": [
                        {
                            "planned_set_id": None,
                            "request_key": str(uuid.uuid4()),
                            "position": 1,
                            "set_type": "top_set",
                            "status": "completed",
                            "actual_load_kg": 80,
                            "actual_reps": 8,
                        }
                    ],
                },
            ],
        }
        sync_resp = self._post_json("/api/v1/athlete/workouts/sync-offline/", offline_payload, token=token)
        self.assertEqual(sync_resp.status_code, 201)
        synced_exs = sync_resp.json()["workout"]["exercises"]
        self.assertEqual(
            [e["exercise"]["id"] for e in synced_exs],
            [str(self.exercise_b.pk), str(self.exercise_a.pk)],
        )
