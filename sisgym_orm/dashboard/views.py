from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.forms import ProfileActivationForm
from accounts.models import AthleteProfile
from coaching.models import DataAccessGrant, WeeklyCoachReview
from coaching.services import (
    build_athlete_alerts,
    build_athlete_coaching_context,
    build_coach_coaching_context,
    get_athlete_training_profile_data,
)
from measurements.models import MeasurementReading, MeasurementType
from measurements.services import create_body_assessment
from nutrition.models import DailyNutritionLog, NutritionGoal
from training.services import build_coach_dashboard_overview, get_athlete_active_plans_with_sessions
from wellness.models import DailyCheckIn
from wellness.services import record_daily_checkin
from workouts.models import WorkoutSession
from workouts.services import compute_workout_metrics

from .services import available_views
from .analytics import build_progress_summary


@login_required
def home(request):
    views = dict(available_views(request.user))
    if not views:
        request.session.pop("active_view", None)
        return render(
            request,
            "dashboard/no_profile.html",
            {"activation_form": ProfileActivationForm(user=request.user)},
        )
    selected = request.session.get("active_view")
    return redirect(f"dashboard:{selected if selected in views else next(iter(views))}")


@login_required
def panel(request, role):
    if role not in dict(available_views(request.user)):
        return render(request, "dashboard/forbidden.html", status=403)
    request.session["active_view"] = role
    context = {"role": role}
    if role == "athlete":
        athlete_profile = request.user.athlete_profile
        today_date = timezone.localdate()

        if request.method == "POST":
            action = request.POST.get("action")
            try:
                if action == "quick_weight":
                    raw_weight = (request.POST.get("weight_kg") or "").strip()
                    if not raw_weight:
                        raise ValidationError("Ingresa tu peso en kg antes de guardar.")
                    weight_type = MeasurementType.objects.filter(code="weight", is_active=True).first()
                    if weight_type is None:
                        raise ValidationError("No está configurado el tipo de medición de peso.")
                    create_body_assessment(
                        actor=request.user,
                        athlete_profile=athlete_profile,
                        readings_data=[{"measurement_type": weight_type, "value": raw_weight, "unit": "kg"}],
                    )
                    messages.success(request, "Peso del día registrado correctamente.")
                    return redirect("dashboard:athlete")
                elif action == "quick_habits":
                    saved_ci = record_daily_checkin(
                        actor=request.user,
                        athlete_profile=athlete_profile,
                        checkin_date=today_date,
                        sleep_hours=request.POST.get("sleep_hours"),
                        energy_level=request.POST.get("energy_level") or None,
                        cardio_minutes=request.POST.get("cardio_minutes"),
                        cardio_modality=request.POST.get("cardio_modality", ""),
                        steps_count=request.POST.get("steps_count"),
                        posing_minutes=request.POST.get("posing_minutes"),
                        preserve_existing_on_partial=True,
                    )
                    messages.success(request, f"Hábitos y cardio del {saved_ci.date:%d/%m/%Y} guardados.")
                    return redirect("dashboard:athlete")
            except PermissionDenied as exc:
                return render(request, "dashboard/forbidden.html", {"forbidden_reason": str(exc)}, status=403)
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))

        context["progress_summary"] = build_progress_summary(request.user, athlete_profile)
        context.update(build_athlete_coaching_context(request.user))
        context.update(get_athlete_training_profile_data(athlete_profile))
        athlete_plans = get_athlete_active_plans_with_sessions(athlete_profile)
        context["athlete_plans"] = athlete_plans

        today_session_row = None
        today_plan_name = ""
        first_pending_row = None
        first_pending_plan_name = ""
        for entry in athlete_plans:
            plan_name = entry["plan"].name
            for row in entry["sessions"]:
                ps = row["planned_session"]
                if row.get("active_workout"):
                    today_session_row = row
                    today_plan_name = plan_name
                    break
                if ps.scheduled_date == today_date and today_session_row is None:
                    today_session_row = row
                    today_plan_name = plan_name
                if first_pending_row is None and row.get("completed_count", 0) == 0:
                    first_pending_row = row
                    first_pending_plan_name = plan_name
            if today_session_row is not None and today_session_row.get("active_workout"):
                break
        if today_session_row is None and first_pending_row is not None:
            today_session_row = first_pending_row
            today_plan_name = first_pending_plan_name

        today_checkin = DailyCheckIn.objects.filter(athlete=athlete_profile, date=today_date).first()
        latest_weight = (
            MeasurementReading.objects.filter(
                assessment__athlete=athlete_profile,
                measurement_type__code="weight",
            )
            .select_related("assessment")
            .order_by("-assessment__measured_at", "-created_at")
            .first()
        )
        today_nutrition = DailyNutritionLog.objects.filter(athlete=athlete_profile, date=today_date).first()
        active_nutrition_goal = (
            NutritionGoal.objects.filter(athlete=athlete_profile, valid_from__lte=today_date)
            .order_by("-valid_from", "-created_at")
            .first()
        )
        latest_coach_review = (
            WeeklyCoachReview.objects.filter(athlete=athlete_profile)
            .select_related("author")
            .order_by("-week_start", "-updated_at")
            .first()
        )
        context["today_agenda"] = {
            "today_date": today_date,
            "today_session_row": today_session_row,
            "today_plan_name": today_plan_name,
            "today_checkin": today_checkin,
            "latest_weight": latest_weight,
            "today_nutrition": today_nutrition,
            "active_nutrition_goal": active_nutrition_goal,
            "latest_coach_review": latest_coach_review,
        }

        recent = list(
            WorkoutSession.objects.filter(athlete=athlete_profile, deleted_at__isnull=True)
            .prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets")
            .order_by("-started_at")[:5]
        )
        context["recent_workouts"] = recent
        context["recent_workout_cards"] = [{"session": ws, "metrics": compute_workout_metrics(ws)} for ws in recent]
        context["total_completed_workouts"] = WorkoutSession.objects.filter(
            athlete=athlete_profile,
            status=WorkoutSession.Status.COMPLETED,
            deleted_at__isnull=True,
        ).count()
    elif role == "coach":
        context.update(build_coach_coaching_context(request.user))
        context.update(build_coach_dashboard_overview(request.user))
        for row in context.get("coach_athlete_rows", []):
            allowed = (
                set(DataAccessGrant.Category.values)
                if row["is_self"]
                else {g["category"] for g in row["grants_summary"] if g["can_view"]}
            )
            row["alerts"] = build_athlete_alerts(row["athlete_profile"], allowed)
        context["has_athlete_profile"] = AthleteProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    return render(request, f"dashboard/{role}.html", context)


@login_required
@require_POST
def switch_view(request):
    role = request.POST.get("view")
    if role not in dict(available_views(request.user)):
        return render(request, "dashboard/forbidden.html", status=403)
    request.session["active_view"] = role
    return redirect(f"dashboard:{role}")


@require_GET
def service_worker_view(request):
    response = render(request, "sw.js", content_type="application/javascript; charset=utf-8")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response
