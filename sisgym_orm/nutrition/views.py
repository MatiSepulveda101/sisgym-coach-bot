from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import AthleteProfile, CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import get_authorized_athletes_for_coach, require_athlete_access

from .forms import (
    DailyNutritionLogForm,
    FoodCreateForm,
    MealItemQuickForm,
    NutritionGoalForm,
    PlannedMealCreateForm,
)
from .models import Food, PlannedMeal
from .services import (
    add_item_to_planned_meal,
    add_meal_with_item,
    build_athlete_nutrition_overview,
    create_food,
    create_nutrition_goal,
    create_planned_meal,
    deactivate_planned_meal,
    ensure_default_foods,
    increment_daily_water,
    record_daily_nutrition_log,
    toggle_planned_meal_for_date,
)


def _resolve_requested_date(request):
    raw = (request.GET.get("date") or request.POST.get("return_date") or "").strip()
    if not raw:
        return timezone.localdate(), False
    try:
        return date.fromisoformat(raw), True
    except ValueError:
        return timezone.localdate(), False


def _forbidden(request, message=None):
    return render(request, "dashboard/forbidden.html", {"forbidden_reason": message}, status=403)


def _require_coach(user):
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Esta sección requiere un perfil de entrenador activo.")


def _process_nutrition_post(request, athlete_profile):
    """Procesa creación de objetivo, plan de comidas, registro por comida/hora, agua o catálogo."""
    action = request.POST.get("action")
    goal_form = None
    log_form = None
    meal_item_form = None
    food_form = None
    planned_meal_form = None

    if action == "create_goal":
        goal_form = NutritionGoalForm(request.POST)
        if goal_form.is_valid():
            cd = goal_form.cleaned_data
            create_nutrition_goal(
                actor=request.user,
                athlete_profile=athlete_profile,
                valid_from=cd["valid_from"],
                valid_to=cd.get("valid_to"),
                calories_kcal=cd.get("calories_kcal"),
                protein_g=cd["protein_g"],
                carbohydrate_g=cd["carbohydrate_g"],
                fat_g=cd["fat_g"],
                notes=cd.get("notes", ""),
            )
            messages.success(request, "Objetivo nutricional guardado. El historial previo se conservó intacto.")
            return {"redirect": True}
        messages.error(request, "Revisa las fechas y cantidades del objetivo nutricional.")
    elif action == "record_log":
        log_form = DailyNutritionLogForm(request.POST)
        if log_form.is_valid():
            cd = log_form.cleaned_data
            saved = record_daily_nutrition_log(
                actor=request.user,
                athlete_profile=athlete_profile,
                log_date=cd["date"],
                calories_kcal=cd.get("calories_kcal"),
                protein_g=cd.get("protein_g"),
                carbohydrate_g=cd.get("carbohydrate_g"),
                fat_g=cd.get("fat_g"),
                water_ml=cd.get("water_ml"),
                notes=cd.get("notes", ""),
            )
            messages.success(request, f"Registro nutricional del {saved.date:%d/%m/%Y} guardado.")
            return {"redirect": True}
        messages.error(request, "Revisa los valores ingresados en el registro diario.")
    elif action == "add_meal_item":
        meal_item_form = MealItemQuickForm(request.POST)
        if meal_item_form.is_valid():
            cd = meal_item_form.cleaned_data
            item = add_meal_with_item(
                actor=request.user,
                athlete_profile=athlete_profile,
                log_date=cd["date"],
                meal_type=cd["meal_type"],
                food=cd["food"],
                quantity=cd["quantity"],
                eaten_at=cd.get("eaten_at"),
                notes=cd.get("notes", ""),
                title=cd.get("title", ""),
                meal_id=cd.get("meal_id"),
            )
            messages.success(
                request,
                f"Agregado {item.snapshot_food_name} ({item.snapshot_calories_kcal} kcal). Total del día actualizado.",
            )
            return {"redirect": True}
        messages.error(request, "Revisa el alimento, hora y cantidad ingresada.")
    elif action == "create_planned_meal":
        planned_meal_form = PlannedMealCreateForm(request.POST)
        if planned_meal_form.is_valid():
            cd = planned_meal_form.cleaned_data
            pm = create_planned_meal(
                actor=request.user,
                athlete_profile=athlete_profile,
                title=cd["title"],
                meal_type=cd["meal_type"],
                suggested_time=cd.get("suggested_time"),
                notes=cd.get("notes", ""),
                initial_food=cd.get("food"),
                initial_quantity=cd.get("quantity") if cd.get("food") else None,
            )
            messages.success(request, f"Comida pautada «{pm.title}» agregada al plan alimentario.")
            return {"redirect": True}
        messages.error(request, "Revisa los datos de la comida pautada.")
    elif action == "add_planned_meal_item":
        pm = get_object_or_404(PlannedMeal, pk=request.POST.get("planned_meal_id"), athlete=athlete_profile)
        food = get_object_or_404(Food, pk=request.POST.get("food"), is_active=True)
        add_item_to_planned_meal(
            actor=request.user,
            planned_meal=pm,
            food=food,
            quantity=request.POST.get("quantity"),
        )
        messages.success(request, f"Alimento «{food.name}» sumado a «{pm.title}».")
        return {"redirect": True}
    elif action == "deactivate_planned_meal":
        pm = get_object_or_404(PlannedMeal, pk=request.POST.get("planned_meal_id"), athlete=athlete_profile)
        deactivate_planned_meal(actor=request.user, planned_meal=pm)
        messages.success(request, f"Se quitó «{pm.title}» del plan alimentario vigente.")
        return {"redirect": True}
    elif action == "toggle_planned_meal":
        pm = get_object_or_404(PlannedMeal, pk=request.POST.get("planned_meal_id"), athlete=athlete_profile)
        log_date_raw = (request.POST.get("date") or "").strip()
        resolved_d = date.fromisoformat(log_date_raw) if log_date_raw else None
        eaten_at_val = forms.TimeField(required=False).clean(request.POST.get("eaten_at") or None)
        checked, _ = toggle_planned_meal_for_date(
            actor=request.user,
            athlete_profile=athlete_profile,
            planned_meal=pm,
            log_date=resolved_d,
            eaten_at=eaten_at_val,
        )
        messages.success(
            request,
            f"«{pm.title}» marcada como cumplida." if checked else f"Se desmarcó «{pm.title}» en este día.",
        )
        return {"redirect": True}
    elif action == "add_water":
        delta_ml = request.POST.get("delta_ml", 250)
        log_date_raw = request.POST.get("date")
        resolved_d = None
        if log_date_raw:
            try:
                resolved_d = date.fromisoformat(log_date_raw)
            except ValueError:
                resolved_d = None
        saved_log = increment_daily_water(
            actor=request.user,
            athlete_profile=athlete_profile,
            log_date=resolved_d,
            delta_ml=delta_ml,
        )
        messages.success(request, f"Agua del {saved_log.date:%d/%m/%Y} actualizada ({saved_log.water_ml} ml).")
        return {"redirect": True}
    elif action == "create_food":
        food_form = FoodCreateForm(request.POST)
        if food_form.is_valid():
            cd = food_form.cleaned_data
            created_food = create_food(
                actor=request.user,
                name=cd["name"],
                barcode=cd.get("barcode"),
                brand=cd.get("brand", ""),
                reference_quantity=cd["reference_quantity"],
                reference_unit=cd["reference_unit"],
                calories_kcal=cd["calories_kcal"],
                protein_g=cd["protein_g"],
                carbohydrate_g=cd["carbohydrate_g"],
                fat_g=cd["fat_g"],
                fiber_g=cd.get("fiber_g"),
            )
            messages.success(request, f"Alimento «{created_food.name}» agregado al catálogo.")
            return {"redirect": True}
        messages.error(request, "Revisa los datos del nuevo alimento.")
    elif action == "delete_meal":
        from .models import Meal
        from .services import soft_delete_meal

        meal = get_object_or_404(Meal, pk=request.POST.get("meal_id"), daily_log__athlete=athlete_profile, deleted_at__isnull=True)
        soft_delete_meal(actor=request.user, meal=meal)
        messages.success(request, f"Comida «{meal.display_title}» eliminada.")
        return {"redirect": True}

    return {
        "redirect": False,
        "goal_form": goal_form,
        "log_form": log_form,
        "meal_item_form": meal_item_form,
        "food_form": food_form,
        "planned_meal_form": planned_meal_form,
    }


