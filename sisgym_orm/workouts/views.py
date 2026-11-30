import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import get_authorized_athletes_for_coach, require_athlete_access
from exercises.models import Exercise
from exercises.services import get_visible_exercises_for_user
from training.models import PlannedSession
from training.services import (
    build_training_calendar_month,
    get_athlete_active_plans_with_sessions,
    parse_calendar_month_param,
    resolve_default_calendar_date,
)

from .forms import FinishWorkoutForm, StartSpontaneousWorkoutForm, SubstituteExerciseForm, WorkoutSetRecordForm
from .models import WorkoutExercise, WorkoutSession, WorkoutSet
from .analytics import build_workout_charts
from .services import (
    add_spontaneous_exercise,
    build_workout_comparison_card,
    compute_workout_metrics,
    correct_workout_set,
    detect_session_pr_set_ids,
    finish_workout_session,
    format_prescribed_set_target,
    get_previous_exercise_logbook,
    record_workout_set,
    repeat_workout_session,
    start_workout_session,
    substitute_workout_exercise,
)


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


@login_required
@require_http_methods(["GET", "POST"])
def workout_list_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete = request.user.athlete_profile
    form = StartSpontaneousWorkoutForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        cleaned = form.cleaned_data
        readiness = int(cleaned["pre_workout_readiness"]) if cleaned["pre_workout_readiness"] else None
        try:
            session = start_workout_session(
                actor=request.user,
                athlete_profile=athlete,
                title=cleaned["title"] or "Entrenamiento libre",
                location=cleaned["location"],
                bodyweight_kg=cleaned["bodyweight_kg"],
                pre_workout_readiness=readiness,
                request_key=request.POST.get("request_key") or uuid.uuid4(),
            )
        except (PermissionDenied, ValidationError) as exc:
            messages.error(request, " ".join(getattr(exc, "messages", [str(exc)])))
        else:
            return redirect("workouts:session_detail", session_id=session.pk)

    sessions = list(
        WorkoutSession.objects.filter(athlete=athlete, deleted_at__isnull=True)
        .select_related("planned_session__plan_revision__plan")
        .prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets")
        .order_by("-started_at", "-created_at")
    )
    session_cards = [{"session": ws, "metrics": compute_workout_metrics(ws)} for ws in sessions]
    plans_data = get_athlete_active_plans_with_sessions(athlete)
    planned_entries = [row for entry in plans_data for row in entry["sessions"]]
    default_cal_date = resolve_default_calendar_date(
        planned_entries=planned_entries,
        workout_entries=sessions,
    )
    cal_year, cal_month = parse_calendar_month_param(request.GET.get("month"), default_date=default_cal_date)
    calendar_data = build_training_calendar_month(
        year=cal_year,
        month=cal_month,
        planned_entries=planned_entries,
        workout_entries=sessions,
    )
    return render(
        request,
        "workouts/list.html",
        {
            "sessions": sessions,
            "session_cards": session_cards,
            "workout_charts": build_workout_charts(athlete),
            "calendar_data": calendar_data,
            "form": form,
            "request_key": uuid.uuid4(),
        },
    )


@login_required
@require_GET
def coach_workout_list_view(request):
    if not request.user.is_staff and not CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists():
        return _forbidden(request, "Esta sección requiere un perfil de entrenador activo.")

    request.session["active_view"] = "coach"
    authorized_athletes = list(get_authorized_athletes_for_coach(request.user, category=DataAccessGrant.Category.TRAINING))
    selected_athlete_id = (request.GET.get("athlete") or "").strip()
    selected_status = (request.GET.get("status") or "").strip()

    sessions_qs = (
        WorkoutSession.objects.filter(athlete__in=authorized_athletes, deleted_at__isnull=True)
        .select_related("athlete__user", "planned_session__plan_revision__plan")
        .prefetch_related(
            "exercises__actual_exercise__primary_muscle_group",
            "exercises__planned_exercise__exercise",
            "exercises__sets__planned_set",
        )
        .order_by("-started_at", "-created_at")
    )
    if selected_athlete_id:
        sessions_qs = sessions_qs.filter(athlete_id=selected_athlete_id)
    if selected_status in WorkoutSession.Status.values:
        sessions_qs = sessions_qs.filter(status=selected_status)
    else:
        selected_status = ""

    sessions = list(sessions_qs[:40])
    comparison_cards = [build_workout_comparison_card(ws) for ws in sessions]
    return render(
        request,
        "workouts/coach_list.html",
        {
            "sessions": sessions,
            "comparison_cards": comparison_cards,
            "authorized_athletes": authorized_athletes,
            "selected_athlete_id": selected_athlete_id,
            "selected_status": selected_status,
            "status_choices": WorkoutSession.Status.choices,
        },
    )


