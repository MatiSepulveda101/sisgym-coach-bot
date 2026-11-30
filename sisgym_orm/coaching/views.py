from datetime import date, timedelta
import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import AthleteProfile, CoachProfile

from .forms import (
    AthleteContextForm,
    AthleteGoalForm,
    AthletePermissionsForm,
    CoachObservationForm,
    RelationshipInviteForm,
    RelationshipReasonForm,
)
from .models import AthleteGoal, CoachingRelationship, DataAccessGrant
from .services import (
    accept_relationship,
    build_athlete_alerts,
    build_coach_coaching_context,
    create_athlete_goal,
    create_coach_observation,
    create_relationship_invitation,
    end_relationship,
    get_active_grants_by_category,
    get_athlete_training_profile_data,
    get_viewable_categories_for_viewer,
    get_visible_observations_for_viewer,
    reject_relationship,
    require_athlete_access,
    require_coach_relationship_access,
    revoke_category_grant,
    save_new_athlete_context,
    update_athlete_goal_status,
    update_relationship_grants,
)


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


def _redirect_to_role_panel(request, relationship=None):
    role_hint = request.POST.get("return_role")
    if role_hint == "athlete" and hasattr(request.user, "athlete_profile"):
        return redirect("dashboard:athlete")
    if role_hint == "coach" and hasattr(request.user, "coach_profile"):
        return redirect("dashboard:coach")
    if relationship is not None:
        if request.user.pk == relationship.athlete_id and request.user.pk != relationship.coach_id:
            if hasattr(request.user, "athlete_profile"):
                return redirect("dashboard:athlete")
        if request.user.pk == relationship.coach_id and request.user.pk != relationship.athlete_id:
            if hasattr(request.user, "coach_profile"):
                return redirect("dashboard:coach")
    return redirect("dashboard:home")


def _render_coach_panel_with_invite_errors(request, invite_form):
    from training.services import build_coach_dashboard_overview

    request.session["active_view"] = "coach"
    context = {
        "role": "coach",
        **build_coach_coaching_context(request.user, invite_form=invite_form),
        **build_coach_dashboard_overview(request.user),
        "has_athlete_profile": AthleteProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists(),
    }
    return render(request, "dashboard/coach.html", context)


def _initial_context_form_for_athlete(current_context):
    if current_context is None:
        return AthleteContextForm()
    return AthleteContextForm(
        initial={
            "training_location": current_context.training_location,
            "target_sessions_per_week": current_context.target_sessions_per_week,
            "session_duration_minutes": current_context.session_duration_minutes,
            "preferred_time_of_day": current_context.preferred_time_of_day,
            "daily_activity_level": current_context.daily_activity_level,
            "available_weekdays": [str(d.weekday) for d in current_context.available_days.all()],
            "available_equipment": [item.equipment_id for item in current_context.equipment_items.all()],
            "preferences": current_context.preferences,
            "declared_limitations": current_context.declared_limitations,
            "cardio_availability_notes": current_context.cardio_availability_notes,
        }
    )


def _process_training_post(request, athlete_profile):
    action = request.POST.get("action")
    if action == "add_goal":
        goal_form = AthleteGoalForm(request.POST)
        if goal_form.is_valid():
            create_athlete_goal(actor=request.user, athlete_profile=athlete_profile, data=goal_form.cleaned_data)
            messages.success(request, "Objetivo registrado correctamente.")
            return True, None, None
        return False, goal_form, None

    if action == "goal_status":
        goal_id = request.POST.get("goal_id")
        new_status = request.POST.get("status")
        reason = request.POST.get("reason", "")
        update_athlete_goal_status(actor=request.user, goal_id=goal_id, status=new_status, reason=reason)
        messages.success(request, "Estado del objetivo actualizado.")
        return True, None, None

    if action == "save_context":
        context_form = AthleteContextForm(request.POST)
        if context_form.is_valid():
            data = context_form.cleaned_data
            save_new_athlete_context(
                actor=request.user,
                athlete_profile=athlete_profile,
                data=data,
                weekdays=data["available_weekdays"],
                equipment_items=data["available_equipment"],
            )
            messages.success(request, "Nuevo contexto de entrenamiento guardado conservando el historial anterior.")
            return True, None, None
        return False, None, context_form

    return True, None, None


