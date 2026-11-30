from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import AthleteProfile, CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import get_authorized_athletes_for_coach, require_athlete_access

from .forms import DailyCheckInForm, DiscomfortReportForm
from .services import build_athlete_wellness_overview, create_discomfort_report, record_daily_checkin


def _resolve_requested_date(request):
    raw = (request.GET.get("date") or request.POST.get("return_date") or "").strip()
    if not raw:
        return timezone.localdate(), False
    try:
        return date.fromisoformat(raw), True
    except ValueError:
        return timezone.localdate(), False


def _initial_checkin_form(selected_date, selected_checkin):
    if selected_checkin is None:
        return DailyCheckInForm(initial={"date": selected_date})
    return DailyCheckInForm(
        initial={
            "date": selected_date,
            "sleep_hours": selected_checkin.sleep_hours,
            "sleep_quality": str(selected_checkin.sleep_quality) if selected_checkin.sleep_quality is not None else "",
            "energy_level": str(selected_checkin.energy_level) if selected_checkin.energy_level is not None else "",
            "stress_level": str(selected_checkin.stress_level) if selected_checkin.stress_level is not None else "",
            "motivation_level": (
                str(selected_checkin.motivation_level) if selected_checkin.motivation_level is not None else ""
            ),
            "cardio_minutes": selected_checkin.cardio_minutes,
            "cardio_modality": selected_checkin.cardio_modality,
            "steps_count": selected_checkin.steps_count,
            "posing_minutes": selected_checkin.posing_minutes,
            "notes": selected_checkin.notes,
        }
    )


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


def _require_coach(user):
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Esta sección requiere un perfil de entrenador activo.")


def _process_wellness_post(request, athlete_profile):
    action = request.POST.get("action")
    checkin_form = None
    discomfort_form = None

    if action == "record_checkin":
        checkin_form = DailyCheckInForm(request.POST)
        if checkin_form.is_valid():
            cd = checkin_form.cleaned_data
            saved = record_daily_checkin(
                actor=request.user,
                athlete_profile=athlete_profile,
                checkin_date=cd["date"],
                sleep_hours=cd.get("sleep_hours"),
                sleep_quality=cd.get("sleep_quality") or None,
                energy_level=cd.get("energy_level") or None,
                stress_level=cd.get("stress_level") or None,
                motivation_level=cd.get("motivation_level") or None,
                cardio_minutes=cd.get("cardio_minutes"),
                cardio_modality=cd.get("cardio_modality", ""),
                steps_count=cd.get("steps_count"),
                posing_minutes=cd.get("posing_minutes"),
                notes=cd.get("notes", ""),
            )
            messages.success(request, f"Check-in de bienestar del {saved.date:%d/%m/%Y} guardado.")
            return True, None, None
        messages.error(request, "Revisa las escalas o horas de sueño ingresadas.")
    elif action == "report_discomfort":
        discomfort_form = DiscomfortReportForm(request.POST, athlete_profile=athlete_profile)
        if discomfort_form.is_valid():
            cd = discomfort_form.cleaned_data
            create_discomfort_report(
                actor=request.user,
                athlete_profile=athlete_profile,
                body_area=cd["body_area"],
                side=cd["side"],
                intensity=cd["intensity"],
                workout_session=cd.get("workout_session"),
                description=cd["description"],
            )
            messages.success(request, "Reporte de molestia registrado en tu historial.")
            return True, None, None
        messages.error(request, "Revisa los datos del reporte de molestia.")

    return False, checkin_form, discomfort_form


