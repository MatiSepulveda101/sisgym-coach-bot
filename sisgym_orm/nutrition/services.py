from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from coaching.models import DataAccessGrant
from coaching.services import require_athlete_access
from measurements.services import build_svg_trend_chart

from .models import (
    DailyNutritionLog,
    Food,
    Meal,
    MealItem,
    MealType,
    NutritionGoal,
    NutritionSource,
    PlannedMeal,
    PlannedMealItem,
    RecordingMode,
    ReferenceUnit,
)

ATWATER_METHOD_CODE = "atwater_4_4_9_v1"


def _parse_non_negative_decimal(value, *, required=False, scale="0.001", field_label="Valor"):
    if value is None or str(value).strip() == "":
        if required:
            raise ValidationError(f"{field_label} es obligatorio.")
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{field_label} debe ser un número válido.")
    if not dec.is_finite() or dec < 0:
        raise ValidationError(f"{field_label} no puede ser negativo.")
    return dec.quantize(Decimal(scale), rounding=ROUND_HALF_UP)


def _parse_non_negative_int(value, *, field_label="Valor"):
    if value is None or str(value).strip() == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field_label} debe ser un número entero válido.")
    if parsed < 0:
        raise ValidationError(f"{field_label} no puede ser negativo.")
    return parsed


def create_nutrition_goal(
    *,
    actor,
    athlete_profile,
    valid_from=None,
    valid_to=None,
    calories_kcal=None,
    protein_g,
    carbohydrate_g,
    fat_g,
    notes="",
    auto_close_open_goal=True,
):
    """Crea un objetivo nutricional cerrando el vigente anterior y validando no solapamiento."""
    resolved_from = valid_from or timezone.localdate()
    if valid_to is not None and valid_to < resolved_from:
        raise ValidationError("La fecha de fin de vigencia no puede ser anterior al inicio.")

    clean_prot = _parse_non_negative_decimal(protein_g, required=True, scale="0.001", field_label="Proteínas objetivo")
    clean_carb = _parse_non_negative_decimal(
        carbohydrate_g, required=True, scale="0.001", field_label="Carbohidratos objetivo"
    )
    clean_fat = _parse_non_negative_decimal(fat_g, required=True, scale="0.001", field_label="Grasas objetivo")
    clean_kcal = _parse_non_negative_decimal(
        calories_kcal, required=False, scale="0.01", field_label="Calorías objetivo"
    )

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.NUTRITION,
            require_edit=True,
            lock=True,
        )

        existing_goals = list(
            NutritionGoal.objects.select_for_update()
            .filter(athlete=athlete_profile)
            .order_by("valid_from", "created_at")
        )

        if auto_close_open_goal:
            for prev in existing_goals:
                if prev.valid_to is None and prev.valid_from < resolved_from:
                    prev.valid_to = resolved_from - timedelta(days=1)
                    prev.save(update_fields=["valid_to"])

        new_end = valid_to or date.max
        for existing in existing_goals:
            ex_end = existing.valid_to or date.max
            if existing.valid_from <= new_end and ex_end >= resolved_from:
                raise ValidationError(
                    "Ya existe un objetivo nutricional con vigencia superpuesta en esas fechas. "
                    "Ajusta las fechas o cierra la vigencia previa."
                )

        return NutritionGoal.objects.create(
            athlete=athlete_profile,
            valid_from=resolved_from,
            valid_to=valid_to,
            calories_kcal=clean_kcal,
            protein_g=clean_prot,
            carbohydrate_g=clean_carb,
            fat_g=clean_fat,
            created_by=actor,
            notes=(notes or "").strip(),
        )


