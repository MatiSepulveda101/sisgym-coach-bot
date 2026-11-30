from urllib.parse import urlencode
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import User

from .forms import ExerciseForm
from .models import Equipment, Exercise, MuscleGroup
from .services import (
    can_create_exercises,
    can_edit_exercise,
    can_view_exercise,
    create_or_update_exercise,
    get_visible_exercises_for_user,
)


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


@login_required
@require_GET
def catalog_view(request):
    if not can_create_exercises(request.user):
        return _forbidden(request, "El catálogo completo de ejercicios está disponible para entrenadores.")

    if not request.user.is_staff:
        request.session["active_view"] = "coach"

    muscle_group_id = request.GET.get("muscle_group") or ""
    equipment_id = request.GET.get("equipment") or ""
    tracking_type = request.GET.get("tracking_type") or ""
    movement_pattern = request.GET.get("movement_pattern") or ""
    search_query = request.GET.get("q") or ""

    exercises_qs = get_visible_exercises_for_user(
        request.user,
        muscle_group_id=muscle_group_id or None,
        equipment_id=equipment_id or None,
        tracking_type=tracking_type or None,
        movement_pattern=movement_pattern or None,
        search_query=search_query,
    )
    paginator = Paginator(exercises_qs, 60)
    page_obj = paginator.get_page(request.GET.get("page"))
    filter_params = {}
    for k, v in (
        ("q", search_query),
        ("muscle_group", muscle_group_id),
        ("equipment", equipment_id),
        ("movement_pattern", movement_pattern),
        ("tracking_type", tracking_type),
    ):
        if v:
            filter_params[k] = v

    return render(
        request,
        "exercises/catalog.html",
        {
            "exercises": page_obj,
            "page_obj": page_obj,
            "total_count": paginator.count,
            "filter_qs": urlencode(filter_params),
            "can_create": can_create_exercises(request.user),
            "muscle_groups": MuscleGroup.objects.filter(is_active=True),
            "equipments": Equipment.objects.filter(is_active=True),
            "tracking_choices": Exercise.TrackingType.choices,
            "pattern_choices": Exercise.MovementPattern.choices,
            "filters": {
                "muscle_group": muscle_group_id,
                "equipment": equipment_id,
                "tracking_type": tracking_type,
                "movement_pattern": movement_pattern,
                "q": search_query,
            },
        },
    )


