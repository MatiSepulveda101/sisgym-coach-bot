import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounts.models import CoachProfile
from coaching.models import DataAccessGrant
from coaching.services import require_athlete_access
from exercises.models import Exercise
from exercises.services import can_view_exercise

from .models import (
    MesocyclePhase,
    PlannedExercise,
    PlannedSession,
    PlannedSet,
    PlanRevision,
    RoutineTemplate,
    SetType,
    TemplateExercise,
    TemplateSession,
    TemplateSet,
    TrainingPlan,
)


def _assert_coach_or_staff(user):
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        raise PermissionDenied("Debes iniciar sesión con una cuenta activa.")
    if not user.is_staff and not CoachProfile.objects.filter(pk=user.pk).exists():
        raise PermissionDenied("Esta acción requiere un perfil de entrenador activo.")


def validate_set_prescription_for_exercise(exercise, set_data):
    """Valida que los objetivos de la serie sean coherentes con el tracking_type del ejercicio."""
    reps_min = set_data.get("target_reps_min")
    reps_max = set_data.get("target_reps_max")
    load_kg = set_data.get("target_load_kg")
    load_adj = set_data.get("load_adjustment_pct")
    duration_s = set_data.get("target_duration_seconds")
    distance_m = set_data.get("target_distance_meters")
    rir = set_data.get("target_rir")
    rpe = set_data.get("target_rpe")
    rest_s = set_data.get("rest_seconds")

    if reps_min is not None and reps_max is not None and reps_min > reps_max:
        raise ValidationError("El rango de repeticiones es inválido: el mínimo no puede superar al máximo.")
    for val, label in ((reps_min, "repeticiones"), (reps_max, "repeticiones"), (load_kg, "carga"), (duration_s, "duración"), (distance_m, "distancia"), (rest_s, "descanso")):
        if val is not None and val < 0:
            raise ValidationError(f"El valor de {label} no puede ser negativo.")
    if rir is not None and not (0 <= rir <= 10):
        raise ValidationError("El RIR objetivo debe estar entre 0 y 10.")
    if rpe is not None and not (Decimal("0") <= Decimal(rpe) <= Decimal("10")):
        raise ValidationError("El RPE objetivo debe estar entre 0 y 10.")

    t = exercise.tracking_type
    if t == Exercise.TrackingType.REPS_LOAD:
        if duration_s is not None or distance_m is not None:
            raise ValidationError(f"El ejercicio '{exercise.name}' registra repeticiones y carga; no admite duración ni distancia objetivo.")
        if exercise.load_type == Exercise.LoadType.NONE and load_kg is not None:
            raise ValidationError(f"El ejercicio '{exercise.name}' no admite carga en kg.")
    elif t == Exercise.TrackingType.REPS_ONLY:
        if load_kg is not None or load_adj is not None or duration_s is not None or distance_m is not None:
            raise ValidationError(f"El ejercicio '{exercise.name}' es de solo repeticiones; no admite carga, duración ni distancia.")
    elif t == Exercise.TrackingType.DURATION:
        if reps_min is not None or reps_max is not None or load_kg is not None or load_adj is not None or distance_m is not None:
            raise ValidationError(f"El ejercicio '{exercise.name}' registra duración en segundos; no admite repeticiones, carga ni distancia.")
    elif t == Exercise.TrackingType.DISTANCE_DURATION:
        if reps_min is not None or reps_max is not None or load_kg is not None or load_adj is not None:
            raise ValidationError(f"El ejercicio '{exercise.name}' registra distancia y duración; no admite repeticiones ni carga.")


def _round_half_kg(value):
    return (value * Decimal("2")).quantize(Decimal("1"), rounding=ROUND_HALF_UP) / Decimal("2")


def _build_timed_sets(exercise, sets_count, duration_seconds, distance_meters):
    count = max(1, sets_count)
    if exercise.tracking_type == Exercise.TrackingType.DURATION:
        return [
            {
                "set_type": SetType.WORKING,
                "target_duration_seconds": duration_seconds or 45,
                "rest_seconds": 60,
                "notes": "Mantener alineación y control respiratorio durante todo el sostén.",
            }
            for _ in range(count)
        ]
    return [
        {
            "set_type": SetType.WORKING,
            "target_duration_seconds": duration_seconds or 180,
            "target_distance_meters": distance_meters or Decimal("500"),
            "rest_seconds": 90,
            "notes": "Ritmo constante y técnica limpia.",
        }
        for _ in range(count)
    ]


def _build_warmup_sets(warmup_sets, allow_load, reference_load_kg):
    sets = []
    for idx in range(max(0, warmup_sets)):
        pct_approx = Decimal("0.50") if idx == 0 else min(Decimal("0.85"), Decimal("0.75") + Decimal("0.05") * (idx - 1))
        approx_load = (
            _round_half_kg(Decimal(reference_load_kg) * pct_approx)
            if (allow_load and reference_load_kg is not None)
            else None
        )
        sets.append(
            {
                "set_type": SetType.WARMUP,
                "target_reps_min": 10 if idx == 0 else 5,
                "target_reps_max": 12 if idx == 0 else 6,
                "target_load_kg": approx_load,
                "rest_seconds": 60 if idx == 0 else 90,
                "target_rir": 4 if idx == 0 else 3,
                "notes": "Serie de aproximación: velocidad controlada, sin fatiga.",
            }
        )
    return sets


def build_ibon_suberbiola_sets(
    *,
    exercise,
    warmup_sets=2,
    top_reps_min=6,
    top_reps_max=8,
    top_load_kg=None,
    top_rir=1,
    top_rest_seconds=210,
    backoff_count=2,
    backoff_reps_min=9,
    backoff_reps_max=12,
    backoff_drop_pct=Decimal("-12.50"),
    backoff_rir=1,
    backoff_rest_seconds=150,
    duration_seconds=45,
    distance_meters=None,
):
    """Genera prescripciones estructuradas siguiendo la metodología Top Set + Back-off + RIR."""
    if exercise.tracking_type in (Exercise.TrackingType.DURATION, Exercise.TrackingType.DISTANCE_DURATION):
        return _build_timed_sets(exercise, backoff_count + 1, duration_seconds, distance_meters)

    allow_load = exercise.tracking_type == Exercise.TrackingType.REPS_LOAD
    sets = _build_warmup_sets(warmup_sets, allow_load, top_load_kg)

    sets.append(
        {
            "set_type": SetType.TOP_SET,
            "target_reps_min": top_reps_min,
            "target_reps_max": top_reps_max,
            "target_load_kg": top_load_kg if allow_load else None,
            "rest_seconds": top_rest_seconds,
            "target_rir": top_rir,
            "notes": "Top Set principal: máxima tensión mecánica respetando el estándar técnico.",
        }
    )

    if backoff_count > 0:
        backoff_load = None
        if allow_load and top_load_kg is not None and backoff_drop_pct is not None:
            factor = Decimal("1") + (Decimal(backoff_drop_pct) / Decimal("100"))
            backoff_load = _round_half_kg(max(Decimal("0"), Decimal(top_load_kg) * factor))
        for idx in range(backoff_count):
            sets.append(
                {
                    "set_type": SetType.BACKOFF,
                    "target_reps_min": backoff_reps_min,
                    "target_reps_max": backoff_reps_max,
                    "target_load_kg": backoff_load,
                    "load_adjustment_pct": backoff_drop_pct if allow_load else None,
                    "rest_seconds": backoff_rest_seconds,
                    "target_rir": backoff_rir,
                    "notes": f"Back-off {idx + 1}: acumular volumen efectivo reduciendo carga respecto al Top Set.",
                }
            )
    return sets


def build_linear_sets(
    *,
    exercise,
    working_sets=3,
    warmup_sets=0,
    reps_min=8,
    reps_max=10,
    load_kg=None,
    rir=2,
    rest_seconds=150,
    duration_seconds=45,
    distance_meters=None,
):
    """Genera series lineales uniformes de trabajo (SetType.WORKING) con aproximación opcional."""
    if exercise.tracking_type in (Exercise.TrackingType.DURATION, Exercise.TrackingType.DISTANCE_DURATION):
        return _build_timed_sets(exercise, working_sets, duration_seconds, distance_meters)

    allow_load = exercise.tracking_type == Exercise.TrackingType.REPS_LOAD
    sets = _build_warmup_sets(warmup_sets, allow_load, load_kg)
    for idx in range(max(1, working_sets)):
        sets.append(
            {
                "set_type": SetType.WORKING,
                "target_reps_min": reps_min,
                "target_reps_max": reps_max,
                "target_load_kg": load_kg if allow_load else None,
                "rest_seconds": rest_seconds,
                "target_rir": rir,
                "notes": f"Serie de trabajo {idx + 1} (carga lineal uniforme).",
            }
        )
    return sets


def _create_exercise_sets(set_model, fk_kwargs, sets_data):
    for idx, s in enumerate(sets_data, start=1):
        set_model.objects.create(
            **fk_kwargs,
            position=idx,
            set_type=s.get("set_type") or SetType.WORKING,
            target_reps_min=s.get("target_reps_min"),
            target_reps_max=s.get("target_reps_max"),
            target_load_kg=s.get("target_load_kg"),
            load_adjustment_pct=s.get("load_adjustment_pct"),
            target_duration_seconds=s.get("target_duration_seconds"),
            target_distance_meters=s.get("target_distance_meters"),
            rest_seconds=s.get("rest_seconds"),
            target_rir=s.get("target_rir"),
            target_rpe=s.get("target_rpe"),
            notes=(s.get("notes") or "").strip(),
        )


def _reindex_positioned(items_qs):
    remaining = list(items_qs.order_by("position"))
    for idx, item in enumerate(remaining, start=1):
        if item.position != idx:
            item.position = idx
            item.save(update_fields=["position"])


def _reindex_session_exercises(items_qs):
    _reindex_positioned(items_qs)


def _reindex_sessions(sessions_qs):
    """Reindexa secuencialmente las posiciones (1..N) de las sesiones restantes tras un borrado."""
    _reindex_positioned(sessions_qs)


def _swap_session_exercise(items_qs, item, direction):
    items = list(items_qs.order_by("position"))
    idx = next((i for i, row in enumerate(items) if row.pk == item.pk), None)
    if idx is None or direction not in ("up", "down"):
        return item
    target_idx = idx - 1 if direction == "up" else idx + 1
    if not (0 <= target_idx < len(items)):
        return item
    other = items[target_idx]
    temp_pos = items[-1].position + 1
    orig_pos = item.position
    other_pos = other.position
    item.position = temp_pos
    item.save(update_fields=["position"])
    other.position = orig_pos
    other.save(update_fields=["position"])
    item.position = other_pos
    item.save(update_fields=["position"])
    return item


