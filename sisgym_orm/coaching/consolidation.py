from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Prefetch
from django.utils import timezone

from measurements.models import BodyAssessment, MeasurementReading
from measurements.services import get_athlete_photos_data
from nutrition.models import DailyNutritionLog, NutritionGoal
from training.models import MacrocycleBlock, TrainingPlan
from training.services import compute_muscle_volume_summary, get_athlete_active_plans_with_sessions
from wellness.models import DailyCheckIn
from workouts.models import WorkoutSession, WorkoutSet

from .models import WeeklyCoachReview


def _q(val, scale="0.01"):
    if val is None:
        return None
    return val.quantize(Decimal(scale), rounding=ROUND_HALF_UP)


def _avg_decimals(values):
    clean = [v for v in values if v is not None]
    if not clean:
        return None
    return sum(clean, Decimal("0")) / Decimal(len(clean))


def _avg_ints(values):
    clean = [Decimal(str(v)) for v in values if v is not None]
    if not clean:
        return None
    return sum(clean, Decimal("0")) / Decimal(len(clean))


def _build_weekly_signal(*, week_row, prev_two_deltas, avg_energy, avg_sleep):
    if week_row["weight_days"] == 0:
        return ("Pendiente", "neutral", "Sin pesajes suficientes en esta semana.")

    notes = []
    tone = "ok"
    label = "Mantener plan"

    delta = week_row["weight_delta_kg"]
    if delta is not None:
        if delta <= Decimal("-0.60"):
            label = "Pérdida rápida"
            tone = "warn"
            notes.append("Descenso > 0,6 kg/sem; vigilar recuperación y masa muscular.")
        elif delta <= Decimal("-0.15"):
            label = "En rango objetivo"
            tone = "ok"
            notes.append("Tendencia descendente controlada (~0,2–0,5 kg/sem).")
        elif delta >= Decimal("0.20"):
            label = "Tendencia al alza"
            tone = "warn"
            notes.append("Peso subiendo; revisar adherencia calórica o retención.")
        else:
            if len(prev_two_deltas) >= 1 and all(
                d is not None and Decimal("-0.15") < d < Decimal("0.15")
                for d in [*prev_two_deltas[-1:], delta]
            ):
                label = "Peso estable (2+ sem)"
                tone = "warn"
                notes.append("Revisar adherencia antes de ajustar ~100–150 kcal.")
            else:
                label = "Estable en semana"
                tone = "neutral"
                notes.append("Evaluar tendencia acumulada de 2–3 semanas.")
    else:
        label = "Línea base"
        tone = "neutral"
        notes.append("Primera semana con registro de peso promedio.")

    if avg_energy is not None and avg_energy <= Decimal("2.2"):
        tone = "warn"
        notes.append("Energía baja promedio; evaluar descanso o descarga.")
    elif avg_sleep is not None and avg_sleep < Decimal("6.0"):
        tone = "warn"
        notes.append("Sueño < 6 h promedio; priorizar recuperación.")

    return (label, tone, " ".join(notes))