@login_required
@require_POST
def start_planned_session_view(request, planned_session_id):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Solo el atleta puede iniciar su sesión desde su espacio.")
    planned_session = get_object_or_404(
        PlannedSession.objects.select_related("plan_revision__plan__athlete"),
        pk=planned_session_id,
    )
    try:
        session = start_workout_session(
            actor=request.user,
            athlete_profile=request.user.athlete_profile,
            planned_session=planned_session,
            request_key=request.POST.get("request_key") or uuid.uuid4(),
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("training:my_plan")
    return redirect("workouts:session_detail", session_id=session.pk)


@login_required
@require_POST
def repeat_session_view(request, session_id):
    source_session = get_object_or_404(
        WorkoutSession.objects.select_related("athlete__user", "planned_session"),
        pk=session_id,
    )
    try:
        new_session = repeat_workout_session(
            actor=request.user,
            source_workout_session=source_session,
            request_key=request.POST.get("request_key") or uuid.uuid4(),
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("workouts:list")
    messages.success(request, f"Nueva sesión iniciada repitiendo «{source_session.display_title}».")
    return redirect("workouts:session_detail", session_id=new_session.pk)


@login_required
@require_http_methods(["GET", "POST"])
def session_detail_view(request, session_id):
    session = get_object_or_404(
        WorkoutSession.objects.select_related("athlete__user", "planned_session__plan_revision__plan", "created_by"),
        pk=session_id,
        deleted_at__isnull=True,
    )
    try:
        relationship = require_athlete_access(request.user, session.athlete, DataAccessGrant.Category.TRAINING, require_edit=False)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    can_edit = relationship is None
    if relationship is not None:
        request.session["active_view"] = "coach"
        try:
            require_athlete_access(request.user, session.athlete, DataAccessGrant.Category.TRAINING, require_edit=True)
            can_edit = True
        except PermissionDenied:
            can_edit = False
    else:
        request.session["active_view"] = "athlete"

    visible_exercises = get_visible_exercises_for_user(request.user) if can_edit else Exercise.objects.none()

    if request.method == "POST":
        if not can_edit:
            return _forbidden(request, "No tienes permiso de edición para modificar esta sesión.")
        action = request.POST.get("action")
        try:
            if action == "add_exercise":
                exercise = get_object_or_404(Exercise, pk=request.POST.get("exercise_id"))
                add_spontaneous_exercise(
                    actor=request.user,
                    workout_session=session,
                    exercise=exercise,
                    machine_setting_notes=request.POST.get("machine_setting_notes", ""),
                )
                messages.success(request, f"Ejercicio «{exercise.name}» añadido a la sesión.")
            elif action in ("record_set", "add_extra_set"):
                wex = get_object_or_404(WorkoutExercise, pk=request.POST.get("workout_exercise_id"), workout_session=session)
                existing_set = None
                if action == "record_set" and request.POST.get("workout_set_id"):
                    existing_set = get_object_or_404(WorkoutSet, pk=request.POST.get("workout_set_id"), workout_exercise=wex)
                form = WorkoutSetRecordForm(request.POST)
                if form.is_valid():
                    cleaned = form.cleaned_data
                    cleaned["status"] = request.POST.get("set_status") or WorkoutSet.Status.COMPLETED
                    record_workout_set(
                        actor=request.user,
                        workout_exercise=wex,
                        set_data=cleaned,
                        existing_set=existing_set,
                        request_key=request.POST.get("request_key") or uuid.uuid4(),
                    )
                    messages.success(request, "Serie registrada.")
                else:
                    messages.error(request, "Revisa los valores numéricos ingresados en la serie.")
            elif action == "substitute_exercise":
                wex = get_object_or_404(WorkoutExercise, pk=request.POST.get("workout_exercise_id"), workout_session=session)
                sub_form = SubstituteExerciseForm(request.POST, visible_exercises=visible_exercises)
                if sub_form.is_valid():
                    substitute_workout_exercise(
                        actor=request.user,
                        workout_exercise=wex,
                        new_exercise=sub_form.cleaned_data["new_exercise"],
                        substitution_reason=sub_form.cleaned_data["substitution_reason"],
                        machine_setting_notes=sub_form.cleaned_data["machine_setting_notes"],
                    )
                    messages.success(request, "Ejercicio sustituido conservando el ejercicio planificado.")
                else:
                    messages.error(request, "Indica un ejercicio sustituto y el motivo.")
            elif action == "correct_set":
                wset = get_object_or_404(
                    WorkoutSet,
                    pk=request.POST.get("workout_set_id"),
                    workout_exercise__workout_session=session,
                )
                form = WorkoutSetRecordForm(request.POST)
                if form.is_valid():
                    cleaned = form.cleaned_data
                    cleaned["status"] = wset.status
                    correct_workout_set(
                        actor=request.user,
                        workout_set=wset,
                        updated_data=cleaned,
                        correction_reason=request.POST.get("correction_reason", ""),
                    )
                    messages.success(request, "Serie corregida conservando el registro original en auditoría.")
                else:
                    messages.error(request, "Revisa los datos ingresados para corregir la serie.")
            elif action == "finish_session":
                finish_form = FinishWorkoutForm(request.POST)
                if finish_form.is_valid():
                    d = finish_form.cleaned_data
                    finish_workout_session(
                        actor=request.user,
                        workout_session=session,
                        status=d["status"],
                        session_rpe=d["session_rpe"],
                        pump_sensation=int(d["pump_sensation"]) if d["pump_sensation"] else None,
                        joint_comfort=int(d["joint_comfort"]) if d["joint_comfort"] else None,
                        notes=d["notes"],
                    )
                    messages.success(request, "Sesión finalizada correctamente.")
            elif action == "delete_session":
                from .services import soft_delete_workout_session

                soft_delete_workout_session(actor=request.user, workout_session=session)
                messages.success(request, f"Sesión «{session.display_title}» eliminada.")
                if relationship is not None:
                    return redirect("workouts:coach_list")
                return redirect("workouts:list")
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("workouts:session_detail", session_id=session.pk)

    exercises_qs = list(
        session.exercises.select_related("actual_exercise__primary_muscle_group", "planned_exercise__exercise")
        .prefetch_related("sets__planned_set", "sets__corrections__corrected_by")
        .order_by("position")
    )
    pr_map = detect_session_pr_set_ids(session)
    exercise_entries = []
    for wex in exercises_qs:
        logbook = get_previous_exercise_logbook(
            session.athlete,
            wex.actual_exercise,
            exclude_session_id=session.pk,
        )
        prev_by_pos = logbook.get("prev_sets_by_pos") or {}
        set_rows = [
            {
                "set": wset,
                "prev_set": prev_by_pos.get(wset.position),
                "prescribed_text": format_prescribed_set_target(wset.planned_set) if wset.planned_set else "",
                "pr_label": pr_map.get(wset.pk),
            }
            for wset in wex.sets.all()
        ]
        exercise_entries.append(
            {
                "workout_exercise": wex,
                "logbook": logbook,
                "set_rows": set_rows,
                "sub_form": SubstituteExerciseForm(visible_exercises=visible_exercises) if can_edit else None,
                "extra_set_key": uuid.uuid4(),
            }
        )

    metrics = compute_workout_metrics(session)
    finish_form = FinishWorkoutForm(
        initial={
            "status": WorkoutSession.Status.COMPLETED,
            "session_rpe": session.session_rpe,
            "pump_sensation": str(session.pump_sensation) if session.pump_sensation else "",
            "joint_comfort": str(session.joint_comfort) if session.joint_comfort else "",
            "notes": session.notes,
        }
    )
    return render(
        request,
        "workouts/session_detail.html",
        {
            "session": session,
            "metrics": metrics,
            "exercise_entries": exercise_entries,
            "visible_exercises": visible_exercises,
            "can_edit": can_edit,
            "finish_form": finish_form,
            "set_sides": WorkoutSet.Side.choices,
            "set_types": WorkoutSet._meta.get_field("set_type").choices,
            "tech_qualities": WorkoutSet.TechniqueQuality.choices,
        },
    )


def _parse_muscle_volume_filters(request):
    from datetime import date, timedelta
    from django.utils import timezone

    today = timezone.localdate()
    preset = (request.GET.get("preset") or "").strip()
    date_from = None
    date_to = None
    if preset in ("7", "14", "30", "70"):
        days = int(preset)
        date_to = today
        date_from = today - timedelta(days=days - 1)
    else:
        raw_from = (request.GET.get("from") or "").strip()
        raw_to = (request.GET.get("to") or "").strip()
        try:
            date_from = date.fromisoformat(raw_from) if raw_from else None
        except ValueError:
            date_from = None
        try:
            date_to = date.fromisoformat(raw_to) if raw_to else None
        except ValueError:
            date_to = None

    mode = (request.GET.get("mode") or "completed").strip()
    include_indirect = request.GET.get("indirect") in ("1", "true", "on")
    return date_from, date_to, mode, include_indirect


@login_required
@require_GET
def muscle_volume_view(request):
    from .volume_map import build_muscle_volume_for_range

    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Necesitas un perfil de atleta para ver tu volumen muscular.")
    request.session["active_view"] = "athlete"
    date_from, date_to, mode, include_indirect = _parse_muscle_volume_filters(request)
    volume = build_muscle_volume_for_range(
        request.user.athlete_profile,
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        include_indirect=include_indirect,
    )
    return render(
        request,
        "workouts/muscle_volume.html",
        {
            "athlete_profile": request.user.athlete_profile,
            "viewer_is_coach": False,
            "volume": volume,
        },
    )


@login_required
@require_GET
def coach_athlete_muscle_volume_view(request, athlete_id):
    from accounts.models import AthleteProfile
    from .volume_map import build_muscle_volume_for_range

    athlete_profile = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    try:
        require_athlete_access(
            request.user,
            athlete_profile,
            DataAccessGrant.Category.TRAINING,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    date_from, date_to, mode, include_indirect = _parse_muscle_volume_filters(request)
    volume = build_muscle_volume_for_range(
        athlete_profile,
        date_from=date_from,
        date_to=date_to,
        mode=mode,
        include_indirect=include_indirect,
    )
    return render(
        request,
        "workouts/muscle_volume.html",
        {
            "athlete_profile": athlete_profile,
            "viewer_is_coach": True,
            "volume": volume,
        },
    )
