from datetime import timedelta
import json

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import AthleteProfile, CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import ensure_coach_self_athlete_profile, get_authorized_athletes_for_coach, require_athlete_access
from exercises.services import get_visible_exercises_for_user
from workouts.models import WorkoutSession
from workouts.services import format_actual_set_result, get_previous_exercise_logbook

from .forms import (
    AssignTemplateForm,
    BlankPlanForm,
    IbonSuberbiolaExerciseForm,
    RoutineTemplateForm,
    SessionForm,
)
from .models import PlannedExercise, PlannedSession, PlanRevision, RoutineTemplate, SetType, TemplateExercise, TemplateSession, TrainingPlan
from .services import (
    add_exercise_to_planned_session,
    add_exercise_to_template_session,
    add_session_to_revision,
    add_session_to_template,
    assign_template_to_athlete,
    attach_session_editor_summaries,
    build_ibon_suberbiola_sets,
    build_linear_sets,
    build_revision_publish_review,
    build_training_calendar_month,
    compute_muscle_volume_summary,
    create_blank_plan,
    create_new_plan_revision,
    create_routine_template,
    delete_planned_exercise,
    delete_planned_session,
    delete_template_exercise,
    delete_template_session,
    duplicate_planned_session,
    duplicate_template_session,
    get_athlete_active_plans_with_sessions,
    move_planned_exercise,
    move_template_exercise,
    parse_calendar_month_param,
    parse_custom_sets_json,
    project_draft_week_mesocycle,
    publish_plan_revision,
    reschedule_planned_session,
    resolve_default_calendar_date,
    save_planned_session_bundle,
    save_template_session_bundle,
    update_planned_exercise,
    update_planned_session,
    update_template_exercise,
    update_template_session,
)


def _wants_json_response(request):
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _parse_bundle_payload_from_request(request):
    raw_json = (request.POST.get("session_bundle_json") or "").strip()
    if raw_json:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValidationError("El formato JSON del paquete de sesión es inválido.") from exc
    elif (request.content_type or "").startswith("application/json"):
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("El cuerpo JSON recibido es inválido.") from exc
    else:
        raise ValidationError("Falta el paquete de datos de la sesión.")

    if not isinstance(data, dict):
        raise ValidationError("El paquete de sesión debe ser un objeto JSON.")
    if "operation_key" not in data and request.POST.get("operation_key"):
        data["operation_key"] = request.POST.get("operation_key")
    if "edit_version" not in data and request.POST.get("edit_version"):
        data["edit_version"] = request.POST.get("edit_version")
    return data


def _build_bundle_json_response(*, saved_sess, result, volume_sessions):
    reloaded = (
        saved_sess.__class__.objects.prefetch_related(
            "exercises__sets",
            "exercises__exercise__primary_muscle_group",
        )
        .get(pk=saved_sess.pk)
    )
    attach_session_editor_summaries([reloaded])
    exercises_payload = [
        {
            "entry_id": str(ex.pk),
            "exercise_id": str(ex.exercise_id),
            "position": ex.position,
            "block_label": ex.block_label,
            "target_tempo": ex.target_tempo,
            "technical_standard": ex.technical_standard,
            "progression_rule": ex.progression_rule,
            "instructions": ex.instructions,
            "compact_summary": ex.compact_summary,
        }
        for ex in reloaded.exercises.all()
    ]
    volume_rows = compute_muscle_volume_summary(planned_sessions=volume_sessions)
    return JsonResponse(
        {
            "ok": True,
            "session_id": str(reloaded.pk),
            "session_name": reloaded.name,
            "scheduled_date": reloaded.scheduled_date.isoformat() if getattr(reloaded, "scheduled_date", None) else "",
            "edit_version": result["edit_version"],
            "idempotent_replay": result["idempotent_replay"],
            "exercises": exercises_payload,
            "muscle_volume_summary": volume_rows,
        }
    )


def _suggest_weekdays_for_base_sessions(sessions):
    presets = {
        1: [0],
        2: [0, 3],
        3: [0, 2, 4],
        4: [0, 1, 3, 4],
        5: [0, 1, 2, 4, 5],
        6: [0, 1, 2, 3, 4, 5],
    }
    count = len(sessions)
    default_pattern = presets.get(count, [min(i, 6) for i in range(count)])
    result = {}
    for idx, sess in enumerate(sessions):
        if sess.scheduled_date is not None:
            result[sess.pk] = sess.scheduled_date.weekday()
        else:
            result[sess.pk] = default_pattern[idx] if idx < len(default_pattern) else min(idx, 6)
    return result


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


def _require_coach(user):
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Esta sección requiere un perfil de entrenador activo.")