@login_required
@require_http_methods(["GET", "POST"])
def my_wellness_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete = request.user.athlete_profile
    selected_date, has_explicit_date = _resolve_requested_date(request)
    checkin_form = None
    discomfort_form = None

    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.WELLNESS,
                require_edit=True,
            )
            redirect_now, checkin_form, discomfort_form = _process_wellness_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if redirect_now:
                if has_explicit_date:
                    return redirect(f"{reverse('wellness:my_wellness')}?date={selected_date.isoformat()}")
                return redirect("wellness:my_wellness")

    overview = build_athlete_wellness_overview(athlete, reference_date=selected_date)
    return render(
        request,
        "wellness/my_wellness.html",
        {
            "athlete_profile": athlete,
            "checkin_form": checkin_form or _initial_checkin_form(selected_date, overview["selected_checkin"]),
            "discomfort_form": discomfort_form or DiscomfortReportForm(athlete_profile=athlete),
            "can_edit": True,
            "is_coach_view": False,
            **overview,
        },
    )


@login_required
@require_GET
def coach_wellness_list_view(request):
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    query = (request.GET.get("q") or "").strip()

    authorized_qs = (
        get_authorized_athletes_for_coach(request.user, category=DataAccessGrant.Category.WELLNESS)
        .select_related("user")
        .order_by("user__first_name", "user__last_name", "user__email")
    )
    if query:
        authorized_qs = authorized_qs.filter(
            Q(user__email__icontains=query)
            | Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
        )

    athletes = list(authorized_qs)
    edit_grants = set(
        DataAccessGrant.objects.filter(
            relationship__coach_id=request.user.pk,
            relationship__status="active",
            relationship__ended_at__isnull=True,
            category=DataAccessGrant.Category.WELLNESS,
            revoked_at__isnull=True,
            can_edit=True,
        ).values_list("relationship__athlete_id", flat=True)
    )

    athlete_rows = []
    for ath in athletes:
        ov = build_athlete_wellness_overview(ath)
        is_self = ath.pk == request.user.pk
        athlete_rows.append(
            {
                "athlete": ath,
                "is_self": is_self,
                "can_edit": is_self or (ath.pk in edit_grants),
                "latest_checkin": ov["latest_checkin"],
                "avg_sleep_hours_7d": ov["avg_sleep_hours_7d"],
                "avg_stress_7d": ov["avg_stress_7d"],
                "recent_discomfort_count": ov["recent_discomfort_count"],
            }
        )

    return render(
        request,
        "wellness/coach_list.html",
        {
            "athlete_rows": athlete_rows,
            "search_query": query,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_wellness_view(request, athlete_id):
    athlete = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    try:
        relationship = require_athlete_access(
            request.user,
            athlete,
            DataAccessGrant.Category.WELLNESS,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    is_self = request.user.pk == athlete.pk
    has_coach_profile = CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    if has_coach_profile:
        request.session["active_view"] = "coach"

    if relationship is None:
        can_edit = True
    else:
        can_edit = DataAccessGrant.objects.filter(
            relationship=relationship,
            category=DataAccessGrant.Category.WELLNESS,
            revoked_at__isnull=True,
            can_edit=True,
        ).exists()

    selected_date, has_explicit_date = _resolve_requested_date(request)
    checkin_form = None
    discomfort_form = None
    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.WELLNESS,
                require_edit=True,
            )
            redirect_now, checkin_form, discomfort_form = _process_wellness_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if redirect_now:
                if has_explicit_date:
                    return redirect(f"{reverse('wellness:athlete_wellness', args=[athlete.pk])}?date={selected_date.isoformat()}")
                return redirect("wellness:athlete_wellness", athlete_id=athlete.pk)

    overview = build_athlete_wellness_overview(athlete, reference_date=selected_date)
    return render(
        request,
        "wellness/athlete_wellness.html",
        {
            "athlete_profile": athlete,
            "relationship": relationship,
            "is_self": is_self,
            "can_edit": can_edit,
            "is_coach_view": has_coach_profile or not is_self,
            "checkin_form": checkin_form or _initial_checkin_form(selected_date, overview["selected_checkin"]),
            "discomfort_form": discomfort_form or DiscomfortReportForm(athlete_profile=athlete),
            **overview,
        },
    )