@login_required
@require_POST
def invite_relationship(request):
    role = request.POST.get("role")
    if role != "coach" or not hasattr(request.user, "coach_profile"):
        return _forbidden(request, "Solo un entrenador puede enviar invitaciones de vinculación.")

    prefix = "coach-invite"
    use_prefix = any(k.startswith(f"{prefix}-") for k in request.POST)
    form = RelationshipInviteForm(request.POST, prefix=prefix if use_prefix else None)

    if not form.is_valid():
        return _render_coach_panel_with_invite_errors(request, form)

    try:
        create_relationship_invitation(
            actor=request.user,
            target_email=form.cleaned_data["email"],
            initiator_role="coach",
            invitation_note=form.cleaned_data["invitation_note"],
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        for err in exc.messages:
            form.add_error(None, err)
        return _render_coach_panel_with_invite_errors(request, form)

    messages.success(request, "Invitación enviada al atleta. Quedará activa cuando la acepte.")
    return redirect("dashboard:coach")


def _handle_relationship_transition(request, relationship_id, action_fn, success_message, *, accept_reason=False):
    relationship = get_object_or_404(CoachingRelationship, pk=relationship_id)
    reason = ""
    if accept_reason:
        reason_form = RelationshipReasonForm(request.POST)
        if reason_form.is_valid():
            reason = reason_form.cleaned_data["reason"]
    try:
        kwargs = {"relationship_id": relationship.pk, "actor": request.user}
        if accept_reason:
            kwargs["reason"] = reason
        action_fn(**kwargs)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return _redirect_to_role_panel(request, relationship)

    messages.success(request, success_message)
    return _redirect_to_role_panel(request, relationship)


@login_required
@require_POST
def accept_relationship_view(request, relationship_id):
    return _handle_relationship_transition(
        request,
        relationship_id,
        accept_relationship,
        "Vínculo aceptado. Ahora puedes administrar exactamente qué categorías compartes.",
    )


@login_required
@require_POST
def reject_relationship_view(request, relationship_id):
    return _handle_relationship_transition(
        request,
        relationship_id,
        reject_relationship,
        "Invitación rechazada. Se conservó el registro histórico.",
        accept_reason=True,
    )


@login_required
@require_POST
def end_relationship_view(request, relationship_id):
    return _handle_relationship_transition(
        request,
        relationship_id,
        end_relationship,
        "Vínculo finalizado. El entrenador dejó de tener acceso a tus datos.",
        accept_reason=True,
    )


@login_required
@require_POST
def update_permissions_view(request, relationship_id):
    relationship = get_object_or_404(CoachingRelationship, pk=relationship_id)
    if request.user.pk != relationship.athlete_id or not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Solo el atleta titular puede administrar los permisos de acceso.")

    prefix = f"grants-{relationship.pk}"
    use_prefix = any(k.startswith(f"{prefix}-") for k in request.POST)
    form = AthletePermissionsForm(request.POST, prefix=prefix if use_prefix else None)
    if not form.is_valid():
        messages.error(request, "Revisa las opciones de permisos seleccionadas.")
        return redirect("dashboard:athlete")

    try:
        update_relationship_grants(
            relationship_id=relationship.pk,
            actor=request.user,
            levels_by_category=form.cleaned_levels(),
            reason=form.cleaned_data["reason"],
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("dashboard:athlete")

    messages.success(request, "Permisos de acceso actualizados correctamente.")
    return redirect("dashboard:athlete")


@login_required
@require_POST
def revoke_permission_view(request, relationship_id, category):
    if category not in DataAccessGrant.Category.values:
        raise Http404("Categoría de permiso no encontrada.")
    relationship = get_object_or_404(CoachingRelationship, pk=relationship_id)
    reason = (request.POST.get("reason") or "").strip()
    try:
        revoke_category_grant(
            relationship_id=relationship.pk,
            actor=request.user,
            category=category,
            reason=reason,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("dashboard:athlete")

    label = DataAccessGrant.Category(category).label
    messages.success(request, f"Se revocó el permiso de «{label}» de forma inmediata.")
    return redirect("dashboard:athlete")


@login_required
@require_http_methods(["GET", "POST"])
def my_context_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete_profile = request.user.athlete_profile
    goal_form = None
    context_form = None

    if request.method == "POST":
        try:
            redirect_now, goal_form, context_form = _process_training_post(request, athlete_profile)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if redirect_now:
                return redirect("coaching:my_context")

    training_data = get_athlete_training_profile_data(athlete_profile)
    return render(
        request,
        "coaching/my_context.html",
        {
            "athlete_profile": athlete_profile,
            "goal_form": goal_form or AthleteGoalForm(),
            "context_form": context_form or _initial_context_form_for_athlete(training_data["current_context"]),
            "goal_statuses": AthleteGoal.Status.choices,
            **training_data,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_detail_view(request, athlete_id):
    from measurements.services import build_athlete_measurements_overview, build_svg_trend_chart, get_athlete_photos_data
    from nutrition.services import build_athlete_nutrition_overview
    from training.models import TrainingPlan
    from training.services import (
        build_training_calendar_month,
        compute_muscle_volume_summary,
        get_athlete_active_plans_with_sessions,
        parse_calendar_month_param,
        resolve_default_calendar_date,
    )
    from wellness.services import build_athlete_wellness_overview
    from workouts.models import WorkoutSession
    from workouts.services import build_exercise_top_set_progression, build_workout_comparison_card

    athlete_profile = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    is_self = request.user.pk == athlete_profile.pk
    if is_self:
        if not CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists():
            return _forbidden(request, "Tu cuenta no tiene un perfil de entrenador activo.")
        relationship = None
        grants_summary = []
        grant_history = []
        can_view_training = can_edit_training = True
        can_view_measurements = can_edit_measurements = True
        can_view_nutrition = can_edit_nutrition = True
        can_view_wellness = can_edit_wellness = True
        can_view_photos = can_edit_photos = True
    else:
        try:
            relationship = require_coach_relationship_access(request.user, athlete_profile)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        grants_summary = get_active_grants_by_category(relationship)
        grant_history = list(relationship.access_grants.select_related("granted_by", "revoked_by").all())

        def _cat_perms(cat):
            g = next((row for row in grants_summary if row["category"] == cat), None)
            return bool(g and g["can_view"]), bool(g and g["can_edit"])

        can_view_training, can_edit_training = _cat_perms(DataAccessGrant.Category.TRAINING)
        can_view_measurements, can_edit_measurements = _cat_perms(DataAccessGrant.Category.MEASUREMENTS)
        can_view_nutrition, can_edit_nutrition = _cat_perms(DataAccessGrant.Category.NUTRITION)
        can_view_wellness, can_edit_wellness = _cat_perms(DataAccessGrant.Category.WELLNESS)
        can_view_photos, can_edit_photos = _cat_perms(DataAccessGrant.Category.PHOTOS)

    request.session["active_view"] = "coach"
    goal_form = None
    context_form = None
    observation_form = None
    posted_observation = False

    if request.method == "POST":
        if request.POST.get("action") == "add_observation":
            posted_observation = True
            observation_form = CoachObservationForm(request.POST)
            if observation_form.is_valid():
                cd = observation_form.cleaned_data
                try:
                    create_coach_observation(
                        actor=request.user,
                        athlete_profile=athlete_profile,
                        category=cd["category"],
                        title=cd["title"],
                        text=cd["text"],
                    )
                except PermissionDenied as exc:
                    return _forbidden(request, str(exc))
                except ValidationError as exc:
                    messages.error(request, " ".join(exc.messages))
                else:
                    messages.success(request, "Observación registrada respetando la categoría de acceso.")
                    return redirect(f"{reverse('coaching:athlete_detail', args=[athlete_profile.pk])}?tab=observations")
            else:
                messages.error(request, "Completa el resumen y texto de la observación.")
        else:
            if not can_edit_training:
                return _forbidden(request, "No tienes permiso de edición en la categoría Entrenamiento para este atleta.")
            try:
                redirect_now, goal_form, context_form = _process_training_post(request, athlete_profile)
            except PermissionDenied as exc:
                return _forbidden(request, str(exc))
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                if redirect_now:
                    return redirect(f"{reverse('coaching:athlete_detail', args=[athlete_profile.pk])}?tab=context")

    requested_tab = (request.GET.get("tab") or "").strip()
    valid_tabs = (
        "plan",
        "workouts",
        "progress",
        "measurements",
        "nutrition",
        "wellness",
        "photos",
        "observations",
        "context",
        "permissions",
    )
    if request.method == "POST":
        active_tab = "observations" if posted_observation else "context"
    elif requested_tab in valid_tabs:
        active_tab = requested_tab
    else:
        active_tab = (
            "plan"
            if can_view_training
            else (
                "measurements"
                if can_view_measurements
                else (
                    "nutrition"
                    if can_view_nutrition
                    else ("wellness" if can_view_wellness else ("photos" if can_view_photos else "permissions"))
                )
            )
        )

    viewable_categories = get_viewable_categories_for_viewer(request.user, athlete_profile)
    editable_obs_choices = [
        (cat, label)
        for cat, label in DataAccessGrant.Category.choices
        if (
            (cat == DataAccessGrant.Category.TRAINING and can_edit_training)
            or (cat == DataAccessGrant.Category.MEASUREMENTS and can_edit_measurements)
            or (cat == DataAccessGrant.Category.NUTRITION and can_edit_nutrition)
            or (cat == DataAccessGrant.Category.WELLNESS and can_edit_wellness)
            or (cat == DataAccessGrant.Category.PHOTOS and can_edit_photos)
        )
    ]
    if observation_form is None:
        observation_form = CoachObservationForm()
    if editable_obs_choices:
        observation_form.fields["category"].choices = editable_obs_choices

    extra = {}
    if can_view_training:
        athlete_plans = list(
            TrainingPlan.objects.filter(athlete=athlete_profile)
            .select_related("source_template", "created_by")
            .prefetch_related("revisions__sessions__exercises__sets", "revisions__sessions__exercises__exercise__primary_muscle_group")
            .order_by("-starts_on", "-created_at")
        )
        active_plans_data = get_athlete_active_plans_with_sessions(athlete_profile)
        planned_entries = [row for entry in active_plans_data for row in entry["sessions"]]
        athlete_workouts = list(
            WorkoutSession.objects.filter(athlete=athlete_profile)
            .select_related("planned_session__plan_revision__plan")
            .prefetch_related(
                "exercises__actual_exercise__primary_muscle_group",
                "exercises__planned_exercise__exercise",
                "exercises__sets__planned_set",
            )
            .order_by("-started_at", "-created_at")
        )
        workout_comparisons = [build_workout_comparison_card(ws) for ws in athlete_workouts[:12]]
        exercise_progression = build_exercise_top_set_progression(athlete_profile)

        planned_sessions_for_vol = [
            row["planned_session"]
            for row in planned_entries
            if row["planned_session"].superseded_at is None
        ]
        planned_muscle_volume = compute_muscle_volume_summary(planned_sessions=planned_sessions_for_vol)

        seven_days_ago = timezone.now() - timedelta(days=7)
        recent_completed = [
            ws
            for ws in athlete_workouts
            if ws.status == WorkoutSession.Status.COMPLETED and ws.started_at >= seven_days_ago
        ]
        actual_muscle_volume_7d = compute_muscle_volume_summary(workout_sessions=recent_completed)

        default_cal_date = resolve_default_calendar_date(
            planned_entries=planned_entries,
            workout_entries=athlete_workouts,
        )
        cal_year, cal_month = parse_calendar_month_param(request.GET.get("month"), default_date=default_cal_date)
        calendar_data = build_training_calendar_month(
            year=cal_year,
            month=cal_month,
            planned_entries=planned_entries,
            workout_entries=athlete_workouts,
        )

        training_data = get_athlete_training_profile_data(athlete_profile)
        extra.update(
            {
                "athlete_plans": athlete_plans,
                "active_plans_data": active_plans_data,
                "latest_plan": athlete_plans[0] if athlete_plans else None,
                "athlete_workouts_count": sum(1 for w in athlete_workouts if w.status == WorkoutSession.Status.COMPLETED),
                "last_workout": athlete_workouts[0] if athlete_workouts else None,
                "workout_comparisons": workout_comparisons,
                "exercise_progression": exercise_progression,
                "planned_muscle_volume": planned_muscle_volume,
                "actual_muscle_volume_7d": actual_muscle_volume_7d,
                "calendar_data": calendar_data,
                "goal_form": goal_form or AthleteGoalForm(),
                "context_form": context_form or _initial_context_form_for_athlete(training_data["current_context"]),
                "goal_statuses": AthleteGoal.Status.choices,
                **training_data,
            }
        )

    if can_view_measurements:
        extra["measurements_overview"] = build_athlete_measurements_overview(athlete_profile)
    if can_view_nutrition:
        extra["nutrition_overview"] = build_athlete_nutrition_overview(athlete_profile)
    if can_view_wellness:
        extra["wellness_overview"] = build_athlete_wellness_overview(athlete_profile)
    if can_view_photos:
        extra["photos_data"] = get_athlete_photos_data(athlete_profile)

    if can_view_training:
        e1rm_chart = None
        from workouts.analytics import build_workout_charts
        extra["workout_charts"] = build_workout_charts(athlete_profile)
        e1rm_chart_exercise = None
        for prog_row in extra.get("exercise_progression") or []:
            pts = [
                (f"{pt['date']:%d/%m}", pt["e1rm_kg"])
                for pt in reversed(prog_row["recent_points"])
                if pt.get("e1rm_kg") is not None
            ]
            if len(pts) >= 2:
                e1rm_chart = build_svg_trend_chart(pts, unit="kg")
                e1rm_chart_exercise = prog_row["exercise"].name
                break
        extra["e1rm_chart"] = e1rm_chart
        extra["e1rm_chart_exercise"] = e1rm_chart_exercise

    return render(
        request,
        "coaching/athlete_detail.html",
        {
            "athlete_profile": athlete_profile,
            "is_self": is_self,
            "relationship": relationship,
            "grants_summary": grants_summary,
            "grant_history": grant_history,
            "can_view_training": can_view_training,
            "can_edit_training": can_edit_training,
            "can_view_measurements": can_view_measurements,
            "can_edit_measurements": can_edit_measurements,
            "can_view_nutrition": can_view_nutrition,
            "can_edit_nutrition": can_edit_nutrition,
            "can_view_wellness": can_view_wellness,
            "can_edit_wellness": can_edit_wellness,
            "can_view_photos": can_view_photos,
            "can_edit_photos": can_edit_photos,
            "athlete_alerts": build_athlete_alerts(athlete_profile, viewable_categories),
            "visible_observations": get_visible_observations_for_viewer(request.user, athlete_profile),
            "observation_form": observation_form,
            "can_add_observation": bool(editable_obs_choices),
            "active_tab": active_tab,
            **extra,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_category_view(request, athlete_id, category):
    if category not in DataAccessGrant.Category.values:
        raise Http404("Categoría no encontrada.")

    athlete_profile = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    category_label = DataAccessGrant.Category(category).label
    goal_form = None
    context_form = None

    if request.method == "POST":
        try:
            require_athlete_access(request.user, athlete_profile, category, require_edit=True)
            if category == DataAccessGrant.Category.TRAINING and request.POST.get("action") in (
                "add_goal",
                "goal_status",
                "save_context",
            ):
                redirect_now, goal_form, context_form = _process_training_post(request, athlete_profile)
                if redirect_now:
                    return redirect("coaching:athlete_category", athlete_id=athlete_profile.pk, category=category)
            else:
                messages.success(request, f"Acción autorizada en «{category_label}» (modo edición verificado).")
                return redirect("coaching:athlete_category", athlete_id=athlete_profile.pk, category=category)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))

    try:
        relationship = require_athlete_access(request.user, athlete_profile, category, require_edit=False)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    active_grant = None
    if relationship is not None:
        active_grant = DataAccessGrant.objects.filter(
            relationship=relationship,
            category=category,
            revoked_at__isnull=True,
        ).first()
    can_edit = relationship is None or bool(active_grant and active_grant.can_edit)

    extra = {}
    if category == DataAccessGrant.Category.TRAINING:
        training_data = get_athlete_training_profile_data(athlete_profile)
        extra.update(training_data)
        extra["goal_form"] = goal_form or AthleteGoalForm()
        extra["context_form"] = context_form or _initial_context_form_for_athlete(training_data["current_context"])
        extra["goal_statuses"] = AthleteGoal.Status.choices
    elif category == DataAccessGrant.Category.MEASUREMENTS:
        from measurements.services import build_athlete_measurements_overview

        extra["measurements_overview"] = build_athlete_measurements_overview(athlete_profile)
    elif category == DataAccessGrant.Category.NUTRITION:
        from nutrition.services import build_athlete_nutrition_overview

        extra["nutrition_overview"] = build_athlete_nutrition_overview(athlete_profile)
    elif category == DataAccessGrant.Category.WELLNESS:
        from wellness.services import build_athlete_wellness_overview

        extra["wellness_overview"] = build_athlete_wellness_overview(athlete_profile)
    elif category == DataAccessGrant.Category.PHOTOS:
        from measurements.services import get_athlete_photos_data

        extra["photos_data"] = get_athlete_photos_data(athlete_profile)

    return render(
        request,
        "coaching/athlete_category.html",
        {
            "athlete_profile": athlete_profile,
            "relationship": relationship,
            "category": category,
            "category_label": category_label,
            "active_grant": active_grant,
            "can_edit": can_edit,
            **extra,
        },
    )


def _consolidation_csv_response(*, athlete_profile, data):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="control-semanal-{athlete_profile.pk}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        [
            "Semana",
            "Desde",
            "Hasta",
            "Días con peso",
            "Peso prom. (kg)",
            "Δ Peso (kg)",
            "Kcal prom.",
            "Prot. prom. (g)",
            "Grasas prom. (g)",
            "Carbs prom. (g)",
            "Cintura (cm)",
            "Sueño prom. (h)",
            "Energía prom. (1-5)",
            "Estrés prom. (1-5)",
            "Cardio total (min)",
            "Pasos prom.",
            "Sesiones",
            "Series hechas",
            "Señal",
            "Comentario",
            "Decisión entrenador",
        ]
    )
    perms = data["permissions"]
    for row in data["weeks"]:
        rev = row.get("coach_review")
        writer.writerow(
            [
                row["week_num"],
                row["week_start"].isoformat(),
                row["week_end"].isoformat(),
                row["weight_days"] if perms["measurements"] else "",
                row["avg_weight_kg"] if perms["measurements"] and row["avg_weight_kg"] is not None else "",
                row["weight_delta_kg"] if perms["measurements"] and row["weight_delta_kg"] is not None else "",
                row["avg_kcal"] if perms["nutrition"] and row["avg_kcal"] is not None else "",
                row["avg_protein_g"] if perms["nutrition"] and row["avg_protein_g"] is not None else "",
                row["avg_fat_g"] if perms["nutrition"] and row["avg_fat_g"] is not None else "",
                row["avg_carbs_g"] if perms["nutrition"] and row["avg_carbs_g"] is not None else "",
                row["waist_cm"] if perms["measurements"] and row["waist_cm"] is not None else "",
                row["avg_sleep_hours"] if perms["wellness"] and row["avg_sleep_hours"] is not None else "",
                row["avg_energy"] if perms["wellness"] and row["avg_energy"] is not None else "",
                row["avg_stress"] if perms["wellness"] and row["avg_stress"] is not None else "",
                row["cardio_minutes_total"] if perms["wellness"] else "",
                row["avg_steps"] if perms["wellness"] and row["avg_steps"] is not None else "",
                row["completed_sessions"] if perms["training"] else "",
                row["completed_sets"] if perms["training"] else "",
                row["signal_label"],
                row["signal_detail"],
                rev.decision_notes if rev else "",
            ]
        )
    return response


def _render_consolidation(request, *, athlete_profile, viewer_is_coach, perms, can_edit_training=False):
    from training.models import MacrocycleBlock
    from .consolidation import build_athlete_weekly_consolidation

    try:
        weeks_count = int(request.GET.get("weeks") or 10)
    except (TypeError, ValueError):
        weeks_count = 10

    data = build_athlete_weekly_consolidation(
        athlete_profile,
        weeks_count=weeks_count,
        include_measurements=perms["measurements"],
        include_nutrition=perms["nutrition"],
        include_wellness=perms["wellness"],
        include_training=perms["training"],
        include_photos=perms.get("photos", False),
    )
    if request.GET.get("format") == "csv":
        return _consolidation_csv_response(athlete_profile=athlete_profile, data=data)

    return render(
        request,
        "coaching/consolidation.html",
        {
            "athlete_profile": athlete_profile,
            "viewer_is_coach": viewer_is_coach,
            "can_edit_training": can_edit_training,
            "consolidation": data,
            "weeks_options": [4, 8, 10, 12, 16],
            "phase_choices": MacrocycleBlock.PhaseType.choices,
        },
    )


@login_required
@require_GET
def my_consolidation_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Necesitas un perfil de atleta para ver tu panel consolidado.")
    request.session["active_view"] = "athlete"
    return _render_consolidation(
        request,
        athlete_profile=request.user.athlete_profile,
        viewer_is_coach=False,
        perms={"measurements": True, "nutrition": True, "wellness": True, "training": True, "photos": True},
        can_edit_training=False,
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_consolidation_view(request, athlete_id):
    from training.models import MacrocycleBlock, TrainingPlan
    from .models import WeeklyCoachReview

    athlete_profile = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    is_self = request.user.pk == athlete_profile.pk
    if is_self:
        if not CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists():
            return _forbidden(request, "Tu cuenta no tiene un perfil de entrenador activo.")
        perms = {"measurements": True, "nutrition": True, "wellness": True, "training": True, "photos": True}
        can_edit_training = True
    else:
        try:
            relationship = require_coach_relationship_access(request.user, athlete_profile)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))

        viewable = get_viewable_categories_for_viewer(request.user, athlete_profile)
        perms = {
            "measurements": DataAccessGrant.Category.MEASUREMENTS in viewable,
            "nutrition": DataAccessGrant.Category.NUTRITION in viewable,
            "wellness": DataAccessGrant.Category.WELLNESS in viewable,
            "training": DataAccessGrant.Category.TRAINING in viewable,
            "photos": DataAccessGrant.Category.PHOTOS in viewable,
        }
        grants_summary = get_active_grants_by_category(relationship)
        tr_grant = next((row for row in grants_summary if row["category"] == DataAccessGrant.Category.TRAINING), None)
        can_edit_training = bool(request.user.is_staff or (tr_grant and tr_grant["can_edit"]))

    request.session["active_view"] = "coach"

    if request.method == "POST":
        if not can_edit_training:
            return _forbidden(request, "No tienes permiso de edición para registrar revisiones o bloques.")
        action = request.POST.get("action")
        weeks_param = request.POST.get("weeks") or request.GET.get("weeks") or "10"
        try:
            if action == "save_weekly_review":
                raw_wk = (request.POST.get("week_start") or "").strip()
                wk_date = date.fromisoformat(raw_wk)
                notes = (request.POST.get("decision_notes") or "").strip()
                if not notes:
                    raise ValidationError("Escribe una decisión o criterio antes de guardar la revisión semanal.")
                raw_cal = (request.POST.get("calorie_adjustment_kcal") or "").strip()
                raw_cardio = (request.POST.get("cardio_target_minutes") or "").strip()
                cal_adj = int(raw_cal) if raw_cal else None
                cardio_tgt = int(raw_cardio) if raw_cardio else None
                WeeklyCoachReview.objects.update_or_create(
                    athlete=athlete_profile,
                    week_start=wk_date,
                    defaults={
                        "author": request.user,
                        "decision_notes": notes,
                        "calorie_adjustment_kcal": cal_adj,
                        "cardio_target_minutes": cardio_tgt,
                    },
                )
                messages.success(request, f"Revisión de la semana {wk_date:%d/%m/%Y} guardada.")
            elif action == "add_macrocycle_block":
                title = (request.POST.get("title") or "").strip()
                if not title:
                    raise ValidationError("Ingresa un nombre para la fase del macrociclo.")
                phase_type = (request.POST.get("phase_type") or MacrocycleBlock.PhaseType.HYPERTROPHY).strip()
                if phase_type not in MacrocycleBlock.PhaseType.values:
                    raise ValidationError("Tipo de fase inválido.")
                starts_on = date.fromisoformat((request.POST.get("starts_on") or "").strip())
                ends_on = date.fromisoformat((request.POST.get("ends_on") or "").strip())
                if ends_on < starts_on:
                    raise ValidationError("La fecha de fin debe ser posterior o igual a la fecha de inicio.")
                raw_kcal = (request.POST.get("target_calories_kcal") or "").strip()
                linked_plan_id = (request.POST.get("linked_plan_id") or "").strip() or None
                linked_plan = (
                    TrainingPlan.objects.filter(pk=linked_plan_id, athlete=athlete_profile, deleted_at__isnull=True).first()
                    if linked_plan_id
                    else None
                )
                next_pos = MacrocycleBlock.objects.filter(athlete=athlete_profile, deleted_at__isnull=True).count() + 1
                MacrocycleBlock.objects.create(
                    athlete=athlete_profile,
                    created_by=request.user,
                    title=title[:120],
                    phase_type=phase_type,
                    starts_on=starts_on,
                    ends_on=ends_on,
                    linked_plan=linked_plan,
                    target_calories_kcal=int(raw_kcal) if raw_kcal else None,
                    priority_focus=(request.POST.get("priority_focus") or "").strip()[:160],
                    notes=(request.POST.get("notes") or "").strip(),
                    position=next_pos,
                )
                messages.success(request, f"Bloque «{title}» añadido al macrociclo.")
            elif action == "delete_macrocycle_block":
                block = get_object_or_404(
                    MacrocycleBlock,
                    pk=request.POST.get("block_id"),
                    athlete=athlete_profile,
                    deleted_at__isnull=True,
                )
                block.deleted_at = timezone.now()
                block.deleted_by = request.user
                block.save(update_fields=["deleted_at", "deleted_by", "updated_at"])
                messages.success(request, f"Bloque «{block.title}» eliminado del macrociclo.")
        except (ValueError, ValidationError) as exc:
            msg = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Revisa los datos numéricos o fechas ingresadas."
            messages.error(request, msg)
        return redirect(f"{reverse('coaching:athlete_consolidation', args=[athlete_profile.pk])}?weeks={weeks_param}")

    return _render_consolidation(
        request,
        athlete_profile=athlete_profile,
        viewer_is_coach=True,
        perms=perms,
        can_edit_training=can_edit_training,
    )