def _build_sets_from_form(exercise, data):
    if data["prescription_mode"] == "ibon_top_backoff":
        return build_ibon_suberbiola_sets(
            exercise=exercise,
            warmup_sets=data["warmup_sets"],
            top_reps_min=data["top_reps_min"],
            top_reps_max=data["top_reps_max"],
            top_load_kg=data["top_load_kg"],
            top_rir=data["top_rir"],
            top_rest_seconds=data["top_rest_seconds"],
            backoff_count=data["backoff_count"],
            backoff_reps_min=data["backoff_reps_min"],
            backoff_reps_max=data["backoff_reps_max"],
            backoff_drop_pct=data["backoff_drop_pct"],
            backoff_rir=data["backoff_rir"],
            backoff_rest_seconds=data["backoff_rest_seconds"],
            duration_seconds=data["duration_seconds"],
            distance_meters=data["distance_meters"],
        )
    return build_linear_sets(
        exercise=exercise,
        working_sets=data["working_sets"],
        warmup_sets=data["warmup_sets"],
        reps_min=data["top_reps_min"],
        reps_max=data["top_reps_max"],
        load_kg=data["top_load_kg"],
        rir=data["top_rir"],
        rest_seconds=data["top_rest_seconds"],
        duration_seconds=data["duration_seconds"],
        distance_meters=data["distance_meters"],
    )


def _resolve_sets_from_request(request, exercise, cleaned_data=None):
    raw_sets_json = (request.POST.get("sets_json") or "").strip()
    if raw_sets_json:
        fallback_rest = (cleaned_data or {}).get("top_rest_seconds") or 180
        return parse_custom_sets_json(
            exercise=exercise,
            raw_sets_json=raw_sets_json,
            fallback_rest_seconds=fallback_rest,
        )
    return _build_sets_from_form(exercise, cleaned_data)


def _extract_exercise_metadata_from_post(request):
    meta = {}
    for field in ("instructions", "technical_standard", "target_tempo", "progression_rule", "block_label"):
        if field in request.POST:
            meta[field] = request.POST.get(field, "")
    return meta


@login_required
@require_http_methods(["GET", "POST"])
def template_list_view(request):
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    if request.method == "POST" and request.POST.get("action") == "delete_template":
        from .services import soft_delete_routine_template

        tmpl = get_object_or_404(RoutineTemplate, pk=request.POST.get("template_id"), deleted_at__isnull=True)
        try:
            soft_delete_routine_template(actor=request.user, template=tmpl)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        messages.success(request, f"Plantilla «{tmpl.name}» eliminada.")
        return redirect("training:template_list")

    form = RoutineTemplateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        template = create_routine_template(actor=request.user, data=form.cleaned_data)
        messages.success(request, "Plantilla creada. Ahora agrega sus sesiones y ejercicios.")
        return redirect("training:template_detail", template_id=template.pk)

    templates = RoutineTemplate.objects.filter(owner_id=request.user.pk, deleted_at__isnull=True).prefetch_related("sessions__exercises")
    return render(
        request,
        "training/template_list.html",
        {"templates": templates, "form": form},
    )


