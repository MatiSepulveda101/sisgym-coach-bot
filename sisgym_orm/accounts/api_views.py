from datetime import date, time, timedelta
from functools import wraps
import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from coaching.consolidation import build_athlete_weekly_consolidation
from coaching.models import DataAccessGrant, WeeklyCoachReview
from coaching.services import (
    create_coach_observation,
    get_authorized_athletes_for_coach,
    get_viewable_categories_for_viewer,
    require_athlete_access,
)
from exercises.models import Exercise
from exercises.services import get_visible_exercises_for_user
from measurements.models import BodyAssessment
from nutrition.models import DailyNutritionLog, Food, Meal, NutritionGoal
from nutrition.services import add_item_to_planned_meal, create_nutrition_goal, create_planned_meal
from training.models import MacrocycleBlock, TrainingPlan
from training.services import (
    add_exercise_to_planned_session,
    add_session_to_revision,
    build_ibon_suberbiola_sets,
    build_linear_sets,
    create_blank_plan,
    get_athlete_active_plans_with_sessions,
    project_draft_week_mesocycle,
    publish_plan_revision,
)
from wellness.models import DailyCheckIn, DiscomfortReport
from workouts.models import WorkoutSession
from workouts.volume_map import build_muscle_volume_for_range

from .models import ApiAccessToken, AthleteProfile, CoachProfile


def _json_error(message, status=400, *, extra=None):
    payload = {"ok": False, "error": message}
    if extra:
        payload.update(extra)
    resp = JsonResponse(payload, status=status)
    if status == 401:
        resp["WWW-Authenticate"] = 'Bearer realm="sisgym-api"'
    return resp


def _extract_bearer_token(request):
    auth = request.headers.get("Authorization") or request.META.get("HTTP_AUTHORIZATION") or ""
    parts = auth.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip()


def require_api_token(scope=None, *, methods=("GET",)):
    """Autentica por Bearer token SHA-256 y valida método HTTP y scope requerido."""

    def decorator(view_func):
        @csrf_exempt
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                return _json_error(
                    f"Método {request.method} no permitido.",
                    status=405,
                    extra={"allowed_methods": list(methods)},
                )
            raw = _extract_bearer_token(request)
            if not raw:
                return _json_error("Falta encabezado Authorization: Bearer <token>.", status=401)
            tok = ApiAccessToken.authenticate_raw(raw)
            if tok is None:
                return _json_error("Token inválido, revocado o expirado.", status=401)
            if scope and not tok.has_scope(scope):
                return _json_error(
                    "El token no tiene permiso para consultar o modificar este recurso.",
                    status=403,
                    extra={"required_scope": scope},
                )
            request.api_token = tok
            request.api_user = tok.user
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


