import base64
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import uuid

from django.conf import settings
from django.contrib.auth import authenticate
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt

from coaching.consolidation import build_athlete_weekly_consolidation
from coaching.models import CoachObservation, CoachingRelationship, DataAccessGrant, WeeklyCoachReview
from coaching.services import (
    accept_relationship,
    build_athlete_alerts,
    end_relationship,
    reject_relationship,
    require_athlete_access,
    update_relationship_grants,
)
from exercises.models import Exercise
from measurements.models import BodyAssessment, MeasurementReading, MeasurementType, PhotoView, ProgressPhoto
from measurements.services import (
    build_athlete_measurements_overview,
    create_body_assessment,
    delete_progress_photo,
    get_athlete_photos_data,
    seed_initial_measurement_types,
    upload_progress_photo,
)
from nutrition.models import DailyNutritionLog, Food, Meal, MealItem, MealType, NutritionGoal, PlannedMeal, ReferenceUnit
from nutrition.services import (
    add_meal_with_item,
    build_athlete_nutrition_overview,
    create_food,
    ensure_default_foods,
    increment_daily_water,
    recalculate_daily_log_from_meals,
    record_daily_nutrition_log,
    soft_delete_meal,
    toggle_planned_meal_for_date,
)
from training.models import PlannedSession, SetType
from training.services import get_athlete_active_plans_with_sessions
from wellness.models import BodyArea, BodySide, DailyCheckIn
from wellness.services import (
    build_athlete_wellness_overview,
    create_discomfort_report,
    record_daily_checkin,
)
from workouts.models import WorkoutExercise, WorkoutSession, WorkoutSet
from workouts.services import (
    add_spontaneous_exercise,
    build_exercise_top_set_progression,
    compute_workout_metrics,
    correct_workout_set,
    detect_session_pr_set_ids,
    finish_workout_session,
    format_actual_set_result,
    format_prescribed_set_target,
    get_previous_exercise_logbook,
    record_workout_set,
    reorder_workout_exercises,
    reorder_workout_sets,
    start_workout_session,
    substitute_workout_exercise,
)
from workouts.volume_map import build_muscle_volume_for_range

from .api_views import _json_error, _num, _parse_json_body, require_api_token
from .models import ApiAccessToken, AthleteProfile, User

MOBILE_DEFAULT_SCOPES = [
    "consolidation",
    "training",
    "workouts",
    "nutrition",
    "measurements",
    "wellness",
    "athlete_write",
]


def _dec_or_none(val, label="valor"):
    if val is None or str(val).strip() == "":
        return None
    try:
        dec = Decimal(str(val).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"Formato numérico inválido para {label}.")
    if not dec.is_finite():
        raise ValidationError(f"Valor no finito para {label}.")
    return dec


def _int_or_none(val, label="valor"):
    if val is None or str(val).strip() == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        raise ValidationError(f"Se esperaba un número entero para {label}.")


def _normalize_mobile_set_data(actual_ex, set_data, existing_set=None):
    """Normaliza carga 0 en ejercicios reps_only y lateralidad válida para unilaterales desde móvil."""
    if (
        actual_ex.tracking_type == Exercise.TrackingType.REPS_ONLY
        and set_data.get("actual_load_kg") is not None
        and set_data["actual_load_kg"] == 0
    ):
        set_data["actual_load_kg"] = None

    if actual_ex.is_unilateral:
        side = (set_data.get("side") or "").strip()
        if not side or side == WorkoutSet.Side.NOT_APPLICABLE:
            if existing_set is not None and existing_set.side in (
                WorkoutSet.Side.LEFT,
                WorkoutSet.Side.RIGHT,
                WorkoutSet.Side.BOTH,
            ):
                set_data["side"] = existing_set.side
            else:
                set_data["side"] = WorkoutSet.Side.BOTH
    return set_data


def _require_self_athlete(request):
    athlete = (
        AthleteProfile.objects.select_related("user")
        .filter(pk=request.api_user.pk, user__is_active=True)
        .first()
    )
    if athlete is None:
        return None, _json_error("Esta cuenta no tiene un perfil de atleta activo.", status=403)
    return athlete, None


def _serialize_exercise_info(ex):
    return {
        "id": str(ex.pk),
        "name": ex.name,
        "muscle_code": ex.primary_muscle_group.code if ex.primary_muscle_group_id else None,
        "muscle_name": ex.primary_muscle_group.name if ex.primary_muscle_group_id else "General",
        "tracking_type": ex.tracking_type,
        "load_type": ex.load_type,
        "is_unilateral": ex.is_unilateral,
        "recommended_tempo": ex.recommended_tempo,
        "load_convention_note": ex.load_convention_note,
        "setup_instructions": ex.setup_instructions,
        "instructions": ex.instructions,
        "coaching_cues": ex.coaching_cues,
        "common_mistakes": ex.common_mistakes,
        "safety_notes": ex.safety_notes,
        "video_url": ex.video_url,
    }


def _serialize_logbook(athlete_profile, exercise, *, exclude_session_id=None):
    lb = get_previous_exercise_logbook(athlete_profile, exercise, exclude_session_id=exclude_session_id)
    prev_by_pos = {}
    for pos, wset in lb["prev_sets_by_pos"].items():
        prev_by_pos[str(pos)] = {
            "actual_load_kg": _num(wset.actual_load_kg),
            "actual_reps": wset.actual_reps,
            "actual_rir": wset.actual_rir,
            "text": format_actual_set_result(wset),
        }
    return {
        "last_top_text": format_actual_set_result(lb["last_top_set"]) if lb["last_top_set"] else None,
        "last_top_load_kg": _num(lb["last_top_set"].actual_load_kg) if lb["last_top_set"] else None,
        "last_top_reps": lb["last_top_set"].actual_reps if lb["last_top_set"] else None,
        "last_working_text": format_actual_set_result(lb["last_working_set"]) if lb["last_working_set"] else None,
        "suggested_backoff_kg": _num(lb["suggested_backoff_kg"]),
        "prev_sets_by_pos": prev_by_pos,
    }


def _serialize_planned_session(ps, athlete_profile, *, plan_name="", completed_count=0):
    exercises_out = []
    planned_exs = (
        ps.exercises.select_related("exercise__primary_muscle_group")
        .prefetch_related("sets")
        .order_by("position")
    )
    for pex in planned_exs:
        ex_info = _serialize_exercise_info(pex.exercise)
        logbook = _serialize_logbook(athlete_profile, pex.exercise)
        exercises_out.append(
            {
                "id": str(pex.pk),
                "position": pex.position,
                "block_label": pex.block_label,
                "target_tempo": pex.target_tempo or pex.exercise.recommended_tempo,
                "technical_standard": pex.technical_standard,
                "progression_rule": pex.progression_rule,
                "instructions": pex.instructions,
                "exercise": ex_info,
                "logbook": logbook,
                "sets": [
                    {
                        "id": str(st.pk),
                        "position": st.position,
                        "set_type": st.set_type,
                        "set_type_label": st.get_set_type_display(),
                        "target_reps_min": st.target_reps_min,
                        "target_reps_max": st.target_reps_max,
                        "target_load_kg": _num(st.target_load_kg),
                        "load_adjustment_pct": _num(st.load_adjustment_pct),
                        "target_rir": st.target_rir,
                        "target_rpe": _num(st.target_rpe),
                        "target_duration_seconds": st.target_duration_seconds,
                        "target_distance_meters": _num(st.target_distance_meters),
                        "rest_seconds": st.rest_seconds or 120,
                        "prescribed_text": format_prescribed_set_target(st),
                        "notes": st.notes,
                    }
                    for st in sorted(pex.sets.all(), key=lambda x: x.position)
                ],
            }
        )
    return {
        "id": str(ps.pk),
        "plan_name": plan_name,
        "name": ps.name,
        "scheduled_date": ps.scheduled_date.isoformat() if ps.scheduled_date else None,
        "focus_note": ps.focus_note,
        "instructions": ps.instructions,
        "estimated_duration_minutes": ps.estimated_duration_minutes,
        "completed_count": completed_count,
        "exercises": exercises_out,
    }