@login_required
@require_GET
def detail_view(request, exercise_id):
    if not can_create_exercises(request.user):
        return _forbidden(request, "La ficha completa del catálogo está disponible para entrenadores.")

    exercise = get_object_or_404(
        Exercise.objects.select_related("primary_muscle_group", "parent_variant", "created_by").prefetch_related(
            "secondary_muscle_links__muscle_group",
            "equipment_links__equipment",
            "variants",
        ),
        pk=exercise_id,
    )
    if not can_view_exercise(request.user, exercise):
        return _forbidden(request, "No tienes acceso a este ejercicio.")

    visible_variants = [v for v in exercise.variants.all() if can_view_exercise(request.user, v)]
    return render(
        request,
        "exercises/detail.html",
        {
            "exercise": exercise,
            "can_edit": can_edit_exercise(request.user, exercise),
            "can_create_variant": can_create_exercises(request.user),
            "visible_variants": visible_variants,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def create_or_edit_view(request, exercise_id=None):
    instance = None
    if exercise_id is not None:
        instance = get_object_or_404(Exercise, pk=exercise_id)
        if not can_edit_exercise(request.user, instance):
            return _forbidden(request, "Solo el entrenador creador o un administrador puede editar este ejercicio.")
    elif not can_create_exercises(request.user):
        return _forbidden(request, "Solo los entrenadores o administradores activos pueden crear ejercicios.")

    visible_exercises = get_visible_exercises_for_user(request.user)

    initial = None
    if request.method == "GET":
        if instance is not None:
            initial = {
                "name": instance.name,
                "parent_variant": instance.parent_variant_id,
                "primary_muscle_group": instance.primary_muscle_group_id,
                "secondary_muscle_groups": list(instance.secondary_muscle_groups.values_list("pk", flat=True)),
                "equipment": list(instance.equipment.values_list("pk", flat=True)),
                "tracking_type": instance.tracking_type,
                "load_type": instance.load_type,
                "movement_pattern": instance.movement_pattern,
                "mechanic_type": instance.mechanic_type,
                "force_type": instance.force_type,
                "difficulty_level": instance.difficulty_level,
                "is_unilateral": instance.is_unilateral,
                "default_grip": instance.default_grip,
                "default_stance": instance.default_stance,
                "recommended_tempo": instance.recommended_tempo,
                "load_convention_note": instance.load_convention_note,
                "description": instance.description,
                "setup_instructions": instance.setup_instructions,
                "instructions": instance.instructions,
                "coaching_cues": instance.coaching_cues,
                "common_mistakes": instance.common_mistakes,
                "safety_notes": instance.safety_notes,
                "video_url": instance.video_url,
                "visibility": instance.visibility,
            }
        else:
            parent_id = request.GET.get("parent")
            if parent_id:
                parent_ex = Exercise.objects.filter(pk=parent_id).first()
                if parent_ex and can_view_exercise(request.user, parent_ex):
                    initial = {
                        "parent_variant": parent_ex.pk,
                        "primary_muscle_group": parent_ex.primary_muscle_group_id,
                        "tracking_type": parent_ex.tracking_type,
                        "load_type": parent_ex.load_type,
                        "movement_pattern": parent_ex.movement_pattern,
                        "mechanic_type": parent_ex.mechanic_type,
                        "force_type": parent_ex.force_type,
                        "is_unilateral": parent_ex.is_unilateral,
                    }

    form = ExerciseForm(
        request.POST or None,
        initial=initial,
        user=request.user,
        visible_exercises=visible_exercises,
        instance=instance,
    )

    if request.method == "POST" and form.is_valid():
        cleaned = form.cleaned_data
        try:
            exercise = create_or_update_exercise(
                actor=request.user,
                instance=instance,
                data=cleaned,
                secondary_muscles=cleaned["secondary_muscle_groups"],
                equipment_items=cleaned["equipment"],
            )
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            for msg in exc.messages:
                form.add_error(None, msg)
        else:
            messages.success(request, "Ejercicio guardado correctamente en el catálogo.")
            return redirect("exercises:detail", exercise_id=exercise.pk)

    return render(
        request,
        "exercises/form.html",
        {"form": form, "instance": instance},
    )


def _safe_uuid_param(raw):
    val = (raw or "").strip()
    if not val:
        return None
    try:
        return str(uuid.UUID(val))
    except (ValueError, TypeError):
        return None


@login_required
@require_GET
def picker_api_view(request):
    """Endpoint JSON paginado y filtrable para el modal selector de ejercicios."""
    if not User.objects.filter(pk=request.user.pk, is_active=True).exists():
        return JsonResponse({"detail": "Cuenta inactiva."}, status=403)

    q = (request.GET.get("q") or "").strip()
    muscle_group_id = _safe_uuid_param(request.GET.get("muscle_group"))
    equipment_id = _safe_uuid_param(request.GET.get("equipment"))
    movement_pattern = (request.GET.get("movement_pattern") or "").strip()
    if movement_pattern not in Exercise.MovementPattern.values:
        movement_pattern = ""
    tracking_type = (request.GET.get("tracking_type") or "").strip()
    if tracking_type not in Exercise.TrackingType.values:
        tracking_type = ""

    try:
        limit = int(request.GET.get("limit") or 80)
    except (TypeError, ValueError):
        limit = 80
    limit = min(max(1, limit), 150)

    qs = get_visible_exercises_for_user(
        request.user,
        muscle_group_id=muscle_group_id,
        equipment_id=equipment_id,
        tracking_type=tracking_type or None,
        movement_pattern=movement_pattern or None,
        search_query=q,
    )
    ordered_qs = qs.annotate(
        starts_with_digit=Case(
            When(name__regex=r"^[0-9]", then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )
    ).order_by("starts_with_digit", "name")

    total_count = ordered_qs.count()
    items = list(ordered_qs[:limit])
    results = [
        {
            "id": str(ex.pk),
            "name": ex.name,
            "muscle": ex.primary_muscle_group.name,
            "muscle_id": str(ex.primary_muscle_group_id),
            "equipment": ", ".join(link.equipment.name for link in ex.equipment_links.all()),
            "pattern": ex.get_movement_pattern_display(),
            "tracking_type": ex.tracking_type,
            "tracking_label": ex.get_tracking_type_display(),
            "load_type": ex.load_type,
            "recommended_tempo": ex.recommended_tempo,
            "is_unilateral": ex.is_unilateral,
            "video_url": ex.video_url,
        }
        for ex in items
    ]

    payload = {"total_count": total_count, "results": results}
    if request.GET.get("include_meta") == "1":
        payload["muscle_groups"] = [
            {"id": str(mg.pk), "name": mg.name, "code": mg.code}
            for mg in MuscleGroup.objects.filter(is_active=True)
        ]
        payload["equipments"] = [
            {"id": str(eq.pk), "name": eq.name, "code": eq.code}
            for eq in Equipment.objects.filter(is_active=True)
        ]
        payload["patterns"] = [{"value": val, "label": lbl} for val, lbl in Exercise.MovementPattern.choices]
        payload["tracking_types"] = [{"value": val, "label": lbl} for val, lbl in Exercise.TrackingType.choices]

    return JsonResponse(payload)