@login_required
@require_http_methods(["GET", "POST"])
def template_detail_view(request, template_id):
    wants_json = _wants_json_response(request)
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        if wants_json:
            return JsonResponse({"ok": False, "errors": [str(exc)]}, status=403)
        return _forbidden(request, str(exc))

    template = get_object_or_404(
        RoutineTemplate.objects.prefetch_related(
            "sessions__exercises__sets",
            "sessions__exercises__exercise__primary_muscle_group",
        ),
        pk=template_id,
        deleted_at__isnull=True,
    )
    if template.owner_id != request.user.pk and not request.user.is_staff:
        msg = "Solo el entrenador propietario puede ver o editar esta plantilla."
        if wants_json:
            return JsonResponse({"ok": False, "errors": [msg]}, status=403)
        return _forbidden(request, msg)

    request.session["active_view"] = "coach"
    visible_exercises = get_visible_exercises_for_user(request.user)
    session_form = SessionForm()
    exercise_form = IbonSuberbiolaExerciseForm(visible_exercises=visible_exercises)
    assign_form = AssignTemplateForm(coach_user=request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "save_session_bundle":
                sess_id = request.POST.get("session_id") or request.POST.get("template_session_id")
                tsess = get_object_or_404(TemplateSession, pk=sess_id, template=template)
                bundle_data = _parse_bundle_payload_from_request(request)
                result = save_template_session_bundle(
                    actor=request.user,
                    template_session=tsess,
                    bundle_data=bundle_data,
                )
                request.session[f"active_sess_tmpl_{template.pk}"] = str(tsess.pk)
                if wants_json:
                    refreshed_sessions = list(
                        template.sessions.prefetch_related("exercises__sets", "exercises__exercise__primary_muscle_group").all()
                    )
                    return _build_bundle_json_response(
                        saved_sess=result["session"],
                        result=result,
                        volume_sessions=refreshed_sessions,
                    )
                messages.success(request, f"Sesión «{result['session'].name}» guardada correctamente.")
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "add_session":
                session_form = SessionForm(request.POST)
                if session_form.is_valid():
                    created = add_session_to_template(actor=request.user, template=template, data=session_form.cleaned_data)
                    request.session[f"active_sess_tmpl_{template.pk}"] = str(created.pk)
                    messages.success(request, "Sesión agregada a la plantilla.")
                    return redirect("training:template_detail", template_id=template.pk)
            elif action == "update_session":
                tsess = get_object_or_404(TemplateSession, pk=request.POST.get("template_session_id"), template=template)
                edit_form = SessionForm(request.POST)
                if edit_form.is_valid():
                    updated = update_template_session(actor=request.user, template_session=tsess, data=edit_form.cleaned_data)
                    request.session[f"active_sess_tmpl_{template.pk}"] = str(updated.pk)
                    messages.success(request, f"Sesión «{updated.name}» actualizada.")
                    return redirect("training:template_detail", template_id=template.pk)
                messages.error(request, "Revisa el nombre y los datos de la sesión.")
            elif action == "delete_session":
                tsess = get_object_or_404(TemplateSession, pk=request.POST.get("template_session_id"), template=template)
                sess_name = tsess.name
                delete_template_session(actor=request.user, template_session=tsess)
                messages.success(request, f"Sesión «{sess_name}» eliminada de la plantilla.")
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "duplicate_session":
                tsess = get_object_or_404(TemplateSession, pk=request.POST.get("template_session_id"), template=template)
                cloned = duplicate_template_session(
                    actor=request.user,
                    template_session=tsess,
                    new_name=request.POST.get("new_name", ""),
                    focus_note=request.POST.get("focus_note"),
                    operation_key=request.POST.get("operation_key"),
                )
                request.session[f"active_sess_tmpl_{template.pk}"] = str(cloned.pk)
                messages.success(request, f"Sesión «{cloned.name}» copiada con todos sus ejercicios y series.")
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "add_exercise":
                tsess = get_object_or_404(TemplateSession, pk=request.POST.get("template_session_id"), template=template)
                exercise_form = IbonSuberbiolaExerciseForm(request.POST, visible_exercises=visible_exercises)
                if exercise_form.is_valid():
                    cleaned = exercise_form.cleaned_data
                    sets_data = _resolve_sets_from_request(request, cleaned["exercise"], cleaned)
                    add_exercise_to_template_session(
                        actor=request.user,
                        template_session=tsess,
                        exercise=cleaned["exercise"],
                        sets_data=sets_data,
                        exercise_meta=cleaned,
                    )
                    request.session[f"active_sess_tmpl_{template.pk}"] = str(tsess.pk)
                    messages.success(request, "Ejercicio y series agregados a la plantilla.")
                    return redirect("training:template_detail", template_id=template.pk)
                else:
                    messages.error(request, "Selecciona un ejercicio y revisa los rangos ingresados.")
            elif action == "update_exercise":
                tex = get_object_or_404(TemplateExercise, pk=request.POST.get("exercise_entry_id"), template_session__template=template)
                sets_data = parse_custom_sets_json(
                    exercise=tex.exercise,
                    raw_sets_json=(request.POST.get("sets_json") or "").strip(),
                )
                update_template_exercise(
                    actor=request.user,
                    template_exercise=tex,
                    sets_data=sets_data,
                    metadata=_extract_exercise_metadata_from_post(request),
                )
                request.session[f"active_sess_tmpl_{template.pk}"] = str(tex.template_session_id)
                messages.success(request, f"Series de «{tex.exercise.name}» actualizadas.")
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "move_exercise":
                tex = get_object_or_404(TemplateExercise, pk=request.POST.get("exercise_entry_id"), template_session__template=template)
                move_template_exercise(actor=request.user, template_exercise=tex, direction=request.POST.get("direction"))
                request.session[f"active_sess_tmpl_{template.pk}"] = str(tex.template_session_id)
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "delete_exercise":
                tex = get_object_or_404(TemplateExercise, pk=request.POST.get("exercise_entry_id"), template_session__template=template)
                sess_id = tex.template_session_id
                ex_name = tex.exercise.name
                delete_template_exercise(actor=request.user, template_exercise=tex)
                request.session[f"active_sess_tmpl_{template.pk}"] = str(sess_id)
                messages.success(request, f"Se eliminó «{ex_name}» de la sesión.")
                return redirect("training:template_detail", template_id=template.pk)
            elif action == "assign":
                assign_form = AssignTemplateForm(request.POST, coach_user=request.user)
                if assign_form.is_valid():
                    cleaned = assign_form.cleaned_data
                    plan = assign_template_to_athlete(
                        actor=request.user,
                        template=template,
                        athlete_profile=cleaned["athlete"],
                        name=cleaned["name"],
                        starts_on=cleaned["starts_on"],
                        ends_on=cleaned["ends_on"],
                        publish=cleaned["publish_immediately"],
                    )
                    messages.success(request, f"Plan «{plan.name}» asignado mediante copia independiente.")
                    return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "enable_self_training":
                ensure_coach_self_athlete_profile(request.user)
                messages.success(
                    request,
                    "Autoentrenamiento activado: ahora puedes asignarte planes y registrar tus propias sesiones.",
                )
                return redirect("training:template_detail", template_id=template.pk)
        except PermissionDenied as exc:
            if wants_json:
                return JsonResponse({"ok": False, "errors": [str(exc)]}, status=403)
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            if wants_json:
                status_code = 409 if getattr(exc, "is_conflict", False) else 400
                return JsonResponse(
                    {
                        "ok": False,
                        "is_conflict": bool(getattr(exc, "is_conflict", False)),
                        "errors": list(exc.messages),
                        "field_errors": getattr(exc, "structured_errors", []),
                    },
                    status=status_code,
                )
            messages.error(request, " ".join(exc.messages))

    template_sessions = list(template.sessions.all())
    attach_session_editor_summaries(template_sessions)
    sess_ids_set = {str(s.pk) for s in template_sessions}
    requested_sess_id = (request.GET.get("session") or request.session.pop(f"active_sess_tmpl_{template.pk}", "") or "").strip()
    active_session_id = requested_sess_id if requested_sess_id in sess_ids_set else (str(template_sessions[0].pk) if template_sessions else "")

    has_athlete_profile = AthleteProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    exercise_tracking_map = {str(ex.pk): ex.tracking_type for ex in visible_exercises}
    muscle_volume_summary = compute_muscle_volume_summary(planned_sessions=template_sessions)
    return render(
        request,
        "training/template_detail.html",
        {
            "template": template,
            "template_sessions": template_sessions,
            "active_session_id": active_session_id,
            "can_edit": True,
            "session_form": session_form,
            "exercise_form": exercise_form,
            "assign_form": assign_form,
            "has_athlete_profile": has_athlete_profile,
            "exercise_tracking_map": exercise_tracking_map,
            "set_type_choices": SetType.choices,
            "muscle_volume_summary": muscle_volume_summary,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def plan_list_view(request):
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    if request.method == "POST" and request.POST.get("action") == "enable_self_training":
        try:
            ensure_coach_self_athlete_profile(request.user)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        messages.success(
            request,
            "Autoentrenamiento activado: ahora puedes asignarte planes y registrar tus propias sesiones.",
        )
        return redirect("training:plan_list")

    if request.method == "POST" and request.POST.get("action") == "delete_plan":
        from .services import soft_delete_training_plan

        target_plan = get_object_or_404(TrainingPlan, pk=request.POST.get("plan_id"), deleted_at__isnull=True)
        try:
            soft_delete_training_plan(actor=request.user, plan=target_plan)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        messages.success(request, f"Plan «{target_plan.name}» eliminado.")
        return redirect("training:plan_list")

    form = BlankPlanForm(request.POST or None, coach_user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            plan, _ = create_blank_plan(
                actor=request.user,
                athlete_profile=form.cleaned_data["athlete"],
                data=form.cleaned_data,
            )
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Plan creado en borrador. Agrega sesiones y publícalo cuando esté listo.")
            return redirect("training:plan_detail", plan_id=plan.pk)

    authorized_athletes = get_authorized_athletes_for_coach(request.user, category=DataAccessGrant.Category.TRAINING)
    plans = (
        TrainingPlan.objects.filter(athlete__in=authorized_athletes, deleted_at__isnull=True)
        .select_related("athlete__user", "source_template", "created_by")
        .prefetch_related("revisions__sessions")
        .order_by("-starts_on", "-created_at")
    )
    has_athlete_profile = AthleteProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    return render(
        request,
        "training/plan_list.html",
        {"plans": plans, "form": form, "has_athlete_profile": has_athlete_profile},
    )


@login_required
@require_http_methods(["GET", "POST"])
def plan_detail_view(request, plan_id):
    wants_json = _wants_json_response(request)
    plan = get_object_or_404(
        TrainingPlan.objects.select_related("athlete__user", "source_template", "created_by"),
        pk=plan_id,
        deleted_at__isnull=True,
    )
    try:
        require_athlete_access(request.user, plan.athlete, DataAccessGrant.Category.TRAINING, require_edit=False)
    except PermissionDenied as exc:
        if wants_json:
            return JsonResponse({"ok": False, "errors": [str(exc)]}, status=403)
        return _forbidden(request, str(exc))

    is_self_plan = request.user.pk == plan.athlete_id
    has_coach_profile = CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    if has_coach_profile:
        request.session["active_view"] = "coach"
    can_edit = has_coach_profile
    if can_edit:
        try:
            require_athlete_access(request.user, plan.athlete, DataAccessGrant.Category.TRAINING, require_edit=True)
        except PermissionDenied:
            can_edit = False

    visible_exercises = get_visible_exercises_for_user(request.user) if can_edit else None
    session_form = SessionForm()
    exercise_form = IbonSuberbiolaExerciseForm(visible_exercises=visible_exercises) if can_edit else None

    if request.method == "POST":
        if not can_edit:
            msg = "Solo un entrenador con permiso de edición en entrenamiento puede modificar el plan."
            if wants_json:
                return JsonResponse({"ok": False, "errors": [msg]}, status=403)
            return _forbidden(request, msg)
        action = request.POST.get("action")
        try:
            if action == "save_session_bundle":
                sess_id = request.POST.get("session_id") or request.POST.get("planned_session_id")
                psess = get_object_or_404(PlannedSession, pk=sess_id, plan_revision__plan=plan)
                bundle_data = _parse_bundle_payload_from_request(request)
                result = save_planned_session_bundle(
                    actor=request.user,
                    planned_session=psess,
                    bundle_data=bundle_data,
                )
                request.session[f"active_sess_plan_{plan.pk}"] = str(psess.pk)
                if wants_json:
                    rev_sessions = list(
                        psess.plan_revision.sessions.prefetch_related(
                            "exercises__sets", "exercises__exercise__primary_muscle_group"
                        ).all()
                    )
                    return _build_bundle_json_response(
                        saved_sess=result["session"],
                        result=result,
                        volume_sessions=rev_sessions,
                    )
                messages.success(request, f"Sesión «{result['session'].name}» guardada en el borrador.")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "new_revision":
                rev = create_new_plan_revision(
                    actor=request.user,
                    plan=plan,
                    change_reason=request.POST.get("change_reason", ""),
                )
                messages.success(request, f"Revisión v{rev.version} creada en borrador. Edita las sesiones pendientes y publícala.")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "publish_revision":
                rev = get_object_or_404(PlanRevision, pk=request.POST.get("revision_id"), plan=plan)
                publish_plan_revision(actor=request.user, revision=rev, replace_pending_sessions=True)
                messages.success(request, f"Revisión v{rev.version} publicada. Las sesiones ya iniciadas mantienen su prescripción original.")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "project_mesocycle":
                weeks_count = request.POST.get("weeks_count", "4")
                apply_rir = request.POST.get("apply_rir_progression") in ("on", "1", "true", "True")
                include_deload = request.POST.get("include_deload") in ("on", "1", "true", "True")
                load_increment_kg = (request.POST.get("load_increment_kg") or "").strip() or None
                operation_key = request.POST.get("operation_key")
                session_weekdays = None
                raw_wd_json = (request.POST.get("session_weekdays_json") or "").strip()
                if raw_wd_json:
                    try:
                        session_weekdays = json.loads(raw_wd_json)
                    except json.JSONDecodeError as exc:
                        raise ValidationError("La distribución por días seleccionada no es válida.") from exc
                else:
                    wd_map = {}
                    for k, v in request.POST.items():
                        if k.startswith("weekday_") and str(v).strip() != "":
                            wd_map[k[len("weekday_"):]] = v
                    if wd_map:
                        session_weekdays = wd_map
                projected = project_draft_week_mesocycle(
                    actor=request.user,
                    plan=plan,
                    weeks_count=weeks_count,
                    apply_rir_progression=apply_rir,
                    load_increment_kg=load_increment_kg,
                    session_weekdays=session_weekdays,
                    operation_key=operation_key,
                    include_deload=include_deload,
                )
                messages.success(
                    request,
                    f"Mesociclo proyectado: se generaron {len(projected)} sesiones adicionales en el borrador.",
                )
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "add_session":
                rev = get_object_or_404(PlanRevision, pk=request.POST.get("revision_id"), plan=plan)
                session_form = SessionForm(request.POST)
                if session_form.is_valid():
                    created = add_session_to_revision(actor=request.user, revision=rev, data=session_form.cleaned_data)
                    request.session[f"active_sess_plan_{plan.pk}"] = str(created.pk)
                    messages.success(request, "Sesión agregada al borrador del plan.")
                    return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "update_session":
                psess = get_object_or_404(PlannedSession, pk=request.POST.get("planned_session_id"), plan_revision__plan=plan)
                edit_form = SessionForm(request.POST)
                if edit_form.is_valid():
                    updated = update_planned_session(actor=request.user, planned_session=psess, data=edit_form.cleaned_data)
                    request.session[f"active_sess_plan_{plan.pk}"] = str(updated.pk)
                    messages.success(request, f"Sesión «{updated.name}» actualizada.")
                    return redirect("training:plan_detail", plan_id=plan.pk)
                messages.error(request, "Revisa el nombre y los datos de la sesión.")
            elif action == "delete_session":
                psess = get_object_or_404(PlannedSession, pk=request.POST.get("planned_session_id"), plan_revision__plan=plan)
                sess_name = psess.name
                delete_planned_session(actor=request.user, planned_session=psess)
                messages.success(request, f"Sesión «{sess_name}» eliminada del borrador.")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "duplicate_session":
                psess = get_object_or_404(PlannedSession, pk=request.POST.get("planned_session_id"), plan_revision__plan=plan)
                parsed_date = forms.DateField(required=False).clean(request.POST.get("scheduled_date") or None)
                cloned = duplicate_planned_session(
                    actor=request.user,
                    planned_session=psess,
                    new_name=request.POST.get("new_name", ""),
                    scheduled_date=parsed_date,
                    focus_note=request.POST.get("focus_note"),
                    operation_key=request.POST.get("operation_key"),
                )
                request.session[f"active_sess_plan_{plan.pk}"] = str(cloned.pk)
                messages.success(request, f"Sesión «{cloned.name}» repetida con todos sus ejercicios y series.")
                return_month = (request.POST.get("return_month") or "").strip()
                if return_month:
                    return redirect(f"{reverse('training:plan_detail', args=[plan.pk])}?month={return_month}")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "reschedule_session":
                psess = get_object_or_404(PlannedSession, pk=request.POST.get("planned_session_id"), plan_revision__plan=plan)
                parsed_date = forms.DateField(required=False).clean(request.POST.get("scheduled_date") or None)
                updated_sess = reschedule_planned_session(
                    actor=request.user,
                    planned_session=psess,
                    scheduled_date=parsed_date,
                )
                request.session[f"active_sess_plan_{plan.pk}"] = str(updated_sess.pk)
                if updated_sess.scheduled_date:
                    messages.success(request, f"Fecha de «{updated_sess.name}» actualizada al {updated_sess.scheduled_date:%d/%m/%Y}.")
                    return redirect(f"{reverse('training:plan_detail', args=[plan.pk])}?month={updated_sess.scheduled_date:%Y-%m}")
                messages.success(request, f"Se quitó la fecha programada de «{updated_sess.name}».")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "add_exercise":
                psess = get_object_or_404(PlannedSession, pk=request.POST.get("planned_session_id"), plan_revision__plan=plan)
                exercise_form = IbonSuberbiolaExerciseForm(request.POST, visible_exercises=visible_exercises)
                if exercise_form.is_valid():
                    cleaned = exercise_form.cleaned_data
                    sets_data = _resolve_sets_from_request(request, cleaned["exercise"], cleaned)
                    add_exercise_to_planned_session(
                        actor=request.user,
                        planned_session=psess,
                        exercise=cleaned["exercise"],
                        sets_data=sets_data,
                        exercise_meta=cleaned,
                    )
                    request.session[f"active_sess_plan_{plan.pk}"] = str(psess.pk)
                    messages.success(request, "Ejercicio programado en el borrador del plan.")
                    return redirect("training:plan_detail", plan_id=plan.pk)
                else:
                    messages.error(request, "Selecciona un ejercicio y revisa los rangos ingresados.")
            elif action == "update_exercise":
                pex = get_object_or_404(PlannedExercise, pk=request.POST.get("exercise_entry_id"), planned_session__plan_revision__plan=plan)
                sets_data = parse_custom_sets_json(
                    exercise=pex.exercise,
                    raw_sets_json=(request.POST.get("sets_json") or "").strip(),
                )
                update_planned_exercise(
                    actor=request.user,
                    planned_exercise=pex,
                    sets_data=sets_data,
                    metadata=_extract_exercise_metadata_from_post(request),
                )
                request.session[f"active_sess_plan_{plan.pk}"] = str(pex.planned_session_id)
                messages.success(request, f"Series de «{pex.exercise.name}» actualizadas.")
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "move_exercise":
                pex = get_object_or_404(PlannedExercise, pk=request.POST.get("exercise_entry_id"), planned_session__plan_revision__plan=plan)
                move_planned_exercise(actor=request.user, planned_exercise=pex, direction=request.POST.get("direction"))
                request.session[f"active_sess_plan_{plan.pk}"] = str(pex.planned_session_id)
                return redirect("training:plan_detail", plan_id=plan.pk)
            elif action == "delete_exercise":
                pex = get_object_or_404(PlannedExercise, pk=request.POST.get("exercise_entry_id"), planned_session__plan_revision__plan=plan)
                sess_id = pex.planned_session_id
                ex_name = pex.exercise.name
                delete_planned_exercise(actor=request.user, planned_exercise=pex)
                request.session[f"active_sess_plan_{plan.pk}"] = str(sess_id)
                messages.success(request, f"Se eliminó «{ex_name}» de la sesión.")
                return redirect("training:plan_detail", plan_id=plan.pk)
        except PermissionDenied as exc:
            if wants_json:
                return JsonResponse({"ok": False, "errors": [str(exc)]}, status=403)
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            if wants_json:
                status_code = 409 if getattr(exc, "is_conflict", False) else 400
                return JsonResponse(
                    {
                        "ok": False,
                        "is_conflict": bool(getattr(exc, "is_conflict", False)),
                        "errors": list(exc.messages),
                        "field_errors": getattr(exc, "structured_errors", []),
                    },
                    status=status_code,
                )
            messages.error(request, " ".join(exc.messages))

    revisions = list(
        plan.revisions.prefetch_related(
            "sessions__exercises__sets",
            "sessions__exercises__exercise__primary_muscle_group",
            "sessions__workout_sessions",
        )
        .order_by("-version")
    )
    draft_revision = next((r for r in revisions if r.status == PlanRevision.Status.DRAFT), None)
    published_revision = next((r for r in revisions if r.status == PlanRevision.Status.PUBLISHED), None)
    draft_has_sessions = bool(draft_revision and len(draft_revision.sessions.all()) > 0)
    draft_has_exercises = bool(draft_revision and any(len(s.exercises.all()) > 0 for s in draft_revision.sessions.all()))
    exercise_tracking_map = {str(ex.pk): ex.tracking_type for ex in visible_exercises} if visible_exercises is not None else {}

    calendar_planned = []
    if draft_revision is not None:
        superseded_in_draft = {s.supersedes_id for s in draft_revision.sessions.all() if s.supersedes_id}
        for s in draft_revision.sessions.all():
            calendar_planned.append({"planned_session": s, "is_draft": True})
        if published_revision is not None:
            for s in published_revision.sessions.all():
                if s.superseded_at is None and s.pk not in superseded_in_draft:
                    calendar_planned.append({"planned_session": s, "is_draft": False})
    elif published_revision is not None:
        for s in published_revision.sessions.all():
            if s.superseded_at is None:
                calendar_planned.append({"planned_session": s, "is_draft": False})

    reusable_sessions = []
    seen_reusable_ids = set()
    for rev in [r for r in (draft_revision, published_revision) if r is not None]:
        for s in rev.sessions.all():
            if s.pk not in seen_reusable_ids:
                reusable_sessions.append(s)
                seen_reusable_ids.add(s.pk)
    reusable_sessions.sort(key=lambda s: (0 if len(s.exercises.all()) > 0 else 1, s.plan_revision.status != PlanRevision.Status.DRAFT, s.position))

    plan_workouts = list(
        WorkoutSession.objects.filter(planned_session__plan_revision__plan=plan)
        .select_related("planned_session")
        .order_by("-started_at")
    )
    default_cal_date = resolve_default_calendar_date(
        planned_entries=calendar_planned,
        workout_entries=plan_workouts,
        fallback=plan.starts_on,
    )
    cal_year, cal_month = parse_calendar_month_param(request.GET.get("month"), default_date=default_cal_date)
    calendar_data = build_training_calendar_month(
        year=cal_year,
        month=cal_month,
        planned_entries=calendar_planned,
        workout_entries=plan_workouts,
    )
    active_sessions_for_vol = [entry["planned_session"] for entry in calendar_planned]
    muscle_volume_summary = compute_muscle_volume_summary(planned_sessions=active_sessions_for_vol)

    logbook_cache = {}
    for rev in revisions[:2]:
        rev_sessions = list(rev.sessions.all())
        attach_session_editor_summaries(rev_sessions)
        for sess in rev_sessions:
            for pex in sess.exercises.all():
                if pex.exercise_id not in logbook_cache:
                    lb = get_previous_exercise_logbook(plan.athlete, pex.exercise)
                    ref_set = lb.get("last_top_set") or lb.get("last_working_set")
                    if ref_set is not None:
                        backoff = None
                        if ref_set.actual_load_kg is not None:
                            from decimal import Decimal, ROUND_HALF_UP

                            raw_bo = ref_set.actual_load_kg * Decimal("0.875")
                            backoff = (raw_bo * 2).quantize(Decimal("1"), rounding=ROUND_HALF_UP) / Decimal("2")
                        logbook_cache[pex.exercise_id] = {
                            "summary_text": format_actual_set_result(ref_set),
                            "session_date": timezone.localtime(ref_set.workout_exercise.workout_session.started_at).date(),
                            "suggested_backoff_kg": backoff,
                        }
                    else:
                        logbook_cache[pex.exercise_id] = None
                pex.latest_athlete_logbook = logbook_cache[pex.exercise_id]

    primary_rev = revisions[0] if revisions else None
    primary_sessions = list(primary_rev.sessions.all()) if primary_rev else []
    sess_ids_set = {str(s.pk) for s in primary_sessions}
    requested_sess_id = (request.GET.get("session") or request.session.pop(f"active_sess_plan_{plan.pk}", "") or "").strip()
    active_session_id = requested_sess_id if requested_sess_id in sess_ids_set else (str(primary_sessions[0].pk) if primary_sessions else "")

    publish_review = build_revision_publish_review(draft_revision) if draft_revision else None
    project_week_context = None
    if can_edit and draft_revision:
        draft_sess_list = list(draft_revision.sessions.all())
        base_candidates = [s for s in draft_sess_list if "(Sem." not in s.name] or draft_sess_list
        if base_candidates:
            suggested_wds = _suggest_weekdays_for_base_sessions(base_candidates)
            project_base_rows = [
                {
                    "session": s,
                    "default_weekday": suggested_wds.get(s.pk, 0),
                }
                for s in base_candidates
            ]
            week_monday = plan.starts_on - timedelta(days=plan.starts_on.weekday())
            existing_other_dates = [
                s.scheduled_date.isoformat()
                for s in draft_sess_list
                if s.scheduled_date is not None and s not in base_candidates
            ]
            project_week_context = {
                "base_rows": project_base_rows,
                "week_monday_iso": week_monday.isoformat(),
                "existing_other_dates_json": json.dumps(existing_other_dates),
                "weekday_choices": [
                    (0, "Lunes"),
                    (1, "Martes"),
                    (2, "Miércoles"),
                    (3, "Jueves"),
                    (4, "Viernes"),
                    (5, "Sábado"),
                    (6, "Domingo"),
                ],
            }

    return render(
        request,
        "training/plan_detail.html",
        {
            "plan": plan,
            "revisions": revisions,
            "draft_revision": draft_revision,
            "published_revision": published_revision,
            "draft_has_sessions": draft_has_sessions,
            "draft_has_exercises": draft_has_exercises,
            "active_session_id": active_session_id,
            "publish_review": publish_review,
            "project_week_context": project_week_context,
            "can_edit": can_edit,
            "is_self_plan": is_self_plan,
            "session_form": session_form,
            "exercise_form": exercise_form,
            "exercise_tracking_map": exercise_tracking_map,
            "set_type_choices": SetType.choices,
            "calendar_data": calendar_data,
            "reusable_sessions": reusable_sessions,
            "muscle_volume_summary": muscle_volume_summary,
        },
    )


@login_required
@require_GET
def my_plan_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    plans_data = get_athlete_active_plans_with_sessions(request.user.athlete_profile)
    draft_plans = list(
        TrainingPlan.objects.filter(
            athlete=request.user.athlete_profile,
            status=TrainingPlan.Status.DRAFT,
        )
        .select_related("created_by")
        .prefetch_related("revisions__sessions")
        .order_by("-created_at")
    )
    planned_entries = [row for entry in plans_data for row in entry["sessions"]]
    workout_entries = list(
        WorkoutSession.objects.filter(athlete=request.user.athlete_profile)
        .select_related("planned_session")
        .order_by("-started_at")
    )
    default_cal_date = resolve_default_calendar_date(
        planned_entries=planned_entries,
        workout_entries=workout_entries,
    )
    cal_year, cal_month = parse_calendar_month_param(request.GET.get("month"), default_date=default_cal_date)
    calendar_data = build_training_calendar_month(
        year=cal_year,
        month=cal_month,
        planned_entries=planned_entries,
        workout_entries=workout_entries,
    )
    has_coach_profile = CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    return render(
        request,
        "training/my_plan.html",
        {
            "plans_data": plans_data,
            "draft_plans": draft_plans,
            "has_coach_profile": has_coach_profile,
            "calendar_data": calendar_data,
        },
    )
