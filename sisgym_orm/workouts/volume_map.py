from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from exercises.models import MuscleGroup
from training.models import PlanRevision, PlannedSet, SetType, TrainingPlan
from workouts.models import WorkoutSet


def _heat_level(sets_count):
    if sets_count <= 0:
        return 0
    if sets_count <= 4:
        return 1
    if sets_count <= 9:
        return 2
    if sets_count <= 15:
        return 3
    return 4


def _volume_zone_meta(active_sets, days_count):
    weekly_rate = round((float(active_sets) * 7.0) / max(1, days_count), 1)
    if weekly_rate <= 0:
        return weekly_rate, "Sin estímulo", "neutral"
    if weekly_rate < 6.0:
        return weekly_rate, "MV / Bajo MEV (<6/sem)", "warn"
    if weekly_rate <= 18.0:
        return weekly_rate, "Óptimo MEV–MAV (6–18/sem)", "ok"
    return weekly_rate, "Alto / Cerca MRV (>18/sem)", "warn"


def _fmt_sets_num(val):
    if isinstance(val, Decimal):
        val = float(val)
    if float(val).is_integer():
        return int(val)
    return round(float(val), 1)


def build_muscle_volume_for_range(
    athlete_profile,
    *,
    date_from=None,
    date_to=None,
    mode="completed",
    include_indirect=False,
):
    """Calcula series efectivas (excluyendo warmup) por grupo muscular, con soporte de volumen indirecto (0,5×) y zonas MEV/MAV/MRV."""
    today = timezone.localdate()
    date_to = date_to or today
    date_from = date_from or (date_to - timedelta(days=6))
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    mode = mode if mode in ("completed", "planned") else "completed"

    groups = list(MuscleGroup.objects.all().order_by("name"))
    buckets = {}
    for mg in groups:
        buckets[mg.code] = {
            "code": mg.code,
            "name": mg.name,
            "direct_completed": 0,
            "indirect_completed": Decimal("0.0"),
            "direct_planned": 0,
            "indirect_planned": Decimal("0.0"),
            "top_sets": 0,
            "backoff_sets": 0,
            "working_sets": 0,
            "warmup_sets": 0,
            "exercises": set(),
        }

    # 1. Series realizadas en WorkoutSet dentro del rango
    completed_qs = (
        WorkoutSet.objects.filter(
            workout_exercise__workout_session__athlete=athlete_profile,
            workout_exercise__workout_session__deleted_at__isnull=True,
            workout_exercise__workout_session__started_at__date__gte=date_from,
            workout_exercise__workout_session__started_at__date__lte=date_to,
            status=WorkoutSet.Status.COMPLETED,
        )
        .select_related(
            "workout_exercise__actual_exercise__primary_muscle_group",
        )
        .prefetch_related(
            "workout_exercise__actual_exercise__secondary_muscle_groups",
        )
    )
    for wset in completed_qs:
        ex = wset.workout_exercise.actual_exercise
        mg = ex.primary_muscle_group
        if not mg or mg.code not in buckets:
            continue
        row = buckets[mg.code]
        if wset.set_type == SetType.WARMUP:
            row["warmup_sets"] += 1
            continue
        row["direct_completed"] += 1
        row["exercises"].add(ex.name)
        if wset.set_type == SetType.TOP_SET:
            row["top_sets"] += 1
        elif wset.set_type == SetType.BACKOFF:
            row["backoff_sets"] += 1
        else:
            row["working_sets"] += 1

        if include_indirect:
            for sec_mg in ex.secondary_muscle_groups.all():
                if sec_mg.code != mg.code and sec_mg.code in buckets:
                    buckets[sec_mg.code]["indirect_completed"] += Decimal("0.5")
                    buckets[sec_mg.code]["exercises"].add(f"{ex.name} (ind.)")

    # 2. Series planificadas en revisiones publicadas activas dentro del rango
    latest_pub_rev_ids = []
    active_plans = TrainingPlan.objects.filter(
        athlete=athlete_profile,
        status=TrainingPlan.Status.ACTIVE,
        deleted_at__isnull=True,
    ).prefetch_related("revisions")
    for plan in active_plans:
        pub = [r for r in plan.revisions.all() if r.status == PlanRevision.Status.PUBLISHED]
        if pub:
            pub.sort(key=lambda r: r.version, reverse=True)
            latest_pub_rev_ids.append(pub[0].pk)

    if latest_pub_rev_ids:
        planned_qs = (
            PlannedSet.objects.filter(
                planned_exercise__planned_session__plan_revision_id__in=latest_pub_rev_ids,
                planned_exercise__planned_session__superseded_at__isnull=True,
                planned_exercise__planned_session__scheduled_date__gte=date_from,
                planned_exercise__planned_session__scheduled_date__lte=date_to,
            )
            .exclude(set_type=SetType.WARMUP)
            .select_related("planned_exercise__exercise__primary_muscle_group")
            .prefetch_related("planned_exercise__exercise__secondary_muscle_groups")
        )
        for pset in planned_qs:
            ex = pset.planned_exercise.exercise
            mg = ex.primary_muscle_group
            if not mg or mg.code not in buckets:
                continue
            buckets[mg.code]["direct_planned"] += 1
            if mode == "planned":
                buckets[mg.code]["exercises"].add(ex.name)
            if include_indirect:
                for sec_mg in ex.secondary_muscle_groups.all():
                    if sec_mg.code != mg.code and sec_mg.code in buckets:
                        buckets[sec_mg.code]["indirect_planned"] += Decimal("0.5")
                        if mode == "planned":
                            buckets[sec_mg.code]["exercises"].add(f"{ex.name} (ind.)")

    days_count = (date_to - date_from).days + 1
    rows = []
    by_code = {}
    total_completed_dec = Decimal("0.0")
    total_planned_dec = Decimal("0.0")
    for code, row in buckets.items():
        comp_total = Decimal(row["direct_completed"]) + row["indirect_completed"]
        plan_total = Decimal(row["direct_planned"]) + row["indirect_planned"]
        active_dec = plan_total if mode == "planned" else comp_total

        row["completed_sets"] = _fmt_sets_num(comp_total)
        row["planned_sets"] = _fmt_sets_num(plan_total)
        row["indirect_completed_sets"] = _fmt_sets_num(row["indirect_completed"])
        row["indirect_planned_sets"] = _fmt_sets_num(row["indirect_planned"])
        row["active_sets"] = _fmt_sets_num(active_dec)
        row["heat_level"] = _heat_level(float(active_dec))
        weekly_rate, zone_label, zone_tone = _volume_zone_meta(active_dec, days_count)
        row["weekly_sets_rate"] = weekly_rate
        row["volume_zone_label"] = zone_label
        row["volume_zone_tone"] = zone_tone
        row["exercises_list"] = sorted(row["exercises"])[:6]
        del row["exercises"]
        row["adherence_pct"] = (
            round((float(comp_total) / float(plan_total)) * 100)
            if plan_total > 0
            else None
        )
        total_completed_dec += comp_total
        total_planned_dec += plan_total
        rows.append(row)
        by_code[code] = row

    rows.sort(key=lambda r: (-r["active_sets"], -r["planned_sets"], r["name"]))
    max_active = max((r["active_sets"] for r in rows), default=0)
    for r in rows:
        r["bar_pct"] = round((r["active_sets"] / max_active) * 100) if max_active > 0 else 0

    return {
        "date_from": date_from,
        "date_to": date_to,
        "days_count": days_count,
        "mode": mode,
        "include_indirect": include_indirect,
        "total_completed": _fmt_sets_num(total_completed_dec),
        "total_planned": _fmt_sets_num(total_planned_dec),
        "rows": rows,
        "by_code": by_code,
    }
