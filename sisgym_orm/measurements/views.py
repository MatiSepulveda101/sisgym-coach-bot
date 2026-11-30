from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import AthleteProfile, CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import get_authorized_athletes_for_coach, require_athlete_access

from .forms import BodyAssessmentForm, MeasurementReadingForm, ProgressPhotoForm
from .models import BodyAssessment, MeasurementType, ProgressPhoto
from .services import (
    add_measurement_reading,
    build_assessment_grouped_readings,
    build_athlete_measurements_overview,
    create_body_assessment,
    delete_progress_photo,
    get_athlete_photos_data,
    upload_progress_photo,
)


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


def _require_coach(user):
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Esta sección requiere un perfil de entrenador activo.")


def _handle_create_assessment_post(request, athlete_profile):
    form = BodyAssessmentForm(request.POST)
    if not form.is_valid():
        return form, None

    cleaned = form.cleaned_data
    readings_data = form.extract_readings_data()
    assessment = create_body_assessment(
        actor=request.user,
        athlete_profile=athlete_profile,
        measured_at=cleaned.get("measured_at"),
        instrument=cleaned.get("instrument", ""),
        protocol=cleaned.get("protocol", ""),
        conditions=cleaned.get("conditions", ""),
        notes=cleaned.get("notes", ""),
        readings_data=readings_data,
    )
    return None, assessment


@login_required
@require_http_methods(["GET", "POST"])
def my_measurements_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete = request.user.athlete_profile
    form = None

    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.MEASUREMENTS,
                require_edit=True,
            )
            form, assessment = _handle_create_assessment_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if assessment is not None:
                messages.success(
                    request,
                    "Evaluación corporal registrada correctamente. Puedes agregar tomas repetidas si lo necesitas.",
                )
                return redirect("measurements:assessment_detail", assessment_id=assessment.pk)
            messages.error(request, "Revisa los valores ingresados en la evaluación.")

    overview = build_athlete_measurements_overview(athlete)
    return render(
        request,
        "measurements/my_measurements.html",
        {
            "athlete_profile": athlete,
            "assessment_form": form or BodyAssessmentForm(),
            "can_edit": True,
            "is_coach_view": False,
            **overview,
        },
    )