def _serialize_workout_session(ws):
    ws = (
        WorkoutSession.objects.select_related("athlete__user", "planned_session__plan_revision__plan")
        .prefetch_related(
            "exercises__actual_exercise__primary_muscle_group",
            "exercises__planned_exercise__exercise",
            "exercises__sets__planned_set",
        )
        .get(pk=ws.pk)
    )
    metrics = compute_workout_metrics(ws)
    pr_map = detect_session_pr_set_ids(ws)
    exercises_out = []

    for wex in sorted(ws.exercises.all(), key=lambda x: x.position):
        pex = wex.planned_exercise
        logbook = _serialize_logbook(ws.athlete, wex.actual_exercise, exclude_session_id=ws.pk)
        # Si ya completó un Top Set en este mismo WorkoutExercise, asegurar cálculo directo de Back-off (-12.5%)
        completed_tops = [
            s
            for s in wex.sets.all()
            if s.status == WorkoutSet.Status.COMPLETED
            and s.set_type == SetType.TOP_SET
            and s.actual_load_kg is not None
        ]
        if completed_tops and logbook["suggested_backoff_kg"] is None:
            top_load = completed_tops[-1].actual_load_kg
            logbook["suggested_backoff_kg"] = float(round(float(top_load) * 0.875 * 2) / 2)

        sets_out = []
        for wset in sorted(wex.sets.all(), key=lambda s: s.position):
            pset = wset.planned_set
            prev_pos = logbook["prev_sets_by_pos"].get(str(wset.position))
            sets_out.append(
                {
                    "id": str(wset.pk),
                    "planned_set_id": str(pset.pk) if pset else None,
                    "position": wset.position,
                    "set_type": wset.set_type,
                    "set_type_label": wset.get_set_type_display(),
                    "status": wset.status,
                    "prescribed_text": format_prescribed_set_target(pset),
                    "target_reps_min": pset.target_reps_min if pset else None,
                    "target_reps_max": pset.target_reps_max if pset else None,
                    "target_load_kg": _num(pset.target_load_kg) if pset else None,
                    "load_adjustment_pct": _num(pset.load_adjustment_pct) if pset else None,
                    "target_rir": pset.target_rir if pset else None,
                    "target_rpe": _num(pset.target_rpe) if pset else None,
                    "target_notes": pset.notes if pset else "",
                    "target_duration_seconds": pset.target_duration_seconds if pset else None,
                    "target_distance_meters": _num(pset.target_distance_meters) if pset else None,
                    "rest_seconds": (pset.rest_seconds if pset and pset.rest_seconds else 120),
                    "actual_load_kg": _num(wset.actual_load_kg),
                    "actual_reps": wset.actual_reps,
                    "actual_rir": wset.actual_rir,
                    "actual_rpe": _num(wset.actual_rpe),
                    "actual_duration_seconds": wset.actual_duration_seconds,
                    "actual_distance_meters": _num(wset.actual_distance_meters),
                    "rest_seconds_recorded": wset.rest_seconds_recorded,
                    "rest_source": wset.rest_source,
                    "side": wset.side,
                    "technique_quality": wset.technique_quality,
                    "notes": wset.notes,
                    "completed_at": wset.completed_at.isoformat() if wset.completed_at else None,
                    "correction_version": wset.correction_version,
                    "previous": prev_pos,
                    "pr_badge": pr_map.get(wset.pk),
                }
            )

        exercises_out.append(
            {
                "id": str(wex.pk),
                "planned_exercise_id": str(pex.pk) if pex else None,
                "planned_exercise_name": pex.exercise.name if pex else None,
                "position": wex.position,
                "status": wex.status,
                "is_substituted": wex.is_substituted,
                "substitution_reason": wex.substitution_reason,
                "machine_setting_notes": wex.machine_setting_notes,
                "notes": wex.notes,
                "block_label": pex.block_label if pex else "",
                "target_tempo": (pex.target_tempo if pex and pex.target_tempo else wex.actual_exercise.recommended_tempo),
                "technical_standard": pex.technical_standard if pex else "",
                "progression_rule": pex.progression_rule if pex else "",
                "instructions": pex.instructions if pex else "",
                "exercise": _serialize_exercise_info(wex.actual_exercise),
                "logbook": logbook,
                "sets": sets_out,
            }
        )

    ps = ws.planned_session
    return {
        "id": str(ws.pk),
        "request_key": str(ws.request_key),
        "planned_session_id": str(ws.planned_session_id) if ws.planned_session_id else None,
        "plan_name": ps.plan_revision.plan.name if ps else "",
        "planned_focus_note": ps.focus_note if ps else "",
        "planned_instructions": ps.instructions if ps else "",
        "title": ws.display_title,
        "status": ws.status,
        "started_at": ws.started_at.isoformat(),
        "ended_at": ws.ended_at.isoformat() if ws.ended_at else None,
        "session_rpe": _num(ws.session_rpe),
        "pre_workout_readiness": ws.pre_workout_readiness,
        "pump_sensation": ws.pump_sensation,
        "joint_comfort": ws.joint_comfort,
        "bodyweight_kg": _num(ws.bodyweight_kg),
        "location": ws.location,
        "notes": ws.notes,
        "metrics": {
            "volume_kg": _num(metrics["volume_kg"]),
            "completed_sets": metrics["completed_sets"],
            "total_sets": metrics["total_sets"],
            "duration_minutes": metrics["duration_minutes"],
            "pr_count": len(pr_map),
        },
        "exercises": exercises_out,
    }


@csrf_exempt
def api_mobile_login_view(request):
    """Autenticación móvil por correo y contraseña; emite un token Bearer SHA-256 sin registrar secretos."""
    if request.method != "POST":
        return _json_error("Método no permitido.", status=405, extra={"allowed_methods": ["POST"]})

    payload, err = _parse_json_body(request)
    if err:
        return err

    raw_email = User.objects.normalize_email((payload.get("email") or "").strip())
    raw_password = payload.get("password") or ""
    device_name = (payload.get("device_name") or "SisGym Mobile").strip()[:100]

    if not raw_email or not raw_password:
        return _json_error("Ingresa tu correo electrónico y contraseña.", status=400)

    user = authenticate(request, username=raw_email, password=raw_password)
    if user is None or not user.is_active:
        return _json_error("Credenciales inválidas o cuenta inactiva.", status=401)

    athlete = AthleteProfile.objects.filter(pk=user.pk, user__is_active=True).first()
    if athlete is None:
        return _json_error(
            "Tu cuenta no tiene un perfil de atleta activo. Actívalo desde la web en Mi cuenta.",
            status=403,
        )

    expires_at = timezone.now() + timedelta(days=90)
    tok_obj, raw_token = ApiAccessToken.issue_token(
        user=user,
        name=device_name or "SisGym Mobile",
        scopes=MOBILE_DEFAULT_SCOPES,
        expires_at=expires_at,
    )
    return JsonResponse(
        {
            "ok": True,
            "token": raw_token,
            "token_prefix": tok_obj.token_prefix,
            "expires_at": expires_at.isoformat(),
            "user": {
                "id": str(user.pk),
                "email": user.email,
                "name": user.get_full_name() or user.get_short_name(),
                "timezone": user.timezone,
                "experience_level": athlete.experience_level,
            },
        }
    )


@require_api_token(methods=("POST",))
def api_mobile_logout_view(request):
    request.api_token.revoke()
    return JsonResponse({"ok": True})


