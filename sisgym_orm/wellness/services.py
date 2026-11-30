from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from coaching.models import DataAccessGrant
from coaching.services import require_athlete_access
from nutrition.services import build_week_strip

from .models import BodyArea, BodySide, DailyCheckIn, DiscomfortReport, WellnessSource

WELLNESS_SCALE_GUIDE = {
    "positive_1_5": "1 = Muy bajo · 2 = Bajo · 3 = Normal · 4 = Alto · 5 = Óptimo",
    "stress_1_5": "1 = Muy bajo · 2 = Bajo · 3 = Moderado · 4 = Alto · 5 = Muy alto",
    "discomfort_0_10": "0 = Sin molestia · 1–3 = Leve · 4–6 = Moderada · 7–10 = Severa (no sustituye valoración clínica)",
}


def _parse_optional_rating_1_5(val, label):
    if val is None or str(val).strip() == "":
        return None
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} debe ser un número entero entre 1 y 5.")
    if not (1 <= parsed <= 5):
        raise ValidationError(f"{label} debe estar entre 1 y 5.")
    return parsed


def _parse_optional_sleep_hours(val):
    if val is None or str(val).strip() == "":
        return None
    try:
        dec = val if isinstance(val, Decimal) else Decimal(str(val).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError("Las horas de sueño deben ser un número válido.")
    if not dec.is_finite() or dec < 0 or dec > 24:
        raise ValidationError("Las horas de sueño deben estar entre 0 y 24.")
    return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _parse_optional_int_range(val, min_v, max_v, label):
    if val is None or str(val).strip() == "":
        return None
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} debe ser un número entero válido.")
    if not (min_v <= parsed <= max_v):
        raise ValidationError(f"{label} debe estar entre {min_v} y {max_v}.")
    return parsed


def record_daily_checkin(
    *,
    actor,
    athlete_profile,
    checkin_date=None,
    sleep_hours=None,
    sleep_quality=None,
    energy_level=None,
    stress_level=None,
    motivation_level=None,
    cardio_minutes=None,
    cardio_modality="",
    steps_count=None,
    posing_minutes=None,
    notes="",
    preserve_existing_on_partial=False,
):
    """Registra o actualiza el check-in diario preservando NULL en campos omitidos."""
    resolved_date = checkin_date or timezone.localdate()
    clean_sleep = _parse_optional_sleep_hours(sleep_hours)
    clean_sq = _parse_optional_rating_1_5(sleep_quality, "Calidad de sueño")
    clean_en = _parse_optional_rating_1_5(energy_level, "Nivel de energía")
    clean_st = _parse_optional_rating_1_5(stress_level, "Nivel de estrés")
    clean_mo = _parse_optional_rating_1_5(motivation_level, "Motivación")
    clean_cardio_min = _parse_optional_int_range(cardio_minutes, 0, 600, "Minutos de cardio")
    clean_cardio_mod = (cardio_modality or "").strip()[:80]
    clean_steps = _parse_optional_int_range(steps_count, 0, 150000, "Pasos del día")
    clean_posing = _parse_optional_int_range(posing_minutes, 0, 300, "Minutos de posing/movilidad")
    clean_notes = (notes or "").strip()

    if (
        all(
            v is None
            for v in (
                clean_sleep,
                clean_sq,
                clean_en,
                clean_st,
                clean_mo,
                clean_cardio_min,
                clean_steps,
                clean_posing,
            )
        )
        and not clean_notes
        and not clean_cardio_mod
    ):
        raise ValidationError("Completa al menos un indicador de bienestar, actividad o nota.")

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.WELLNESS,
            require_edit=True,
            lock=True,
        )
        source = (
            WellnessSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else WellnessSource.COACH_MANUAL
        )
        existing = (
            DailyCheckIn.objects.select_for_update()
            .filter(athlete=athlete_profile, date=resolved_date)
            .first()
        )
        if existing is not None:
            if preserve_existing_on_partial:
                if clean_sleep is not None:
                    existing.sleep_hours = clean_sleep
                if clean_sq is not None:
                    existing.sleep_quality = clean_sq
                if clean_en is not None:
                    existing.energy_level = clean_en
                if clean_st is not None:
                    existing.stress_level = clean_st
                if clean_mo is not None:
                    existing.motivation_level = clean_mo
                if clean_cardio_min is not None:
                    existing.cardio_minutes = clean_cardio_min
                if clean_cardio_mod:
                    existing.cardio_modality = clean_cardio_mod
                if clean_steps is not None:
                    existing.steps_count = clean_steps
                if clean_posing is not None:
                    existing.posing_minutes = clean_posing
                if clean_notes:
                    existing.notes = clean_notes
            else:
                existing.sleep_hours = clean_sleep
                existing.sleep_quality = clean_sq
                existing.energy_level = clean_en
                existing.stress_level = clean_st
                existing.motivation_level = clean_mo
                existing.cardio_minutes = clean_cardio_min
                existing.cardio_modality = clean_cardio_mod
                existing.steps_count = clean_steps
                existing.posing_minutes = clean_posing
                existing.notes = clean_notes
            existing.source = source
            existing.recorded_by = actor
            existing.save()
            return existing

        return DailyCheckIn.objects.create(
            athlete=athlete_profile,
            date=resolved_date,
            sleep_hours=clean_sleep,
            sleep_quality=clean_sq,
            energy_level=clean_en,
            stress_level=clean_st,
            motivation_level=clean_mo,
            cardio_minutes=clean_cardio_min,
            cardio_modality=clean_cardio_mod,
            steps_count=clean_steps,
            posing_minutes=clean_posing,
            notes=clean_notes,
            source=source,
            recorded_by=actor,
        )