@login_required
@require_GET
def coach_measurements_list_view(request):
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    query = (request.GET.get("q") or "").strip()

    authorized_qs = (
        get_authorized_athletes_for_coach(request.user, category=DataAccessGrant.Category.MEASUREMENTS)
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
            category=DataAccessGrant.Category.MEASUREMENTS,
            revoked_at__isnull=True,
            can_edit=True,
        ).values_list("relationship__athlete_id", flat=True)
    )

    athlete_rows = []
    for ath in athletes:
        ov = build_athlete_measurements_overview(ath)
        is_self = ath.pk == request.user.pk
        athlete_rows.append(
            {
                "athlete": ath,
                "is_self": is_self,
                "can_edit": is_self or (ath.pk in edit_grants),
                "total_assessments": ov["total_assessments"],
                "latest_assessment": ov["latest_assessment"],
                "latest_weight": ov["latest_weight"],
                "latest_waist": ov["latest_waist"],
            }
        )

    return render(
        request,
        "measurements/coach_list.html",
        {
            "athlete_rows": athlete_rows,
            "search_query": query,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_measurements_view(request, athlete_id):
    athlete = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    try:
        relationship = require_athlete_access(
            request.user,
            athlete,
            DataAccessGrant.Category.MEASUREMENTS,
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
            category=DataAccessGrant.Category.MEASUREMENTS,
            revoked_at__isnull=True,
            can_edit=True,
        ).exists()

    form = None
    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.MEASUREMENTS,
                require_edit=True,
            )
            form, assessment = _handle_create_assessment_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if assessment is not None:
                messages.success(
                    request,
                    f"Evaluación corporal registrada para {athlete}.",
                )
                return redirect("measurements:assessment_detail", assessment_id=assessment.pk)
            messages.error(request, "Revisa los valores ingresados en la evaluación.")

    overview = build_athlete_measurements_overview(athlete)
    return render(
        request,
        "measurements/athlete_measurements.html",
        {
            "athlete_profile": athlete,
            "relationship": relationship,
            "is_self": is_self,
            "can_edit": can_edit,
            "is_coach_view": has_coach_profile or not is_self,
            "assessment_form": form or BodyAssessmentForm(),
            **overview,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def assessment_detail_view(request, assessment_id):
    assessment = get_object_or_404(
        BodyAssessment.objects.select_related("athlete__user", "recorded_by").prefetch_related(
            "readings__measurement_type"
        ),
        pk=assessment_id,
    )
    athlete = assessment.athlete
    try:
        relationship = require_athlete_access(
            request.user,
            athlete,
            DataAccessGrant.Category.MEASUREMENTS,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    if relationship is None:
        can_edit = True
    else:
        can_edit = DataAccessGrant.objects.filter(
            relationship=relationship,
            category=DataAccessGrant.Category.MEASUREMENTS,
            revoked_at__isnull=True,
            can_edit=True,
        ).exists()

    has_coach_profile = CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    is_coach_view = (request.user.pk != athlete.pk) or (
        has_coach_profile and request.session.get("active_view") == "coach"
    )
    if is_coach_view and has_coach_profile:
        request.session["active_view"] = "coach"
    elif request.user.pk == athlete.pk and not is_coach_view:
        request.session["active_view"] = "athlete"

    reading_form = None
    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.MEASUREMENTS,
                require_edit=True,
            )
            reading_form = MeasurementReadingForm(request.POST)
            if reading_form.is_valid():
                cd = reading_form.cleaned_data
                add_measurement_reading(
                    actor=request.user,
                    assessment=assessment,
                    measurement_type=cd["measurement_type"],
                    value=cd["value"],
                    unit=cd.get("unit") or None,
                    side=cd["side"],
                    repetition_index=cd.get("repetition_index"),
                    notes=cd.get("notes", ""),
                )
                messages.success(request, "Lectura corporal agregada al registro histórico.")
                return redirect("measurements:assessment_detail", assessment_id=assessment.pk)
            messages.error(request, "Revisa el tipo, valor y unidad de la lectura.")
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))

    grouped_readings = build_assessment_grouped_readings(assessment)
    active_types = MeasurementType.objects.filter(is_active=True).order_by("display_order", "name")
    measurement_types_meta = {
        str(mt.pk): {
            "unit": mt.canonical_unit,
            "supports_side": mt.supports_side,
            "hint": mt.protocol_hint,
        }
        for mt in active_types
    }
    back_url = (
        reverse("measurements:athlete_measurements", args=[athlete.pk])
        if is_coach_view
        else reverse("measurements:my_measurements")
    )

    return render(
        request,
        "measurements/assessment_detail.html",
        {
            "assessment": assessment,
            "athlete_profile": athlete,
            "grouped_readings": grouped_readings,
            "reading_form": reading_form or MeasurementReadingForm(),
            "measurement_types_meta": measurement_types_meta,
            "can_edit": can_edit,
            "is_coach_view": is_coach_view,
            "back_url": back_url,
        },
    )


def _process_photo_upload_post(request, athlete_profile):
    form = ProgressPhotoForm(request.POST, request.FILES, athlete_profile=athlete_profile)
    if not form.is_valid():
        return form, None
    cd = form.cleaned_data
    photo = upload_progress_photo(
        actor=request.user,
        athlete_profile=athlete_profile,
        uploaded_file=cd["image"],
        view=cd["view"],
        taken_at=cd.get("taken_at"),
        assessment=cd.get("assessment"),
        notes=cd.get("notes", ""),
    )
    return None, photo


@login_required
@require_http_methods(["GET", "POST"])
def my_photos_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete = request.user.athlete_profile
    form = None

    if request.method == "POST":
        try:
            require_athlete_access(request.user, athlete, DataAccessGrant.Category.PHOTOS, require_edit=True)
            form, photo = _process_photo_upload_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if photo is not None:
                messages.success(request, "Foto privada cargada y metadatos EXIF eliminados.")
                return redirect("measurements:my_photos")
            messages.error(request, "Revisa el archivo o datos seleccionados.")

    photos_data = get_athlete_photos_data(athlete)
    return render(
        request,
        "measurements/photos.html",
        {
            "athlete_profile": athlete,
            "photo_form": form or ProgressPhotoForm(athlete_profile=athlete),
            "can_edit": True,
            "is_coach_view": False,
            **photos_data,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_photos_view(request, athlete_id):
    athlete = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    try:
        relationship = require_athlete_access(
            request.user,
            athlete,
            DataAccessGrant.Category.PHOTOS,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    has_coach_profile = CoachProfile.objects.filter(pk=request.user.pk, user__is_active=True).exists()
    if has_coach_profile:
        request.session["active_view"] = "coach"

    can_edit = relationship is None or DataAccessGrant.objects.filter(
        relationship=relationship,
        category=DataAccessGrant.Category.PHOTOS,
        revoked_at__isnull=True,
        can_edit=True,
    ).exists()

    form = None
    if request.method == "POST":
        try:
            require_athlete_access(request.user, athlete, DataAccessGrant.Category.PHOTOS, require_edit=True)
            form, photo = _process_photo_upload_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if photo is not None:
                messages.success(request, f"Foto privada cargada para {athlete}.")
                return redirect("measurements:athlete_photos", athlete_id=athlete.pk)
            messages.error(request, "Revisa el archivo o datos seleccionados.")

    photos_data = get_athlete_photos_data(athlete)
    return render(
        request,
        "measurements/photos.html",
        {
            "athlete_profile": athlete,
            "photo_form": form or ProgressPhotoForm(athlete_profile=athlete),
            "can_edit": can_edit,
            "is_coach_view": has_coach_profile or request.user.pk != athlete.pk,
            **photos_data,
        },
    )


@login_required
@require_GET
def serve_private_photo_view(request, photo_id):
    """Sirve archivos privados de progreso validando permiso vigente en categoría photos en cada descarga."""
    photo = get_object_or_404(ProgressPhoto.objects.select_related("athlete__user"), pk=photo_id)
    try:
        require_athlete_access(
            request.user,
            photo.athlete,
            DataAccessGrant.Category.PHOTOS,
            require_edit=False,
        )
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    abs_path = Path(settings.PRIVATE_MEDIA_ROOT) / photo.relative_path
    if not abs_path.is_file():
        raise Http404("Archivo privado no encontrado.")

    response = HttpResponse(abs_path.read_bytes(), content_type=photo.content_type)
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def delete_photo_view(request, photo_id):
    photo = get_object_or_404(ProgressPhoto.objects.select_related("athlete__user"), pk=photo_id)
    athlete_id = photo.athlete_id
    is_owner = request.user.pk == athlete_id
    try:
        delete_progress_photo(actor=request.user, photo=photo)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))
    messages.success(request, "Foto de progreso eliminada permanentemente.")
    if is_owner and request.session.get("active_view") != "coach":
        return redirect("measurements:my_photos")
    return redirect("measurements:athlete_photos", athlete_id=athlete_id)