@require_api_token(scope="training", methods=("GET",))
def api_athlete_today_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err

    today_date = timezone.localdate()
    plans_data = get_athlete_active_plans_with_sessions(athlete)

    today_session_row = None
    today_plan_name = ""
    first_pending_row = None
    first_pending_plan_name = ""
    week_sessions_out = []
    window_start = today_date - timedelta(days=7)
    window_end = today_date + timedelta(days=14)

    for entry in plans_data:
        plan_name = entry["plan"].name
        for row in entry["sessions"]:
            ps = row["planned_session"]
            if row.get("active_workout") and today_session_row is None:
                today_session_row = row
                today_plan_name = plan_name
            if ps.scheduled_date == today_date and today_session_row is None:
                today_session_row = row
                today_plan_name = plan_name
            if first_pending_row is None and row.get("completed_count", 0) == 0:
                first_pending_row = row
                first_pending_plan_name = plan_name

            in_window = (
                ps.scheduled_date is None
                or (window_start <= ps.scheduled_date <= window_end)
            )
            if in_window and len(week_sessions_out) < 24:
                week_sessions_out.append(
                    _serialize_planned_session(
                        ps,
                        athlete,
                        plan_name=plan_name,
                        completed_count=row.get("completed_count", 0),
                    )
                )

    if today_session_row is None and first_pending_row is not None:
        today_session_row = first_pending_row
        today_plan_name = first_pending_plan_name

    today_session_payload = None
    if today_session_row is not None:
        ps_today = today_session_row["planned_session"]
        today_session_payload = _serialize_planned_session(
            ps_today,
            athlete,
            plan_name=today_plan_name,
            completed_count=today_session_row.get("completed_count", 0),
        )

    active_ws = (
        WorkoutSession.objects.filter(
            athlete=athlete,
            status=WorkoutSession.Status.IN_PROGRESS,
            deleted_at__isnull=True,
        )
        .order_by("-started_at")
        .first()
    )

    weight_readings = list(
        MeasurementReading.objects.filter(
            assessment__athlete=athlete,
            measurement_type__code="weight",
        )
        .select_related("assessment")
        .order_by("-assessment__measured_at", "-created_at")[:2]
    )
    latest_weight = None
    if weight_readings:
        curr_w = weight_readings[0]
        prev_w = weight_readings[1] if len(weight_readings) > 1 else None
        latest_weight = {
            "value_kg": _num(curr_w.value),
            "measured_at": curr_w.assessment.measured_at.isoformat(),
            "delta_kg": _num(curr_w.value - prev_w.value) if prev_w else None,
        }

    today_ci = DailyCheckIn.objects.filter(athlete=athlete, date=today_date).first()
    nutr_overview = build_athlete_nutrition_overview(athlete, reference_date=today_date)
    ds = nutr_overview["day_summary"]

    latest_review = (
        WeeklyCoachReview.objects.filter(athlete=athlete)
        .select_related("author")
        .order_by("-week_start", "-updated_at")
        .first()
    )
    recent_obs = list(
        CoachObservation.objects.filter(athlete=athlete)
        .select_related("author")
        .order_by("-recorded_at")[:5]
    )
    alerts = build_athlete_alerts(athlete, set(DataAccessGrant.Category.values))
    pending_invitations_count = CoachingRelationship.objects.filter(
        athlete=athlete,
        status=CoachingRelationship.Status.PENDING,
    ).count()

    return JsonResponse(
        {
            "ok": True,
            "synced_at": timezone.now().isoformat(),
            "today_date": today_date.isoformat(),
            "pending_invitations_count": pending_invitations_count,
            "athlete": {
                "id": str(athlete.pk),
                "name": str(athlete),
                "email": athlete.user.email,
                "timezone": athlete.user.timezone,
                "experience_level": athlete.experience_level,
            },
            "active_plans_summary": [
                {
                    "id": str(entry["plan"].pk),
                    "name": entry["plan"].name,
                    "objective": entry["plan"].objective,
                    "progression_guidelines": entry["plan"].progression_guidelines,
                    "starts_on": entry["plan"].starts_on.isoformat(),
                    "ends_on": entry["plan"].ends_on.isoformat() if entry["plan"].ends_on else None,
                    "sessions_count": len(entry["sessions"]),
                }
                for entry in plans_data
            ],
            "today_session": today_session_payload,
            "active_workout": _serialize_workout_session(active_ws) if active_ws else None,
            "week_sessions": week_sessions_out,
            "daily_status": {
                "latest_weight": latest_weight,
                "today_checkin": {
                    "date": today_ci.date.isoformat(),
                    "sleep_hours": _num(today_ci.sleep_hours),
                    "sleep_quality": today_ci.sleep_quality,
                    "energy_level": today_ci.energy_level,
                    "stress_level": today_ci.stress_level,
                    "motivation_level": today_ci.motivation_level,
                    "cardio_minutes": today_ci.cardio_minutes,
                    "cardio_modality": today_ci.cardio_modality,
                    "steps_count": today_ci.steps_count,
                    "notes": today_ci.notes,
                }
                if today_ci
                else None,
                "today_nutrition": {
                    "consumed_kcal": _num(ds["consumed_kcal"]),
                    "target_kcal": _num(ds["target_kcal"]),
                    "remaining_kcal": _num(ds["remaining_kcal"]),
                    "kcal_pct": ds["kcal_pct"],
                    "consumed_prot": _num(ds["consumed_prot"]),
                    "target_prot": _num(ds["target_prot"]),
                    "prot_pct": ds["prot_pct"],
                    "consumed_carb": _num(ds["consumed_carb"]),
                    "target_carb": _num(ds["target_carb"]),
                    "carb_pct": ds["carb_pct"],
                    "consumed_fat": _num(ds["consumed_fat"]),
                    "target_fat": _num(ds["target_fat"]),
                    "fat_pct": ds["fat_pct"],
                    "water_ml": ds["water_ml"],
                    "meals_count": len(nutr_overview["day_meals_cards"]),
                },
            },
            "feedback": {
                "latest_coach_review": {
                    "week_start": latest_review.week_start.isoformat(),
                    "decision_notes": latest_review.decision_notes,
                    "calorie_adjustment_kcal": latest_review.calorie_adjustment_kcal,
                    "cardio_target_minutes": latest_review.cardio_target_minutes,
                    "author_name": latest_review.author.get_full_name() or latest_review.author.email,
                }
                if latest_review
                else None,
                "recent_observations": [
                    {
                        "id": str(obs.pk),
                        "category": obs.category,
                        "category_label": obs.get_category_display(),
                        "title": obs.title,
                        "text": obs.text,
                        "recorded_at": obs.recorded_at.isoformat(),
                        "author_name": obs.author.get_full_name() or obs.author.email,
                    }
                    for obs in recent_obs
                ],
                "alerts": alerts,
            },
        }
    )