@login_required
@require_http_methods(["GET", "POST"])
def my_nutrition_view(request):
    if not hasattr(request.user, "athlete_profile"):
        return _forbidden(request, "Esta sección requiere contar con un perfil de atleta activo.")

    request.session["active_view"] = "athlete"
    athlete = request.user.athlete_profile
    ensure_default_foods(request.user)
    selected_date, has_explicit_date = _resolve_requested_date(request)
    post_state = {}

    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.NUTRITION,
                require_edit=True,
            )
            post_state = _process_nutrition_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if post_state.get("redirect"):
                if has_explicit_date:
                    return redirect(f"{reverse('nutrition:my_nutrition')}?date={selected_date.isoformat()}")
                return redirect("nutrition:my_nutrition")

    overview = build_athlete_nutrition_overview(athlete, reference_date=selected_date)
    day_log = overview["day_summary"]["log"]
    return render(
        request,
        "nutrition/my_nutrition.html",
        {
            "athlete_profile": athlete,
            "goal_form": post_state.get("goal_form") or NutritionGoalForm(),
            "log_form": post_state.get("log_form")
            or DailyNutritionLogForm(
                initial={
                    "date": selected_date,
                    "calories_kcal": day_log.calories_kcal if day_log else None,
                    "protein_g": day_log.protein_g if day_log else None,
                    "carbohydrate_g": day_log.carbohydrate_g if day_log else None,
                    "fat_g": day_log.fat_g if day_log else None,
                    "water_ml": day_log.water_ml if day_log else None,
                    "notes": day_log.notes if day_log else "",
                }
            ),
            "meal_item_form": post_state.get("meal_item_form") or MealItemQuickForm(initial={"date": selected_date}),
            "food_form": post_state.get("food_form") or FoodCreateForm(),
            "planned_meal_form": post_state.get("planned_meal_form") or PlannedMealCreateForm(),
            "can_edit": True,
            "is_coach_view": False,
            **overview,
        },
    )