def record_daily_nutrition_log(
    *,
    actor,
    athlete_profile,
    log_date=None,
    calories_kcal=None,
    protein_g=None,
    carbohydrate_g=None,
    fat_g=None,
    water_ml=None,
    notes="",
    recording_mode=RecordingMode.DAILY_TOTAL,
):
    """Registra o actualiza de forma idempotente el total diario preservando NULL en ausencias."""
    if recording_mode != RecordingMode.DAILY_TOTAL:
        raise ValidationError("Para registrar alimentos por comida utiliza el panel de comidas del día.")

    resolved_date = log_date or timezone.localdate()
    clean_kcal = _parse_non_negative_decimal(calories_kcal, required=False, scale="0.01", field_label="Calorías")
    clean_prot = _parse_non_negative_decimal(protein_g, required=False, scale="0.001", field_label="Proteínas")
    clean_carb = _parse_non_negative_decimal(carbohydrate_g, required=False, scale="0.001", field_label="Carbohidratos")
    clean_fat = _parse_non_negative_decimal(fat_g, required=False, scale="0.001", field_label="Grasas")
    clean_water = _parse_non_negative_int(water_ml, field_label="Agua (ml)")
    clean_notes = (notes or "").strip()

    if all(v is None for v in (clean_kcal, clean_prot, clean_carb, clean_fat, clean_water)) and not clean_notes:
        raise ValidationError("Ingresa al menos un dato nutricional (calorías, macros, agua o notas).")

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.NUTRITION,
            require_edit=True,
            lock=True,
        )
        resolved_source = (
            NutritionSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else NutritionSource.COACH_MANUAL
        )

        existing = (
            DailyNutritionLog.objects.select_for_update()
            .filter(athlete=athlete_profile, date=resolved_date)
            .first()
        )
        if existing is not None:
            if existing.meals.exists():
                raise ValidationError(
                    "Esta fecha ya tiene comidas registradas. Agrega o ajusta alimentos en el registro del día."
                )
            existing.recording_mode = RecordingMode.DAILY_TOTAL
            existing.calories_kcal = clean_kcal
            existing.protein_g = clean_prot
            existing.carbohydrate_g = clean_carb
            existing.fat_g = clean_fat
            existing.water_ml = clean_water
            existing.notes = clean_notes
            existing.source = resolved_source
            existing.recorded_by = actor
            existing.save()
            return existing

        return DailyNutritionLog.objects.create(
            athlete=athlete_profile,
            date=resolved_date,
            recording_mode=RecordingMode.DAILY_TOTAL,
            calories_kcal=clean_kcal,
            protein_g=clean_prot,
            carbohydrate_g=clean_carb,
            fat_g=clean_fat,
            water_ml=clean_water,
            notes=clean_notes,
            source=resolved_source,
            recorded_by=actor,
        )


def resolve_goal_for_date(goals_list, target_date):
    """Retorna el objetivo cuya vigencia cubre exactamente la fecha consultada."""
    for goal in goals_list:
        if goal.valid_from <= target_date and (goal.valid_to is None or goal.valid_to >= target_date):
            return goal
    return None


def _diff_or_none(actual, target, *, scale="0.01"):
    if actual is None or target is None:
        return None
    return (actual - target).quantize(Decimal(scale), rounding=ROUND_HALF_UP)