@require_api_token(scope="workouts", methods=("GET",))
def api_athlete_workout_detail_view(request, session_id):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    ws = WorkoutSession.objects.filter(pk=session_id, athlete=athlete, deleted_at__isnull=True).first()
    if ws is None:
        return _json_error("Sesión de entrenamiento no encontrada.", status=404)
    return JsonResponse({"ok": True, "workout": _serialize_workout_session(ws)})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_start_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    planned_session = None
    ps_id = (payload.get("planned_session_id") or "").strip()
    if ps_id:
        planned_session = (
            PlannedSession.objects.select_related("plan_revision__plan")
            .filter(pk=ps_id)
            .first()
        )
        if planned_session is None:
            return _json_error("La sesión planificada indicada no existe.", status=404)

    try:
        ws = start_workout_session(
            actor=request.api_user,
            athlete_profile=athlete,
            planned_session=planned_session,
            title=payload.get("title") or "",
            request_key=payload.get("request_key"),
            location=payload.get("location") or "",
            pre_workout_readiness=_int_or_none(payload.get("pre_workout_readiness"), "disposición previa"),
            bodyweight_kg=_dec_or_none(payload.get("bodyweight_kg"), "peso corporal"),
            notes=payload.get("notes") or "",
        )
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(ws)}, status=201)


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_set_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    wex_id = (payload.get("workout_exercise_id") or "").strip()
    wset_id = (payload.get("workout_set_id") or "").strip()
    wex = (
        WorkoutExercise.objects.select_related("workout_session", "actual_exercise")
        .filter(pk=wex_id, workout_session__athlete=athlete, workout_session__deleted_at__isnull=True)
        .first()
        if wex_id
        else None
    )
    existing_set = None
    if wset_id:
        existing_set = (
            WorkoutSet.objects.select_related("workout_exercise__workout_session", "workout_exercise__actual_exercise")
            .filter(
                pk=wset_id,
                workout_exercise__workout_session__athlete=athlete,
                workout_exercise__workout_session__deleted_at__isnull=True,
            )
            .first()
        )
        if existing_set is None:
            return _json_error("La serie indicada no existe.", status=404)
        if wex is None:
            wex = existing_set.workout_exercise

    if wex is None:
        return _json_error("Debes indicar workout_exercise_id o workout_set_id válido.", status=400)

    try:
        set_data = _normalize_mobile_set_data(
            wex.actual_exercise,
            {
                "status": payload.get("status") or WorkoutSet.Status.COMPLETED,
                "set_type": payload.get("set_type"),
                "actual_load_kg": _dec_or_none(payload.get("actual_load_kg"), "carga (kg)"),
                "actual_reps": _int_or_none(payload.get("actual_reps"), "repeticiones"),
                "actual_rir": _int_or_none(payload.get("actual_rir"), "RIR"),
                "actual_rpe": _dec_or_none(payload.get("actual_rpe"), "RPE"),
                "actual_duration_seconds": _int_or_none(payload.get("actual_duration_seconds"), "duración"),
                "actual_distance_meters": _dec_or_none(payload.get("actual_distance_meters"), "distancia"),
                "rest_seconds_recorded": _int_or_none(payload.get("rest_seconds_recorded"), "descanso"),
                "rest_source": payload.get("rest_source") or WorkoutSet.RestSource.TIMER,
                "side": payload.get("side"),
                "technique_quality": payload.get("technique_quality"),
                "notes": payload.get("notes") or "",
            },
            existing_set=existing_set,
        )
        req_key = payload.get("request_key")
        req_uuid = uuid.UUID(str(req_key)) if req_key else None

        if (
            existing_set is not None
            and existing_set.status == WorkoutSet.Status.COMPLETED
            and (req_uuid is None or existing_set.request_key != req_uuid)
        ):
            saved_set = correct_workout_set(
                actor=request.api_user,
                workout_set=existing_set,
                updated_data=set_data,
                correction_reason=payload.get("correction_reason") or "Ajuste en vivo desde app móvil",
            )
        else:
            saved_set = record_workout_set(
                actor=request.api_user,
                workout_exercise=wex,
                set_data=set_data,
                existing_set=existing_set,
                request_key=req_key,
            )
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    serialized = _serialize_workout_session(wex.workout_session)
    return JsonResponse({"ok": True, "saved_set_id": str(saved_set.pk), "workout": serialized})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_substitute_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    wex = (
        WorkoutExercise.objects.select_related("workout_session")
        .filter(
            pk=payload.get("workout_exercise_id"),
            workout_session__athlete=athlete,
            workout_session__deleted_at__isnull=True,
        )
        .first()
    )
    if wex is None:
        return _json_error("Ejercicio de la sesión no encontrado.", status=404)

    new_ex = Exercise.objects.filter(pk=payload.get("new_exercise_id"), is_active=True).first()
    if new_ex is None:
        return _json_error("El ejercicio sustituto no existe o no está activo.", status=404)

    try:
        substitute_workout_exercise(
            actor=request.api_user,
            workout_exercise=wex,
            new_exercise=new_ex,
            substitution_reason=payload.get("substitution_reason") or "Máquina ocupada / adaptación en gimnasio",
            machine_setting_notes=payload.get("machine_setting_notes") or "",
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(wex.workout_session)})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_add_exercise_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    ws = WorkoutSession.objects.filter(
        pk=payload.get("workout_session_id"),
        athlete=athlete,
        deleted_at__isnull=True,
    ).first()
    if ws is None:
        return _json_error("Sesión de entrenamiento no encontrada.", status=404)

    ex = Exercise.objects.filter(pk=payload.get("exercise_id"), is_active=True).first()
    if ex is None:
        return _json_error("El ejercicio seleccionado no existe o no está activo.", status=404)

    try:
        sets_count = max(1, min(10, int(payload.get("sets_count") or 3)))
        set_type = payload.get("set_type") or SetType.WORKING
        if set_type not in SetType.values:
            set_type = SetType.WORKING

        with transaction.atomic():
            wex = add_spontaneous_exercise(
                actor=request.api_user,
                workout_session=ws,
                exercise=ex,
                machine_setting_notes=payload.get("machine_setting_notes") or "",
                notes=payload.get("notes") or "",
            )
            for idx in range(1, sets_count + 1):
                WorkoutSet.objects.create(
                    workout_exercise=wex,
                    planned_set=None,
                    position=idx,
                    set_type=set_type,
                    side=WorkoutSet.Side.LEFT if ex.is_unilateral else WorkoutSet.Side.NOT_APPLICABLE,
                    status=WorkoutSet.Status.PENDING,
                )
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(ws)}, status=201)


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_reorder_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    ws = WorkoutSession.objects.filter(
        pk=payload.get("workout_session_id"),
        athlete=athlete,
        deleted_at__isnull=True,
    ).first()
    if ws is None:
        return _json_error("Sesión de entrenamiento no encontrada.", status=404)

    kind = (payload.get("kind") or "").strip()
    ordered_ids = payload.get("ordered_ids")
    if not isinstance(ordered_ids, list):
        return _json_error("El campo ordered_ids debe ser una lista.", status=400)

    try:
        if kind == "exercises":
            reorder_workout_exercises(
                actor=request.api_user,
                workout_session=ws,
                ordered_ids=ordered_ids,
            )
        elif kind == "sets":
            wex = WorkoutExercise.objects.filter(
                pk=payload.get("workout_exercise_id"),
                workout_session=ws,
            ).first()
            if wex is None:
                return _json_error("Ejercicio de la sesión no encontrado.", status=404)
            reorder_workout_sets(
                actor=request.api_user,
                workout_exercise=wex,
                ordered_ids=ordered_ids,
            )
        else:
            return _json_error("El campo kind debe ser 'exercises' o 'sets'.", status=400)
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(ws)})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_finish_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    ws = WorkoutSession.objects.filter(
        pk=payload.get("workout_session_id"),
        athlete=athlete,
        deleted_at__isnull=True,
    ).first()
    if ws is None:
        return _json_error("Sesión de entrenamiento no encontrada.", status=404)

    try:
        bw = _dec_or_none(payload.get("bodyweight_kg"), "peso corporal")
        if bw is not None and bw > 0:
            ws.bodyweight_kg = bw
            ws.save(update_fields=["bodyweight_kg", "updated_at"])

        finished = finish_workout_session(
            actor=request.api_user,
            workout_session=ws,
            status=payload.get("status") or WorkoutSession.Status.COMPLETED,
            session_rpe=_dec_or_none(payload.get("session_rpe"), "RPE global"),
            pump_sensation=_int_or_none(payload.get("pump_sensation"), "congestión"),
            joint_comfort=_int_or_none(payload.get("joint_comfort"), "comodidad articular"),
            notes=payload.get("notes"),
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(finished)})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_workout_sync_offline_view(request):
    """Sincroniza de forma atómica e idempotente una sesión grabada offline en el teléfono."""
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    ps_id = (payload.get("planned_session_id") or "").strip()
    planned_session = None
    if ps_id:
        planned_session = PlannedSession.objects.select_related("plan_revision__plan").filter(pk=ps_id).first()

    try:
        req_key_raw = payload.get("request_key")
        if req_key_raw:
            existing_done = WorkoutSession.objects.filter(
                athlete=athlete,
                request_key=uuid.UUID(str(req_key_raw)),
                status=WorkoutSession.Status.COMPLETED,
                deleted_at__isnull=True,
            ).first()
            if existing_done is not None:
                return JsonResponse({"ok": True, "workout": _serialize_workout_session(existing_done)}, status=201)

        with transaction.atomic():
            ws = start_workout_session(
                actor=request.api_user,
                athlete_profile=athlete,
                planned_session=planned_session,
                title=payload.get("title") or "",
                request_key=payload.get("request_key"),
                location=payload.get("location") or "",
                pre_workout_readiness=_int_or_none(payload.get("pre_workout_readiness"), "disposición previa"),
                bodyweight_kg=_dec_or_none(payload.get("bodyweight_kg"), "peso corporal"),
                notes=payload.get("notes") or "",
            )

            raw_started = parse_datetime(payload.get("started_at") or "") if payload.get("started_at") else None
            if raw_started is not None:
                if timezone.is_naive(raw_started):
                    raw_started = timezone.make_aware(raw_started)
                ws.started_at = raw_started
                ws.save(update_fields=["started_at", "updated_at"])

            wex_by_planned = {
                str(wex.planned_exercise_id): wex
                for wex in ws.exercises.select_related("actual_exercise").prefetch_related("sets")
                if wex.planned_exercise_id
            }

            ordered_wex_ids = []
            for ex_row in payload.get("exercises") or []:
                pex_id = (ex_row.get("planned_exercise_id") or "").strip()
                actual_ex_id = (ex_row.get("actual_exercise_id") or "").strip()
                actual_ex = Exercise.objects.filter(pk=actual_ex_id, is_active=True).first() if actual_ex_id else None

                if pex_id and pex_id in wex_by_planned:
                    target_wex = wex_by_planned[pex_id]
                    if actual_ex and target_wex.actual_exercise_id != actual_ex.pk:
                        target_wex = substitute_workout_exercise(
                            actor=request.api_user,
                            workout_exercise=target_wex,
                            new_exercise=actual_ex,
                            substitution_reason=ex_row.get("substitution_reason") or "Sustitución offline en gimnasio",
                            machine_setting_notes=ex_row.get("machine_setting_notes") or "",
                        )
                else:
                    if actual_ex is None:
                        continue
                    target_wex = add_spontaneous_exercise(
                        actor=request.api_user,
                        workout_session=ws,
                        exercise=actual_ex,
                        machine_setting_notes=ex_row.get("machine_setting_notes") or "",
                        notes=ex_row.get("notes") or "",
                    )

                ordered_wex_ids.append(str(target_wex.pk))
                existing_sets_by_planned = {
                    str(st.planned_set_id): st
                    for st in target_wex.sets.all()
                    if st.planned_set_id
                }
                existing_sets_by_pos = {st.position: st for st in target_wex.sets.all()}
                ordered_set_ids = []

                for st_row in ex_row.get("sets") or []:
                    st_status = st_row.get("status") or WorkoutSet.Status.PENDING
                    pset_id = (st_row.get("planned_set_id") or "").strip()
                    matched_set = existing_sets_by_planned.get(pset_id) if pset_id else existing_sets_by_pos.get(st_row.get("position"))

                    if st_status == WorkoutSet.Status.PENDING:
                        if matched_set is not None and str(matched_set.pk) not in ordered_set_ids:
                            ordered_set_ids.append(str(matched_set.pk))
                        continue

                    set_data = _normalize_mobile_set_data(
                        target_wex.actual_exercise,
                        {
                            "status": st_status,
                            "set_type": st_row.get("set_type"),
                            "actual_load_kg": _dec_or_none(st_row.get("actual_load_kg"), "carga"),
                            "actual_reps": _int_or_none(st_row.get("actual_reps"), "repeticiones"),
                            "actual_rir": _int_or_none(st_row.get("actual_rir"), "RIR"),
                            "actual_rpe": _dec_or_none(st_row.get("actual_rpe"), "RPE"),
                            "actual_duration_seconds": _int_or_none(st_row.get("actual_duration_seconds"), "duración"),
                            "actual_distance_meters": _dec_or_none(st_row.get("actual_distance_meters"), "distancia"),
                            "rest_seconds_recorded": _int_or_none(st_row.get("rest_seconds_recorded"), "descanso"),
                            "rest_source": st_row.get("rest_source") or WorkoutSet.RestSource.TIMER,
                            "side": st_row.get("side"),
                            "notes": st_row.get("notes") or "",
                        },
                        existing_set=matched_set,
                    )
                    req_key = st_row.get("request_key")
                    req_uuid = uuid.UUID(str(req_key)) if req_key else None
                    if (
                        matched_set is not None
                        and matched_set.status == WorkoutSet.Status.COMPLETED
                        and (req_uuid is None or matched_set.request_key != req_uuid)
                    ):
                        saved_st = correct_workout_set(
                            actor=request.api_user,
                            workout_set=matched_set,
                            updated_data=set_data,
                            correction_reason="Sincronización offline desde app móvil",
                        )
                    else:
                        saved_st = record_workout_set(
                            actor=request.api_user,
                            workout_exercise=target_wex,
                            set_data=set_data,
                            existing_set=matched_set,
                            request_key=req_key,
                        )
                    if str(saved_st.pk) not in ordered_set_ids:
                        ordered_set_ids.append(str(saved_st.pk))

                if ordered_set_ids:
                    current_set_ids = [str(s.pk) for s in target_wex.sets.order_by("position")]
                    final_set_ids = list(ordered_set_ids) + [sid for sid in current_set_ids if sid not in ordered_set_ids]
                    if final_set_ids != current_set_ids:
                        reorder_workout_sets(
                            actor=request.api_user,
                            workout_exercise=target_wex,
                            ordered_ids=final_set_ids,
                        )

            if ordered_wex_ids:
                current_ex_ids = [str(ex.pk) for ex in ws.exercises.order_by("position")]
                final_ex_ids = list(ordered_wex_ids) + [eid for eid in current_ex_ids if eid not in ordered_wex_ids]
                if final_ex_ids != current_ex_ids:
                    reorder_workout_exercises(
                        actor=request.api_user,
                        workout_session=ws,
                        ordered_ids=final_ex_ids,
                    )

            target_status = payload.get("status") or WorkoutSession.Status.COMPLETED
            if target_status in (
                WorkoutSession.Status.COMPLETED,
                WorkoutSession.Status.PARTIAL,
                WorkoutSession.Status.ABANDONED,
            ):
                ws = finish_workout_session(
                    actor=request.api_user,
                    workout_session=ws,
                    status=target_status,
                    session_rpe=_dec_or_none(payload.get("session_rpe"), "RPE global"),
                    pump_sensation=_int_or_none(payload.get("pump_sensation"), "congestión"),
                    joint_comfort=_int_or_none(payload.get("joint_comfort"), "comodidad articular"),
                    notes=payload.get("notes"),
                )
                raw_ended = parse_datetime(payload.get("ended_at") or "") if payload.get("ended_at") else None
                if raw_ended is not None:
                    if timezone.is_naive(raw_ended):
                        raw_ended = timezone.make_aware(raw_ended)
                    if raw_ended >= ws.started_at:
                        ws.ended_at = raw_ended
                        ws.save(update_fields=["ended_at", "updated_at"])
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "workout": _serialize_workout_session(ws)}, status=201)