def _opt_int(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Los valores numéricos de las series deben ser enteros válidos.") from exc


def _opt_dec(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError("El peso o ajuste numérico ingresado no es válido.") from exc


def parse_custom_sets_json(*, exercise, raw_sets_json, fallback_rest_seconds=180):
    """Convierte la lista JSON de series editadas manualmente en prescripciones validadas."""
    try:
        payload = json.loads(raw_sets_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValidationError("Formato inválido en la configuración manual de series.") from exc
    if not isinstance(payload, list) or not payload:
        raise ValidationError("Debes definir al menos una serie para el ejercicio.")
    if len(payload) > 30:
        raise ValidationError("Un ejercicio no puede superar las 30 series en una misma sesión.")

    t = exercise.tracking_type
    allow_load = t == Exercise.TrackingType.REPS_LOAD and exercise.load_type != Exercise.LoadType.NONE
    is_reps = t in (Exercise.TrackingType.REPS_LOAD, Exercise.TrackingType.REPS_ONLY)
    is_timed = t in (Exercise.TrackingType.DURATION, Exercise.TrackingType.DISTANCE_DURATION)

    parsed_sets = []
    for row in payload:
        if not isinstance(row, dict):
            raise ValidationError("Cada serie personalizada debe tener un formato válido.")
        set_type = row.get("set_type") or SetType.WORKING
        if set_type not in SetType.values:
            raise ValidationError("Tipo de serie no válido.")

        r_min = _opt_int(row.get("target_reps_min")) if is_reps else None
        r_max = _opt_int(row.get("target_reps_max")) if is_reps else None
        if r_min is not None and r_max is None:
            r_max = r_min
        elif r_max is not None and r_min is None:
            r_min = r_max

        load_kg = _opt_dec(row.get("target_load_kg")) if allow_load else None
        load_adj = _opt_dec(row.get("load_adjustment_pct")) if (allow_load and set_type == SetType.BACKOFF) else None
        dur_s = _opt_int(row.get("target_duration_seconds")) if is_timed else None
        dist_m = _opt_dec(row.get("target_distance_meters")) if t == Exercise.TrackingType.DISTANCE_DURATION else None
        rir = _opt_int(row.get("target_rir"))
        rest_s = _opt_int(row.get("rest_seconds"))
        if rest_s is None:
            rest_s = fallback_rest_seconds

        s_dict = {
            "set_type": set_type,
            "target_reps_min": r_min,
            "target_reps_max": r_max,
            "target_load_kg": load_kg,
            "load_adjustment_pct": load_adj,
            "target_duration_seconds": dur_s,
            "target_distance_meters": dist_m,
            "rest_seconds": rest_s,
            "target_rir": rir,
            "notes": (row.get("notes") or "")[:255].strip(),
        }
        validate_set_prescription_for_exercise(exercise, s_dict)
        parsed_sets.append(s_dict)
    return parsed_sets


def create_routine_template(*, actor, data):
    _assert_coach_or_staff(actor)
    coach = CoachProfile.objects.filter(pk=actor.pk).first()
    if coach is None:
        raise PermissionDenied("Debes contar con perfil de entrenador para crear plantillas.")
    return RoutineTemplate.objects.create(
        owner=coach,
        name=data["name"].strip(),
        description=(data.get("description") or "").strip(),
        objective=(data.get("objective") or "").strip(),
        mesocycle_phase=data.get("mesocycle_phase") or MesocyclePhase.INTENSIFICATION,
        progression_guidelines=(data.get("progression_guidelines") or "").strip(),
        target_days_per_week=data.get("target_days_per_week"),
    )


def add_session_to_template(*, actor, template, data):
    _assert_coach_or_staff(actor)
    if template.owner_id != actor.pk and not actor.is_staff:
        raise PermissionDenied("Solo el entrenador propietario puede editar esta plantilla.")
    with transaction.atomic():
        locked = RoutineTemplate.objects.select_for_update().get(pk=template.pk)
        next_pos = (locked.sessions.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        return TemplateSession.objects.create(
            template=locked,
            name=data["name"].strip(),
            position=next_pos,
            focus_note=(data.get("focus_note") or "").strip(),
            estimated_duration_minutes=data.get("estimated_duration_minutes"),
            instructions=(data.get("instructions") or "").strip(),
        )


def _bump_session_edit_version(session_obj, operation_key=None):
    session_obj.edit_version = (session_obj.edit_version or 1) + 1
    fields = ["edit_version", "updated_at"]
    if operation_key is not None:
        session_obj.last_operation_key = operation_key
        fields.append("last_operation_key")
    session_obj.save(update_fields=fields)


def _normalize_uuid(raw, *, field_label="identificador de operación"):
    val = (str(raw).strip() if raw is not None else "")
    if not val:
        return None
    try:
        return uuid.UUID(val)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"El {field_label} no es un UUID válido.") from exc


def _fmt_dec_compact(value):
    if value is None:
        return None
    d = Decimal(str(value))
    txt = format(d, "f")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt or "0"


def summarize_exercise_sets(sets_iterable, *, tracking_type="reps_load", load_type="external"):
    """Resume fielmente las series de un ejercicio sin homogeneizar series mixtas en silencio."""
    sets = list(sets_iterable)
    total = len(sets)
    sets_payload = [
        {
            "set_type": s.set_type,
            "target_reps_min": s.target_reps_min,
            "target_reps_max": s.target_reps_max,
            "target_load_kg": _fmt_dec_compact(s.target_load_kg),
            "load_adjustment_pct": _fmt_dec_compact(s.load_adjustment_pct),
            "target_duration_seconds": s.target_duration_seconds,
            "target_distance_meters": _fmt_dec_compact(s.target_distance_meters),
            "target_rir": s.target_rir,
            "target_rpe": _fmt_dec_compact(s.target_rpe),
            "rest_seconds": s.rest_seconds,
            "notes": s.notes or "",
        }
        for s in sets
    ]

    if not sets:
        return {
            "total_sets": 0,
            "working_sets_count": 0,
            "warmup_sets_count": 0,
            "top_sets_count": 0,
            "backoff_sets_count": 0,
            "is_mixed": False,
            "mixed_label": "",
            "reps_display": "",
            "reps_input": "",
            "load_display": "",
            "load_input": "",
            "rir_display": "",
            "rir_input": "",
            "rest_display": "",
            "rest_input": "180",
            "duration_display": "",
            "duration_input": "",
            "distance_display": "",
            "distance_input": "",
            "sets_payload": sets_payload,
        }

    warmup_count = sum(1 for s in sets if s.set_type == SetType.WARMUP)
    top_count = sum(1 for s in sets if s.set_type == SetType.TOP_SET)
    backoff_count = sum(1 for s in sets if s.set_type == SetType.BACKOFF)
    working_count = sum(1 for s in sets if s.set_type == SetType.WORKING)
    other_count = total - warmup_count - top_count - backoff_count - working_count

    distinct_types = {s.set_type for s in sets}
    reps_pairs = {(s.target_reps_min, s.target_reps_max) for s in sets}
    loads = {s.target_load_kg for s in sets}
    rirs = {s.target_rir for s in sets}
    rests = {s.rest_seconds for s in sets}
    durations = {s.target_duration_seconds for s in sets}
    distances = {s.target_distance_meters for s in sets}

    is_mixed = (
        len(distinct_types) > 1
        or any(t != SetType.WORKING for t in distinct_types)
        or len(reps_pairs) > 1
        or len(loads) > 1
        or len(rirs) > 1
        or len(rests) > 1
        or len(durations) > 1
        or len(distances) > 1
    )

    mixed_parts = []
    if warmup_count:
        mixed_parts.append(f"{warmup_count} aprox")
    if top_count:
        mixed_parts.append(f"{top_count} Top")
    if backoff_count:
        mixed_parts.append(f"{backoff_count} Back-off")
    if working_count and (warmup_count or top_count or backoff_count or other_count):
        mixed_parts.append(f"{working_count} efect.")
    if other_count:
        mixed_parts.append(f"{other_count} esp.")
    mixed_label = f"Varias ({' · '.join(mixed_parts)})" if mixed_parts else (f"Varias ({total} series)" if is_mixed else "")

    if len(reps_pairs) == 1:
        rmin, rmax = next(iter(reps_pairs))
        if rmin is None and rmax is None:
            reps_input = ""
        elif rmin == rmax:
            reps_input = str(rmin)
        else:
            reps_input = f"{rmin or 0}-{rmax or 0}"
        reps_display = reps_input or "—"
    else:
        reps_display = "Varias"
        reps_input = ""

    allow_load = tracking_type == Exercise.TrackingType.REPS_LOAD and load_type != Exercise.LoadType.NONE
    if not allow_load:
        load_display = "—"
        load_input = ""
    elif len(loads) == 1:
        single_load = next(iter(loads))
        load_input = _fmt_dec_compact(single_load) or ""
        load_display = f"{load_input} kg" if load_input else "—"
    else:
        load_display = "Varias"
        load_input = ""

    if len(rirs) == 1:
        single_rir = next(iter(rirs))
        rir_input = str(single_rir) if single_rir is not None else ""
        rir_display = f"RIR {rir_input}" if rir_input else "—"
    else:
        rir_display = "Varias"
        rir_input = ""

    if len(rests) == 1:
        single_rest = next(iter(rests))
        rest_input = str(single_rest) if single_rest is not None else ""
        rest_display = f"{rest_input} s" if rest_input else "—"
    else:
        rest_display = "Varias"
        rest_input = ""

    if len(durations) == 1:
        single_dur = next(iter(durations))
        duration_input = str(single_dur) if single_dur is not None else ""
        duration_display = f"{duration_input} s" if duration_input else "—"
    else:
        duration_display = "Varias"
        duration_input = ""

    if len(distances) == 1:
        single_dist = next(iter(distances))
        distance_input = _fmt_dec_compact(single_dist) or ""
        distance_display = f"{distance_input} m" if distance_input else "—"
    else:
        distance_display = "Varias"
        distance_input = ""

    return {
        "total_sets": total,
        "working_sets_count": working_count,
        "warmup_sets_count": warmup_count,
        "top_sets_count": top_count,
        "backoff_sets_count": backoff_count,
        "is_mixed": is_mixed,
        "mixed_label": mixed_label,
        "reps_display": reps_display,
        "reps_input": reps_input,
        "load_display": load_display,
        "load_input": load_input,
        "rir_display": rir_display,
        "rir_input": rir_input,
        "rest_display": rest_display,
        "rest_input": rest_input,
        "duration_display": duration_display,
        "duration_input": duration_input,
        "distance_display": distance_display,
        "distance_input": distance_input,
        "sets_payload": sets_payload,
    }


def attach_session_editor_summaries(sessions):
    """Adjunta resumen compacto y payload JSON fiel a cada ejercicio de las sesiones dadas."""
    for sess in sessions:
        for ex_entry in sess.exercises.all():
            ex = ex_entry.exercise
            summary = summarize_exercise_sets(
                ex_entry.sets.all(),
                tracking_type=ex.tracking_type,
                load_type=ex.load_type,
            )
            ex_entry.compact_summary = summary
            ex_entry.sets_json_initial = json.dumps(summary["sets_payload"])


def _apply_session_metadata(sess, data, *, include_date=False):
    """Aplica cambios de nombre, enfoque, duración e indicaciones (y fecha opcional) a una sesión."""
    update_fields = ["name", "focus_note", "estimated_duration_minutes", "instructions", "edit_version", "updated_at"]
    sess.name = data["name"].strip()[:150]
    sess.focus_note = (data.get("focus_note") or "").strip()[:200]
    sess.estimated_duration_minutes = data.get("estimated_duration_minutes")
    sess.instructions = (data.get("instructions") or "").strip()
    sess.edit_version = (sess.edit_version or 1) + 1
    if include_date:
        sess.scheduled_date = data.get("scheduled_date")
        update_fields.append("scheduled_date")
    sess.save(update_fields=update_fields)
    return sess


def update_template_session(*, actor, template_session, data):
    """Edita metadatos de una sesión modelo dentro de una plantilla propiedad del entrenador."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_tmpl = RoutineTemplate.objects.select_for_update().get(pk=template_session.template_id)
        if locked_tmpl.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede editar esta plantilla.")
        locked_sess = TemplateSession.objects.select_for_update().get(pk=template_session.pk, template=locked_tmpl)
        return _apply_session_metadata(locked_sess, data, include_date=False)


def delete_template_session(*, actor, template_session):
    """Elimina una sesión de plantilla junto con sus ejercicios/series y reindexa las restantes."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_tmpl = RoutineTemplate.objects.select_for_update().get(pk=template_session.template_id)
        if locked_tmpl.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede editar esta plantilla.")
        locked_sess = TemplateSession.objects.select_for_update().get(pk=template_session.pk, template=locked_tmpl)
        TemplateSet.objects.filter(template_exercise__template_session=locked_sess).delete()
        locked_sess.exercises.all().delete()
        locked_sess.delete()
        _reindex_sessions(locked_tmpl.sessions)


def add_exercise_to_template_session(*, actor, template_session, exercise, sets_data, exercise_meta=None):
    _assert_coach_or_staff(actor)
    if template_session.template.owner_id != actor.pk and not actor.is_staff:
        raise PermissionDenied("Solo el entrenador propietario puede modificar esta plantilla.")
    if not can_view_exercise(actor, exercise):
        raise PermissionDenied("No tienes acceso al ejercicio seleccionado.")
    if not sets_data:
        raise ValidationError("Debes incluir al menos una serie prescrita para el ejercicio.")

    for s in sets_data:
        validate_set_prescription_for_exercise(exercise, s)

    meta = exercise_meta or {}
    with transaction.atomic():
        locked_sess = TemplateSession.objects.select_for_update().get(pk=template_session.pk)
        next_pos = (locked_sess.exercises.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        tex = TemplateExercise.objects.create(
            template_session=locked_sess,
            exercise=exercise,
            position=next_pos,
            block_label=(meta.get("block_label") or "").strip(),
            target_tempo=(meta.get("target_tempo") or exercise.recommended_tempo or "").strip(),
            technical_standard=(meta.get("technical_standard") or "").strip(),
            progression_rule=(meta.get("progression_rule") or "").strip(),
            instructions=(meta.get("instructions") or "").strip(),
        )
        _create_exercise_sets(TemplateSet, {"template_exercise": tex}, sets_data)
        _bump_session_edit_version(locked_sess)
        return tex


def _apply_exercise_metadata(entry, *, instructions=None, technical_standard=None, metadata=None):
    meta = metadata or {}
    if instructions is not None:
        entry.instructions = instructions.strip()
    elif "instructions" in meta:
        entry.instructions = (meta["instructions"] or "").strip()
    if technical_standard is not None:
        entry.technical_standard = technical_standard.strip()
    elif "technical_standard" in meta:
        entry.technical_standard = (meta["technical_standard"] or "").strip()[:255]
    for attr, limit in (("target_tempo", 32), ("progression_rule", 255), ("block_label", 64)):
        if attr in meta:
            setattr(entry, attr, (meta[attr] or "").strip()[:limit])
    entry.save(update_fields=["instructions", "technical_standard", "target_tempo", "progression_rule", "block_label"])


def update_template_exercise(
    *,
    actor,
    template_exercise,
    sets_data,
    instructions=None,
    technical_standard=None,
    metadata=None,
):
    _assert_coach_or_staff(actor)
    if not sets_data:
        raise ValidationError("Debes incluir al menos una serie prescrita para el ejercicio.")
    for s in sets_data:
        validate_set_prescription_for_exercise(template_exercise.exercise, s)

    with transaction.atomic():
        locked_tex = TemplateExercise.objects.select_for_update().select_related("template_session__template").get(
            pk=template_exercise.pk
        )
        if locked_tex.template_session.template.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede modificar esta plantilla.")
        _apply_exercise_metadata(
            locked_tex,
            instructions=instructions,
            technical_standard=technical_standard,
            metadata=metadata,
        )
        locked_tex.sets.all().delete()
        _create_exercise_sets(TemplateSet, {"template_exercise": locked_tex}, sets_data)
        locked_sess = TemplateSession.objects.select_for_update().get(pk=locked_tex.template_session_id)
        _bump_session_edit_version(locked_sess)
        return locked_tex


def delete_template_exercise(*, actor, template_exercise):
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_tex = TemplateExercise.objects.select_for_update().select_related("template_session__template").get(
            pk=template_exercise.pk
        )
        sess = TemplateSession.objects.select_for_update().get(pk=locked_tex.template_session_id)
        if sess.template.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede modificar esta plantilla.")
        locked_tex.sets.all().delete()
        locked_tex.delete()
        _reindex_session_exercises(sess.exercises)
        _bump_session_edit_version(sess)


def move_template_exercise(*, actor, template_exercise, direction):
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_tex = TemplateExercise.objects.select_for_update().select_related("template_session__template").get(
            pk=template_exercise.pk
        )
        sess = TemplateSession.objects.select_for_update().get(pk=locked_tex.template_session_id)
        if sess.template.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede reordenar esta plantilla.")
        moved = _swap_session_exercise(sess.exercises, locked_tex, direction)
        _bump_session_edit_version(sess)
        return moved


def _clone_session_exercises(
    source_exercises,
    *,
    target_session,
    session_fk_name,
    ex_model,
    set_model,
    ex_fk_name,
    rir_delta=0,
    load_delta_kg=None,
    is_deload=False,
):
    for src_ex in source_exercises:
        new_ex = ex_model.objects.create(
            **{session_fk_name: target_session},
            exercise=src_ex.exercise,
            position=src_ex.position,
            block_label=src_ex.block_label,
            target_tempo=src_ex.target_tempo,
            technical_standard=src_ex.technical_standard,
            progression_rule=src_ex.progression_rule,
            instructions=src_ex.instructions,
        )
        raw_sets = list(src_ex.sets.all())
        if is_deload:
            warmups = [st for st in raw_sets if st.set_type == SetType.WARMUP]
            effectives = [st for st in raw_sets if st.set_type != SetType.WARMUP]
            keep_count = max(1, (len(effectives) + 1) // 2) if effectives else 0
            sets_to_copy = warmups + effectives[:keep_count]
        else:
            sets_to_copy = raw_sets

        for idx_s, src_set in enumerate(sets_to_copy, start=1):
            resolved_rir = src_set.target_rir
            if is_deload:
                if src_set.set_type != SetType.WARMUP:
                    resolved_rir = 4
            elif rir_delta and resolved_rir is not None and src_set.set_type != SetType.WARMUP:
                resolved_rir = max(0, resolved_rir - rir_delta)
            resolved_load = src_set.target_load_kg
            if not is_deload and load_delta_kg and resolved_load is not None and src_set.set_type != SetType.WARMUP:
                resolved_load = max(Decimal("0"), resolved_load + Decimal(load_delta_kg))
            resolved_notes = src_set.notes
            if is_deload and src_set.set_type != SetType.WARMUP and not resolved_notes:
                resolved_notes = "Descarga (-50% volumen)"
            set_model.objects.create(
                **{ex_fk_name: new_ex},
                position=idx_s if is_deload else src_set.position,
                set_type=src_set.set_type,
                target_reps_min=src_set.target_reps_min,
                target_reps_max=src_set.target_reps_max,
                target_load_kg=resolved_load,
                load_adjustment_pct=src_set.load_adjustment_pct,
                target_duration_seconds=src_set.target_duration_seconds,
                target_distance_meters=src_set.target_distance_meters,
                rest_seconds=src_set.rest_seconds,
                target_rir=resolved_rir,
                target_rpe=src_set.target_rpe,
                notes=resolved_notes,
            )


def _copy_exercises_into_planned_session(
    source_exercises, target_planned_session, *, rir_delta=0, load_delta_kg=None, is_deload=False
):
    _clone_session_exercises(
        source_exercises,
        target_session=target_planned_session,
        session_fk_name="planned_session",
        ex_model=PlannedExercise,
        set_model=PlannedSet,
        ex_fk_name="planned_exercise",
        rir_delta=rir_delta,
        load_delta_kg=load_delta_kg,
        is_deload=is_deload,
    )


def duplicate_template_session(*, actor, template_session, new_name="", focus_note=None, operation_key=None):
    """Duplica profundamente una sesión de plantilla para repetirla en otro día."""
    _assert_coach_or_staff(actor)
    op_key = _normalize_uuid(operation_key)
    with transaction.atomic():
        locked_tmpl = RoutineTemplate.objects.select_for_update().get(pk=template_session.template_id)
        if locked_tmpl.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede editar esta plantilla.")
        if op_key is not None and locked_tmpl.last_operation_key == op_key:
            existing = locked_tmpl.sessions.filter(last_operation_key=op_key).first()
            if existing is not None:
                return existing
        src = (
            TemplateSession.objects.prefetch_related("exercises__sets", "exercises__exercise")
            .get(pk=template_session.pk, template=locked_tmpl)
        )
        next_pos = (locked_tmpl.sessions.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        cloned = TemplateSession.objects.create(
            template=locked_tmpl,
            name=(new_name or f"{src.name} (copia)").strip()[:150],
            position=next_pos,
            focus_note=src.focus_note if focus_note is None else focus_note.strip()[:200],
            estimated_duration_minutes=src.estimated_duration_minutes,
            instructions=src.instructions,
            last_operation_key=op_key,
        )
        _clone_session_exercises(
            src.exercises.all(),
            target_session=cloned,
            session_fk_name="template_session",
            ex_model=TemplateExercise,
            set_model=TemplateSet,
            ex_fk_name="template_exercise",
        )
        if op_key is not None:
            locked_tmpl.last_operation_key = op_key
            locked_tmpl.save(update_fields=["last_operation_key", "updated_at"])
        return cloned


def duplicate_planned_session(*, actor, planned_session, new_name="", scheduled_date=None, focus_note=None, operation_key=None):
    """Duplica profundamente una sesión con sus ejercicios y series en el borrador activo (creándolo si viene de una revisión publicada)."""
    _assert_coach_or_staff(actor)
    op_key = _normalize_uuid(operation_key)
    with transaction.atomic():
        src = (
            PlannedSession.objects.prefetch_related("exercises__sets", "exercises__exercise")
            .select_related("plan_revision__plan__athlete__user")
            .get(pk=planned_session.pk)
        )
        locked_plan = (
            TrainingPlan.objects.select_for_update()
            .select_related("athlete__user")
            .get(pk=src.plan_revision.plan_id)
        )
        require_athlete_access(
            actor,
            locked_plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        source_rev = PlanRevision.objects.select_for_update().get(pk=src.plan_revision_id)
        if source_rev.status == PlanRevision.Status.DRAFT:
            target_rev = source_rev
        else:
            target_rev = (
                locked_plan.revisions.select_for_update()
                .filter(status=PlanRevision.Status.DRAFT)
                .first()
            )
            if target_rev is None:
                target_rev = create_new_plan_revision(
                    actor=actor,
                    plan=locked_plan,
                    change_reason=f"Repetir sesión {src.name}",
                )

        if op_key is not None and target_rev.last_operation_key == op_key:
            existing = target_rev.sessions.filter(last_operation_key=op_key).first()
            if existing is not None:
                return existing

        next_pos = (target_rev.sessions.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        cloned = PlannedSession.objects.create(
            plan_revision=target_rev,
            name=(new_name or f"{src.name} (copia)").strip()[:150],
            scheduled_date=scheduled_date,
            position=next_pos,
            focus_note=src.focus_note if focus_note is None else focus_note.strip()[:200],
            estimated_duration_minutes=src.estimated_duration_minutes,
            instructions=src.instructions,
            last_operation_key=op_key,
        )
        _copy_exercises_into_planned_session(src.exercises.all(), cloned)
        if op_key is not None:
            target_rev.last_operation_key = op_key
            target_rev.save(update_fields=["last_operation_key"])
        return cloned


def _lock_draft_planned_session(actor, planned_session, *, not_draft_msg):
    locked_sess = (
        PlannedSession.objects.select_for_update()
        .select_related("plan_revision__plan__athlete__user")
        .get(pk=planned_session.pk)
    )
    locked_rev = PlanRevision.objects.select_for_update().get(pk=locked_sess.plan_revision_id)
    require_athlete_access(
        actor,
        locked_rev.plan.athlete,
        DataAccessGrant.Category.TRAINING,
        require_edit=True,
        lock=True,
    )
    if locked_rev.status != PlanRevision.Status.DRAFT:
        raise ValidationError(not_draft_msg)
    return locked_sess, locked_rev


def reschedule_planned_session(*, actor, planned_session, scheduled_date, new_name=None):
    """Actualiza la fecha programada (y opcionalmente el nombre) de una sesión en revisión borrador."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_sess, _ = _lock_draft_planned_session(
            actor,
            planned_session,
            not_draft_msg="Solo puedes reprogramar fechas dentro de una revisión en borrador.",
        )
        update_fields = ["scheduled_date", "edit_version", "updated_at"]
        locked_sess.scheduled_date = scheduled_date
        locked_sess.edit_version = (locked_sess.edit_version or 1) + 1
        if new_name is not None and new_name.strip():
            locked_sess.name = new_name.strip()[:150]
            update_fields.append("name")
        locked_sess.save(update_fields=update_fields)
        return locked_sess


def update_planned_session(*, actor, planned_session, data):
    """Edita metadatos y fecha programada de una sesión en revisión borrador sin registros."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_sess, _ = _lock_draft_planned_session(
            actor,
            planned_session,
            not_draft_msg="Solo puedes editar sesiones dentro de una revisión en borrador.",
        )
        if locked_sess.workout_sessions.exists():
            raise ValidationError("Esta sesión ya fue iniciada y no admite edición.")
        return _apply_session_metadata(locked_sess, data, include_date=True)


def delete_planned_session(*, actor, planned_session):
    """Elimina una sesión de borrador sin registros junto con sus ejercicios/series y reindexa."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_sess, locked_rev = _lock_draft_planned_session(
            actor,
            planned_session,
            not_draft_msg="No se pueden eliminar sesiones de una revisión publicada.",
        )
        if locked_sess.workout_sessions.exists():
            raise ValidationError("Esta sesión ya fue iniciada y no puede eliminarse.")
        PlannedSet.objects.filter(planned_exercise__planned_session=locked_sess).delete()
        locked_sess.exercises.all().delete()
        locked_sess.superseded_by_sessions.update(supersedes=None)
        locked_sess.delete()
        _reindex_sessions(locked_rev.sessions)


def assign_template_to_athlete(
    *,
    actor,
    template,
    athlete_profile,
    name="",
    objective="",
    starts_on=None,
    ends_on=None,
    publish=True,
):
    """Copia profundamente una plantilla en un plan independiente asignado al atleta."""
    _assert_coach_or_staff(actor)
    if template.owner_id != actor.pk and not actor.is_staff:
        raise PermissionDenied("Solo el entrenador propietario puede asignar esta plantilla.")

    start_date = starts_on or timezone.localdate()
    if ends_on is not None and ends_on < start_date:
        raise ValidationError("La fecha de término no puede ser anterior a la fecha de inicio.")

    with transaction.atomic():
        require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)

        plan = TrainingPlan.objects.create(
            athlete=athlete_profile,
            created_by=actor,
            source_template=template,
            name=(name or template.name).strip(),
            objective=(objective or template.objective).strip(),
            mesocycle_phase=template.mesocycle_phase,
            progression_guidelines=template.progression_guidelines,
            starts_on=start_date,
            ends_on=ends_on,
            status=TrainingPlan.Status.ACTIVE if publish else TrainingPlan.Status.DRAFT,
        )
        now = timezone.now()
        revision = PlanRevision.objects.create(
            plan=plan,
            version=1,
            status=PlanRevision.Status.PUBLISHED if publish else PlanRevision.Status.DRAFT,
            change_reason="Asignación inicial desde plantilla",
            created_by=actor,
            published_at=now if publish else None,
        )
        sessions = template.sessions.prefetch_related("exercises__sets", "exercises__exercise").order_by("position")
        for idx, tsess in enumerate(sessions):
            psess = PlannedSession.objects.create(
                plan_revision=revision,
                name=tsess.name,
                position=tsess.position,
                scheduled_date=start_date + timezone.timedelta(days=idx) if publish else None,
                focus_note=tsess.focus_note,
                estimated_duration_minutes=tsess.estimated_duration_minutes,
                instructions=tsess.instructions,
            )
            _copy_exercises_into_planned_session(tsess.exercises.all(), psess)
        return plan


def create_blank_plan(*, actor, athlete_profile, data):
    """Crea un plan personalizado sin plantilla previa y su revisión v1 en borrador."""
    _assert_coach_or_staff(actor)
    starts_on = data.get("starts_on") or timezone.localdate()
    ends_on = data.get("ends_on")
    if ends_on is not None and ends_on < starts_on:
        raise ValidationError("La fecha de término no puede ser anterior a la fecha de inicio.")

    with transaction.atomic():
        require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        plan = TrainingPlan.objects.create(
            athlete=athlete_profile,
            created_by=actor,
            name=data["name"].strip(),
            objective=(data.get("objective") or "").strip(),
            mesocycle_phase=data.get("mesocycle_phase") or MesocyclePhase.INTENSIFICATION,
            progression_guidelines=(data.get("progression_guidelines") or "").strip(),
            starts_on=starts_on,
            ends_on=ends_on,
            status=TrainingPlan.Status.DRAFT,
        )
        revision = PlanRevision.objects.create(
            plan=plan,
            version=1,
            status=PlanRevision.Status.DRAFT,
            change_reason="Creación inicial de plan personalizado",
            created_by=actor,
        )
        return plan, revision


def add_session_to_revision(*, actor, revision, data):
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_rev = PlanRevision.objects.select_for_update().select_related("plan__athlete__user").get(pk=revision.pk)
        require_athlete_access(
            actor,
            locked_rev.plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_rev.status != PlanRevision.Status.DRAFT:
            raise ValidationError("Una revisión publicada es inmutable. Crea una nueva revisión en borrador para modificar sesiones.")
        next_pos = (locked_rev.sessions.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        return PlannedSession.objects.create(
            plan_revision=locked_rev,
            name=data["name"].strip(),
            scheduled_date=data.get("scheduled_date"),
            position=next_pos,
            focus_note=(data.get("focus_note") or "").strip(),
            estimated_duration_minutes=data.get("estimated_duration_minutes"),
            instructions=(data.get("instructions") or "").strip(),
        )


def add_exercise_to_planned_session(*, actor, planned_session, exercise, sets_data, exercise_meta=None):
    _assert_coach_or_staff(actor)
    if not can_view_exercise(actor, exercise):
        raise PermissionDenied("No tienes acceso al ejercicio seleccionado.")
    if not sets_data:
        raise ValidationError("Debes incluir al menos una serie prescrita.")

    for s in sets_data:
        validate_set_prescription_for_exercise(exercise, s)

    meta = exercise_meta or {}
    with transaction.atomic():
        locked_sess = (
            PlannedSession.objects.select_for_update()
            .select_related("plan_revision__plan__athlete__user")
            .get(pk=planned_session.pk)
        )
        require_athlete_access(
            actor,
            locked_sess.plan_revision.plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_sess.plan_revision.status != PlanRevision.Status.DRAFT:
            raise ValidationError("No se puede editar una revisión publicada. Crea una nueva revisión para agregar o cambiar ejercicios.")

        next_pos = (locked_sess.exercises.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        pex = PlannedExercise.objects.create(
            planned_session=locked_sess,
            exercise=exercise,
            position=next_pos,
            block_label=(meta.get("block_label") or "").strip(),
            target_tempo=(meta.get("target_tempo") or exercise.recommended_tempo or "").strip(),
            technical_standard=(meta.get("technical_standard") or "").strip(),
            progression_rule=(meta.get("progression_rule") or "").strip(),
            instructions=(meta.get("instructions") or "").strip(),
        )
        _create_exercise_sets(PlannedSet, {"planned_exercise": pex}, sets_data)
        _bump_session_edit_version(locked_sess)
        return pex


def update_planned_exercise(
    *,
    actor,
    planned_exercise,
    sets_data,
    instructions=None,
    technical_standard=None,
    metadata=None,
):
    _assert_coach_or_staff(actor)
    if not sets_data:
        raise ValidationError("Debes incluir al menos una serie prescrita.")
    for s in sets_data:
        validate_set_prescription_for_exercise(planned_exercise.exercise, s)

    with transaction.atomic():
        locked_pex = (
            PlannedExercise.objects.select_for_update()
            .select_related("planned_session__plan_revision__plan__athlete__user", "exercise")
            .get(pk=planned_exercise.pk)
        )
        locked_sess = locked_pex.planned_session
        require_athlete_access(
            actor,
            locked_sess.plan_revision.plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_sess.plan_revision.status != PlanRevision.Status.DRAFT:
            raise ValidationError("No se puede editar una revisión publicada. Crea una nueva revisión en borrador.")
        if locked_sess.workout_sessions.exists():
            raise ValidationError("Esta sesión ya fue iniciada y no admite edición de sus ejercicios.")
        _apply_exercise_metadata(
            locked_pex,
            instructions=instructions,
            technical_standard=technical_standard,
            metadata=metadata,
        )
        locked_pex.sets.all().delete()
        _create_exercise_sets(PlannedSet, {"planned_exercise": locked_pex}, sets_data)
        locked_sess_mut = PlannedSession.objects.select_for_update().get(pk=locked_sess.pk)
        _bump_session_edit_version(locked_sess_mut)
        return locked_pex


def delete_planned_exercise(*, actor, planned_exercise):
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_pex = (
            PlannedExercise.objects.select_for_update()
            .select_related("planned_session__plan_revision__plan__athlete__user")
            .get(pk=planned_exercise.pk)
        )
        locked_sess = PlannedSession.objects.select_for_update().get(pk=locked_pex.planned_session_id)
        require_athlete_access(
            actor,
            locked_sess.plan_revision.plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_sess.plan_revision.status != PlanRevision.Status.DRAFT:
            raise ValidationError("No se pueden eliminar ejercicios de una revisión publicada.")
        if locked_sess.workout_sessions.exists():
            raise ValidationError("Esta sesión ya fue iniciada y no admite eliminar ejercicios.")
        locked_pex.sets.all().delete()
        locked_pex.delete()
        _reindex_session_exercises(locked_sess.exercises)
        _bump_session_edit_version(locked_sess)


def move_planned_exercise(*, actor, planned_exercise, direction):
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_pex = (
            PlannedExercise.objects.select_for_update()
            .select_related("planned_session__plan_revision__plan__athlete__user")
            .get(pk=planned_exercise.pk)
        )
        locked_sess = PlannedSession.objects.select_for_update().get(pk=locked_pex.planned_session_id)
        require_athlete_access(
            actor,
            locked_sess.plan_revision.plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_sess.plan_revision.status != PlanRevision.Status.DRAFT:
            raise ValidationError("No se pueden reordenar ejercicios de una revisión publicada.")
        moved = _swap_session_exercise(locked_sess.exercises, locked_pex, direction)
        _bump_session_edit_version(locked_sess)
        return moved


def create_new_plan_revision(*, actor, plan, change_reason="", clone_pending_from_latest=True):
    """Crea una nueva revisión en borrador copiando sesiones pendientes para edición segura."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_plan = TrainingPlan.objects.select_for_update().select_related("athlete__user").get(pk=plan.pk)
        require_athlete_access(actor, locked_plan.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)

        existing_draft = locked_plan.revisions.filter(status=PlanRevision.Status.DRAFT).first()
        if existing_draft is not None:
            raise ValidationError("Ya existe una revisión en borrador para este plan. Edítala o publícala antes de crear otra.")

        latest_version = locked_plan.revisions.order_by("-version").values_list("version", flat=True).first() or 0
        new_rev = PlanRevision.objects.create(
            plan=locked_plan,
            version=latest_version + 1,
            status=PlanRevision.Status.DRAFT,
            change_reason=(change_reason or "").strip() or f"Revisión v{latest_version + 1}",
            created_by=actor,
        )

        if clone_pending_from_latest:
            latest_pub = locked_plan.revisions.filter(status=PlanRevision.Status.PUBLISHED).order_by("-version").first()
            if latest_pub is not None:
                pending_sessions = (
                    latest_pub.sessions.filter(superseded_at__isnull=True, workout_sessions__isnull=True)
                    .prefetch_related("exercises__sets", "exercises__exercise")
                    .order_by("position")
                )
                for idx, old_sess in enumerate(pending_sessions, start=1):
                    new_sess = PlannedSession.objects.create(
                        plan_revision=new_rev,
                        logical_key=old_sess.logical_key,
                        name=old_sess.name,
                        scheduled_date=old_sess.scheduled_date,
                        position=idx,
                        focus_note=old_sess.focus_note,
                        estimated_duration_minutes=old_sess.estimated_duration_minutes,
                        instructions=old_sess.instructions,
                        supersedes=old_sess,
                    )
                    _copy_exercises_into_planned_session(old_sess.exercises.all(), new_sess)
        return new_rev


_BUNDLE_FIELD_LABELS = {
    "set_type": "Tipo de serie",
    "target_reps_min": "Reps mín",
    "target_reps_max": "Reps máx",
    "target_load_kg": "Carga (kg)",
    "load_adjustment_pct": "Ajuste %",
    "target_duration_seconds": "Duración (s)",
    "target_distance_meters": "Distancia (m)",
    "target_rir": "RIR",
    "target_rpe": "RPE",
    "rest_seconds": "Descanso (s)",
    "notes": "Notas de serie",
}


def _strict_bundle_int(raw, field, label, idx0, ex_name, set_num, errors):
    if raw is None or str(raw).strip() == "":
        return None
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        errors.append(
            {
                "exercise_index": idx0,
                "exercise_name": ex_name,
                "set_index": set_num,
                "field": field,
                "message": f"Ejercicio #{idx0 + 1} ({ex_name}), serie #{set_num} [{label}]: debe ser un número entero válido.",
            }
        )
        return None
    if isinstance(raw, float):
        return int(raw)
    s = str(raw).strip()
    try:
        return int(s)
    except (TypeError, ValueError):
        errors.append(
            {
                "exercise_index": idx0,
                "exercise_name": ex_name,
                "set_index": set_num,
                "field": field,
                "message": f"Ejercicio #{idx0 + 1} ({ex_name}), serie #{set_num} [{label}]: debe ser un número entero válido.",
            }
        )
        return None


def _strict_bundle_dec(raw, field, label, idx0, ex_name, set_num, errors):
    if raw is None or str(raw).strip() == "":
        return None
    if isinstance(raw, bool):
        errors.append(
            {
                "exercise_index": idx0,
                "exercise_name": ex_name,
                "set_index": set_num,
                "field": field,
                "message": f"Ejercicio #{idx0 + 1} ({ex_name}), serie #{set_num} [{label}]: debe ser un número decimal válido.",
            }
        )
        return None
    s = str(raw).strip().replace(",", ".")
    try:
        val = Decimal(s)
        if not val.is_finite():
            raise InvalidOperation
        return val
    except (InvalidOperation, ValueError):
        errors.append(
            {
                "exercise_index": idx0,
                "exercise_name": ex_name,
                "set_index": set_num,
                "field": field,
                "message": f"Ejercicio #{idx0 + 1} ({ex_name}), serie #{set_num} [{label}]: debe ser un número decimal válido.",
            }
        )
        return None


def _add_bundle_error(errors, *, idx0, ex_name, set_num, field, message):
    label = _BUNDLE_FIELD_LABELS.get(field, field)
    prefix = f"Ejercicio #{idx0 + 1} ({ex_name}), serie #{set_num} [{label}]: " if idx0 is not None else ""
    errors.append(
        {
            "exercise_index": idx0,
            "exercise_name": ex_name,
            "set_index": set_num,
            "field": field,
            "message": f"{prefix}{message}",
        }
    )


def _validate_strict_bundle_set(exercise, raw_set, *, idx0, set_num, fallback_rest_seconds, errors):
    ex_name = exercise.name
    if not isinstance(raw_set, dict):
        _add_bundle_error(
            errors,
            idx0=idx0,
            ex_name=ex_name,
            set_num=set_num,
            field="set_type",
            message="formato de serie inválido.",
        )
        return None

    set_type = raw_set.get("set_type") or SetType.WORKING
    if set_type not in SetType.values:
        _add_bundle_error(
            errors,
            idx0=idx0,
            ex_name=ex_name,
            set_num=set_num,
            field="set_type",
            message="tipo de serie no válido.",
        )

    before_count = len(errors)
    r_min = _strict_bundle_int(raw_set.get("target_reps_min"), "target_reps_min", "Reps mín", idx0, ex_name, set_num, errors)
    r_max = _strict_bundle_int(raw_set.get("target_reps_max"), "target_reps_max", "Reps máx", idx0, ex_name, set_num, errors)
    load_kg = _strict_bundle_dec(raw_set.get("target_load_kg"), "target_load_kg", "Carga (kg)", idx0, ex_name, set_num, errors)
    load_adj = _strict_bundle_dec(raw_set.get("load_adjustment_pct"), "load_adjustment_pct", "Ajuste %", idx0, ex_name, set_num, errors)
    dur_s = _strict_bundle_int(raw_set.get("target_duration_seconds"), "target_duration_seconds", "Duración (s)", idx0, ex_name, set_num, errors)
    dist_m = _strict_bundle_dec(raw_set.get("target_distance_meters"), "target_distance_meters", "Distancia (m)", idx0, ex_name, set_num, errors)
    rir = _strict_bundle_int(raw_set.get("target_rir"), "target_rir", "RIR", idx0, ex_name, set_num, errors)
    rpe = _strict_bundle_dec(raw_set.get("target_rpe"), "target_rpe", "RPE", idx0, ex_name, set_num, errors)

    raw_rest = raw_set.get("rest_seconds")
    if raw_rest is None or str(raw_rest).strip() == "":
        rest_s = fallback_rest_seconds
    else:
        rest_s = _strict_bundle_int(raw_rest, "rest_seconds", "Descanso (s)", idx0, ex_name, set_num, errors)

    t = exercise.tracking_type
    if t in (Exercise.TrackingType.REPS_LOAD, Exercise.TrackingType.REPS_ONLY):
        if r_min is not None and r_max is None:
            r_max = r_min
        elif r_max is not None and r_min is None:
            r_min = r_max

    if r_min is not None and r_min < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_reps_min", message="no puede ser negativo.")
    if r_max is not None and r_max < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_reps_max", message="no puede ser negativo.")
    if r_min is not None and r_max is not None and r_min > r_max:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_reps_max", message="el máximo de repeticiones debe ser mayor o igual al mínimo.")
    if load_kg is not None and load_kg < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_load_kg", message="la carga no puede ser negativa.")
    if load_adj is not None and (load_adj < Decimal("-95") or load_adj > Decimal("100")):
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="load_adjustment_pct", message="el ajuste % debe estar entre -95 y 100.")
    if dur_s is not None and dur_s < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_duration_seconds", message="la duración no puede ser negativa.")
    if dist_m is not None and dist_m < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_distance_meters", message="la distancia no puede ser negativa.")
    if rest_s is not None and rest_s < 0:
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="rest_seconds", message="el descanso no puede ser negativo.")
    if rir is not None and not (0 <= rir <= 10):
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_rir", message="el RIR objetivo debe estar entre 0 y 10.")
    if rpe is not None and not (Decimal("0") <= rpe <= Decimal("10")):
        _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_rpe", message="el RPE objetivo debe estar entre 0 y 10.")

    if t == Exercise.TrackingType.REPS_LOAD:
        if dur_s is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_duration_seconds", message="este ejercicio registra repeticiones y carga; no admite duración objetivo.")
        if dist_m is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_distance_meters", message="este ejercicio registra repeticiones y carga; no admite distancia objetivo.")
        if exercise.load_type == Exercise.LoadType.NONE and load_kg is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_load_kg", message="este ejercicio no admite carga en kg.")
    elif t == Exercise.TrackingType.REPS_ONLY:
        if load_kg is not None or load_adj is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_load_kg", message="este ejercicio es de solo repeticiones y no admite carga.")
        if dur_s is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_duration_seconds", message="este ejercicio es de solo repeticiones y no admite duración.")
        if dist_m is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_distance_meters", message="este ejercicio es de solo repeticiones y no admite distancia.")
    elif t == Exercise.TrackingType.DURATION:
        if r_min is not None or r_max is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_reps_min", message="este ejercicio registra duración en segundos; no admite repeticiones.")
        if load_kg is not None or load_adj is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_load_kg", message="este ejercicio registra duración en segundos; no admite carga.")
        if dist_m is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_distance_meters", message="este ejercicio registra duración en segundos; no admite distancia.")
    elif t == Exercise.TrackingType.DISTANCE_DURATION:
        if r_min is not None or r_max is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_reps_min", message="este ejercicio registra distancia y duración; no admite repeticiones.")
        if load_kg is not None or load_adj is not None:
            _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="target_load_kg", message="este ejercicio registra distancia y duración; no admite carga.")

    s_dict = {
        "set_type": set_type,
        "target_reps_min": r_min,
        "target_reps_max": r_max,
        "target_load_kg": load_kg,
        "load_adjustment_pct": load_adj if (t == Exercise.TrackingType.REPS_LOAD and set_type == SetType.BACKOFF) else load_adj,
        "target_duration_seconds": dur_s,
        "target_distance_meters": dist_m,
        "rest_seconds": rest_s,
        "target_rir": rir,
        "target_rpe": rpe,
        "notes": (raw_set.get("notes") or "")[:255].strip(),
    }
    if len(errors) == before_count:
        try:
            validate_set_prescription_for_exercise(exercise, s_dict)
        except ValidationError as exc:
            for msg in exc.messages:
                _add_bundle_error(errors, idx0=idx0, ex_name=ex_name, set_num=set_num, field="set_type", message=msg)
    return s_dict


def _save_session_bundle_locked(
    *,
    actor,
    locked_sess,
    bundle_data,
    session_fk_name,
    ex_model,
    set_model,
    ex_fk_name,
    allow_scheduled_date=False,
):
    if not isinstance(bundle_data, dict):
        raise ValidationError("El paquete de datos de la sesión debe tener un formato válido.")

    op_key = _normalize_uuid(bundle_data.get("operation_key"))
    if op_key is not None and locked_sess.last_operation_key == op_key:
        existing_entries = list(locked_sess.exercises.select_related("exercise").prefetch_related("sets").order_by("position"))
        return {
            "session": locked_sess,
            "edit_version": locked_sess.edit_version,
            "idempotent_replay": True,
            "exercises": existing_entries,
        }

    raw_edit_ver = bundle_data.get("edit_version")
    if raw_edit_ver is not None and str(raw_edit_ver).strip() != "":
        try:
            expected_ver = int(raw_edit_ver)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Versión de edición inválida.") from exc
        if expected_ver != locked_sess.edit_version:
            conflict_exc = ValidationError(
                "Conflicto de edición: la sesión fue modificada recientemente desde otra ventana o petición. "
                "Recarga la página para revisar los cambios antes de guardar."
            )
            conflict_exc.is_conflict = True
            raise conflict_exc

    structured_errors = []
    session_meta = bundle_data.get("session_meta")
    pending_session_updates = {}
    if session_meta is not None:
        if not isinstance(session_meta, dict):
            raise ValidationError("Metadatos de sesión inválidos.")
        if "name" in session_meta:
            sess_name = (session_meta.get("name") or "").strip()
            if not sess_name:
                structured_errors.append(
                    {
                        "exercise_index": None,
                        "exercise_name": None,
                        "set_index": None,
                        "field": "session_name",
                        "message": "El nombre de la sesión es obligatorio.",
                    }
                )
            else:
                pending_session_updates["name"] = sess_name[:150]
        if "focus_note" in session_meta:
            pending_session_updates["focus_note"] = (session_meta.get("focus_note") or "").strip()[:200]
        if "instructions" in session_meta:
            pending_session_updates["instructions"] = (session_meta.get("instructions") or "").strip()
        if "estimated_duration_minutes" in session_meta:
            raw_dur = session_meta.get("estimated_duration_minutes")
            if raw_dur is None or str(raw_dur).strip() == "":
                pending_session_updates["estimated_duration_minutes"] = None
            else:
                try:
                    dur_val = int(str(raw_dur).strip())
                    if dur_val < 1 or dur_val > 480:
                        raise ValueError
                    pending_session_updates["estimated_duration_minutes"] = dur_val
                except (TypeError, ValueError):
                    structured_errors.append(
                        {
                            "exercise_index": None,
                            "exercise_name": None,
                            "set_index": None,
                            "field": "session_estimated_duration_minutes",
                            "message": "La duración estimada de la sesión debe estar entre 1 y 480 minutos.",
                        }
                    )
        if allow_scheduled_date and "scheduled_date" in session_meta:
            raw_date = session_meta.get("scheduled_date")
            if raw_date is None or str(raw_date).strip() == "":
                pending_session_updates["scheduled_date"] = None
            elif isinstance(raw_date, date):
                pending_session_updates["scheduled_date"] = raw_date
            else:
                try:
                    pending_session_updates["scheduled_date"] = date.fromisoformat(str(raw_date).strip())
                except ValueError:
                    structured_errors.append(
                        {
                            "exercise_index": None,
                            "exercise_name": None,
                            "set_index": None,
                            "field": "session_scheduled_date",
                            "message": "La fecha programada de la sesión no es válida (usa formato AAAA-MM-DD).",
                        }
                    )

    raw_exercises = bundle_data.get("exercises")
    if not isinstance(raw_exercises, list):
        raise ValidationError("La lista de ejercicios de la sesión debe tener un formato válido.")

    existing_qs = locked_sess.exercises.select_related("exercise").prefetch_related("sets").order_by("position")
    existing_by_id = {entry.pk: entry for entry in existing_qs}
    seen_entry_ids = set()
    validated_entries = []

    for idx0, item in enumerate(raw_exercises):
        if not isinstance(item, dict):
            structured_errors.append(
                {
                    "exercise_index": idx0,
                    "exercise_name": f"Ejercicio #{idx0 + 1}",
                    "set_index": 1,
                    "field": "exercise",
                    "message": f"Ejercicio #{idx0 + 1}: formato inválido.",
                }
            )
            continue

        raw_entry_id = item.get("entry_id")
        existing_entry = None
        if raw_entry_id is not None and str(raw_entry_id).strip() != "":
            entry_uuid = _normalize_uuid(raw_entry_id, field_label="identificador de ejercicio")
            if entry_uuid not in existing_by_id or entry_uuid in seen_entry_ids:
                raise ValidationError("Identificador de ejercicio inválido o perteneciente a otra sesión.")
            seen_entry_ids.add(entry_uuid)
            existing_entry = existing_by_id[entry_uuid]

        raw_ex_id = item.get("exercise_id") or (str(existing_entry.exercise_id) if existing_entry else "")
        ex_uuid = _normalize_uuid(raw_ex_id, field_label="ejercicio")
        if ex_uuid is None:
            structured_errors.append(
                {
                    "exercise_index": idx0,
                    "exercise_name": f"Ejercicio #{idx0 + 1}",
                    "set_index": 1,
                    "field": "exercise",
                    "message": f"Ejercicio #{idx0 + 1}: debes indicar un ejercicio válido.",
                }
            )
            continue

        exercise = Exercise.objects.select_related("primary_muscle_group").filter(pk=ex_uuid).first()
        if exercise is None:
            structured_errors.append(
                {
                    "exercise_index": idx0,
                    "exercise_name": f"Ejercicio #{idx0 + 1}",
                    "set_index": 1,
                    "field": "exercise",
                    "message": f"Ejercicio #{idx0 + 1}: el ejercicio seleccionado no existe.",
                }
            )
            continue
        if not can_view_exercise(actor, exercise):
            raise PermissionDenied("No tienes acceso al ejercicio seleccionado.")

        raw_sets = item.get("sets")
        if not isinstance(raw_sets, list) or not raw_sets:
            _add_bundle_error(
                structured_errors,
                idx0=idx0,
                ex_name=exercise.name,
                set_num=1,
                field="sets",
                message="debe incluir al menos una serie prescrita.",
            )
            continue
        if len(raw_sets) > 30:
            _add_bundle_error(
                structured_errors,
                idx0=idx0,
                ex_name=exercise.name,
                set_num=len(raw_sets),
                field="sets",
                message="un ejercicio no puede superar las 30 series en una misma sesión.",
            )
            continue

        parsed_sets = []
        for set_num, raw_set in enumerate(raw_sets, start=1):
            parsed = _validate_strict_bundle_set(
                exercise,
                raw_set,
                idx0=idx0,
                set_num=set_num,
                fallback_rest_seconds=180,
                errors=structured_errors,
            )
            if parsed is not None:
                parsed_sets.append(parsed)

        meta = {
            "block_label": (item.get("block_label") or "").strip()[:64],
            "target_tempo": (item.get("target_tempo") if "target_tempo" in item else (existing_entry.target_tempo if existing_entry else exercise.recommended_tempo) or "").strip()[:32],
            "technical_standard": (item.get("technical_standard") or "").strip()[:255],
            "progression_rule": (item.get("progression_rule") or "").strip()[:255],
            "instructions": (item.get("instructions") or "").strip(),
        }
        validated_entries.append(
            {
                "existing_entry": existing_entry,
                "exercise": exercise,
                "meta": meta,
                "sets": parsed_sets,
            }
        )

    if structured_errors:
        exc = ValidationError([err["message"] for err in structured_errors])
        exc.structured_errors = structured_errors
        raise exc

    # Eliminar los ejercicios quitados explícitamente de la sesión
    to_remove = [entry for pk, entry in existing_by_id.items() if pk not in seen_entry_ids]
    if to_remove:
        set_model.objects.filter(**{f"{ex_fk_name}__in": to_remove}).delete()
        ex_model.objects.filter(pk__in=[e.pk for e in to_remove]).delete()

    # Desplazar temporalmente posiciones conservadas para evitar colisiones UniqueConstraint
    kept_entries = [item["existing_entry"] for item in validated_entries if item["existing_entry"] is not None]
    if kept_entries:
        offset_base = max((e.position for e in existing_by_id.values()), default=0) + 100
        for i, kept in enumerate(kept_entries):
            kept.position = offset_base + i
            kept.save(update_fields=["position"])

    saved_entries = []
    for final_pos, item in enumerate(validated_entries, start=1):
        existing_entry = item["existing_entry"]
        meta = item["meta"]
        if existing_entry is not None:
            existing_entry.exercise = item["exercise"]
            existing_entry.position = final_pos
            existing_entry.block_label = meta["block_label"]
            existing_entry.target_tempo = meta["target_tempo"]
            existing_entry.technical_standard = meta["technical_standard"]
            existing_entry.progression_rule = meta["progression_rule"]
            existing_entry.instructions = meta["instructions"]
            existing_entry.save(
                update_fields=[
                    "exercise",
                    "position",
                    "block_label",
                    "target_tempo",
                    "technical_standard",
                    "progression_rule",
                    "instructions",
                ]
            )
            existing_entry.sets.all().delete()
            target_entry = existing_entry
        else:
            target_entry = ex_model.objects.create(
                **{session_fk_name: locked_sess},
                exercise=item["exercise"],
                position=final_pos,
                block_label=meta["block_label"],
                target_tempo=meta["target_tempo"],
                technical_standard=meta["technical_standard"],
                progression_rule=meta["progression_rule"],
                instructions=meta["instructions"],
            )
        _create_exercise_sets(set_model, {ex_fk_name: target_entry}, item["sets"])
        saved_entries.append(target_entry)

    update_sess_fields = ["edit_version", "updated_at"]
    for attr, val in pending_session_updates.items():
        setattr(locked_sess, attr, val)
        update_sess_fields.append(attr)
    locked_sess.edit_version = (locked_sess.edit_version or 1) + 1
    if op_key is not None:
        locked_sess.last_operation_key = op_key
        update_sess_fields.append("last_operation_key")
    locked_sess.save(update_fields=update_sess_fields)

    return {
        "session": locked_sess,
        "edit_version": locked_sess.edit_version,
        "idempotent_replay": False,
        "exercises": saved_entries,
    }


def save_template_session_bundle(*, actor, template_session, bundle_data):
    """Guarda de forma atómica todos los ejercicios, series y metadatos de una sesión de plantilla."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_tmpl = RoutineTemplate.objects.select_for_update().get(pk=template_session.template_id)
        if locked_tmpl.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede editar esta plantilla.")
        locked_sess = TemplateSession.objects.select_for_update().get(pk=template_session.pk, template=locked_tmpl)
        return _save_session_bundle_locked(
            actor=actor,
            locked_sess=locked_sess,
            bundle_data=bundle_data,
            session_fk_name="template_session",
            ex_model=TemplateExercise,
            set_model=TemplateSet,
            ex_fk_name="template_exercise",
            allow_scheduled_date=False,
        )


def save_planned_session_bundle(*, actor, planned_session, bundle_data):
    """Guarda de forma atómica todos los ejercicios, series y metadatos de una sesión de plan en borrador."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_sess = (
            PlannedSession.objects.select_for_update()
            .select_related("plan_revision__plan__athlete__user")
            .get(pk=planned_session.pk)
        )
        locked_rev = PlanRevision.objects.select_for_update().get(pk=locked_sess.plan_revision_id)
        locked_plan = TrainingPlan.objects.select_for_update().select_related("athlete__user").get(pk=locked_rev.plan_id)
        require_athlete_access(
            actor,
            locked_plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_rev.status != PlanRevision.Status.DRAFT:
            raise ValidationError("No se puede editar una revisión publicada. Crea una nueva revisión en borrador.")
        if locked_sess.workout_sessions.exists():
            raise ValidationError("Esta sesión ya fue iniciada y no admite edición.")
        return _save_session_bundle_locked(
            actor=actor,
            locked_sess=locked_sess,
            bundle_data=bundle_data,
            session_fk_name="planned_session",
            ex_model=PlannedExercise,
            set_model=PlannedSet,
            ex_fk_name="planned_exercise",
            allow_scheduled_date=True,
        )


def project_draft_week_mesocycle(
    *,
    actor,
    plan,
    weeks_count=4,
    apply_rir_progression=False,
    load_increment_kg=None,
    session_weekdays=None,
    operation_key=None,
    include_deload=False,
):
    """Proyecta la semana base del borrador en N semanas sucesivas (+7 días c/u) con distribución explícita y protección frente a conflictos."""
    _assert_coach_or_staff(actor)
    try:
        total_weeks = int(weeks_count)
    except (TypeError, ValueError):
        raise ValidationError("La cantidad de semanas debe ser un número entero entre 2 y 12.")
    if total_weeks < 2 or total_weeks > 12:
        raise ValidationError("La proyección de mesociclo admite entre 2 y 12 semanas.")

    parsed_load_inc = None
    if load_increment_kg is not None and str(load_increment_kg).strip() != "":
        try:
            parsed_load_inc = Decimal(str(load_increment_kg).strip().replace(",", "."))
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("El incremento semanal de carga (kg) debe ser un número válido.") from exc
        if parsed_load_inc < 0 or parsed_load_inc > Decimal("100"):
            raise ValidationError("El incremento semanal de carga debe estar entre 0 y 100 kg.")

    op_key = _normalize_uuid(operation_key)

    with transaction.atomic():
        locked_plan = TrainingPlan.objects.select_for_update().select_related("athlete__user").get(pk=plan.pk)
        require_athlete_access(
            actor,
            locked_plan.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        draft_rev = (
            locked_plan.revisions.select_for_update()
            .filter(status=PlanRevision.Status.DRAFT)
            .first()
        )
        if draft_rev is None:
            raise ValidationError("Abre una revisión en borrador antes de proyectar el mesociclo.")

        if op_key is not None and draft_rev.last_operation_key == op_key:
            return list(draft_rev.sessions.filter(last_operation_key=op_key).order_by("position"))

        draft_sessions = list(
            draft_rev.sessions.prefetch_related("exercises__sets", "exercises__exercise", "workout_sessions").order_by("position")
        )
        if not draft_sessions:
            raise ValidationError("Agrega al menos una sesión a la semana base antes de proyectar el mesociclo.")

        sess_by_id = {str(s.pk): s for s in draft_sessions}
        week_monday = locked_plan.starts_on - timedelta(days=locked_plan.starts_on.weekday())

        if session_weekdays and isinstance(session_weekdays, dict):
            base_sessions = []
            resolved_base_dates = {}
            for raw_sid, raw_wd in session_weekdays.items():
                sess = sess_by_id.get(str(raw_sid))
                if sess is None:
                    raise ValidationError("La distribución seleccionada incluye una sesión ajena al borrador actual.")
                try:
                    wd = int(raw_wd)
                except (TypeError, ValueError) as exc:
                    raise ValidationError("El día de la semana seleccionado no es válido.") from exc
                if wd < 0 or wd > 6:
                    raise ValidationError("El día de la semana debe estar entre Lunes (0) y Domingo (6).")
                base_sessions.append(sess)
                resolved_base_dates[sess.pk] = week_monday + timedelta(days=wd)
            base_sessions.sort(key=lambda s: (resolved_base_dates[s.pk], s.position))
        else:
            for idx, sess in enumerate(draft_sessions):
                if sess.scheduled_date is None:
                    sess.scheduled_date = locked_plan.starts_on + timedelta(days=idx)
                    sess.save(update_fields=["scheduled_date"])
            min_date = min(s.scheduled_date for s in draft_sessions)
            week_cutoff = min_date + timedelta(days=7)
            base_sessions = [s for s in draft_sessions if s.scheduled_date < week_cutoff] or draft_sessions
            resolved_base_dates = {s.pk: s.scheduled_date for s in base_sessions}

        base_ids = {s.pk for s in base_sessions}
        other_sessions = [s for s in draft_sessions if s.pk not in base_ids]
        target_dates = {
            resolved_base_dates[b.pk] + timedelta(days=7 * (week_num - 1))
            for week_num in range(2, total_weeks + 1)
            for b in base_sessions
        }
        has_date_conflict = any(s.scheduled_date in target_dates for s in other_sessions)
        has_started_other = any(s.workout_sessions.exists() for s in other_sessions)
        if has_date_conflict or has_started_other:
            raise ValidationError(
                "Conflicto al repetir semana: ya existen sesiones programadas en las semanas o fechas destino. "
                "Revisa las fechas o elimina las semanas proyectadas anteriores antes de regenerar."
            )

        for base_sess in base_sessions:
            target_date = resolved_base_dates[base_sess.pk]
            if base_sess.scheduled_date != target_date:
                if base_sess.workout_sessions.exists():
                    raise ValidationError(f"La sesión «{base_sess.name}» ya fue iniciada y conserva su fecha original.")
                base_sess.scheduled_date = target_date
                base_sess.edit_version = (base_sess.edit_version or 1) + 1
                base_sess.save(update_fields=["scheduled_date", "edit_version", "updated_at"])

        next_pos = max(s.position for s in draft_sessions) + 1
        max_date = max(resolved_base_dates[s.pk] for s in base_sessions)

        created_sessions = []
        for week_num in range(2, total_weeks + 1):
            day_shift = 7 * (week_num - 1)
            is_deload_week = bool(
                include_deload and (week_num == total_weeks or (total_weeks >= 6 and week_num % 5 == 0))
            )
            rir_delta = (week_num - 1) if apply_rir_progression else 0
            load_delta_kg = (parsed_load_inc * (week_num - 1)) if parsed_load_inc else None
            for base_sess in base_sessions:
                proj_date = resolved_base_dates[base_sess.pk] + timedelta(days=day_shift)
                if proj_date > max_date:
                    max_date = proj_date
                base_title = base_sess.name.split(" (Sem.")[0].strip()
                suffix = f" (Sem. {week_num} · Descarga)" if is_deload_week else f" (Sem. {week_num})"
                proj_sess = PlannedSession.objects.create(
                    plan_revision=draft_rev,
                    name=f"{base_title}{suffix}"[:150],
                    scheduled_date=proj_date,
                    position=next_pos,
                    focus_note=base_sess.focus_note,
                    estimated_duration_minutes=base_sess.estimated_duration_minutes,
                    instructions=base_sess.instructions,
                    last_operation_key=op_key,
                )
                _copy_exercises_into_planned_session(
                    base_sess.exercises.all(),
                    proj_sess,
                    rir_delta=rir_delta,
                    load_delta_kg=load_delta_kg,
                    is_deload=is_deload_week,
                )
                created_sessions.append(proj_sess)
                next_pos += 1

        if op_key is not None:
            draft_rev.last_operation_key = op_key
            draft_rev.save(update_fields=["last_operation_key"])

        if locked_plan.ends_on is None or locked_plan.ends_on < max_date:
            locked_plan.ends_on = max_date
            locked_plan.save(update_fields=["ends_on", "updated_at"])

        return created_sessions


def build_revision_publish_review(revision):
    """Construye el resumen previo a publicar y activar una revisión del plan."""
    sessions = list(revision.sessions.all())
    sessions_count = len(sessions)
    exercises_count = sum(len(s.exercises.all()) for s in sessions)
    effective_sets_count = 0
    empty_sessions = []
    unscheduled_sessions = []
    for sess in sessions:
        ex_list = list(sess.exercises.all())
        if not ex_list:
            empty_sessions.append(sess)
        if sess.scheduled_date is None:
            unscheduled_sessions.append(sess)
        for ex in ex_list:
            effective_sets_count += sum(1 for st in ex.sets.all() if st.set_type != SetType.WARMUP)

    plan = revision.plan
    previous_published_sessions = list(
        PlannedSession.objects.filter(
            plan_revision__plan=plan,
            plan_revision__status=PlanRevision.Status.PUBLISHED,
            superseded_at__isnull=True,
        )
        .prefetch_related("workout_sessions")
    )
    pending_to_supersede_count = sum(1 for s in previous_published_sessions if not s.workout_sessions.all())
    preserved_started_count = sum(1 for s in previous_published_sessions if s.workout_sessions.all())

    blocking_errors = []
    warnings = []
    if sessions_count == 0:
        blocking_errors.append("Agrega al menos una sesión guardada en el borrador antes de activar la rutina.")
    if empty_sessions:
        names = ", ".join(s.name for s in empty_sessions[:3])
        extra = f" y {len(empty_sessions) - 3} más" if len(empty_sessions) > 3 else ""
        warnings.append(f"Hay {len(empty_sessions)} sesión(es) sin ejercicios ({names}{extra}).")
    if unscheduled_sessions:
        warnings.append(f"Hay {len(unscheduled_sessions)} sesión(es) sin fecha asignada en el calendario.")

    return {
        "revision": revision,
        "plan": plan,
        "athlete": plan.athlete,
        "sessions_count": sessions_count,
        "exercises_count": exercises_count,
        "effective_sets_count": effective_sets_count,
        "empty_sessions": empty_sessions,
        "unscheduled_sessions": unscheduled_sessions,
        "pending_to_supersede_count": pending_to_supersede_count,
        "preserved_started_count": preserved_started_count,
        "warnings": warnings,
        "blocking_errors": blocking_errors,
        "can_publish": len(blocking_errors) == 0,
    }


def publish_plan_revision(*, actor, revision, replace_pending_sessions=True):
    """Publica una revisión en borrador de forma atómica e inmutable y sustituye solo sesiones pendientes."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked_rev = PlanRevision.objects.select_for_update().select_related("plan__athlete__user").get(pk=revision.pk)
        locked_plan = TrainingPlan.objects.select_for_update().get(pk=locked_rev.plan_id)
        require_athlete_access(actor, locked_plan.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)

        if locked_rev.status == PlanRevision.Status.PUBLISHED:
            raise ValidationError("Esta revisión ya fue publicada y no puede republicarse.")
        if not locked_rev.sessions.exists():
            raise ValidationError("Agrega al menos una sesión antes de publicar el plan.")

        now = timezone.now()
        if replace_pending_sessions:
            from workouts.models import WorkoutSession

            started_subquery = WorkoutSession.objects.filter(planned_session_id=OuterRef("pk"))
            previous_pending = (
                PlannedSession.objects.select_for_update()
                .annotate(has_workout=Exists(started_subquery))
                .filter(
                    plan_revision__plan=locked_plan,
                    plan_revision__status=PlanRevision.Status.PUBLISHED,
                    superseded_at__isnull=True,
                    has_workout=False,
                )
            )
            for old_sess in previous_pending:
                old_sess.superseded_at = now
                old_sess.save(update_fields=["superseded_at"])

        locked_rev.status = PlanRevision.Status.PUBLISHED
        locked_rev.published_at = now
        locked_rev.save(update_fields=["status", "published_at"])

        if locked_plan.status == TrainingPlan.Status.DRAFT:
            locked_plan.status = TrainingPlan.Status.ACTIVE
            locked_plan.save(update_fields=["status", "updated_at"])
        return locked_rev


def get_athlete_active_plans_with_sessions(athlete_profile):
    """Retorna planes activos con sesiones vigentes (no sustituidas) y las ya iniciadas de revisiones previas."""
    plans = list(
        TrainingPlan.objects.filter(athlete=athlete_profile, status=TrainingPlan.Status.ACTIVE, deleted_at__isnull=True)
        .select_related("created_by", "source_template")
        .prefetch_related(
            "revisions__sessions__exercises__sets",
            "revisions__sessions__exercises__exercise",
            "revisions__sessions__workout_sessions",
        )
        .order_by("-starts_on", "-created_at")
    )
    entries = []
    for plan in plans:
        published_revs = [r for r in plan.revisions.all() if r.status == PlanRevision.Status.PUBLISHED]
        published_revs.sort(key=lambda r: r.version, reverse=True)
        latest_pub = published_revs[0] if published_revs else None

        sessions_list = []
        seen_ids = set()
        if latest_pub is not None:
            for s in latest_pub.sessions.all():
                if s.superseded_at is None:
                    sessions_list.append(s)
                    seen_ids.add(s.pk)
        # Incluir sesiones ya iniciadas de revisiones previas para conservar su prescripción original
        for rev in published_revs[1:]:
            for s in rev.sessions.all():
                if s.pk not in seen_ids and any(True for _ in s.workout_sessions.all()):
                    sessions_list.append(s)
                    seen_ids.add(s.pk)

        session_rows = []
        for s in sessions_list:
            workouts = sorted(s.workout_sessions.all(), key=lambda w: w.started_at, reverse=True)
            active_workout = next((w for w in workouts if w.status == "in_progress"), None)
            completed_workouts = [w for w in workouts if w.status != "in_progress"]
            last_completed = completed_workouts[0] if completed_workouts else None
            session_rows.append(
                {
                    "planned_session": s,
                    "workout_session": active_workout or last_completed,
                    "active_workout": active_workout,
                    "last_completed_workout": last_completed,
                    "completed_count": len(completed_workouts),
                }
            )

        entries.append(
            {
                "plan": plan,
                "latest_revision": latest_pub,
                "sessions": session_rows,
            }
        )
    return entries


SPANISH_MONTH_NAMES = {
    1: "Enero",
    2: "Febrero",
    3: "Marzo",
    4: "Abril",
    5: "Mayo",
    6: "Junio",
    7: "Julio",
    8: "Agosto",
    9: "Septiembre",
    10: "Octubre",
    11: "Noviembre",
    12: "Diciembre",
}

SPANISH_WEEKDAY_SHORT = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")


def parse_calendar_month_param(raw_month, default_date=None):
    """Parsea un parámetro ?month=YYYY-MM devolviendo (año, mes) válido sin lanzar excepciones."""
    fallback = default_date or timezone.localdate()
    if raw_month:
        parts = str(raw_month).strip().split("-")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            year = int(parts[0])
            month = int(parts[1])
            if 1900 <= year <= 2100 and 1 <= month <= 12:
                return year, month
    return fallback.year, fallback.month


def resolve_default_calendar_date(*, planned_entries=(), workout_entries=(), fallback=None):
    """Elige el mes inicial más útil para el calendario (mes actual si tiene actividad o primera fecha programada)."""
    today = timezone.localdate()
    for raw in planned_entries:
        psess = raw["planned_session"] if isinstance(raw, dict) else raw
        if psess.scheduled_date and psess.scheduled_date.year == today.year and psess.scheduled_date.month == today.month:
            return today
    for ws in workout_entries:
        wd = _workout_local_date(ws)
        if wd.year == today.year and wd.month == today.month:
            return today
    scheduled_dates = []
    for raw in planned_entries:
        psess = raw["planned_session"] if isinstance(raw, dict) else raw
        if psess.scheduled_date:
            scheduled_dates.append(psess.scheduled_date)
    if scheduled_dates:
        return min(scheduled_dates)
    if workout_entries:
        return _workout_local_date(workout_entries[0])
    return fallback or today


def _normalize_planned_calendar_entry(entry):
    if isinstance(entry, dict):
        psess = entry["planned_session"]
        return {
            "planned_session": psess,
            "plan_name": entry.get("plan_name") or psess.plan_revision.plan.name,
            "active_workout": entry.get("active_workout"),
            "last_completed_workout": entry.get("last_completed_workout"),
            "completed_count": entry.get("completed_count", 0),
            "is_draft": entry.get("is_draft", psess.plan_revision.status == PlanRevision.Status.DRAFT),
            "exercise_count": len(psess.exercises.all()),
        }
    return {
        "planned_session": entry,
        "plan_name": entry.plan_revision.plan.name,
        "active_workout": None,
        "last_completed_workout": None,
        "completed_count": 0,
        "is_draft": entry.plan_revision.status == PlanRevision.Status.DRAFT,
        "exercise_count": len(entry.exercises.all()),
    }


def _workout_local_date(workout_session):
    dt = workout_session.started_at
    if timezone.is_aware(dt):
        return timezone.localdate(dt)
    return dt.date()


def build_training_calendar_month(*, year, month, planned_entries=(), workout_entries=(), today=None):
    """Construye la estructura mensual (Lunes a Domingo) para planificador y vista de atleta."""
    current_today = today or timezone.localdate()
    cal = calendar.Calendar(firstweekday=0)

    planned_by_date = {}
    unscheduled_planned = []
    for raw_entry in planned_entries:
        item = _normalize_planned_calendar_entry(raw_entry)
        sched_date = item["planned_session"].scheduled_date
        if sched_date is None:
            unscheduled_planned.append(item)
        else:
            planned_by_date.setdefault(sched_date, []).append(item)

    workouts_by_date = {}
    for ws in workout_entries:
        w_date = _workout_local_date(ws)
        workouts_by_date.setdefault(w_date, []).append(ws)

    month_start = date(year, month, 1)
    if month == 1:
        prev_year, prev_month = year - 1, 12
    else:
        prev_year, prev_month = year, month - 1
    if month == 12:
        next_year, next_month = year + 1, 1
    else:
        next_year, next_month = year, month + 1

    scheduled_in_month = 0
    workouts_in_month = 0
    weeks = []
    for week_dates in cal.monthdatescalendar(year, month):
        cells = []
        for day_date in week_dates:
            in_month = day_date.month == month
            p_items = planned_by_date.get(day_date, [])
            w_items = workouts_by_date.get(day_date, [])
            if in_month:
                scheduled_in_month += len(p_items)
                workouts_in_month += len(w_items)
            cells.append(
                {
                    "date": day_date,
                    "iso": day_date.isoformat(),
                    "day": day_date.day,
                    "in_month": in_month,
                    "is_today": day_date == current_today,
                    "planned_items": p_items,
                    "workout_items": w_items,
                }
            )
        weeks.append(cells)

    return {
        "year": year,
        "month": month,
        "month_start": month_start,
        "month_param": f"{year:04d}-{month:02d}",
        "month_label": f"{SPANISH_MONTH_NAMES[month]} {year}",
        "prev_year": prev_year,
        "prev_month": prev_month,
        "prev_month_param": f"{prev_year:04d}-{prev_month:02d}",
        "next_year": next_year,
        "next_month": next_month,
        "next_month_param": f"{next_year:04d}-{next_month:02d}",
        "today": current_today,
        "today_month_param": f"{current_today.year:04d}-{current_today.month:02d}",
        "weekdays": SPANISH_WEEKDAY_SHORT,
        "weeks": weeks,
        "unscheduled_planned": unscheduled_planned,
        "scheduled_count": scheduled_in_month,
        "workout_count": workouts_in_month,
    }


def compute_muscle_volume_summary(*, planned_sessions=(), workout_sessions=()):
    """Calcula series efectivas por grupo muscular excluyendo series de aproximación (warmup)."""
    buckets = {}

    def _accumulate(muscle_name, set_type):
        row = buckets.setdefault(
            muscle_name,
            {
                "muscle": muscle_name,
                "effective_sets": 0,
                "top_sets": 0,
                "backoff_sets": 0,
                "working_sets": 0,
                "warmup_sets": 0,
            },
        )
        if set_type == SetType.WARMUP:
            row["warmup_sets"] += 1
            return
        row["effective_sets"] += 1
        if set_type == SetType.TOP_SET:
            row["top_sets"] += 1
        elif set_type == SetType.BACKOFF:
            row["backoff_sets"] += 1
        else:
            row["working_sets"] += 1

    for sess in planned_sessions:
        for ex_entry in sess.exercises.all():
            mg = ex_entry.exercise.primary_muscle_group
            muscle_name = mg.name if mg else "Sin grupo muscular"
            for pset in ex_entry.sets.all():
                _accumulate(muscle_name, pset.set_type)

    for ws in workout_sessions:
        for wex in ws.exercises.all():
            mg = wex.actual_exercise.primary_muscle_group
            muscle_name = mg.name if mg else "Sin grupo muscular"
            for wset in wex.sets.all():
                if wset.status == "completed":
                    _accumulate(muscle_name, wset.set_type)

    rows = sorted(buckets.values(), key=lambda r: (-r["effective_sets"], r["muscle"]))
    max_effective = max((r["effective_sets"] for r in rows), default=0)
    for row in rows:
        row["bar_pct"] = round((row["effective_sets"] / max_effective) * 100) if max_effective > 0 else 0
    return rows


def build_coach_dashboard_overview(coach_user):
    """Construye KPIs ejecutivos y tabla de seguimiento de atletas autorizados (más autoentrenamiento)."""
    from accounts.models import AthleteProfile
    from coaching.models import CoachingRelationship
    from coaching.services import get_active_grants_by_category
    from workouts.models import WorkoutSession

    relationships = list(
        CoachingRelationship.objects.filter(
            coach_id=coach_user.pk,
            status=CoachingRelationship.Status.ACTIVE,
            ended_at__isnull=True,
        )
        .select_related("coach__user", "athlete__user")
        .prefetch_related("access_grants")
        .order_by("athlete__user__first_name", "athlete__user__last_name", "athlete__user__email")
    )

    rows = []
    self_athlete = AthleteProfile.objects.select_related("user").filter(pk=coach_user.pk, user__is_active=True).first()
    if self_athlete is not None:
        rows.append(
            {
                "athlete_profile": self_athlete,
                "relationship": None,
                "is_self": True,
                "grants_summary": [],
                "can_view_training": True,
                "can_edit_training": True,
            }
        )

    for rel in relationships:
        grants_summary = get_active_grants_by_category(rel)
        tr_row = next((g for g in grants_summary if g["category"] == DataAccessGrant.Category.TRAINING), None)
        rows.append(
            {
                "athlete_profile": rel.athlete,
                "relationship": rel,
                "is_self": False,
                "grants_summary": grants_summary,
                "can_view_training": bool(tr_row and tr_row["can_view"]),
                "can_edit_training": bool(tr_row and tr_row["can_edit"]),
            }
        )

    training_athlete_ids = [r["athlete_profile"].pk for r in rows if r["can_view_training"]]
    plans_by_athlete = {}
    workouts_by_athlete = {}

    if training_athlete_ids:
        plans = (
            TrainingPlan.objects.filter(athlete_id__in=training_athlete_ids, deleted_at__isnull=True)
            .select_related("source_template")
            .prefetch_related("revisions")
            .order_by("-starts_on", "-created_at")
        )
        for plan in plans:
            plans_by_athlete.setdefault(plan.athlete_id, []).append(plan)

        workouts = (
            WorkoutSession.objects.filter(athlete_id__in=training_athlete_ids, deleted_at__isnull=True)
            .select_related("planned_session")
            .order_by("-started_at", "-created_at")
        )
        for ws in workouts:
            workouts_by_athlete.setdefault(ws.athlete_id, []).append(ws)

    seven_days_ago = timezone.now() - timedelta(days=7)
    today = timezone.localdate()

    workouts_7d_total = 0
    active_plans_total = 0
    draft_plans_total = 0

    for row in rows:
        aid = row["athlete_profile"].pk
        ath_plans = plans_by_athlete.get(aid, [])
        active_plan = next((p for p in ath_plans if p.status == TrainingPlan.Status.ACTIVE), None)
        draft_plan = next((p for p in ath_plans if p.status == TrainingPlan.Status.DRAFT), None)
        ath_workouts = workouts_by_athlete.get(aid, [])

        last_workout = ath_workouts[0] if ath_workouts else None
        in_progress_workout = next((w for w in ath_workouts if w.status == WorkoutSession.Status.IN_PROGRESS), None)
        completed_workouts = [w for w in ath_workouts if w.status == WorkoutSession.Status.COMPLETED]
        workouts_7d = sum(1 for w in completed_workouts if w.started_at >= seven_days_ago)

        active_plans_total += sum(1 for p in ath_plans if p.status == TrainingPlan.Status.ACTIVE)
        draft_plans_total += sum(1 for p in ath_plans if p.status == TrainingPlan.Status.DRAFT)
        workouts_7d_total += workouts_7d

        latest_date = _workout_local_date(last_workout) if last_workout else None
        is_stale = bool(
            row["can_view_training"]
            and active_plan is not None
            and (latest_date is None or latest_date < today - timedelta(days=7))
        )
        row.update(
            {
                "active_plan": active_plan,
                "draft_plan": draft_plan,
                "latest_plan": active_plan or draft_plan,
                "plans_count": len(ath_plans),
                "last_workout": last_workout,
                "in_progress_workout": in_progress_workout,
                "workouts_7d": workouts_7d,
                "total_completed_workouts": len(completed_workouts),
                "is_stale": is_stale,
                "filter_has_plan": "yes" if (active_plan or draft_plan) else "no",
                "filter_stale": "yes" if is_stale else "no",
            }
        )

    pending_invites_total = CoachingRelationship.objects.filter(
        coach_id=coach_user.pk,
        status=CoachingRelationship.Status.PENDING,
    ).count()

    return {
        "coach_kpis": {
            "athletes_total": len(rows),
            "workouts_7d_total": workouts_7d_total,
            "active_plans_total": active_plans_total,
            "draft_plans_total": draft_plans_total,
            "pending_invites_total": pending_invites_total,
        },
        "coach_athlete_rows": rows,
    }


def soft_delete_routine_template(*, actor, template):
    """Borrado lógico de una plantilla de rutina conservando historial y planes derivados."""
    _assert_coach_or_staff(actor)
    with transaction.atomic():
        locked = RoutineTemplate.objects.select_for_update().get(pk=template.pk)
        if locked.owner_id != actor.pk and not actor.is_staff:
            raise PermissionDenied("Solo el entrenador propietario puede eliminar esta plantilla.")
        if locked.deleted_at is None:
            locked.deleted_at = timezone.now()
            locked.deleted_by = actor
            locked.is_active = False
            locked.save(update_fields=["deleted_at", "deleted_by", "is_active", "updated_at"])
        return locked


def soft_delete_training_plan(*, actor, plan):
    """Borrado lógico de un plan de entrenamiento conservando revisiones y sesiones registradas."""
    with transaction.atomic():
        locked = TrainingPlan.objects.select_for_update().select_related("athlete__user").get(pk=plan.pk)
        require_athlete_access(
            actor,
            locked.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked.deleted_at is None:
            locked.deleted_at = timezone.now()
            locked.deleted_by = actor
            locked.status = TrainingPlan.Status.ARCHIVED
            locked.save(update_fields=["deleted_at", "deleted_by", "status", "updated_at"])
        return locked