def build_athlete_weekly_consolidation(
    athlete_profile,
    *,
    weeks_count=10,
    end_date=None,
    include_measurements=True,
    include_nutrition=True,
    include_wellness=True,
    include_training=True,
    include_photos=False,
):
    """Construye el panel consolidado de preparación y control semanal para un atleta."""
    weeks_count = max(4, min(int(weeks_count or 10), 24))
    today = end_date or timezone.localdate()
    current_week_monday = today - timedelta(days=today.weekday())
    first_week_monday = current_week_monday - timedelta(weeks=weeks_count - 1)
    last_week_sunday = current_week_monday + timedelta(days=6)

    # Buckets semanales indexados por lunes de cada semana
    week_buckets = []
    week_index_by_monday = {}
    for i in range(weeks_count):
        w_start = first_week_monday + timedelta(weeks=i)
        w_end = w_start + timedelta(days=6)
        week_index_by_monday[w_start] = i
        week_buckets.append(
            {
                "week_num": i + 1,
                "week_start": w_start,
                "week_end": w_end,
                "weights_by_day": defaultdict(list),
                "waists": [],
                "kcals": [],
                "proteins": [],
                "fats": [],
                "carbs": [],
                "sleep_hours": [],
                "energies": [],
                "stresses": [],
                "cardio_minutes_total": 0,
                "posing_minutes_total": 0,
                "steps_list": [],
                "completed_sessions": 0,
                "completed_sets": 0,
            }
        )

    def _bucket_for_date(d):
        if d is None or d < first_week_monday or d > last_week_sunday:
            return None
        monday = d - timedelta(days=d.weekday())
        idx = week_index_by_monday.get(monday)
        return week_buckets[idx] if idx is not None else None

    current_weight_kg = None
    current_waist_cm = None
    if include_measurements:
        readings = (
            MeasurementReading.objects.filter(
                assessment__athlete=athlete_profile,
                measurement_type__code__in=["weight", "waist_circumference"],
            )
            .select_related("assessment", "measurement_type")
            .order_by("assessment__measured_at", "repetition_index")
        )
        for rd in readings:
            local_date = timezone.localtime(rd.assessment.measured_at).date()
            code = rd.measurement_type.code
            if code == "weight":
                current_weight_kg = rd.value
                b = _bucket_for_date(local_date)
                if b is not None:
                    b["weights_by_day"][local_date].append(rd.value)
            elif code == "waist_circumference":
                current_waist_cm = rd.value
                b = _bucket_for_date(local_date)
                if b is not None:
                    b["waists"].append(rd.value)

    goal_summary = None
    if include_nutrition:
        active_goal = (
            NutritionGoal.objects.filter(athlete=athlete_profile, valid_from__lte=today)
            .order_by("-valid_from", "-created_at")
            .first()
        )
        if active_goal:
            p = active_goal.protein_g
            c = active_goal.carbohydrate_g
            f = active_goal.fat_g
            atwater_kcal = active_goal.atwater_calories_kcal or Decimal("0")
            eff_kcal = active_goal.effective_calories_kcal or atwater_kcal
            denom_kcal = atwater_kcal if atwater_kcal > 0 else eff_kcal
            goal_summary = {
                "calories_kcal": _q(eff_kcal, "1"),
                "atwater_kcal": _q(atwater_kcal, "1"),
                "protein_g": _q(p, "0.1"),
                "fat_g": _q(f, "0.1"),
                "carbohydrate_g": _q(c, "0.1"),
                "valid_from": active_goal.valid_from,
                "protein_per_kg": _q(p / current_weight_kg, "0.01") if current_weight_kg else None,
                "fat_per_kg": _q(f / current_weight_kg, "0.01") if current_weight_kg else None,
                "carbs_per_kg": _q(c / current_weight_kg, "0.01") if current_weight_kg else None,
                "protein_pct": _q((p * Decimal("4") / denom_kcal) * Decimal("100"), "0.1") if denom_kcal > 0 else None,
                "fat_pct": _q((f * Decimal("9") / denom_kcal) * Decimal("100"), "0.1") if denom_kcal > 0 else None,
                "carbs_pct": _q((c * Decimal("4") / denom_kcal) * Decimal("100"), "0.1") if denom_kcal > 0 else None,
            }

        logs = DailyNutritionLog.objects.filter(
            athlete=athlete_profile,
            date__gte=first_week_monday,
            date__lte=last_week_sunday,
        )
        for log in logs:
            b = _bucket_for_date(log.date)
            if b is None:
                continue
            eff_kcal = log.calories_kcal
            if eff_kcal is None and log.protein_g is not None and log.carbohydrate_g is not None and log.fat_g is not None:
                eff_kcal = (
                    (log.protein_g * Decimal("4"))
                    + (log.carbohydrate_g * Decimal("4"))
                    + (log.fat_g * Decimal("9"))
                )
            if eff_kcal is not None:
                b["kcals"].append(eff_kcal)
            if log.protein_g is not None:
                b["proteins"].append(log.protein_g)
            if log.fat_g is not None:
                b["fats"].append(log.fat_g)
            if log.carbohydrate_g is not None:
                b["carbs"].append(log.carbohydrate_g)

    if include_wellness:
        checkins = DailyCheckIn.objects.filter(
            athlete=athlete_profile,
            date__gte=first_week_monday,
            date__lte=last_week_sunday,
        )
        for ci in checkins:
            b = _bucket_for_date(ci.date)
            if b is None:
                continue
            if ci.sleep_hours is not None:
                b["sleep_hours"].append(ci.sleep_hours)
            if ci.energy_level is not None:
                b["energies"].append(ci.energy_level)
            if ci.stress_level is not None:
                b["stresses"].append(ci.stress_level)
            if ci.cardio_minutes is not None:
                b["cardio_minutes_total"] += ci.cardio_minutes
            if ci.posing_minutes is not None:
                b["posing_minutes_total"] += ci.posing_minutes
            if ci.steps_count is not None:
                b["steps_list"].append(ci.steps_count)

    training_summary = None
    if include_training:
        active_plans = get_athlete_active_plans_with_sessions(athlete_profile)
        active_plan_entry = active_plans[0] if active_plans else None
        active_plan = active_plan_entry["plan"] if active_plan_entry else None
        raw_sessions = active_plan_entry["sessions"] if active_plan_entry else []
        planned_sessions_list = [s["planned_session"] if isinstance(s, dict) else s for s in raw_sessions]

        muscle_distribution = compute_muscle_volume_summary(planned_sessions=planned_sessions_list)
        total_planned_sets = sum(r["effective_sets"] for r in muscle_distribution)
        training_summary = {
            "plan_name": active_plan.name if active_plan else None,
            "planned_sessions_count": len(planned_sessions_list),
            "planned_effective_sets": total_planned_sets,
            "muscle_distribution": muscle_distribution,
        }

        ws_qs = (
            WorkoutSession.objects.filter(
                athlete=athlete_profile,
                deleted_at__isnull=True,
                started_at__date__gte=first_week_monday,
                started_at__date__lte=last_week_sunday,
            )
            .prefetch_related(
                Prefetch(
                    "exercises__sets",
                    queryset=WorkoutSet.objects.filter(status=WorkoutSet.Status.COMPLETED),
                )
            )
        )
        for ws in ws_qs:
            local_d = timezone.localtime(ws.started_at).date()
            b = _bucket_for_date(local_d)
            if b is None:
                continue
            if ws.status == WorkoutSession.Status.COMPLETED:
                b["completed_sessions"] += 1
            for wex in ws.exercises.all():
                b["completed_sets"] += sum(1 for _ in wex.sets.all())

    reviews_by_week = {
        rev.week_start: rev
        for rev in WeeklyCoachReview.objects.filter(
            athlete=athlete_profile,
            week_start__gte=first_week_monday,
            week_start__lte=last_week_sunday,
        ).select_related("author")
    }

    macrocycle_blocks = []
    available_plans = []
    if include_training:
        macrocycle_blocks = list(
            MacrocycleBlock.objects.filter(athlete=athlete_profile, deleted_at__isnull=True)
            .select_related("linked_plan")
            .order_by("starts_on", "position", "created_at")
        )
        available_plans = list(
            TrainingPlan.objects.filter(athlete=athlete_profile, deleted_at__isnull=True)
            .order_by("-starts_on", "-created_at")
        )

    photo_comparisons = []
    if include_photos:
        photo_comparisons = get_athlete_photos_data(athlete_profile)["comparisons"]

    # Consolidación final semana a semana
    weekly_rows = []
    prev_avg_weight = None
    recent_deltas = []
    weeks_with_weight = 0
    total_completed_sets = 0

    for b in week_buckets:
        daily_avgs = [_avg_decimals(vals) for vals in b["weights_by_day"].values() if vals]
        avg_weight = _q(_avg_decimals(daily_avgs), "0.01") if daily_avgs else None
        weight_days = len(daily_avgs)
        if weight_days > 0:
            weeks_with_weight += 1

        weight_delta = None
        if avg_weight is not None and prev_avg_weight is not None:
            weight_delta = _q(avg_weight - prev_avg_weight, "0.01")
        if avg_weight is not None:
            prev_avg_weight = avg_weight

        avg_energy = _q(_avg_ints(b["energies"]), "0.1")
        avg_sleep = _q(_avg_decimals(b["sleep_hours"]), "0.1")
        avg_stress = _q(_avg_ints(b["stresses"]), "0.1")
        avg_steps = int(_q(_avg_ints(b["steps_list"]), "1")) if b["steps_list"] else None
        total_completed_sets += b["completed_sets"]

        row = {
            "week_num": b["week_num"],
            "week_start": b["week_start"],
            "week_end": b["week_end"],
            "weight_days": weight_days,
            "avg_weight_kg": avg_weight,
            "weight_delta_kg": weight_delta,
            "waist_cm": _q(_avg_decimals(b["waists"]), "0.1"),
            "nutrition_days": len(b["kcals"]),
            "avg_kcal": _q(_avg_decimals(b["kcals"]), "1"),
            "avg_protein_g": _q(_avg_decimals(b["proteins"]), "0.1"),
            "avg_fat_g": _q(_avg_decimals(b["fats"]), "0.1"),
            "avg_carbs_g": _q(_avg_decimals(b["carbs"]), "0.1"),
            "checkin_days": max(len(b["sleep_hours"]), len(b["energies"])),
            "avg_sleep_hours": avg_sleep,
            "avg_energy": avg_energy,
            "avg_stress": avg_stress,
            "cardio_minutes_total": b["cardio_minutes_total"],
            "posing_minutes_total": b["posing_minutes_total"],
            "avg_steps": avg_steps,
            "completed_sessions": b["completed_sessions"],
            "completed_sets": b["completed_sets"],
            "coach_review": reviews_by_week.get(b["week_start"]),
        }
        sig_label, sig_tone, sig_detail = _build_weekly_signal(
            week_row=row,
            prev_two_deltas=recent_deltas,
            avg_energy=avg_energy,
            avg_sleep=avg_sleep,
        )
        row["signal_label"] = sig_label
        row["signal_tone"] = sig_tone
        row["signal_detail"] = sig_detail
        if weight_delta is not None:
            recent_deltas.append(weight_delta)
        weekly_rows.append(row)

    weighted_weeks = [r for r in weekly_rows if r["avg_weight_kg"] is not None]
    start_avg_weight = weighted_weeks[0]["avg_weight_kg"] if weighted_weeks else None
    latest_avg_weight = weighted_weeks[-1]["avg_weight_kg"] if weighted_weeks else None
    total_weight_delta = (
        _q(latest_avg_weight - start_avg_weight, "0.01")
        if start_avg_weight is not None and latest_avg_weight is not None and len(weighted_weeks) > 1
        else None
    )

    # Gráficos compatibles con templates/dashboard/_chart_panel.html
    charts = []
    if include_measurements:
        weight_chart_rows = [
            {
                "date": r["week_start"].isoformat(),
                "timestamp": int(timezone.make_aware(timezone.datetime.combine(r["week_start"], timezone.datetime.min.time())).timestamp() * 1000),
                "label": f"Sem {r['week_num']} ({r['week_start'].strftime('%d/%m')})",
                "values": [float(r["avg_weight_kg"]) if r["avg_weight_kg"] is not None else None],
            }
            for r in weekly_rows
        ]
        charts.append(
            {
                "key": "weekly_avg_weight",
                "title": "Evolución de peso promedio semanal",
                "description": "Promedio semanal real de pesajes registrados (reduce el ruido diario).",
                "unit": "kg",
                "has_data": any(r["avg_weight_kg"] is not None for r in weekly_rows),
                "datasets": [{"label": "Peso prom. (kg)", "color": "#16a34a"}],
                "rows": weight_chart_rows,
            }
        )

    if include_nutrition:
        kcal_chart_rows = [
            {
                "date": r["week_start"].isoformat(),
                "timestamp": int(timezone.make_aware(timezone.datetime.combine(r["week_start"], timezone.datetime.min.time())).timestamp() * 1000),
                "label": f"Sem {r['week_num']} ({r['week_start'].strftime('%d/%m')})",
                "values": [float(r["avg_kcal"]) if r["avg_kcal"] is not None else None],
            }
            for r in weekly_rows
        ]
        charts.append(
            {
                "key": "weekly_avg_kcal",
                "title": "Ingesta calórica promedio semanal",
                "description": "Promedio de calorías diarias registradas por semana.",
                "unit": "kcal/día",
                "has_data": any(r["avg_kcal"] is not None for r in weekly_rows),
                "datasets": [{"label": "Kcal prom.", "color": "#0284c7"}],
                "rows": kcal_chart_rows,
            }
        )

    return {
        "weeks_count": weeks_count,
        "period_start": first_week_monday,
        "period_end": last_week_sunday,
        "permissions": {
            "measurements": include_measurements,
            "nutrition": include_nutrition,
            "wellness": include_wellness,
            "training": include_training,
            "photos": include_photos,
        },
        "macrocycle_blocks": macrocycle_blocks,
        "available_plans": available_plans,
        "photo_comparisons": photo_comparisons,
        "composition": {
            "current_weight_kg": _q(current_weight_kg, "0.01") if current_weight_kg else None,
            "current_waist_cm": _q(current_waist_cm, "0.1") if current_waist_cm else None,
            "goal": goal_summary,
        },
        "training": training_summary,
        "block": {
            "weeks_with_weight": weeks_with_weight,
            "weeks_count": weeks_count,
            "start_avg_weight_kg": start_avg_weight,
            "latest_avg_weight_kg": latest_avg_weight,
            "total_weight_delta_kg": total_weight_delta,
            "total_completed_sets": total_completed_sets,
        },
        "weeks": weekly_rows,
        "charts_payload": {"charts": charts},
    }