def _serialize_food(f):
    return {
        "id": str(f.pk),
        "name": f.name,
        "barcode": f.barcode,
        "brand": f.brand,
        "reference_quantity": _num(f.reference_quantity),
        "reference_unit": f.reference_unit,
        "unit_hint": f.input_unit_hint,
        "calories_kcal": _num(f.calories_kcal),
        "protein_g": _num(f.protein_g),
        "carbohydrate_g": _num(f.carbohydrate_g),
        "fat_g": _num(f.fat_g),
        "fiber_g": _num(f.fiber_g),
    }


def _build_mobile_nutrition_day_payload(athlete, selected_date):
    overview = build_athlete_nutrition_overview(athlete, reference_date=selected_date)
    ds = overview["day_summary"]

    # Últimos días con comidas registradas para copiar día o comidas frecuentes en 1 toque
    prev_logs = list(
        DailyNutritionLog.objects.filter(athlete=athlete)
        .exclude(date=selected_date)
        .order_by("-date")[:7]
    )
    prev_meals = list(
        Meal.objects.filter(daily_log__in=prev_logs, deleted_at__isnull=True)
        .select_related("daily_log")
        .prefetch_related("items__food")
        .order_by("-daily_log__date", "created_at")
    )
    recent_days_map = {}
    frequent_meals_out = []
    seen_meal_signatures = set()

    for pm in prev_meals:
        d_iso = pm.daily_log.date.isoformat()
        m_items = list(pm.items.all())
        if not m_items:
            continue
        m_kcal = sum((it.snapshot_calories_kcal for it in m_items), Decimal("0"))
        m_prot = sum((it.snapshot_protein_g for it in m_items), Decimal("0"))
        recent_days_map.setdefault(
            d_iso,
            {
                "date": d_iso,
                "meals_count": 0,
                "calories_kcal": _num(pm.daily_log.calories_kcal),
                "protein_g": _num(pm.daily_log.protein_g),
            },
        )["meals_count"] += 1

        sig = (pm.meal_type, tuple((it.food_id, float(it.quantity)) for it in m_items))
        if sig not in seen_meal_signatures and len(frequent_meals_out) < 10:
            seen_meal_signatures.add(sig)
            frequent_meals_out.append(
                {
                    "id": str(pm.pk),
                    "source_date": d_iso,
                    "meal_type": pm.meal_type,
                    "meal_type_label": pm.get_meal_type_display(),
                    "title": pm.display_title,
                    "total_kcal": _num(m_kcal),
                    "total_prot": _num(m_prot),
                    "items_summary": ", ".join(f"{it.snapshot_food_name} ({_num(it.quantity)})" for it in m_items[:3]),
                }
            )

    return {
        "ok": True,
        "selected_date": overview["selected_date_iso"],
        "prev_date": overview["prev_date_iso"],
        "next_date": overview["next_date_iso"],
        "is_today": overview["is_selected_today"],
        "week_days": [
            {
                "date": wd["iso"],
                "label_short": wd["label_short"],
                "day_num": wd["day_num"],
                "is_selected": wd["is_selected"],
                "is_today": wd["is_today"],
                "has_data": wd["has_data"],
            }
            for wd in overview["week_days"]
        ],
        "summary": {
            "recording_mode": ds["log"].recording_mode if ds["log"] else "meals",
            "consumed_kcal": _num(ds["consumed_kcal"]),
            "target_kcal": _num(ds["target_kcal"]),
            "remaining_kcal": _num(ds["remaining_kcal"]),
            "kcal_pct": ds["kcal_pct"],
            "consumed_prot": _num(ds["consumed_prot"]),
            "target_prot": _num(ds["target_prot"]),
            "prot_pct": ds["prot_pct"],
            "consumed_carb": _num(ds["consumed_carb"]),
            "target_carb": _num(ds["target_carb"]),
            "carb_pct": ds["carb_pct"],
            "consumed_fat": _num(ds["consumed_fat"]),
            "target_fat": _num(ds["target_fat"]),
            "fat_pct": ds["fat_pct"],
            "water_ml": ds["water_ml"],
            "avg_kcal_7d": _num(overview["avg_kcal_7d"]),
            "avg_prot_7d": _num(overview["avg_prot_7d"]),
        },
        "planned_meals": [
            {
                "id": str(row["planned_meal"].pk),
                "title": row["planned_meal"].title,
                "meal_type": row["planned_meal"].meal_type,
                "meal_type_label": row["planned_meal"].get_meal_type_display(),
                "suggested_time": row["planned_meal"].suggested_time.strftime("%H:%M")
                if row["planned_meal"].suggested_time
                else None,
                "notes": row["planned_meal"].notes,
                "is_completed": row["completed_meal"] is not None,
                "total_kcal": _num(row["total_kcal"]),
                "total_prot": _num(row["total_prot"]),
                "total_carb": _num(row["total_carb"]),
                "total_fat": _num(row["total_fat"]),
                "items": [
                    {
                        "food_name": it.food.name,
                        "quantity": _num(it.quantity),
                        "unit_hint": it.food.input_unit_hint,
                    }
                    for it in row["items"]
                ],
            }
            for row in overview["planned_meal_rows"]
        ],
        "meals": [
            {
                "id": str(card["meal"].pk),
                "title": card["meal"].display_title,
                "meal_type": card["meal"].meal_type,
                "meal_type_label": card["meal"].get_meal_type_display(),
                "eaten_at": card["meal"].eaten_at.strftime("%H:%M") if card["meal"].eaten_at else None,
                "total_kcal": _num(card["total_kcal"]),
                "total_prot": _num(card["total_prot"]),
                "total_carb": _num(card["total_carb"]),
                "total_fat": _num(card["total_fat"]),
                "items": [
                    {
                        "id": str(it.pk),
                        "food_id": str(it.food_id),
                        "food_name": it.snapshot_food_name,
                        "quantity": _num(it.quantity),
                        "calories_kcal": _num(it.snapshot_calories_kcal),
                        "protein_g": _num(it.snapshot_protein_g),
                        "carbohydrate_g": _num(it.snapshot_carbohydrate_g),
                        "fat_g": _num(it.snapshot_fat_g),
                    }
                    for it in card["items"]
                ],
            }
            for card in overview["day_meals_cards"]
        ],
        "copy_shortcuts": {
            "recent_days": list(recent_days_map.values()),
            "frequent_meals": frequent_meals_out,
        },
        "meal_types": [{"code": c, "label": lbl} for c, lbl in MealType.choices],
    }


@require_api_token(scope="nutrition", methods=("GET",))
def api_athlete_nutrition_day_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    ensure_default_foods(request.api_user)
    raw_date = (request.GET.get("date") or "").strip()
    try:
        selected_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        selected_date = timezone.localdate()
    return JsonResponse(_build_mobile_nutrition_day_payload(athlete, selected_date))