def _parse_json_body(request):
    try:
        raw = request.body.decode("utf-8") if request.body else "{}"
        data = json.loads(raw or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, _json_error("El cuerpo de la petición debe ser JSON válido.", status=400)
    if not isinstance(data, dict):
        return None, _json_error("El cuerpo JSON debe ser un objeto.", status=400)
    return data, None


def _require_coach_write_target(request, payload, *, category):
    user = request.api_user
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        return None, _json_error("Esta cuenta no tiene un perfil de entrenador activo.", status=403)
    raw_id = (payload.get("athlete_id") or "").strip()
    if raw_id:
        try:
            athlete_profile = AthleteProfile.objects.select_related("user").get(pk=raw_id, user__is_active=True)
        except (AthleteProfile.DoesNotExist, ValueError):
            return None, _json_error("Atleta no encontrado.", status=404)
    else:
        athlete_profile = AthleteProfile.objects.select_related("user").filter(pk=user.pk, user__is_active=True).first()
        if athlete_profile is None:
            return None, _json_error("Indica athlete_id en el JSON para el atleta destino.", status=400)
    try:
        require_athlete_access(user, athlete_profile, category, require_edit=True)
    except PermissionDenied as exc:
        return None, _json_error(str(exc), status=403)
    return athlete_profile, None


def _resolve_target_athlete(request, *, category):
    raw_id = (request.GET.get("athlete_id") or "").strip()
    if raw_id:
        try:
            athlete_profile = AthleteProfile.objects.select_related("user").get(pk=raw_id, user__is_active=True)
        except (AthleteProfile.DoesNotExist, ValueError):
            return None, _json_error("Atleta no encontrado.", status=404)
        try:
            require_athlete_access(request.api_user, athlete_profile, category, require_edit=False)
        except PermissionDenied as exc:
            return None, _json_error(str(exc), status=403)
        return athlete_profile, None

    athlete_profile = AthleteProfile.objects.select_related("user").filter(pk=request.api_user.pk, user__is_active=True).first()
    if athlete_profile is None:
        return None, _json_error(
            "Tu usuario no tiene perfil de atleta activo. Indica ?athlete_id=<uuid> para consultar un atleta autorizado.",
            status=404,
        )
    return athlete_profile, None


def _parse_date_range(request, default_days=14):
    today = timezone.localdate()
    raw_from = (request.GET.get("from") or "").strip()
    raw_to = (request.GET.get("to") or "").strip()
    try:
        date_to = date.fromisoformat(raw_to) if raw_to else today
    except ValueError:
        date_to = today
    try:
        date_from = date.fromisoformat(raw_from) if raw_from else (date_to - timedelta(days=default_days - 1))
    except ValueError:
        date_from = date_to - timedelta(days=default_days - 1)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


def _parse_limit(request, default=20, max_limit=100):
    try:
        val = int(request.GET.get("limit") or default)
    except (TypeError, ValueError):
        val = default
    return max(1, min(val, max_limit))


def _num(val):
    return float(val) if val is not None else None


@require_api_token()
def api_me_view(request):
    user = request.api_user
    has_athlete = AthleteProfile.objects.filter(pk=user.pk, user__is_active=True).exists()
    has_coach = CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists()
    authorized_athletes = []
    if has_coach or user.is_staff:
        for ath in get_authorized_athletes_for_coach(user):
            authorized_athletes.append(
                {
                    "athlete_id": str(ath.pk),
                    "name": str(ath),
                    "is_self": ath.pk == user.pk,
                }
            )
    return JsonResponse(
        {
            "ok": True,
            "user": {
                "id": str(user.pk),
                "name": user.get_full_name() or user.get_short_name(),
                "timezone": user.timezone,
                "has_athlete_profile": has_athlete,
                "has_coach_profile": has_coach,
            },
            "token": {
                "name": request.api_token.name,
                "prefix": request.api_token.token_prefix,
                "scopes": request.api_token.scopes,
                "expires_at": request.api_token.expires_at.isoformat() if request.api_token.expires_at else None,
            },
            "authorized_athletes": authorized_athletes,
            "endpoints": [
                {"path": "/api/v1/me/", "scope": None, "description": "Identidad, scopes y atletas autorizados"},
                {"path": "/api/v1/athlete/summary/", "scope": "consolidation", "description": "Control semanal consolidado, macrociclo y metas"},
                {"path": "/api/v1/training/plans/", "scope": "training", "description": "Planes activos publicados, sesiones y series prescritas"},
                {"path": "/api/v1/workouts/", "scope": "workouts", "description": "Sesiones registradas y volumen muscular por rango de fechas"},
                {"path": "/api/v1/nutrition/", "scope": "nutrition", "description": "Objetivo vigente, registros diarios y comidas"},
                {"path": "/api/v1/measurements/", "method": "GET", "scope": "measurements", "description": "Evaluaciones y lecturas corporales"},
                {"path": "/api/v1/wellness/", "method": "GET", "scope": "wellness", "description": "Check-ins diarios (sueño, energía, cardio, pasos) y molestias"},
                {"path": "/api/v1/exercises/", "method": "GET", "scope": "training", "description": "Catálogo de ejercicios disponibles para prescribir"},
                {"path": "/api/v1/coach/weekly-review/", "method": "POST", "scope": "coach_write", "description": "Guardar decisión semanal, ajuste calórico y meta de cardio"},
                {"path": "/api/v1/coach/nutrition-goal/", "method": "POST", "scope": "coach_write", "description": "Definir objetivo nutricional (kcal y macros) con vigencia"},
                {"path": "/api/v1/coach/planned-meal/", "method": "POST", "scope": "coach_write", "description": "Crear comida en el plan alimentario del atleta"},
                {"path": "/api/v1/coach/macrocycle-block/", "method": "POST", "scope": "coach_write", "description": "Crear bloque de macrociclo"},
                {"path": "/api/v1/coach/plans/", "method": "POST", "scope": "coach_write", "description": "Crear plan, sesiones, ejercicios (Ibon/lineal), mesociclo y publicar"},
                {"path": "/api/v1/coach/observation/", "method": "POST", "scope": "coach_write", "description": "Registrar observación cualitativa por categoría"},
            ],
        }
    )


@require_api_token(scope="consolidation")
def api_athlete_summary_view(request):
    raw_id = (request.GET.get("athlete_id") or "").strip()
    if raw_id:
        try:
            athlete_profile = AthleteProfile.objects.select_related("user").get(pk=raw_id, user__is_active=True)
        except (AthleteProfile.DoesNotExist, ValueError):
            return _json_error("Atleta no encontrado.", status=404)
        viewable = get_viewable_categories_for_viewer(request.api_user, athlete_profile)
        if not viewable and request.api_user.pk != athlete_profile.pk and not request.api_user.is_staff:
            return _json_error("No tienes autorización vigente para consultar a este atleta.", status=403)
    else:
        athlete_profile = AthleteProfile.objects.select_related("user").filter(pk=request.api_user.pk, user__is_active=True).first()
        if athlete_profile is None:
            return _json_error("Perfil de atleta no encontrado.", status=404)
        viewable = set(DataAccessGrant.Category.values)

    try:
        weeks_count = int(request.GET.get("weeks") or 10)
    except (TypeError, ValueError):
        weeks_count = 10

    data = build_athlete_weekly_consolidation(
        athlete_profile,
        weeks_count=weeks_count,
        include_measurements=DataAccessGrant.Category.MEASUREMENTS in viewable,
        include_nutrition=DataAccessGrant.Category.NUTRITION in viewable,
        include_wellness=DataAccessGrant.Category.WELLNESS in viewable,
        include_training=DataAccessGrant.Category.TRAINING in viewable,
        include_photos=False,
    )
    goal = data["composition"]["goal"]
    return JsonResponse(
        {
            "ok": True,
            "athlete": {"id": str(athlete_profile.pk), "name": str(athlete_profile)},
            "period": {
                "start": data["period_start"].isoformat(),
                "end": data["period_end"].isoformat(),
                "weeks_count": data["weeks_count"],
            },
            "permissions": data["permissions"],
            "composition": {
                "current_weight_kg": _num(data["composition"]["current_weight_kg"]),
                "current_waist_cm": _num(data["composition"]["current_waist_cm"]),
                "goal": {
                    "calories_kcal": _num(goal["calories_kcal"]),
                    "protein_g": _num(goal["protein_g"]),
                    "fat_g": _num(goal["fat_g"]),
                    "carbohydrate_g": _num(goal["carbohydrate_g"]),
                    "protein_per_kg": _num(goal["protein_per_kg"]),
                    "fat_per_kg": _num(goal["fat_per_kg"]),
                    "carbs_per_kg": _num(goal["carbs_per_kg"]),
                    "protein_pct": _num(goal["protein_pct"]),
                    "fat_pct": _num(goal["fat_pct"]),
                    "carbs_pct": _num(goal["carbs_pct"]),
                } if goal else None,
            },
            "macrocycle_blocks": [
                {
                    "id": str(b.pk),
                    "title": b.title,
                    "phase_type": b.phase_type,
                    "starts_on": b.starts_on.isoformat(),
                    "ends_on": b.ends_on.isoformat(),
                    "target_calories_kcal": b.target_calories_kcal,
                    "priority_focus": b.priority_focus,
                }
                for b in data["macrocycle_blocks"]
            ],
            "weeks": [
                {
                    "week_num": w["week_num"],
                    "week_start": w["week_start"].isoformat(),
                    "week_end": w["week_end"].isoformat(),
                    "weight_days": w["weight_days"],
                    "avg_weight_kg": _num(w["avg_weight_kg"]),
                    "weight_delta_kg": _num(w["weight_delta_kg"]),
                    "waist_cm": _num(w["waist_cm"]),
                    "avg_kcal": _num(w["avg_kcal"]),
                    "avg_protein_g": _num(w["avg_protein_g"]),
                    "avg_fat_g": _num(w["avg_fat_g"]),
                    "avg_carbs_g": _num(w["avg_carbs_g"]),
                    "avg_sleep_hours": _num(w["avg_sleep_hours"]),
                    "avg_energy": _num(w["avg_energy"]),
                    "avg_stress": _num(w["avg_stress"]),
                    "cardio_minutes_total": w["cardio_minutes_total"],
                    "avg_steps": w["avg_steps"],
                    "completed_sessions": w["completed_sessions"],
                    "completed_sets": w["completed_sets"],
                    "signal": w["signal_label"],
                    "signal_detail": w["signal_detail"],
                    "coach_decision": w["coach_review"].decision_notes if w.get("coach_review") else None,
                }
                for w in data["weeks"]
            ],
        }
    )


@require_api_token(scope="training")
def api_training_plans_view(request):
    athlete_profile, err = _resolve_target_athlete(request, category=DataAccessGrant.Category.TRAINING)
    if err:
        return err

    plans_data = get_athlete_active_plans_with_sessions(athlete_profile)
    plans_out = []
    for entry in plans_data:
        plan = entry["plan"]
        sessions_out = []
        for srow in entry["sessions"]:
            ps = srow["planned_session"]
            exercises_out = []
            for pex in ps.exercises.all():
                exercises_out.append(
                    {
                        "exercise": pex.exercise.name,
                        "muscle_group": pex.exercise.primary_muscle_group.name if pex.exercise.primary_muscle_group else None,
                        "sets": [
                            {
                                "position": st.position,
                                "set_type": st.set_type,
                                "target_reps_min": st.target_reps_min,
                                "target_reps_max": st.target_reps_max,
                                "target_load_kg": _num(st.target_load_kg),
                                "target_rir": st.target_rir,
                                "rest_seconds": st.rest_seconds,
                            }
                            for st in pex.sets.all()
                        ],
                    }
                )
            sessions_out.append(
                {
                    "id": str(ps.pk),
                    "name": ps.name,
                    "scheduled_date": ps.scheduled_date.isoformat() if ps.scheduled_date else None,
                    "focus_note": ps.focus_note,
                    "completed_count": srow.get("completed_count", 0),
                    "exercises": exercises_out,
                }
            )
        plans_out.append(
            {
                "id": str(plan.pk),
                "name": plan.name,
                "mesocycle_phase": plan.mesocycle_phase,
                "starts_on": plan.starts_on.isoformat(),
                "ends_on": plan.ends_on.isoformat() if plan.ends_on else None,
                "sessions": sessions_out,
            }
        )
    return JsonResponse({"ok": True, "athlete_id": str(athlete_profile.pk), "plans": plans_out})


@require_api_token(scope="workouts")
def api_workouts_view(request):
    athlete_profile, err = _resolve_target_athlete(request, category=DataAccessGrant.Category.TRAINING)
    if err:
        return err

    date_from, date_to = _parse_date_range(request, default_days=30)
    limit = _parse_limit(request, default=20, max_limit=100)
    include_indirect = request.GET.get("indirect") in ("1", "true")

    sessions_qs = (
        WorkoutSession.objects.filter(
            athlete=athlete_profile,
            deleted_at__isnull=True,
            started_at__date__gte=date_from,
            started_at__date__lte=date_to,
        )
        .select_related("planned_session")
        .prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets")
        .order_by("-started_at")[:limit]
    )
    sessions_out = []
    for ws in sessions_qs:
        exercises_out = []
        for wex in ws.exercises.all():
            exercises_out.append(
                {
                    "exercise": wex.actual_exercise.name,
                    "muscle_group": wex.actual_exercise.primary_muscle_group.name if wex.actual_exercise.primary_muscle_group else None,
                    "sets": [
                        {
                            "position": st.position,
                            "set_type": st.set_type,
                            "status": st.status,
                            "actual_load_kg": _num(st.actual_load_kg),
                            "actual_reps": st.actual_reps,
                            "actual_rir": st.actual_rir,
                            "rest_seconds_recorded": st.rest_seconds_recorded,
                        }
                        for st in wex.sets.all()
                    ],
                }
            )
        sessions_out.append(
            {
                "id": str(ws.pk),
                "title": ws.display_title,
                "status": ws.status,
                "started_at": ws.started_at.isoformat(),
                "ended_at": ws.ended_at.isoformat() if ws.ended_at else None,
                "session_rpe": _num(ws.session_rpe),
                "exercises": exercises_out,
            }
        )

    vol = build_muscle_volume_for_range(
        athlete_profile,
        date_from=date_from,
        date_to=date_to,
        mode="completed",
        include_indirect=include_indirect,
    )
    return JsonResponse(
        {
            "ok": True,
            "athlete_id": str(athlete_profile.pk),
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "sessions": sessions_out,
            "muscle_volume": [
                {
                    "code": r["code"],
                    "name": r["name"],
                    "completed_sets": r["completed_sets"],
                    "planned_sets": r["planned_sets"],
                    "weekly_sets_rate": r["weekly_sets_rate"],
                    "volume_zone": r["volume_zone_label"],
                }
                for r in vol["rows"]
                if r["completed_sets"] > 0 or r["planned_sets"] > 0
            ],
        }
    )


@require_api_token(scope="nutrition")
def api_nutrition_view(request):
    athlete_profile, err = _resolve_target_athlete(request, category=DataAccessGrant.Category.NUTRITION)
    if err:
        return err

    date_from, date_to = _parse_date_range(request, default_days=14)
    limit = _parse_limit(request, default=30, max_limit=100)

    goal = (
        NutritionGoal.objects.filter(athlete=athlete_profile, valid_from__lte=date_to)
        .order_by("-valid_from", "-created_at")
        .first()
    )
    logs = list(
        DailyNutritionLog.objects.filter(athlete=athlete_profile, date__gte=date_from, date__lte=date_to)
        .order_by("-date")[:limit]
    )
    meals_by_log = {}
    for m in (
        Meal.objects.filter(daily_log__in=logs, deleted_at__isnull=True)
        .prefetch_related("items")
        .order_by("eaten_at", "created_at")
    ):
        meals_by_log.setdefault(m.daily_log_id, []).append(
            {
                "id": str(m.pk),
                "title": m.display_title,
                "meal_type": m.meal_type,
                "eaten_at": m.eaten_at.strftime("%H:%M") if m.eaten_at else None,
                "items": [
                    {
                        "food": it.snapshot_food_name,
                        "quantity": _num(it.quantity),
                        "calories_kcal": _num(it.snapshot_calories_kcal),
                        "protein_g": _num(it.snapshot_protein_g),
                        "carbohydrate_g": _num(it.snapshot_carbohydrate_g),
                        "fat_g": _num(it.snapshot_fat_g),
                    }
                    for it in m.items.all()
                ],
            }
        )

    return JsonResponse(
        {
            "ok": True,
            "athlete_id": str(athlete_profile.pk),
            "goal": {
                "valid_from": goal.valid_from.isoformat(),
                "calories_kcal": _num(goal.effective_calories_kcal),
                "protein_g": _num(goal.protein_g),
                "carbohydrate_g": _num(goal.carbohydrate_g),
                "fat_g": _num(goal.fat_g),
            } if goal else None,
            "daily_logs": [
                {
                    "date": lg.date.isoformat(),
                    "recording_mode": lg.recording_mode,
                    "calories_kcal": _num(lg.calories_kcal),
                    "protein_g": _num(lg.protein_g),
                    "carbohydrate_g": _num(lg.carbohydrate_g),
                    "fat_g": _num(lg.fat_g),
                    "water_ml": lg.water_ml,
                    "meals": meals_by_log.get(lg.pk, []),
                }
                for lg in logs
            ],
        }
    )


@require_api_token(scope="measurements")
def api_measurements_view(request):
    athlete_profile, err = _resolve_target_athlete(request, category=DataAccessGrant.Category.MEASUREMENTS)
    if err:
        return err

    limit = _parse_limit(request, default=20, max_limit=50)
    assessments = (
        BodyAssessment.objects.filter(athlete=athlete_profile)
        .prefetch_related("readings__measurement_type")
        .order_by("-measured_at")[:limit]
    )
    return JsonResponse(
        {
            "ok": True,
            "athlete_id": str(athlete_profile.pk),
            "assessments": [
                {
                    "id": str(a.pk),
                    "measured_at": a.measured_at.isoformat(),
                    "readings": [
                        {
                            "code": r.measurement_type.code,
                            "name": r.measurement_type.name,
                            "value": _num(r.value),
                            "unit": r.unit,
                            "side": r.side,
                        }
                        for r in a.readings.all()
                    ],
                }
                for a in assessments
            ],
        }
    )


@require_api_token(scope="wellness")
def api_wellness_view(request):
    athlete_profile, err = _resolve_target_athlete(request, category=DataAccessGrant.Category.WELLNESS)
    if err:
        return err

    date_from, date_to = _parse_date_range(request, default_days=14)
    limit = _parse_limit(request, default=30, max_limit=60)
    checkins = DailyCheckIn.objects.filter(
        athlete=athlete_profile,
        date__gte=date_from,
        date__lte=date_to,
    ).order_by("-date")[:limit]
    discomforts = DiscomfortReport.objects.filter(
        athlete=athlete_profile,
        reported_at__date__gte=date_from,
        reported_at__date__lte=date_to,
    ).order_by("-reported_at")[:limit]

    return JsonResponse(
        {
            "ok": True,
            "athlete_id": str(athlete_profile.pk),
            "checkins": [
                {
                    "date": c.date.isoformat(),
                    "sleep_hours": _num(c.sleep_hours),
                    "sleep_quality": c.sleep_quality,
                    "energy_level": c.energy_level,
                    "stress_level": c.stress_level,
                    "motivation_level": c.motivation_level,
                    "cardio_minutes": c.cardio_minutes,
                    "cardio_modality": c.cardio_modality,
                    "steps_count": c.steps_count,
                    "posing_minutes": c.posing_minutes,
                }
                for c in checkins
            ],
            "discomforts": [
                {
                    "reported_at": d.reported_at.isoformat(),
                    "body_area": d.body_area,
                    "side": d.side,
                    "intensity": d.intensity,
                    "description": d.description,
                }
                for d in discomforts
            ],
        }
    )


@require_api_token(scope="training")
def api_exercises_view(request):
    q = (request.GET.get("q") or "").strip()
    muscle = (request.GET.get("muscle") or "").strip()
    limit = _parse_limit(request, default=40, max_limit=250)
    qs = get_visible_exercises_for_user(request.api_user).select_related("primary_muscle_group")
    if q:
        qs = qs.filter(name__icontains=q)
    if muscle:
        qs = qs.filter(primary_muscle_group__code=muscle)
    items = [
        {
            "id": str(ex.pk),
            "name": ex.name,
            "muscle_code": ex.primary_muscle_group.code if ex.primary_muscle_group else None,
            "muscle_name": ex.primary_muscle_group.name if ex.primary_muscle_group else "General",
            "tracking_type": ex.tracking_type,
            "load_type": ex.load_type,
            "is_unilateral": ex.is_unilateral,
            "recommended_tempo": ex.recommended_tempo,
            "load_convention_note": ex.load_convention_note,
            "setup_instructions": ex.setup_instructions,
            "coaching_cues": ex.coaching_cues,
            "instructions": ex.instructions,
            "common_mistakes": ex.common_mistakes,
            "safety_notes": ex.safety_notes,
            "video_url": ex.video_url,
        }
        for ex in qs.order_by("name")[:limit]
    ]
    return JsonResponse({"ok": True, "count": len(items), "exercises": items})


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_weekly_review_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    athlete_profile, err = _require_coach_write_target(request, payload, category=DataAccessGrant.Category.TRAINING)
    if err:
        return err

    raw_wk = (payload.get("week_start") or "").strip()
    notes = (payload.get("decision_notes") or "").strip()
    if not raw_wk or not notes:
        return _json_error("Se requieren week_start (YYYY-MM-DD) y decision_notes.", status=400)
    try:
        wk_date = date.fromisoformat(raw_wk)
        cal_adj = int(payload["calorie_adjustment_kcal"]) if payload.get("calorie_adjustment_kcal") is not None else None
        cardio_tgt = int(payload["cardio_target_minutes"]) if payload.get("cardio_target_minutes") is not None else None
    except (ValueError, TypeError):
        return _json_error("Formato inválido en week_start, calorie_adjustment_kcal o cardio_target_minutes.", status=400)

    rev, _ = WeeklyCoachReview.objects.update_or_create(
        athlete=athlete_profile,
        week_start=wk_date,
        defaults={
            "author": request.api_user,
            "decision_notes": notes,
            "calorie_adjustment_kcal": cal_adj,
            "cardio_target_minutes": cardio_tgt,
        },
    )
    return JsonResponse(
        {
            "ok": True,
            "review": {
                "id": str(rev.pk),
                "athlete_id": str(athlete_profile.pk),
                "week_start": rev.week_start.isoformat(),
                "decision_notes": rev.decision_notes,
                "calorie_adjustment_kcal": rev.calorie_adjustment_kcal,
                "cardio_target_minutes": rev.cardio_target_minutes,
            },
        },
        status=201,
    )


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_nutrition_goal_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    athlete_profile, err = _require_coach_write_target(request, payload, category=DataAccessGrant.Category.NUTRITION)
    if err:
        return err
    try:
        valid_from = date.fromisoformat(str(payload.get("valid_from") or timezone.localdate().isoformat()))
        valid_to = date.fromisoformat(str(payload["valid_to"])) if payload.get("valid_to") else None
        goal = create_nutrition_goal(
            actor=request.api_user,
            athlete_profile=athlete_profile,
            valid_from=valid_from,
            valid_to=valid_to,
            calories_kcal=payload.get("calories_kcal"),
            protein_g=payload.get("protein_g"),
            carbohydrate_g=payload.get("carbohydrate_g"),
            fat_g=payload.get("fat_g"),
            notes=payload.get("notes", ""),
        )
    except (ValueError, ValidationError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Datos inválidos para el objetivo nutricional."
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse(
        {
            "ok": True,
            "goal": {
                "id": str(goal.pk),
                "valid_from": goal.valid_from.isoformat(),
                "calories_kcal": _num(goal.effective_calories_kcal),
                "protein_g": _num(goal.protein_g),
                "carbohydrate_g": _num(goal.carbohydrate_g),
                "fat_g": _num(goal.fat_g),
            },
        },
        status=201,
    )


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_planned_meal_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    athlete_profile, err = _require_coach_write_target(request, payload, category=DataAccessGrant.Category.NUTRITION)
    if err:
        return err
    try:
        raw_time = (payload.get("target_time") or "").strip()
        target_time = time.fromisoformat(raw_time) if raw_time else None
        with transaction.atomic():
            pm = create_planned_meal(
                actor=request.api_user,
                athlete_profile=athlete_profile,
                title=payload.get("title", ""),
                meal_type=payload.get("meal_type") or "lunch",
                target_time=target_time,
                notes=payload.get("notes", ""),
            )
            for item_row in payload.get("items") or []:
                food = Food.objects.filter(pk=item_row.get("food_id"), is_active=True).first()
                if food is None:
                    raise ValidationError("Uno de los alimentos indicados no existe o no está activo.")
                add_item_to_planned_meal(
                    actor=request.api_user,
                    planned_meal=pm,
                    food=food,
                    quantity=item_row.get("quantity"),
                )
    except (ValueError, ValidationError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Datos inválidos para la comida pautada."
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse({"ok": True, "planned_meal": {"id": str(pm.pk), "title": pm.title}}, status=201)


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_macrocycle_block_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    athlete_profile, err = _require_coach_write_target(request, payload, category=DataAccessGrant.Category.TRAINING)
    if err:
        return err
    try:
        title = (payload.get("title") or "").strip()
        if not title:
            raise ValidationError("El campo title es obligatorio.")
        phase_type = (payload.get("phase_type") or MacrocycleBlock.PhaseType.HYPERTROPHY).strip()
        if phase_type not in MacrocycleBlock.PhaseType.values:
            raise ValidationError("phase_type no válido.")
        starts_on = date.fromisoformat(str(payload.get("starts_on") or ""))
        ends_on = date.fromisoformat(str(payload.get("ends_on") or ""))
        if ends_on < starts_on:
            raise ValidationError("ends_on debe ser mayor o igual a starts_on.")
        linked_plan_id = payload.get("linked_plan_id")
        linked_plan = (
            TrainingPlan.objects.filter(pk=linked_plan_id, athlete=athlete_profile, deleted_at__isnull=True).first()
            if linked_plan_id
            else None
        )
        next_pos = MacrocycleBlock.objects.filter(athlete=athlete_profile, deleted_at__isnull=True).count() + 1
        blk = MacrocycleBlock.objects.create(
            athlete=athlete_profile,
            created_by=request.api_user,
            title=title[:120],
            phase_type=phase_type,
            starts_on=starts_on,
            ends_on=ends_on,
            linked_plan=linked_plan,
            target_calories_kcal=int(payload["target_calories_kcal"]) if payload.get("target_calories_kcal") is not None else None,
            priority_focus=(payload.get("priority_focus") or "").strip()[:160],
            notes=(payload.get("notes") or "").strip(),
            position=next_pos,
        )
    except (ValueError, TypeError, ValidationError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Revisa fechas o campos numéricos del bloque."
        return _json_error(msg, status=400)

    return JsonResponse(
        {
            "ok": True,
            "macrocycle_block": {
                "id": str(blk.pk),
                "title": blk.title,
                "phase_type": blk.phase_type,
                "starts_on": blk.starts_on.isoformat(),
                "ends_on": blk.ends_on.isoformat(),
            },
        },
        status=201,
    )


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_create_plan_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    athlete_profile, err = _require_coach_write_target(request, payload, category=DataAccessGrant.Category.TRAINING)
    if err:
        return err
    try:
        with transaction.atomic():
            plan, draft_rev = create_blank_plan(
                actor=request.api_user,
                athlete_profile=athlete_profile,
                data={
                    "name": payload.get("name"),
                    "objective": payload.get("objective", ""),
                    "mesocycle_phase": payload.get("mesocycle_phase") or "intensification",
                    "starts_on": date.fromisoformat(str(payload.get("starts_on") or timezone.localdate().isoformat())),
                    "ends_on": date.fromisoformat(str(payload["ends_on"])) if payload.get("ends_on") else None,
                    "progression_guidelines": payload.get("progression_guidelines", ""),
                },
            )
            for sess_row in payload.get("sessions") or []:
                ps = add_session_to_revision(
                    actor=request.api_user,
                    revision=draft_rev,
                    data={
                        "name": sess_row.get("name"),
                        "scheduled_date": date.fromisoformat(str(sess_row["scheduled_date"])) if sess_row.get("scheduled_date") else None,
                        "focus_note": sess_row.get("focus_note", ""),
                        "estimated_duration_minutes": sess_row.get("estimated_duration_minutes"),
                        "instructions": sess_row.get("instructions", ""),
                    },
                )
                for ex_row in sess_row.get("exercises") or []:
                    exercise = Exercise.objects.filter(pk=ex_row.get("exercise_id"), is_active=True).first()
                    if exercise is None:
                        raise ValidationError("Ejercicio no encontrado o inactivo.")
                    mode = ex_row.get("mode") or "linear"
                    if ex_row.get("sets"):
                        sets_data = ex_row["sets"]
                    elif mode == "ibon_top_backoff":
                        sets_data = build_ibon_suberbiola_sets(
                            exercise=exercise,
                            warmup_sets=ex_row.get("warmup_sets", 2),
                            top_reps_min=ex_row.get("top_reps_min", 6),
                            top_reps_max=ex_row.get("top_reps_max", 8),
                            top_load_kg=ex_row.get("top_load_kg"),
                            top_rir=ex_row.get("top_rir", 2),
                            backoff_count=ex_row.get("backoff_count", 2),
                            backoff_reps_min=ex_row.get("backoff_reps_min", 8),
                            backoff_reps_max=ex_row.get("backoff_reps_max", 12),
                            backoff_rir=ex_row.get("backoff_rir", 2),
                        )
                    else:
                        sets_data = build_linear_sets(
                            exercise=exercise,
                            sets_count=ex_row.get("sets_count", 3),
                            reps_min=ex_row.get("reps_min", 8),
                            reps_max=ex_row.get("reps_max", 12),
                            load_kg=ex_row.get("load_kg"),
                            rir=ex_row.get("rir", 2),
                            rest_seconds=ex_row.get("rest_seconds", 120),
                        )
                    add_exercise_to_planned_session(
                        actor=request.api_user,
                        planned_session=ps,
                        exercise=exercise,
                        sets_data=sets_data,
                        exercise_meta={
                            "instructions": ex_row.get("instructions", ""),
                            "technical_standard": ex_row.get("technical_standard", ""),
                            "progression_rule": ex_row.get("progression_rule", ""),
                        },
                    )
            proj_weeks = payload.get("project_weeks")
            if proj_weeks and int(proj_weeks) >= 2:
                project_draft_week_mesocycle(
                    actor=request.api_user,
                    plan=plan,
                    weeks_count=int(proj_weeks),
                    apply_rir_progression=bool(payload.get("apply_rir_progression")),
                    load_increment_kg=payload.get("load_increment_kg"),
                    include_deload=bool(payload.get("include_deload")),
                )
            if payload.get("publish"):
                publish_plan_revision(actor=request.api_user, revision=draft_rev)
    except (ValueError, TypeError, ValidationError) as exc:
        msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Datos inválidos al crear el plan."
        return _json_error(msg, status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    plan.refresh_from_db()
    return JsonResponse(
        {
            "ok": True,
            "plan": {
                "id": str(plan.pk),
                "name": plan.name,
                "status": plan.status,
                "starts_on": plan.starts_on.isoformat(),
                "sessions_count": draft_rev.sessions.count(),
            },
        },
        status=201,
    )


@require_api_token(scope="coach_write", methods=("POST",))
def api_coach_observation_view(request):
    payload, err = _parse_json_body(request)
    if err:
        return err
    category = (payload.get("category") or DataAccessGrant.Category.TRAINING).strip()
    if category not in DataAccessGrant.Category.values:
        return _json_error("Categoría inválida.", status=400)
    athlete_profile, err = _require_coach_write_target(request, payload, category=category)
    if err:
        return err
    try:
        obs = create_coach_observation(
            actor=request.api_user,
            athlete_profile=athlete_profile,
            category=category,
            title=payload.get("title", ""),
            text=payload.get("text", ""),
        )
    except ValidationError as exc:
        return _json_error(" ".join(exc.messages), status=400)
    except PermissionDenied as exc:
        return _json_error(str(exc), status=403)

    return JsonResponse(
        {"ok": True, "observation": {"id": str(obs.pk), "category": obs.category, "title": obs.title}},
        status=201,
    )