@login_required
@require_GET
def coach_nutrition_list_view(request):
    try:
        _require_coach(request.user)
    except PermissionDenied as exc:
        return _forbidden(request, str(exc))

    request.session["active_view"] = "coach"
    query = (request.GET.get("q") or "").strip()

    authorized_qs = (
        get_authorized_athletes_for_coach(request.user, category=DataAccessGrant.Category.NUTRITION)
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
            category=DataAccessGrant.Category.NUTRITION,
            revoked_at__isnull=True,
            can_edit=True,
        ).values_list("relationship__athlete_id", flat=True)
    )

    athlete_rows = []
    for ath in athletes:
        ov = build_athlete_nutrition_overview(ath)
        is_self = ath.pk == request.user.pk
        athlete_rows.append(
            {
                "athlete": ath,
                "is_self": is_self,
                "can_edit": is_self or (ath.pk in edit_grants),
                "current_goal": ov["current_goal"],
                "latest_log": ov["latest_log"],
                "total_logs": ov["total_logs"],
                "avg_kcal_7d": ov["avg_kcal_7d"],
            }
        )

    return render(
        request,
        "nutrition/coach_list.html",
        {
            "athlete_rows": athlete_rows,
            "search_query": query,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def athlete_nutrition_view(request, athlete_id):
    athlete = get_object_or_404(AthleteProfile.objects.select_related("user"), pk=athlete_id)
    try:
        relationship = require_athlete_access(
            request.user,
            athlete,
            DataAccessGrant.Category.NUTRITION,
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
            category=DataAccessGrant.Category.NUTRITION,
            revoked_at__isnull=True,
            can_edit=True,
        ).exists()

    ensure_default_foods(request.user)
    selected_date, has_explicit_date = _resolve_requested_date(request)
    post_state = {}
    if request.method == "POST":
        try:
            require_athlete_access(
                request.user,
                athlete,
                DataAccessGrant.Category.NUTRITION,
                require_edit=True,
            )
            post_state = _process_nutrition_post(request, athlete)
        except PermissionDenied as exc:
            return _forbidden(request, str(exc))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if post_state.get("redirect"):
                if has_explicit_date:
                    return redirect(f"{reverse('nutrition:athlete_nutrition', args=[athlete.pk])}?date={selected_date.isoformat()}")
                return redirect("nutrition:athlete_nutrition", athlete_id=athlete.pk)

    overview = build_athlete_nutrition_overview(athlete, reference_date=selected_date)
    day_log = overview["day_summary"]["log"]
    return render(
        request,
        "nutrition/athlete_nutrition.html",
        {
            "athlete_profile": athlete,
            "relationship": relationship,
            "is_self": is_self,
            "can_edit": can_edit,
            "is_coach_view": has_coach_profile or not is_self,
            "goal_form": post_state.get("goal_form") or NutritionGoalForm(),
            "log_form": post_state.get("log_form")
            or DailyNutritionLogForm(
                initial={
                    "date": selected_date,
                    "calories_kcal": day_log.calories_kcal if day_log else None,
                    "protein_g": day_log.protein_g if day_log else None,
                    "carbohydrate_g": day_log.carbohydrate_g if day_log else None,
                    "fat_g": day_log.fat_g if day_log else None,
                    "water_ml": day_log.water_ml if day_log else None,
                    "notes": day_log.notes if day_log else "",
                }
            ),
            "meal_item_form": post_state.get("meal_item_form") or MealItemQuickForm(initial={"date": selected_date}),
            "food_form": post_state.get("food_form") or FoodCreateForm(),
            "planned_meal_form": post_state.get("planned_meal_form") or PlannedMealCreateForm(),
            **overview,
        },
    )


@login_required
@require_GET
def food_picker_api_view(request):
    """Endpoint JSON paginado compatible con DataTables server-side para buscar alimentos por nombre, marca o código."""
    if not getattr(request.user, "is_active", False):
        return JsonResponse({"detail": "Cuenta inactiva."}, status=403)

    base_qs = Food.objects.filter(is_active=True)
    records_total = base_qs.count()

    scope = (request.GET.get("scope") or "all").strip()
    qs = base_qs
    if scope == "chile":
        qs = qs.filter(Q(barcode__startswith="780") | Q(barcode__isnull=True))
    elif scope == "barcode":
        qs = qs.exclude(barcode__isnull=True)
    elif scope == "basic":
        qs = qs.filter(barcode__isnull=True)

    search_val = (request.GET.get("search[value]") or request.GET.get("q") or "").strip()
    if search_val:
        qs = qs.filter(
            Q(name__icontains=search_val)
            | Q(brand__icontains=search_val)
            | Q(barcode__icontains=search_val)
        )

    records_filtered = qs.count()

    try:
        draw = int(request.GET.get("draw") or 1)
    except (TypeError, ValueError):
        draw = 1
    try:
        start = max(0, int(request.GET.get("start") or 0))
    except (TypeError, ValueError):
        start = 0
    try:
        length = min(max(10, int(request.GET.get("length") or 15)), 50)
    except (TypeError, ValueError):
        length = 15

    # Orden por columna de DataTables o prioridad por defecto (básicos + Chile 780 + resto)
    order_col_idx = request.GET.get("order[0][column]")
    order_dir = "-" if request.GET.get("order[0][dir]") == "desc" else ""
    col_map = {
        "0": "name",
        "1": "barcode",
        "2": "calories_kcal",
        "3": "protein_g",
        "4": "carbohydrate_g",
        "5": "fat_g",
    }
    if order_col_idx in col_map:
        qs = qs.order_by(f"{order_dir}{col_map[order_col_idx]}", "name")
    else:
        qs = qs.annotate(
            cl_priority=Case(
                When(barcode__isnull=True, then=Value(0)),
                When(barcode__startswith="780", then=Value(1)),
                default=Value(2),
                output_field=IntegerField(),
            )
        ).order_by("cl_priority", "name")

    items = list(qs[start : start + length])
    data = [
        {
            "id": str(f.pk),
            "name": f.name,
            "brand": f.brand,
            "barcode": f.barcode or "",
            "reference_unit_display": f.get_reference_unit_display(),
            "input_unit_hint": f.input_unit_hint,
            "calories_kcal": f"{f.calories_kcal:.0f}",
            "protein_g": f"{f.protein_g:.1f}",
            "carbohydrate_g": f"{f.carbohydrate_g:.1f}",
            "fat_g": f"{f.fat_g:.1f}",
            "label": f"{f.name} ({f.get_reference_unit_display()})",
        }
        for f in items
    ]
    return JsonResponse(
        {
            "draw": draw,
            "recordsTotal": records_total,
            "recordsFiltered": records_filtered,
            "data": data,
        }
    )