@require_api_token(scope="nutrition", methods=("GET", "POST"))
def api_athlete_foods_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    ensure_default_foods(request.api_user)

    if request.method == "GET":
        barcode = (request.GET.get("barcode") or "").strip()
        q = (request.GET.get("q") or "").strip()
        exact = None
        if barcode:
            exact_obj = Food.objects.filter(barcode=barcode, is_active=True).first()
            if exact_obj:
                exact = _serialize_food(exact_obj)

        qs = Food.objects.filter(is_active=True)
        if q:
            qs = qs.filter(name__icontains=q) | Food.objects.filter(is_active=True, brand__icontains=q)
        items = [_serialize_food(f) for f in qs.order_by("name")[:40]]
        return JsonResponse({"ok": True, "exact_barcode_match": exact, "foods": items})

    # POST: crear o devolver alimento escaneado/personalizado (requiere athlete_write)
    if not request.api_token.has_scope("athlete_write"):
        return _json_error("El token no tiene permiso athlete_write.", status=403)

    payload, err = _parse_json_body(request)
    if err:
        return err

    clean_barcode = (payload.get("barcode") or "").strip()[:32] or None
    if clean_barcode:
        existing_bc = Food.objects.filter(barcode=clean_barcode, is_active=True).first()
        if existing_bc is not None:
            return JsonResponse({"ok": True, "food": _serialize_food(existing_bc)})

    clean_name = (payload.get("name") or "").strip()[:160]
    if clean_name:
        existing_nm = Food.objects.filter(name__iexact=clean_name, is_active=True).first()
        if existing_nm is not None:
            if clean_barcode and not existing_nm.barcode:
                existing_nm.barcode = clean_barcode
                existing_nm.save(update_fields=["barcode"])
            return JsonResponse({"ok": True, "food": _serialize_food(existing_nm)})

    try:
        food = create_food(
            actor=request.api_user,
            name=clean_name,
            barcode=clean_barcode,
            brand=payload.get("brand") or "",
            reference_quantity=payload.get("reference_quantity") or "100.00",
            reference_unit=payload.get("reference_unit") or ReferenceUnit.GRAMS_100,
            calories_kcal=payload.get("calories_kcal"),
            protein_g=payload.get("protein_g"),
            carbohydrate_g=payload.get("carbohydrate_g"),
            fat_g=payload.get("fat_g"),
            fiber_g=payload.get("fiber_g"),
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)

    return JsonResponse({"ok": True, "food": _serialize_food(food)}, status=201)


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_nutrition_action_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    action = (payload.get("action") or "").strip()
    raw_date = (payload.get("date") or "").strip()
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        return _json_error("Fecha inválida (usa YYYY-MM-DD).", status=400)

    try:
        if action == "add_item":
            food = Food.objects.filter(pk=payload.get("food_id"), is_active=True).first()
            if food is None:
                return _json_error("Selecciona un alimento válido.", status=404)
            raw_time = (payload.get("eaten_at") or "").strip()
            eaten_at = time.fromisoformat(raw_time) if raw_time else None
            add_meal_with_item(
                actor=request.api_user,
                athlete_profile=athlete,
                log_date=target_date,
                meal_type=payload.get("meal_type") or MealType.LUNCH,
                food=food,
                quantity=payload.get("quantity"),
                eaten_at=eaten_at,
                notes=payload.get("notes") or "",
                title=payload.get("title") or "",
                meal_id=payload.get("meal_id") or None,
            )
        elif action == "delete_meal":
            meal = Meal.objects.filter(
                pk=payload.get("meal_id"),
                daily_log__athlete=athlete,
                deleted_at__isnull=True,
            ).first()
            if meal is None:
                return _json_error("Comida no encontrada.", status=404)
            soft_delete_meal(actor=request.api_user, meal=meal)
        elif action == "toggle_planned_meal":
            pm = PlannedMeal.objects.filter(pk=payload.get("planned_meal_id"), athlete=athlete, is_active=True).first()
            if pm is None:
                return _json_error("Comida del plan no encontrada.", status=404)
            toggle_planned_meal_for_date(
                actor=request.api_user,
                athlete_profile=athlete,
                planned_meal=pm,
                log_date=target_date,
            )
        elif action == "add_water":
            increment_daily_water(
                actor=request.api_user,
                athlete_profile=athlete,
                log_date=target_date,
                delta_ml=payload.get("delta_ml") or 250,
            )
        elif action == "daily_total":
            record_daily_nutrition_log(
                actor=request.api_user,
                athlete_profile=athlete,
                log_date=target_date,
                calories_kcal=payload.get("calories_kcal"),
                protein_g=payload.get("protein_g"),
                carbohydrate_g=payload.get("carbohydrate_g"),
                fat_g=payload.get("fat_g"),
                water_ml=payload.get("water_ml"),
                notes=payload.get("notes") or "",
            )
        elif action == "copy_meal":
            src_meal = (
                Meal.objects.prefetch_related("items__food")
                .filter(pk=payload.get("source_meal_id"), daily_log__athlete=athlete, deleted_at__isnull=True)
                .first()
            )
            if src_meal is None:
                return _json_error("La comida origen para copiar no existe.", status=404)
            target_meal_type = payload.get("meal_type") or src_meal.meal_type
            with transaction.atomic():
                created_meal_id = None
                for it in src_meal.items.all():
                    if not it.food.is_active:
                        continue
                    new_item = add_meal_with_item(
                        actor=request.api_user,
                        athlete_profile=athlete,
                        log_date=target_date,
                        meal_type=target_meal_type,
                        food=it.food,
                        quantity=it.quantity,
                        title=src_meal.title,
                        meal_id=created_meal_id,
                    )
                    created_meal_id = new_item.meal_id
        elif action == "copy_day":
            raw_src_date = (payload.get("source_date") or "").strip()
            src_date = date.fromisoformat(raw_src_date)
            src_meals = list(
                Meal.objects.prefetch_related("items__food")
                .filter(daily_log__athlete=athlete, daily_log__date=src_date, deleted_at__isnull=True)
                .order_by("eaten_at", "created_at")
            )
            if not src_meals:
                return _json_error("La fecha origen no tiene comidas registradas para copiar.", status=400)
            with transaction.atomic():
                for sm in src_meals:
                    created_meal_id = None
                    for it in sm.items.all():
                        if not it.food.is_active:
                            continue
                        new_item = add_meal_with_item(
                            actor=request.api_user,
                            athlete_profile=athlete,
                            log_date=target_date,
                            meal_type=sm.meal_type,
                            food=it.food,
                            quantity=it.quantity,
                            eaten_at=sm.eaten_at,
                            title=sm.title,
                            meal_id=created_meal_id,
                        )
                        created_meal_id = new_item.meal_id
        else:
            return _json_error("Acción nutricional no reconocida.", status=400)
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse(_build_mobile_nutrition_day_payload(athlete, target_date))