def _progress_pct(actual, target):
    if actual is None or target is None or target <= 0:
        return 0
    pct = int((Decimal(actual) / Decimal(target) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return max(0, min(100, pct))


_WEEKDAY_SHORT = ("L", "M", "M", "J", "V", "S", "D")


def build_week_strip(selected_date, active_dates, *, today=None):
    """Genera los 7 días (Lunes–Domingo) de la semana de `selected_date` para navegación diaria."""
    ref_today = today or timezone.localdate()
    monday = selected_date - timedelta(days=selected_date.weekday())
    days = []
    for idx, short in enumerate(_WEEKDAY_SHORT):
        d = monday + timedelta(days=idx)
        days.append(
            {
                "date": d,
                "iso": d.isoformat(),
                "label_short": short,
                "day_num": d.day,
                "is_selected": d == selected_date,
                "is_today": d == ref_today,
                "has_data": d in active_dates,
            }
        )
    return days


def build_athlete_nutrition_overview(athlete_profile, reference_date=None):
    """Construye vista diaria flexible (plan pautado con check + comidas reales a hora variable) e historial."""
    from .analytics import build_nutrition_charts
    selected_date = reference_date or timezone.localdate()
    today_date = timezone.localdate()
    goals = list(
        NutritionGoal.objects.filter(athlete=athlete_profile)
        .select_related("created_by")
        .order_by("-valid_from", "-created_at")
    )
    logs = list(
        DailyNutritionLog.objects.filter(athlete=athlete_profile)
        .select_related("recorded_by")
        .order_by("-date", "-created_at")
    )
    logs_by_date = {row.date: row for row in logs}

    current_goal = resolve_goal_for_date(goals, today_date)

    log_cards = []
    for log in logs:
        matched_goal = resolve_goal_for_date(goals, log.date)
        goal_kcal = matched_goal.effective_calories_kcal if matched_goal else None
        log_cards.append(
            {
                "log": log,
                "matched_goal": matched_goal,
                "direct_calories_kcal": log.calories_kcal,
                "estimated_calories_kcal": log.atwater_estimate_kcal,
                "calories_diff": _diff_or_none(log.calories_kcal, goal_kcal, scale="0.01"),
                "protein_diff": _diff_or_none(log.protein_g, matched_goal.protein_g if matched_goal else None),
                "carb_diff": _diff_or_none(
                    log.carbohydrate_g, matched_goal.carbohydrate_g if matched_goal else None
                ),
                "fat_diff": _diff_or_none(log.fat_g, matched_goal.fat_g if matched_goal else None),
            }
        )

    window_start = today_date - timedelta(days=6)
    recent_logs = [row for row in logs if window_start <= row.date <= today_date]
    kcal_vals = [row.calories_kcal for row in recent_logs if row.calories_kcal is not None]
    prot_vals = [row.protein_g for row in recent_logs if row.protein_g is not None]
    water_vals = [Decimal(row.water_ml) for row in recent_logs if row.water_ml is not None]

    avg_kcal_7d = (
        (sum(kcal_vals) / Decimal(len(kcal_vals))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if kcal_vals
        else None
    )
    avg_prot_7d = (
        (sum(prot_vals) / Decimal(len(prot_vals))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if prot_vals
        else None
    )
    avg_water_7d = int((sum(water_vals) / Decimal(len(water_vals))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if water_vals else None

    meals = list(
        Meal.objects.filter(daily_log__athlete=athlete_profile, deleted_at__isnull=True)
        .select_related("daily_log", "created_by", "planned_meal")
        .prefetch_related("items", "items__food")
        .order_by("-daily_log__date", "created_at")
    )
    foods = list(Food.objects.filter(is_active=True).order_by("name"))
    kcal_points = [
        (f"{log.date:%d/%m}", log.calories_kcal)
        for log in reversed(logs)
        if log.calories_kcal is not None
    ]
    nutrition_chart = build_svg_trend_chart(kcal_points, unit="kcal")

    day_log = logs_by_date.get(selected_date)
    day_goal = resolve_goal_for_date(goals, selected_date)
    consumed_kcal = Decimal("0")
    kcal_is_estimated = False
    if day_log is not None:
        if day_log.calories_kcal is not None:
            consumed_kcal = day_log.calories_kcal
        elif day_log.atwater_estimate_kcal is not None:
            consumed_kcal = day_log.atwater_estimate_kcal
            kcal_is_estimated = True

    target_kcal = day_goal.effective_calories_kcal if day_goal else None
    remaining_kcal = max(Decimal("0"), target_kcal - consumed_kcal) if target_kcal is not None else None
    consumed_prot = day_log.protein_g if (day_log and day_log.protein_g is not None) else Decimal("0")
    consumed_carb = day_log.carbohydrate_g if (day_log and day_log.carbohydrate_g is not None) else Decimal("0")
    consumed_fat = day_log.fat_g if (day_log and day_log.fat_g is not None) else Decimal("0")
    target_prot = day_goal.protein_g if day_goal else None
    target_carb = day_goal.carbohydrate_g if day_goal else None
    target_fat = day_goal.fat_g if day_goal else None

    day_summary = {
        "log": day_log,
        "goal": day_goal,
        "consumed_kcal": consumed_kcal,
        "kcal_is_estimated": kcal_is_estimated,
        "target_kcal": target_kcal,
        "remaining_kcal": remaining_kcal,
        "kcal_pct": _progress_pct(consumed_kcal, target_kcal),
        "consumed_prot": consumed_prot,
        "target_prot": target_prot,
        "prot_pct": _progress_pct(consumed_prot, target_prot),
        "consumed_carb": consumed_carb,
        "target_carb": target_carb,
        "carb_pct": _progress_pct(consumed_carb, target_carb),
        "consumed_fat": consumed_fat,
        "target_fat": target_fat,
        "fat_pct": _progress_pct(consumed_fat, target_fat),
        "water_ml": day_log.water_ml if (day_log and day_log.water_ml is not None) else 0,
        "has_log": day_log is not None,
    }

    day_meals = sorted(
        [m for m in meals if m.daily_log.date == selected_date],
        key=lambda m: (m.eaten_at is None, m.eaten_at or time.max, m.created_at),
    )
    day_meals_cards = []
    completed_planned_map = {}
    for meal in day_meals:
        if meal.planned_meal_id:
            completed_planned_map[meal.planned_meal_id] = meal
        m_items = list(meal.items.all())
        day_meals_cards.append(
            {
                "meal": meal,
                "items": m_items,
                "total_kcal": sum((it.snapshot_calories_kcal for it in m_items), Decimal("0")),
                "total_prot": sum((it.snapshot_protein_g for it in m_items), Decimal("0")),
                "total_carb": sum((it.snapshot_carbohydrate_g for it in m_items), Decimal("0")),
                "total_fat": sum((it.snapshot_fat_g for it in m_items), Decimal("0")),
            }
        )

    planned_meals = list(
        PlannedMeal.objects.filter(athlete=athlete_profile, is_active=True)
        .select_related("created_by")
        .prefetch_related("items__food")
        .order_by("position", "created_at")
    )
    planned_meal_rows = []
    for pm in planned_meals:
        pm_items = list(pm.items.all())
        planned_meal_rows.append(
            {
                "planned_meal": pm,
                "items": pm_items,
                "completed_meal": completed_planned_map.get(pm.pk),
                "total_kcal": sum((it.estimated_calories_kcal for it in pm_items), Decimal("0")),
                "total_prot": sum((it.estimated_protein_g for it in pm_items), Decimal("0")),
                "total_carb": sum((it.estimated_carbohydrate_g for it in pm_items), Decimal("0")),
                "total_fat": sum((it.estimated_fat_g for it in pm_items), Decimal("0")),
            }
        )

    week_days = build_week_strip(selected_date, set(logs_by_date.keys()), today=today_date)

    return {
        "goals": goals,
        "current_goal": current_goal,
        "log_cards": log_cards,
        "meals": meals,
        "foods": foods,
        "nutrition_chart": nutrition_chart,
        "nutrition_charts": build_nutrition_charts(logs, goals, selected_date),
        "latest_log": logs[0] if logs else None,
        "total_logs": len(logs),
        "days_logged_7d": len(recent_logs),
        "avg_kcal_7d": avg_kcal_7d,
        "avg_prot_7d": avg_prot_7d,
        "avg_water_7d": avg_water_7d,
        "atwater_method_code": ATWATER_METHOD_CODE,
        "selected_date": selected_date,
        "selected_date_iso": selected_date.isoformat(),
        "prev_date_iso": (selected_date - timedelta(days=1)).isoformat(),
        "next_date_iso": (selected_date + timedelta(days=1)).isoformat(),
        "is_selected_today": selected_date == today_date,
        "week_days": week_days,
        "day_summary": day_summary,
        "day_meals_cards": day_meals_cards,
        "planned_meal_rows": planned_meal_rows,
    }


DEFAULT_INITIAL_FOODS = [
    ("Pechuga de pollo cocida", "100.00", ReferenceUnit.GRAMS_100, "165.00", "31.000", "0.000", "3.600", None),
    ("Huevo entero", "100.00", ReferenceUnit.GRAMS_100, "155.00", "13.000", "1.100", "11.000", None),
    ("Arroz blanco cocido", "100.00", ReferenceUnit.GRAMS_100, "130.00", "2.700", "28.000", "0.300", "0.400"),
    ("Avena arrollada", "100.00", ReferenceUnit.GRAMS_100, "389.00", "16.900", "66.300", "6.900", "10.600"),
    ("Banana", "100.00", ReferenceUnit.GRAMS_100, "89.00", "1.100", "22.800", "0.300", "2.600"),
    ("Palta / aguacate", "100.00", ReferenceUnit.GRAMS_100, "160.00", "2.000", "8.500", "14.700", "6.700"),
    ("Yogur griego natural", "100.00", ReferenceUnit.GRAMS_100, "59.00", "10.000", "3.600", "0.400", None),
    ("Atún al natural", "100.00", ReferenceUnit.GRAMS_100, "116.00", "25.500", "0.000", "0.800", None),
    ("Proteína whey (1 scoop 30 g)", "1.00", ReferenceUnit.SERVING, "120.00", "24.000", "2.500", "1.500", None),
    ("Aceite de oliva", "100.00", ReferenceUnit.ML_100, "884.00", "0.000", "0.000", "100.000", None),
]


def ensure_default_foods(actor):
    """Carga un catálogo base de alimentos comunes si la tabla está aún vacía."""
    if actor is None or Food.objects.exists():
        return
    for name, ref_qty, unit, kcal, prot, carb, fat, fiber in DEFAULT_INITIAL_FOODS:
        Food.objects.get_or_create(
            name=name,
            defaults={
                "reference_quantity": Decimal(ref_qty),
                "reference_unit": unit,
                "calories_kcal": Decimal(kcal),
                "protein_g": Decimal(prot),
                "carbohydrate_g": Decimal(carb),
                "fat_g": Decimal(fat),
                "fiber_g": Decimal(fiber) if fiber is not None else None,
                "created_by": actor,
            },
        )


def create_food(
    *,
    actor,
    name,
    barcode=None,
    brand="",
    reference_quantity=Decimal("100.00"),
    reference_unit=ReferenceUnit.GRAMS_100,
    calories_kcal,
    protein_g,
    carbohydrate_g,
    fat_g,
    fiber_g=None,
):
    """Crea un alimento reutilizable con valores por unidad de referencia."""
    clean_name = (name or "").strip()[:160]
    if not clean_name:
        raise ValidationError("El nombre del alimento es obligatorio.")
    if Food.objects.filter(name__iexact=clean_name).exists():
        raise ValidationError("Ya existe un alimento registrado con ese nombre.")
    clean_barcode = (barcode or "").strip()[:32] or None
    if clean_barcode and Food.objects.filter(barcode=clean_barcode).exists():
        raise ValidationError("Ya existe un alimento registrado con ese código de barras.")
    clean_brand = (brand or "").strip()[:120]
    if reference_unit not in {c for c, _ in ReferenceUnit.choices}:
        raise ValidationError("Unidad de referencia inválida.")

    ref_qty = _parse_non_negative_decimal(reference_quantity, required=True, scale="0.01", field_label="Cantidad base")
    if ref_qty <= 0:
        raise ValidationError("La cantidad base debe ser mayor que cero.")

    return Food.objects.create(
        name=clean_name,
        barcode=clean_barcode,
        brand=clean_brand,
        reference_quantity=ref_qty,
        reference_unit=reference_unit,
        calories_kcal=_parse_non_negative_decimal(calories_kcal, required=True, scale="0.01", field_label="Calorías"),
        protein_g=_parse_non_negative_decimal(protein_g, required=True, scale="0.001", field_label="Proteínas"),
        carbohydrate_g=_parse_non_negative_decimal(
            carbohydrate_g, required=True, scale="0.001", field_label="Carbohidratos"
        ),
        fat_g=_parse_non_negative_decimal(fat_g, required=True, scale="0.001", field_label="Grasas"),
        fiber_g=_parse_non_negative_decimal(fiber_g, required=False, scale="0.001", field_label="Fibra"),
        created_by=actor,
    )


DEFAULT_FOODS_CATALOG_PATH = Path(__file__).resolve().parent / "data" / "foods_catalog.json"


def import_foods_catalog_from_json(*, actor, json_path=None, limit=None):
    """Importa de forma idempotente alimentos con código de barras y macros desde un archivo JSON."""
    target_path = Path(json_path) if json_path else DEFAULT_FOODS_CATALOG_PATH
    if not target_path.exists():
        raise ValidationError(f"No se encontró el archivo de catálogo de alimentos en {target_path}.")

    with target_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload, list):
        raise ValidationError("El archivo JSON del catálogo de alimentos debe contener una lista.")
    if limit is not None and limit > 0:
        payload = payload[:limit]

    existing_by_barcode = {f.barcode: f for f in Food.objects.exclude(barcode__isnull=True)}
    existing_by_name = {f.name.lower(): f for f in Food.objects.all()}

    created = 0
    updated = 0
    skipped = 0

    with transaction.atomic():
        for raw in payload:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            raw_name = (raw.get("name") or "").strip()[:160]
            if not raw_name:
                skipped += 1
                continue
            raw_barcode = (raw.get("barcode") or "").strip()[:32] or None
            raw_brand = (raw.get("brand") or "").strip()[:120]
            ref_unit = raw.get("reference_unit") or ReferenceUnit.GRAMS_100
            if ref_unit not in {c for c, _ in ReferenceUnit.choices}:
                ref_unit = ReferenceUnit.GRAMS_100

            try:
                ref_qty = _parse_non_negative_decimal(
                    raw.get("reference_quantity", "100.00"),
                    required=True,
                    scale="0.01",
                    field_label="Cantidad base",
                )
                kcal = _parse_non_negative_decimal(raw.get("calories_kcal"), required=True, scale="0.01", field_label="Calorías")
                prot = _parse_non_negative_decimal(raw.get("protein_g"), required=True, scale="0.001", field_label="Proteínas")
                carb = _parse_non_negative_decimal(raw.get("carbohydrate_g"), required=True, scale="0.001", field_label="Carbohidratos")
                fat = _parse_non_negative_decimal(raw.get("fat_g"), required=True, scale="0.001", field_label="Grasas")
                fiber = _parse_non_negative_decimal(raw.get("fiber_g"), required=False, scale="0.001", field_label="Fibra")
            except ValidationError:
                skipped += 1
                continue

            if ref_qty <= 0:
                skipped += 1
                continue

            existing = None
            if raw_barcode and raw_barcode in existing_by_barcode:
                existing = existing_by_barcode[raw_barcode]
            elif raw_name.lower() in existing_by_name:
                existing = existing_by_name[raw_name.lower()]

            if existing is not None:
                # Respetar unicidad de barcode y name al actualizar
                if raw_barcode and existing.barcode is None and raw_barcode not in existing_by_barcode:
                    existing.barcode = raw_barcode
                    existing_by_barcode[raw_barcode] = existing
                if raw_brand and not existing.brand:
                    existing.brand = raw_brand
                existing.reference_quantity = ref_qty
                existing.reference_unit = ref_unit
                existing.calories_kcal = kcal
                existing.protein_g = prot
                existing.carbohydrate_g = carb
                existing.fat_g = fat
                if fiber is not None:
                    existing.fiber_g = fiber
                existing.save(
                    update_fields=[
                        "barcode",
                        "brand",
                        "reference_quantity",
                        "reference_unit",
                        "calories_kcal",
                        "protein_g",
                        "carbohydrate_g",
                        "fat_g",
                        "fiber_g",
                    ]
                )
                updated += 1
                continue

            # Asegurar nombre único incluso si otro producto tiene igual nombre y distinto código de barras
            final_name = raw_name
            if final_name.lower() in existing_by_name:
                suffix = f" ({raw_barcode})" if raw_barcode else ""
                final_name = f"{raw_name[: max(1, 160 - len(suffix))]}{suffix}"
                if final_name.lower() in existing_by_name:
                    skipped += 1
                    continue

            new_food = Food.objects.create(
                name=final_name,
                barcode=raw_barcode,
                brand=raw_brand,
                reference_quantity=ref_qty,
                reference_unit=ref_unit,
                calories_kcal=kcal,
                protein_g=prot,
                carbohydrate_g=carb,
                fat_g=fat,
                fiber_g=fiber,
                created_by=actor,
            )
            existing_by_name[final_name.lower()] = new_food
            if raw_barcode:
                existing_by_barcode[raw_barcode] = new_food
            created += 1

    return {
        "total_in_json": len(payload),
        "created": created,
        "updated": updated,
        "skipped": skipped,
    }


def recalculate_daily_log_from_meals(daily_log):
    """Deriva el total diario estrictamente desde MealItem sin sumarse al modo daily_total."""
    agg = MealItem.objects.filter(meal__daily_log=daily_log, meal__deleted_at__isnull=True).aggregate(
        kcal=Sum("snapshot_calories_kcal"),
        prot=Sum("snapshot_protein_g"),
        carb=Sum("snapshot_carbohydrate_g"),
        fat=Sum("snapshot_fat_g"),
    )
    daily_log.recording_mode = RecordingMode.MEALS
    daily_log.calories_kcal = (agg["kcal"] or Decimal("0.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    daily_log.protein_g = (agg["prot"] or Decimal("0.000")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    daily_log.carbohydrate_g = (agg["carb"] or Decimal("0.000")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    daily_log.fat_g = (agg["fat"] or Decimal("0.000")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    daily_log.source = NutritionSource.SYSTEM_CALCULATED
    daily_log.save(
        update_fields=[
            "recording_mode",
            "calories_kcal",
            "protein_g",
            "carbohydrate_g",
            "fat_g",
            "source",
            "updated_at",
        ]
    )
    return daily_log


def add_meal_with_item(
    *,
    actor,
    athlete_profile,
    log_date=None,
    meal_type=MealType.LUNCH,
    food,
    quantity,
    eaten_at=None,
    notes="",
    title="",
    meal_id=None,
):
    """Registra alimento a una hora flexible con instantánea nutricional fija y recalcula el día."""
    require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.NUTRITION, require_edit=True)
    if meal_type not in {c for c, _ in MealType.choices}:
        raise ValidationError("Tipo de comida inválido.")
    if food is None or not food.is_active:
        raise ValidationError("Selecciona un alimento activo válido.")

    clean_qty = _parse_non_negative_decimal(quantity, required=True, scale="0.01", field_label="Cantidad")
    if clean_qty <= 0:
        raise ValidationError("La cantidad consumida debe ser mayor que cero.")

    resolved_date = log_date or timezone.localdate()
    if isinstance(resolved_date, str):
        resolved_date = date.fromisoformat(resolved_date)
    clean_notes = (notes or "").strip()
    clean_title = (title or "").strip()[:120]

    with transaction.atomic():
        daily_log, _ = DailyNutritionLog.objects.select_for_update().get_or_create(
            athlete=athlete_profile,
            date=resolved_date,
            defaults={
                "recording_mode": RecordingMode.MEALS,
                "source": NutritionSource.SYSTEM_CALCULATED,
                "recorded_by": actor,
            },
        )
        if meal_id:
            meal = Meal.objects.filter(pk=meal_id, daily_log=daily_log, deleted_at__isnull=True).first()
            if meal is None:
                raise ValidationError("No se encontró la comida seleccionada en esta fecha.")
            created = False
        elif clean_title or eaten_at is not None:
            meal, created = Meal.objects.get_or_create(
                daily_log=daily_log,
                meal_type=meal_type,
                title=clean_title,
                eaten_at=eaten_at,
                planned_meal__isnull=True,
                defaults={
                    "notes": clean_notes,
                    "created_by": actor,
                },
            )
        else:
            meal, created = Meal.objects.get_or_create(
                daily_log=daily_log,
                meal_type=meal_type,
                title="",
                planned_meal__isnull=True,
                defaults={
                    "eaten_at": eaten_at,
                    "notes": clean_notes,
                    "created_by": actor,
                },
            )
        if not created:
            update_fields = []
            if eaten_at and meal.eaten_at is None:
                meal.eaten_at = eaten_at
                update_fields.append("eaten_at")
            if clean_title and not meal.title:
                meal.title = clean_title
                update_fields.append("title")
            if clean_notes and clean_notes not in meal.notes:
                meal.notes = f"{meal.notes}\n{clean_notes}".strip() if meal.notes else clean_notes
                update_fields.append("notes")
            if update_fields:
                meal.save(update_fields=update_fields)

        ratio = clean_qty / food.reference_quantity
        item = MealItem.objects.create(
            meal=meal,
            food=food,
            quantity=clean_qty,
            snapshot_food_name=food.name,
            snapshot_reference_unit=food.reference_unit,
            snapshot_reference_quantity=food.reference_quantity,
            snapshot_calories_kcal=(food.calories_kcal * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            snapshot_protein_g=(food.protein_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
            snapshot_carbohydrate_g=(food.carbohydrate_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
            snapshot_fat_g=(food.fat_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
        )
        recalculate_daily_log_from_meals(daily_log)
    return item


def create_planned_meal(
    *,
    actor,
    athlete_profile,
    title,
    meal_type=MealType.LUNCH,
    suggested_time=None,
    notes="",
    initial_food=None,
    initial_quantity=None,
):
    """Define una comida base del plan alimentario para que el atleta pueda marcarla y adaptar su hora."""
    require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.NUTRITION, require_edit=True)
    clean_title = (title or "").strip()[:120]
    if not clean_title:
        raise ValidationError("El nombre de la comida pautada es obligatorio.")
    if meal_type not in {c for c, _ in MealType.choices}:
        raise ValidationError("Tipo de comida inválido.")

    with transaction.atomic():
        next_pos = (
            PlannedMeal.objects.filter(athlete=athlete_profile, is_active=True)
            .order_by("-position")
            .values_list("position", flat=True)
            .first()
            or 0
        ) + 1
        pm = PlannedMeal.objects.create(
            athlete=athlete_profile,
            meal_type=meal_type,
            title=clean_title,
            suggested_time=suggested_time,
            position=next_pos,
            notes=(notes or "").strip(),
            created_by=actor,
        )
        if initial_food is not None and initial_quantity is not None:
            qty = _parse_non_negative_decimal(initial_quantity, required=True, scale="0.01", field_label="Cantidad")
            if qty <= 0:
                raise ValidationError("La cantidad debe ser mayor que cero.")
            PlannedMealItem.objects.create(planned_meal=pm, food=initial_food, quantity=qty)
        return pm


def add_item_to_planned_meal(*, actor, planned_meal, food, quantity):
    """Agrega un alimento sugerido a una comida existente del plan alimentario."""
    require_athlete_access(actor, planned_meal.athlete, DataAccessGrant.Category.NUTRITION, require_edit=True)
    if food is None or not food.is_active:
        raise ValidationError("Selecciona un alimento activo válido.")
    qty = _parse_non_negative_decimal(quantity, required=True, scale="0.01", field_label="Cantidad")
    if qty <= 0:
        raise ValidationError("La cantidad debe ser mayor que cero.")
    return PlannedMealItem.objects.create(planned_meal=planned_meal, food=food, quantity=qty)


def deactivate_planned_meal(*, actor, planned_meal):
    """Archiva una comida del plan alimentario sin alterar registros históricos ya marcados."""
    require_athlete_access(actor, planned_meal.athlete, DataAccessGrant.Category.NUTRITION, require_edit=True)
    planned_meal.is_active = False
    planned_meal.save(update_fields=["is_active"])
    return planned_meal


def toggle_planned_meal_for_date(*, actor, athlete_profile, planned_meal, log_date=None, eaten_at=None):
    """Marca o desmarca como cumplida una comida del plan en la fecha dada con hora real flexible."""
    require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.NUTRITION, require_edit=True)
    if planned_meal.athlete_id != athlete_profile.pk:
        raise ValidationError("La comida del plan no pertenece a este atleta.")

    resolved_date = log_date or timezone.localdate()
    if isinstance(resolved_date, str):
        resolved_date = date.fromisoformat(resolved_date)

    with transaction.atomic():
        daily_log, _ = DailyNutritionLog.objects.select_for_update().get_or_create(
            athlete=athlete_profile,
            date=resolved_date,
            defaults={
                "recording_mode": RecordingMode.MEALS,
                "source": NutritionSource.SYSTEM_CALCULATED,
                "recorded_by": actor,
            },
        )
        existing = Meal.objects.filter(daily_log=daily_log, planned_meal=planned_meal, deleted_at__isnull=True).first()
        if existing is not None:
            existing.delete()
            recalculate_daily_log_from_meals(daily_log)
            return False, None

        resolved_time = eaten_at or planned_meal.suggested_time or timezone.localtime().time().replace(second=0, microsecond=0)
        meal = Meal.objects.create(
            daily_log=daily_log,
            planned_meal=planned_meal,
            meal_type=planned_meal.meal_type,
            title=planned_meal.title,
            eaten_at=resolved_time,
            notes=planned_meal.notes,
            created_by=actor,
        )
        for p_item in planned_meal.items.select_related("food").all():
            food = p_item.food
            ratio = p_item.quantity / food.reference_quantity
            MealItem.objects.create(
                meal=meal,
                food=food,
                quantity=p_item.quantity,
                snapshot_food_name=food.name,
                snapshot_reference_unit=food.reference_unit,
                snapshot_reference_quantity=food.reference_quantity,
                snapshot_calories_kcal=(food.calories_kcal * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                snapshot_protein_g=(food.protein_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
                snapshot_carbohydrate_g=(food.carbohydrate_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
                snapshot_fat_g=(food.fat_g * ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
            )
        recalculate_daily_log_from_meals(daily_log)
        return True, meal


def increment_daily_water(*, actor, athlete_profile, log_date=None, delta_ml=250):
    """Incrementa de forma rápida la ingesta de agua del día sin sobrescribir comidas ni macros."""
    clean_delta = _parse_non_negative_int(delta_ml, field_label="Cantidad de agua (ml)")
    if clean_delta is None or clean_delta <= 0 or clean_delta > 5000:
        raise ValidationError("El incremento de agua debe ser entre 1 y 5000 ml.")
    resolved_date = log_date or timezone.localdate()
    if isinstance(resolved_date, str):
        resolved_date = date.fromisoformat(resolved_date)

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.NUTRITION,
            require_edit=True,
            lock=True,
        )
        resolved_source = (
            NutritionSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else NutritionSource.COACH_MANUAL
        )
        daily_log, created = DailyNutritionLog.objects.select_for_update().get_or_create(
            athlete=athlete_profile,
            date=resolved_date,
            defaults={
                "recording_mode": RecordingMode.DAILY_TOTAL,
                "water_ml": clean_delta,
                "source": resolved_source,
                "recorded_by": actor,
            },
        )
        if not created:
            daily_log.water_ml = (daily_log.water_ml or 0) + clean_delta
            daily_log.save(update_fields=["water_ml", "updated_at"])
        return daily_log


def soft_delete_meal(*, actor, meal):
    """Borrado lógico de una comida del día y recálculo automático del total diario."""
    with transaction.atomic():
        locked_meal = Meal.objects.select_for_update().select_related("daily_log__athlete__user").get(pk=meal.pk)
        require_athlete_access(
            actor,
            locked_meal.daily_log.athlete,
            DataAccessGrant.Category.NUTRITION,
            require_edit=True,
            lock=True,
        )
        if locked_meal.deleted_at is None:
            locked_meal.deleted_at = timezone.now()
            locked_meal.deleted_by = actor
            locked_meal.save(update_fields=["deleted_at", "deleted_by"])
            recalculate_daily_log_from_meals(locked_meal.daily_log)
        return locked_meal