def create_discomfort_report(
    *,
    actor,
    athlete_profile,
    body_area,
    intensity,
    description,
    side=BodySide.NOT_APPLICABLE,
    workout_session=None,
    reported_at=None,
):
    """Registra una molestia física (sin diagnóstico médico), validando sesión del mismo atleta."""
    if body_area not in BodyArea.values:
        raise ValidationError("Zona corporal no válida.")
    if side not in BodySide.values:
        raise ValidationError("Lateralidad no válida.")
    try:
        clean_intensity = int(intensity)
    except (TypeError, ValueError):
        raise ValidationError("La intensidad debe ser un entero entre 0 y 10.")
    if not (0 <= clean_intensity <= 10):
        raise ValidationError("La intensidad de molestia debe estar entre 0 y 10.")

    clean_desc = (description or "").strip()
    if not clean_desc:
        raise ValidationError("Describe brevemente el contexto de la molestia.")

    if workout_session is not None and workout_session.athlete_id != athlete_profile.pk:
        raise ValidationError("La sesión de entrenamiento vinculada no pertenece a este atleta.")

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.WELLNESS,
            require_edit=True,
            lock=True,
        )
        source = (
            WellnessSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else WellnessSource.COACH_MANUAL
        )
        return DiscomfortReport.objects.create(
            athlete=athlete_profile,
            workout_session=workout_session,
            reported_at=reported_at or timezone.now(),
            body_area=body_area,
            side=side,
            intensity=clean_intensity,
            description=clean_desc,
            source=source,
            recorded_by=actor,
        )


def _avg_decimals(values, *, scale="0.1"):
    if not values:
        return None
    dec_vals = [Decimal(v) for v in values]
    return (sum(dec_vals) / Decimal(len(dec_vals))).quantize(Decimal(scale), rounding=ROUND_HALF_UP)


def build_athlete_wellness_overview(athlete_profile, reference_date=None):
    """Construye vista diaria del check-in, tira semanal y resúmenes de recuperación y molestias."""
    from .analytics import build_wellness_charts
    selected_date = reference_date or timezone.localdate()
    today_date = timezone.localdate()
    checkins = list(
        DailyCheckIn.objects.filter(athlete=athlete_profile)
        .select_related("recorded_by")
        .order_by("-date", "-created_at")
    )
    discomforts = list(
        DiscomfortReport.objects.filter(athlete=athlete_profile)
        .select_related("recorded_by", "workout_session")
        .order_by("-reported_at", "-created_at")
    )
    checkins_by_date = {c.date: c for c in checkins}
    selected_checkin = checkins_by_date.get(selected_date)
    week_days = build_week_strip(selected_date, set(checkins_by_date.keys()), today=today_date)

    window_start = today_date - timedelta(days=6)
    recent_checkins = [c for c in checkins if window_start <= c.date <= today_date]
    fourteen_days_ago = timezone.now() - timedelta(days=14)
    recent_discomforts = [d for d in discomforts if d.reported_at >= fourteen_days_ago]

    return {
        "checkins": checkins,
        "wellness_charts": build_wellness_charts(checkins, discomforts, selected_date),
        "selected_checkin": selected_checkin,
        "selected_date": selected_date,
        "selected_date_iso": selected_date.isoformat(),
        "prev_date_iso": (selected_date - timedelta(days=1)).isoformat(),
        "next_date_iso": (selected_date + timedelta(days=1)).isoformat(),
        "is_selected_today": selected_date == today_date,
        "week_days": week_days,
        "latest_checkin": checkins[0] if checkins else None,
        "discomforts": discomforts,
        "recent_discomforts": recent_discomforts,
        "total_checkins": len(checkins),
        "days_checked_7d": len(recent_checkins),
        "recent_discomfort_count": len(recent_discomforts),
        "avg_sleep_hours_7d": _avg_decimals([c.sleep_hours for c in recent_checkins if c.sleep_hours is not None]),
        "avg_sleep_quality_7d": _avg_decimals([c.sleep_quality for c in recent_checkins if c.sleep_quality is not None]),
        "avg_energy_7d": _avg_decimals([c.energy_level for c in recent_checkins if c.energy_level is not None]),
        "avg_stress_7d": _avg_decimals([c.stress_level for c in recent_checkins if c.stress_level is not None]),
        "avg_motivation_7d": _avg_decimals([c.motivation_level for c in recent_checkins if c.motivation_level is not None]),
        "scale_guide": WELLNESS_SCALE_GUIDE,
    }