@require_api_token(scope="measurements", methods=("GET",))
def api_athlete_measurements_overview_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    seed_initial_measurement_types()
    overview = build_athlete_measurements_overview(athlete)
    photos_data = get_athlete_photos_data(athlete)
    mtypes = list(MeasurementType.objects.filter(is_active=True).order_by("display_order", "name"))

    # Tendencia real de peso corporal (EMA 7 días, alpha = 2 / (7 + 1) = 0.25)
    weight_row = next(
        (
            r
            for r in overview["site_evolution"]
            if r["measurement_type"].code == "weight" and r["side"] == "not_applicable"
        ),
        None,
    )
    ema_points = []
    current_ema_kg = None
    prev_7d_ema_kg = None
    ema_delta_kg = None
    if weight_row and weight_row["history_points"]:
        alpha = 0.25
        ema_val = None
        all_ema = []
        for pt in weight_row["history_points"]:
            raw_v = float(pt["value"])
            ema_val = raw_v if ema_val is None else (alpha * raw_v + (1.0 - alpha) * ema_val)
            all_ema.append(
                {
                    "dt": pt["measured_at"],
                    "date": pt["measured_at"].strftime("%d/%m"),
                    "iso": pt["measured_at"].isoformat(),
                    "value": round(ema_val, 2),
                    "raw_value": raw_v,
                }
            )
        ema_points = [
            {"date": p["date"], "iso": p["iso"], "value": p["value"], "raw_value": p["raw_value"]}
            for p in all_ema[-20:]
        ]
        current_ema_kg = all_ema[-1]["value"]
        cutoff_dt = all_ema[-1]["dt"] - timedelta(days=7)
        baseline_pts = [p for p in all_ema if p["dt"] <= cutoff_dt]
        if baseline_pts:
            prev_7d_ema_kg = baseline_pts[-1]["value"]
        elif len(all_ema) >= 2:
            prev_7d_ema_kg = all_ema[0]["value"]
        if prev_7d_ema_kg is not None:
            ema_delta_kg = round(current_ema_kg - prev_7d_ema_kg, 2)

    weekly_cons = build_athlete_weekly_consolidation(
        athlete,
        weeks_count=2,
        include_measurements=True,
        include_nutrition=True,
        include_wellness=True,
        include_training=True,
        include_photos=False,
    )
    latest_wk = weekly_cons["weeks"][-1] if weekly_cons["weeks"] else None
    weekly_summary = (
        {
            "week_start": latest_wk["week_start"].isoformat(),
            "week_end": latest_wk["week_end"].isoformat(),
            "avg_weight_kg": _num(latest_wk["avg_weight_kg"]),
            "weight_delta_kg": _num(latest_wk["weight_delta_kg"]),
            "avg_kcal": _num(latest_wk["avg_kcal"]),
            "avg_protein_g": _num(latest_wk["avg_protein_g"]),
            "avg_sleep_hours": _num(latest_wk["avg_sleep_hours"]),
            "avg_steps": latest_wk["avg_steps"],
            "cardio_minutes_total": latest_wk["cardio_minutes_total"],
            "completed_sessions": latest_wk["completed_sessions"],
            "completed_sets": latest_wk["completed_sets"],
            "signal": latest_wk["signal_label"],
            "signal_detail": latest_wk["signal_detail"],
        }
        if latest_wk
        else None
    )

    return JsonResponse(
        {
            "ok": True,
            "weight_trend_7d": {
                "current_ema_kg": current_ema_kg,
                "prev_7d_ema_kg": prev_7d_ema_kg,
                "ema_delta_kg": ema_delta_kg,
                "ema_points": ema_points,
            },
            "weekly_summary": weekly_summary,
            "measurement_types": [
                {
                    "id": str(mt.pk),
                    "code": mt.code,
                    "name": mt.name,
                    "category": mt.category,
                    "unit": mt.canonical_unit,
                    "supports_side": mt.supports_side,
                    "protocol_hint": mt.protocol_hint,
                }
                for mt in mtypes
            ],
            "site_evolution": [
                {
                    "code": row["measurement_type"].code,
                    "name": row["measurement_type"].name,
                    "side": row["side"],
                    "side_label": row["side_label"],
                    "unit": row["unit"],
                    "latest_value": _num(row["latest_value"]),
                    "latest_date": row["latest_date"].isoformat(),
                    "previous_value": _num(row["previous_value"]),
                    "delta": _num(row["delta"]),
                    "points": [
                        {
                            "date": pt["measured_at"].strftime("%d/%m"),
                            "iso": pt["measured_at"].isoformat(),
                            "value": _num(pt["value"]),
                        }
                        for pt in row["history_points"][-16:]
                    ],
                }
                for row in overview["site_evolution"]
            ],
            "recent_assessments": [
                {
                    "id": str(card["assessment"].pk),
                    "measured_at": card["assessment"].measured_at.isoformat(),
                    "conditions": card["assessment"].conditions,
                    "notes": card["assessment"].notes,
                    "groups": [
                        {
                            "code": g["measurement_type"].code,
                            "name": g["measurement_type"].name,
                            "side_label": g["side_label"],
                            "value": _num(g["representative_value"]),
                            "unit": g["unit"],
                        }
                        for g in card["groups"]
                    ],
                }
                for card in overview["assessments_cards"][:12]
            ],
            "photos": [
                {
                    "id": str(ph.pk),
                    "taken_at": ph.taken_at.isoformat(),
                    "view": ph.view,
                    "view_label": ph.get_view_display(),
                    "notes": ph.notes,
                    "image_path": f"/api/v1/athlete/photos/{ph.pk}/image/",
                }
                for ph in photos_data["photos"]
            ],
            "comparisons": [
                {
                    "view": cmp_row["view"],
                    "view_label": cmp_row["view_label"],
                    "count": cmp_row["count"],
                    "earliest": {
                        "id": str(cmp_row["earliest"].pk),
                        "taken_at": cmp_row["earliest"].taken_at.isoformat(),
                        "image_path": f"/api/v1/athlete/photos/{cmp_row['earliest'].pk}/image/",
                    },
                    "latest": {
                        "id": str(cmp_row["latest"].pk),
                        "taken_at": cmp_row["latest"].taken_at.isoformat(),
                        "image_path": f"/api/v1/athlete/photos/{cmp_row['latest'].pk}/image/",
                    },
                }
                for cmp_row in photos_data["comparisons"]
            ],
        }
    )


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_measurements_record_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    seed_initial_measurement_types()
    mtypes_by_code = {mt.code: mt for mt in MeasurementType.objects.filter(is_active=True)}
    readings_in = payload.get("readings") or []
    if not readings_in and payload.get("weight_kg") is not None:
        readings_in = [{"code": "weight", "value": payload.get("weight_kg"), "unit": "kg"}]

    if not readings_in:
        return _json_error("Ingresa al menos una medición (p. ej. peso o perímetros).", status=400)

    resolved_rows = []
    for row in readings_in:
        code = (row.get("code") or "").strip()
        mt = mtypes_by_code.get(code)
        if mt is None:
            return _json_error(f"Tipo de medición '{code}' no reconocido.", status=400)
        resolved_rows.append(
            {
                "measurement_type": mt,
                "value": row.get("value"),
                "unit": row.get("unit") or mt.canonical_unit,
                "side": row.get("side"),
                "notes": row.get("notes") or "",
            }
        )

    try:
        assessment = create_body_assessment(
            actor=request.api_user,
            athlete_profile=athlete,
            conditions=payload.get("conditions") or "En ayunas",
            notes=payload.get("notes") or "",
            readings_data=resolved_rows,
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "assessment_id": str(assessment.pk)}, status=201)


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_photo_upload_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err

    uploaded = request.FILES.get("photo")
    view_val = PhotoView.FRONT
    notes = ""

    if uploaded is not None:
        view_val = (request.POST.get("view") or PhotoView.FRONT).strip()
        notes = request.POST.get("notes") or ""
    else:
        payload, jerr = _parse_json_body(request)
        if jerr:
            return jerr
        b64 = (payload.get("image_base64") or "").strip()
        if "," in b64 and b64.startswith("data:"):
            b64 = b64.split(",", 1)[1]
        if not b64:
            return _json_error("Envía la imagen como archivo 'photo' o 'image_base64'.", status=400)
        try:
            raw_bytes = base64.b64decode(b64, validate=True)
        except Exception:
            return _json_error("Cadena base64 de imagen inválida.", status=400)
        uploaded = SimpleUploadedFile("progress.jpg", raw_bytes, content_type="image/jpeg")
        view_val = (payload.get("view") or PhotoView.FRONT).strip()
        notes = payload.get("notes") or ""

    try:
        photo = upload_progress_photo(
            actor=request.api_user,
            athlete_profile=athlete,
            uploaded_file=uploaded,
            view=view_val,
            notes=notes,
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse(
        {
            "ok": True,
            "photo": {
                "id": str(photo.pk),
                "taken_at": photo.taken_at.isoformat(),
                "view": photo.view,
                "view_label": photo.get_view_display(),
                "notes": photo.notes,
                "image_path": f"/api/v1/athlete/photos/{photo.pk}/image/",
            },
        },
        status=201,
    )


@require_api_token(scope="measurements", methods=("GET",))
def api_athlete_photo_image_view(request, photo_id):
    photo = ProgressPhoto.objects.select_related("athlete__user").filter(pk=photo_id).first()
    if photo is None:
        raise Http404("Foto no encontrada.")
    try:
        require_athlete_access(
            request.api_user,
            photo.athlete,
            DataAccessGrant.Category.PHOTOS,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    abs_path = settings.PRIVATE_MEDIA_ROOT / photo.relative_path
    if not abs_path.exists():
        raise Http404("Archivo privado no disponible.")

    resp = HttpResponse(abs_path.read_bytes(), content_type=photo.content_type)
    resp["Cache-Control"] = "private, no-store, max-age=0"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_photo_delete_view(request, photo_id):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    photo = ProgressPhoto.objects.filter(pk=photo_id, athlete=athlete).first()
    if photo is None:
        return _json_error("Foto no encontrada.", status=404)
    try:
        delete_progress_photo(actor=request.api_user, photo=photo)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)
    return JsonResponse({"ok": True})


@require_api_token(scope="wellness", methods=("GET",))
def api_athlete_wellness_day_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    raw_date = (request.GET.get("date") or "").strip()
    try:
        selected_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        selected_date = timezone.localdate()

    ov = build_athlete_wellness_overview(athlete, reference_date=selected_date)
    ci = ov["selected_checkin"]

    return JsonResponse(
        {
            "ok": True,
            "selected_date": ov["selected_date_iso"],
            "prev_date": ov["prev_date_iso"],
            "next_date": ov["next_date_iso"],
            "is_today": ov["is_selected_today"],
            "week_days": [
                {
                    "date": wd["iso"],
                    "label_short": wd["label_short"],
                    "day_num": wd["day_num"],
                    "is_selected": wd["is_selected"],
                    "is_today": wd["is_today"],
                    "has_data": wd["has_data"],
                }
                for wd in ov["week_days"]
            ],
            "checkin": {
                "date": ci.date.isoformat(),
                "sleep_hours": _num(ci.sleep_hours),
                "sleep_quality": ci.sleep_quality,
                "energy_level": ci.energy_level,
                "stress_level": ci.stress_level,
                "motivation_level": ci.motivation_level,
                "cardio_minutes": ci.cardio_minutes,
                "cardio_modality": ci.cardio_modality,
                "steps_count": ci.steps_count,
                "posing_minutes": ci.posing_minutes,
                "notes": ci.notes,
            }
            if ci
            else None,
            "averages_7d": {
                "days_checked": ov["days_checked_7d"],
                "sleep_hours": _num(ov["avg_sleep_hours_7d"]),
                "sleep_quality": _num(ov["avg_sleep_quality_7d"]),
                "energy_level": _num(ov["avg_energy_7d"]),
                "stress_level": _num(ov["avg_stress_7d"]),
                "motivation_level": _num(ov["avg_motivation_7d"]),
            },
            "recent_discomforts": [
                {
                    "id": str(d.pk),
                    "reported_at": d.reported_at.isoformat(),
                    "body_area": d.body_area,
                    "body_area_label": d.get_body_area_display(),
                    "side": d.side,
                    "side_label": d.get_side_display(),
                    "intensity": d.intensity,
                    "description": d.description,
                }
                for d in ov["discomforts"][:15]
            ],
            "body_areas": [{"code": c, "label": lbl} for c, lbl in BodyArea.choices],
            "body_sides": [{"code": c, "label": lbl} for c, lbl in BodySide.choices],
            "scale_guide": ov["scale_guide"],
        }
    )


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_wellness_checkin_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    raw_date = (payload.get("date") or "").strip()
    try:
        checkin_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
        ci = record_daily_checkin(
            actor=request.api_user,
            athlete_profile=athlete,
            checkin_date=checkin_date,
            sleep_hours=payload.get("sleep_hours"),
            sleep_quality=payload.get("sleep_quality"),
            energy_level=payload.get("energy_level"),
            stress_level=payload.get("stress_level"),
            motivation_level=payload.get("motivation_level"),
            cardio_minutes=payload.get("cardio_minutes"),
            cardio_modality=payload.get("cardio_modality") or "",
            steps_count=payload.get("steps_count"),
            posing_minutes=payload.get("posing_minutes"),
            notes=payload.get("notes") or "",
            preserve_existing_on_partial=bool(payload.get("partial")),
        )
    except (ValidationError, ValueError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "date": ci.date.isoformat()})


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_wellness_discomfort_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    ws = None
    if payload.get("workout_session_id"):
        ws = WorkoutSession.objects.filter(pk=payload.get("workout_session_id"), athlete=athlete).first()

    try:
        disc = create_discomfort_report(
            actor=request.api_user,
            athlete_profile=athlete,
            body_area=payload.get("body_area") or "",
            side=payload.get("side") or BodySide.NOT_APPLICABLE,
            intensity=payload.get("intensity"),
            description=payload.get("description") or "",
            workout_session=ws,
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "discomfort_id": str(disc.pk)}, status=201)


@require_api_token(scope="workouts", methods=("GET",))
def api_athlete_feedback_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err

    today_date = timezone.localdate()
    e1rm_rows = build_exercise_top_set_progression(athlete, limit_exercises=20)
    vol_7d = build_muscle_volume_for_range(
        athlete,
        date_from=today_date - timedelta(days=6),
        date_to=today_date,
        mode="completed",
        include_indirect=True,
    )
    consolidation = build_athlete_weekly_consolidation(
        athlete,
        weeks_count=8,
        include_measurements=True,
        include_nutrition=True,
        include_wellness=True,
        include_training=True,
        include_photos=False,
    )
    observations = list(
        CoachObservation.objects.filter(athlete=athlete)
        .select_related("author")
        .order_by("-recorded_at")[:15]
    )
    links = list(
        CoachingRelationship.objects.filter(
            athlete=athlete,
            status__in=[CoachingRelationship.Status.ACTIVE, CoachingRelationship.Status.PENDING],
        )
        .select_related("coach__user")
        .order_by("-invited_at")
    )

    return JsonResponse(
        {
            "ok": True,
            "e1rm_progression": [
                {
                    "exercise_id": str(row["exercise"].pk),
                    "exercise_name": row["exercise"].name,
                    "muscle_group": row["muscle_group"],
                    "sessions_count": row["sessions_count"],
                    "best_top_load_kg": _num(row["best_top_load_kg"]),
                    "best_e1rm_kg": _num(row["best_e1rm_kg"]),
                    "load_delta_kg": _num(row["load_delta_kg"]),
                    "latest_top_text": row["latest_point"]["top_text"],
                    "points": [
                        {
                            "date": pt["date"].strftime("%d/%m"),
                            "iso": pt["date"].isoformat(),
                            "top_load_kg": _num(pt["top_load_kg"]),
                            "top_reps": pt["top_reps"],
                            "e1rm_kg": _num(pt["e1rm_kg"]),
                        }
                        for pt in reversed(row["recent_points"])
                    ],
                }
                for row in e1rm_rows
            ],
            "muscle_volume_7d": [
                {
                    "code": r["code"],
                    "name": r["name"],
                    "completed_sets": r["completed_sets"],
                    "planned_sets": r["planned_sets"],
                    "weekly_sets_rate": _num(r["weekly_sets_rate"]),
                    "volume_zone": r["volume_zone_label"],
                }
                for r in vol_7d["rows"]
                if r["completed_sets"] > 0 or r["planned_sets"] > 0
            ],
            "weekly_consolidation": [
                {
                    "week_num": w["week_num"],
                    "week_start": w["week_start"].isoformat(),
                    "week_end": w["week_end"].isoformat(),
                    "avg_weight_kg": _num(w["avg_weight_kg"]),
                    "weight_delta_kg": _num(w["weight_delta_kg"]),
                    "avg_kcal": _num(w["avg_kcal"]),
                    "avg_protein_g": _num(w["avg_protein_g"]),
                    "avg_sleep_hours": _num(w["avg_sleep_hours"]),
                    "avg_steps": w["avg_steps"],
                    "cardio_minutes_total": w["cardio_minutes_total"],
                    "completed_sessions": w["completed_sessions"],
                    "completed_sets": w["completed_sets"],
                    "signal": w["signal_label"],
                    "signal_detail": w["signal_detail"],
                    "coach_decision": w["coach_review"].decision_notes if w.get("coach_review") else None,
                    "calorie_adjustment_kcal": w["coach_review"].calorie_adjustment_kcal if w.get("coach_review") else None,
                    "cardio_target_minutes": w["coach_review"].cardio_target_minutes if w.get("coach_review") else None,
                }
                for w in consolidation["weeks"]
            ],
            "coach_observations": [
                {
                    "id": str(obs.pk),
                    "category": obs.category,
                    "category_label": obs.get_category_display(),
                    "title": obs.title,
                    "text": obs.text,
                    "recorded_at": obs.recorded_at.isoformat(),
                    "author_name": obs.author.get_full_name() or obs.author.email,
                }
                for obs in observations
            ],
            "coaching_links": [
                {
                    "id": str(rel.pk),
                    "coach_name": rel.coach.display_name,
                    "status": rel.status,
                    "status_label": rel.get_status_display(),
                }
                for rel in links
            ],
        }
    )


def _serialize_coaching_overview(athlete):
    rels = (
        CoachingRelationship.objects.filter(
            athlete=athlete,
            status__in=[CoachingRelationship.Status.PENDING, CoachingRelationship.Status.ACTIVE],
        )
        .select_related("coach__user")
        .prefetch_related("access_grants")
        .order_by("-invited_at")
    )
    rel_out = []
    for rel in rels:
        grants_map = {cat: "none" for cat in DataAccessGrant.Category.values}
        for grant in rel.access_grants.all():
            if grant.revoked_at is None:
                grants_map[grant.category] = "edit" if grant.can_edit else ("view" if grant.can_view else "none")
        rel_out.append(
            {
                "id": str(rel.pk),
                "coach_id": str(rel.coach_id),
                "coach_name": rel.coach.display_name,
                "coach_email": rel.coach.user.email,
                "status": rel.status,
                "status_label": rel.get_status_display(),
                "invited_at": rel.invited_at.isoformat(),
                "accepted_at": rel.accepted_at.isoformat() if rel.accepted_at else None,
                "invitation_note": rel.invitation_note,
                "grants": grants_map,
            }
        )
    return {
        "ok": True,
        "categories": [{"code": c, "label": lbl} for c, lbl in DataAccessGrant.Category.choices],
        "levels": [
            {"code": "none", "label": "Sin acceso"},
            {"code": "view", "label": "Lectura"},
            {"code": "edit", "label": "Edición"},
        ],
        "relationships": rel_out,
    }


@require_api_token(scope="training", methods=("GET",))
def api_athlete_coaching_overview_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    return JsonResponse(_serialize_coaching_overview(athlete))


@require_api_token(scope="athlete_write", methods=("POST",))
def api_athlete_coaching_action_view(request):
    athlete, err = _require_self_athlete(request)
    if err:
        return err
    payload, err = _parse_json_body(request)
    if err:
        return err

    action = (payload.get("action") or "").strip()
    rel_id = (payload.get("relationship_id") or "").strip()
    if not rel_id:
        return _json_error("Debes indicar relationship_id.", status=400)
    if not CoachingRelationship.objects.filter(pk=rel_id).exists():
        return _json_error("Vínculo no encontrado.", status=404)

    try:
        if action == "accept":
            accept_relationship(relationship_id=rel_id, actor=request.api_user)
        elif action == "reject":
            reject_relationship(
                relationship_id=rel_id,
                actor=request.api_user,
                reason=payload.get("reason") or "",
            )
        elif action == "end":
            end_relationship(
                relationship_id=rel_id,
                actor=request.api_user,
                reason=payload.get("reason") or "",
            )
        elif action == "update_grants":
            levels = payload.get("grants")
            if not isinstance(levels, dict):
                return _json_error("El campo grants debe ser un objeto categoría -> nivel.", status=400)
            update_relationship_grants(
                relationship_id=rel_id,
                actor=request.api_user,
                levels_by_category=levels,
                reason=payload.get("reason") or "Actualizado desde la app móvil",
            )
        else:
            return _json_error("Acción de vínculo no reconocida.", status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)

    return JsonResponse(_serialize_coaching_overview(athlete))
