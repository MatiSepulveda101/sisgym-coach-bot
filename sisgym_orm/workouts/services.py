from decimal import Decimal, ROUND_HALF_UP
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from coaching.models import DataAccessGrant
from coaching.services import require_athlete_access
from exercises.models import Exercise
from exercises.services import can_view_exercise
from training.models import PlanRevision, SetType

from .models import WorkoutExercise, WorkoutSession, WorkoutSet, WorkoutSetCorrection


def _round_half_kg(value):
    return (value * Decimal("2")).quantize(Decimal("1"), rounding=ROUND_HALF_UP) / Decimal("2")


def validate_actual_set_data(exercise, set_data, *, status=WorkoutSet.Status.COMPLETED):
    reps = set_data.get("actual_reps")
    load_kg = set_data.get("actual_load_kg")
    duration_s = set_data.get("actual_duration_seconds")
    distance_m = set_data.get("actual_distance_meters")
    rir = set_data.get("actual_rir")
    rpe = set_data.get("actual_rpe")
    rest_s = set_data.get("rest_seconds_recorded")
    side = set_data.get("side") or WorkoutSet.Side.NOT_APPLICABLE

    for val, label in ((reps, "repeticiones"), (load_kg, "carga"), (duration_s, "duración"), (distance_m, "distancia"), (rest_s, "descanso")):
        if val is not None and val < 0:
            raise ValidationError(f"El valor de {label} no puede ser negativo.")
    if rir is not None and not (0 <= rir <= 10):
        raise ValidationError("El RIR real debe estar entre 0 y 10.")
    if rpe is not None and not (Decimal("0") <= Decimal(rpe) <= Decimal("10")):
        raise ValidationError("El RPE real debe estar entre 0 y 10.")

    t = exercise.tracking_type
    if t == Exercise.TrackingType.REPS_LOAD:
        if duration_s is not None or distance_m is not None:
            raise ValidationError(f"'{exercise.name}' no registra duración ni distancia.")
        if exercise.load_type == Exercise.LoadType.NONE and load_kg is not None:
            raise ValidationError(f"'{exercise.name}' no admite carga externa en kg.")
        if status == WorkoutSet.Status.COMPLETED and reps is None:
            raise ValidationError(f"Indica las repeticiones realizadas para '{exercise.name}'.")
    elif t == Exercise.TrackingType.REPS_ONLY:
        if (load_kg is not None and Decimal(load_kg) != 0) or duration_s is not None or distance_m is not None:
            raise ValidationError(f"'{exercise.name}' registra solo repeticiones (sin carga en kg, duración ni distancia).")
        if status == WorkoutSet.Status.COMPLETED and reps is None:
            raise ValidationError(f"Indica las repeticiones realizadas para '{exercise.name}'.")
    elif t == Exercise.TrackingType.DURATION:
        if reps is not None or load_kg is not None or distance_m is not None:
            raise ValidationError(f"'{exercise.name}' registra solo duración en segundos.")
        if status == WorkoutSet.Status.COMPLETED and duration_s is None:
            raise ValidationError(f"Indica la duración realizada en segundos para '{exercise.name}'.")
    elif t == Exercise.TrackingType.DISTANCE_DURATION:
        if reps is not None or load_kg is not None:
            raise ValidationError(f"'{exercise.name}' registra distancia y duración (sin repeticiones ni carga en kg).")
        if status == WorkoutSet.Status.COMPLETED and duration_s is None and distance_m is None:
            raise ValidationError(f"Indica distancia o duración realizada para '{exercise.name}'.")

    if exercise.is_unilateral and status == WorkoutSet.Status.COMPLETED:
        if side not in (WorkoutSet.Side.LEFT, WorkoutSet.Side.RIGHT, WorkoutSet.Side.BOTH):
            raise ValidationError(f"'{exercise.name}' es unilateral: indica el lado (izquierdo, derecho o ambos por separado).")


def start_workout_session(
    *,
    actor,
    athlete_profile,
    planned_session=None,
    title="",
    request_key=None,
    location="",
    pre_workout_readiness=None,
    bodyweight_kg=None,
    notes="",
):
    """Inicia una sesión planificada o espontánea de forma idempotente (nunca la marca como completada al abrir)."""
    req_key = uuid.UUID(str(request_key)) if request_key else uuid.uuid4()

    with transaction.atomic():
        require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)

        existing_by_key = WorkoutSession.objects.filter(athlete=athlete_profile, request_key=req_key).first()
        if existing_by_key is not None:
            expected_ps_id = planned_session.pk if planned_session is not None else None
            if existing_by_key.planned_session_id != expected_ps_id:
                raise ValidationError("Conflicto de idempotencia: la clave ya corresponde a otra sesión distinta.")
            return existing_by_key

        if planned_session is not None:
            if planned_session.plan_revision.plan.athlete_id != athlete_profile.pk:
                raise PermissionDenied("La sesión planificada no pertenece a este atleta.")
            if planned_session.plan_revision.status != PlanRevision.Status.PUBLISHED:
                raise ValidationError("Solo se pueden iniciar sesiones de una revisión publicada.")
            if planned_session.superseded_at is not None:
                raise ValidationError("Esta sesión fue sustituida por una revisión más reciente del plan.")

            existing_by_plan = WorkoutSession.objects.filter(
                planned_session=planned_session,
                status=WorkoutSession.Status.IN_PROGRESS,
            ).first()
            if existing_by_plan is not None:
                return existing_by_plan

        source = (
            WorkoutSession.Source.ATHLETE_MANUAL
            if actor.pk == athlete_profile.pk
            else WorkoutSession.Source.COACH_MANUAL
        )
        session = WorkoutSession.objects.create(
            athlete=athlete_profile,
            planned_session=planned_session,
            title=(title or "").strip(),
            status=WorkoutSession.Status.IN_PROGRESS,
            started_at=timezone.now(),
            location=(location or "").strip(),
            pre_workout_readiness=pre_workout_readiness,
            bodyweight_kg=bodyweight_kg,
            notes=(notes or "").strip(),
            source=source,
            created_by=actor,
            request_key=req_key,
        )

        if planned_session is not None:
            planned_exercises = planned_session.exercises.select_related("exercise").prefetch_related("sets").order_by("position")
            for pex in planned_exercises:
                wex = WorkoutExercise.objects.create(
                    workout_session=session,
                    planned_exercise=pex,
                    actual_exercise=pex.exercise,
                    position=pex.position,
                    status=WorkoutExercise.Status.PENDING,
                )
                for pset in pex.sets.all():
                    WorkoutSet.objects.create(
                        workout_exercise=wex,
                        planned_set=pset,
                        position=pset.position,
                        set_type=pset.set_type,
                        side=WorkoutSet.Side.LEFT if pex.exercise.is_unilateral else WorkoutSet.Side.NOT_APPLICABLE,
                        status=WorkoutSet.Status.PENDING,
                    )
        return session


def add_spontaneous_exercise(*, actor, workout_session, exercise, machine_setting_notes="", notes=""):
    """Agrega un ejercicio no planificado a una sesión de entrenamiento abierta."""
    if not can_view_exercise(actor, exercise):
        raise PermissionDenied("No tienes acceso al ejercicio seleccionado.")
    with transaction.atomic():
        locked_sess = WorkoutSession.objects.select_for_update().select_related("athlete__user").get(pk=workout_session.pk)
        require_athlete_access(actor, locked_sess.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        next_pos = (locked_sess.exercises.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        return WorkoutExercise.objects.create(
            workout_session=locked_sess,
            planned_exercise=None,
            actual_exercise=exercise,
            position=next_pos,
            status=WorkoutExercise.Status.PENDING,
            machine_setting_notes=(machine_setting_notes or "").strip(),
            notes=(notes or "").strip(),
        )


def _refresh_exercise_status(workout_exercise):
    statuses = list(workout_exercise.sets.values_list("status", flat=True))
    if not statuses:
        return
    if all(s == WorkoutSet.Status.COMPLETED for s in statuses):
        new_status = WorkoutExercise.Status.COMPLETED
    elif all(s == WorkoutSet.Status.SKIPPED for s in statuses):
        new_status = WorkoutExercise.Status.SKIPPED
    elif any(s == WorkoutSet.Status.COMPLETED for s in statuses):
        new_status = WorkoutExercise.Status.PARTIAL
    else:
        new_status = WorkoutExercise.Status.PENDING
    if workout_exercise.status != new_status:
        workout_exercise.status = new_status
        workout_exercise.save(update_fields=["status"])


def record_workout_set(
    *,
    actor,
    workout_exercise,
    set_data,
    existing_set=None,
    request_key=None,
):
    """Registra una serie planificada pendiente o añade una serie adicional de forma idempotente."""
    req_key = uuid.UUID(str(request_key)) if request_key else uuid.uuid4()
    status = set_data.get("status") or WorkoutSet.Status.COMPLETED

    with transaction.atomic():
        locked_ex = (
            WorkoutExercise.objects.select_for_update()
            .select_related("workout_session__athlete__user", "actual_exercise")
            .get(pk=workout_exercise.pk)
        )
        require_athlete_access(
            actor,
            locked_ex.workout_session.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )

        locked_set = None
        effective_data = dict(set_data)
        if existing_set is not None:
            locked_set = WorkoutSet.objects.select_for_update().get(pk=existing_set.pk, workout_exercise=locked_ex)
            if not effective_data.get("side") and locked_set.side:
                effective_data["side"] = locked_set.side
        if (
            locked_ex.actual_exercise.tracking_type == Exercise.TrackingType.REPS_ONLY
            and effective_data.get("actual_load_kg") is not None
            and Decimal(effective_data["actual_load_kg"]) == 0
        ):
            effective_data["actual_load_kg"] = None

        validate_actual_set_data(locked_ex.actual_exercise, effective_data, status=status)
        now = timezone.now()

        if locked_set is not None:
            if locked_set.status == WorkoutSet.Status.COMPLETED:
                # Si llega la misma request_key, devolver idempotente; si es otra acción, pedir corrección auditada
                if locked_set.request_key == req_key:
                    return locked_set
                raise ValidationError("Esta serie ya fue completada. Usa 'Corregir serie' para editarla con trazabilidad.")

            locked_set.set_type = effective_data.get("set_type") or locked_set.set_type
            locked_set.actual_reps = effective_data.get("actual_reps")
            locked_set.actual_load_kg = effective_data.get("actual_load_kg")
            locked_set.actual_duration_seconds = effective_data.get("actual_duration_seconds")
            locked_set.actual_distance_meters = effective_data.get("actual_distance_meters")
            locked_set.actual_rir = effective_data.get("actual_rir")
            locked_set.actual_rpe = effective_data.get("actual_rpe")
            locked_set.side = effective_data.get("side") or locked_set.side
            locked_set.technique_quality = effective_data.get("technique_quality") or locked_set.technique_quality
            locked_set.rest_seconds_recorded = effective_data.get("rest_seconds_recorded")
            locked_set.rest_source = effective_data.get("rest_source") or locked_set.rest_source
            locked_set.status = status
            locked_set.completed_at = now if status == WorkoutSet.Status.COMPLETED else None
            locked_set.notes = (effective_data.get("notes") or "").strip()
            locked_set.request_key = req_key
            locked_set.save()
            _refresh_exercise_status(locked_ex)
            return locked_set

        # Verificar idempotencia en series adicionales por (workout_exercise, request_key)
        duplicate = WorkoutSet.objects.filter(workout_exercise=locked_ex, request_key=req_key).first()
        if duplicate is not None:
            same_payload = (
                duplicate.actual_reps == effective_data.get("actual_reps")
                and duplicate.actual_load_kg == effective_data.get("actual_load_kg")
                and duplicate.actual_duration_seconds == effective_data.get("actual_duration_seconds")
                and duplicate.actual_distance_meters == effective_data.get("actual_distance_meters")
            )
            if same_payload:
                return duplicate
            raise ValidationError("Conflicto de idempotencia: esta clave de serie ya se usó con datos diferentes.")

        next_pos = (locked_ex.sets.order_by("-position").values_list("position", flat=True).first() or 0) + 1
        new_set = WorkoutSet.objects.create(
            workout_exercise=locked_ex,
            planned_set=None,
            position=next_pos,
            set_type=effective_data.get("set_type") or SetType.WORKING,
            actual_reps=effective_data.get("actual_reps"),
            actual_load_kg=effective_data.get("actual_load_kg"),
            actual_duration_seconds=effective_data.get("actual_duration_seconds"),
            actual_distance_meters=effective_data.get("actual_distance_meters"),
            actual_rir=effective_data.get("actual_rir"),
            actual_rpe=effective_data.get("actual_rpe"),
            side=effective_data.get("side") or (
                WorkoutSet.Side.LEFT if locked_ex.actual_exercise.is_unilateral else WorkoutSet.Side.NOT_APPLICABLE
            ),
            technique_quality=effective_data.get("technique_quality") or WorkoutSet.TechniqueQuality.STRICT,
            rest_seconds_recorded=effective_data.get("rest_seconds_recorded"),
            rest_source=effective_data.get("rest_source") or WorkoutSet.RestSource.MANUAL,
            status=status,
            completed_at=now if status == WorkoutSet.Status.COMPLETED else None,
            notes=(effective_data.get("notes") or "").strip(),
            request_key=req_key,
        )
        _refresh_exercise_status(locked_ex)
        return new_set


def substitute_workout_exercise(*, actor, workout_exercise, new_exercise, substitution_reason, machine_setting_notes=""):
    """Sustituye un ejercicio en la sesión conservando el planned_exercise original y exigiendo motivo."""
    if not can_view_exercise(actor, new_exercise):
        raise PermissionDenied("No tienes acceso al ejercicio sustituto.")
    reason = (substitution_reason or "").strip()
    with transaction.atomic():
        locked_ex = (
            WorkoutExercise.objects.select_for_update()
            .select_related("workout_session__athlete__user")
            .get(pk=workout_exercise.pk)
        )
        require_athlete_access(
            actor,
            locked_ex.workout_session.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_ex.actual_exercise_id != new_exercise.pk and not reason:
            raise ValidationError("Indica el motivo de la sustitución del ejercicio.")
        locked_ex.actual_exercise = new_exercise
        locked_ex.substitution_reason = reason
        if machine_setting_notes:
            locked_ex.machine_setting_notes = machine_setting_notes.strip()
        locked_ex.save(update_fields=["actual_exercise", "substitution_reason", "machine_setting_notes"])
        return locked_ex


def correct_workout_set(*, actor, workout_set, updated_data, correction_reason):
    """Corrige una serie guardando una instantánea de los datos anteriores en WorkoutSetCorrection."""
    reason = (correction_reason or "").strip()
    if not reason:
        raise ValidationError("Debes indicar el motivo de la corrección para mantener la trazabilidad.")

    with transaction.atomic():
        locked_set = (
            WorkoutSet.objects.select_for_update()
            .select_related("workout_exercise__workout_session__athlete__user", "workout_exercise__actual_exercise")
            .get(pk=workout_set.pk)
        )
        require_athlete_access(
            actor,
            locked_set.workout_exercise.workout_session.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )

        new_status = updated_data.get("status") or locked_set.status
        effective_data = dict(updated_data)
        if not effective_data.get("side") and locked_set.side:
            effective_data["side"] = locked_set.side
        if (
            locked_set.workout_exercise.actual_exercise.tracking_type == Exercise.TrackingType.REPS_ONLY
            and effective_data.get("actual_load_kg") is not None
            and Decimal(effective_data["actual_load_kg"]) == 0
        ):
            effective_data["actual_load_kg"] = None
        validate_actual_set_data(locked_set.workout_exercise.actual_exercise, effective_data, status=new_status)

        WorkoutSetCorrection.objects.create(
            workout_set=locked_set,
            version=locked_set.correction_version,
            previous_reps=locked_set.actual_reps,
            previous_load_kg=locked_set.actual_load_kg,
            previous_duration_seconds=locked_set.actual_duration_seconds,
            previous_distance_meters=locked_set.actual_distance_meters,
            previous_rir=locked_set.actual_rir,
            previous_side=locked_set.side,
            previous_status=locked_set.status,
            correction_reason=reason,
            corrected_by=actor,
        )

        locked_set.actual_reps = effective_data.get("actual_reps")
        locked_set.actual_load_kg = effective_data.get("actual_load_kg")
        locked_set.actual_duration_seconds = effective_data.get("actual_duration_seconds")
        locked_set.actual_distance_meters = effective_data.get("actual_distance_meters")
        locked_set.actual_rir = effective_data.get("actual_rir")
        if effective_data.get("side"):
            locked_set.side = effective_data["side"]
        locked_set.status = new_status
        if new_status == WorkoutSet.Status.COMPLETED and locked_set.completed_at is None:
            locked_set.completed_at = timezone.now()
        locked_set.correction_version += 1
        locked_set.save()
        _refresh_exercise_status(locked_set.workout_exercise)
        return locked_set


def finish_workout_session(
    *,
    actor,
    workout_session,
    status=WorkoutSession.Status.COMPLETED,
    session_rpe=None,
    pump_sensation=None,
    joint_comfort=None,
    notes=None,
):
    if status not in (WorkoutSession.Status.COMPLETED, WorkoutSession.Status.PARTIAL, WorkoutSession.Status.ABANDONED):
        raise ValidationError("Estado de cierre no válido.")
    if session_rpe is not None and not (Decimal("0") <= Decimal(session_rpe) <= Decimal("10")):
        raise ValidationError("El RPE de sesión debe estar entre 0 y 10.")

    with transaction.atomic():
        locked_sess = WorkoutSession.objects.select_for_update().select_related("athlete__user").get(pk=workout_session.pk)
        require_athlete_access(actor, locked_sess.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        locked_sess.status = status
        locked_sess.ended_at = max(timezone.now(), locked_sess.started_at)
        if session_rpe is not None:
            locked_sess.session_rpe = session_rpe
        if pump_sensation is not None:
            locked_sess.pump_sensation = pump_sensation
        if joint_comfort is not None:
            locked_sess.joint_comfort = joint_comfort
        if notes is not None:
            locked_sess.notes = notes.strip()
        locked_sess.save(
            update_fields=[
                "status",
                "ended_at",
                "session_rpe",
                "pump_sensation",
                "joint_comfort",
                "notes",
                "updated_at",
            ]
        )
        return locked_sess


def get_previous_exercise_logbook(athlete_profile, exercise, *, exclude_session_id=None):
    """Obtiene los últimos registros reales de este ejercicio para guiar la sobrecarga progresiva."""
    qs = WorkoutSet.objects.filter(
        workout_exercise__workout_session__athlete=athlete_profile,
        workout_exercise__actual_exercise=exercise,
        status=WorkoutSet.Status.COMPLETED,
    ).select_related("workout_exercise__workout_session")
    if exclude_session_id is not None:
        qs = qs.exclude(workout_exercise__workout_session_id=exclude_session_id)
    qs = qs.order_by("-completed_at", "-created_at")

    last_top_set = qs.filter(set_type=SetType.TOP_SET).first()
    last_working_set = qs.exclude(set_type=SetType.WARMUP).first()

    # Si ya registró un Top Set en la sesión actual, calcula la carga sugerida de Back-off (-12.5%)
    current_top_load = None
    if exclude_session_id is not None:
        current_top = (
            WorkoutSet.objects.filter(
                workout_exercise__workout_session_id=exclude_session_id,
                workout_exercise__actual_exercise=exercise,
                set_type=SetType.TOP_SET,
                status=WorkoutSet.Status.COMPLETED,
                actual_load_kg__isnull=False,
            )
            .order_by("-completed_at")
            .first()
        )
        if current_top is not None:
            current_top_load = current_top.actual_load_kg

    # Mapear sets de la última sesión previa por posición para columna ANTERIOR estilo Hevy
    prev_sets_by_pos = {}
    first_prev = qs.first()
    if first_prev is not None:
        prev_sess_id = first_prev.workout_exercise.workout_session_id
        for ps in qs.filter(workout_exercise__workout_session_id=prev_sess_id).order_by("position"):
            prev_sets_by_pos.setdefault(ps.position, ps)

    suggested_backoff_kg = (
        _round_half_kg(current_top_load * Decimal("0.875")) if current_top_load is not None else None
    )
    return {
        "last_top_set": last_top_set,
        "last_working_set": last_working_set,
        "suggested_backoff_kg": suggested_backoff_kg,
        "prev_sets_by_pos": prev_sets_by_pos,
    }


def repeat_workout_session(*, actor, source_workout_session, request_key=None):
    """Inicia una nueva sesión de entrenamiento repitiendo una sesión previa (planificada o libre)."""
    req_key = uuid.UUID(str(request_key)) if request_key else uuid.uuid4()
    with transaction.atomic():
        src = (
            WorkoutSession.objects.select_related("athlete__user", "planned_session__plan_revision__plan")
            .prefetch_related("exercises__sets", "exercises__actual_exercise")
            .get(pk=source_workout_session.pk)
        )
        require_athlete_access(actor, src.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)

        ps = src.planned_session
        if (
            ps is not None
            and ps.superseded_at is None
            and ps.plan_revision.status == PlanRevision.Status.PUBLISHED
        ):
            return start_workout_session(
                actor=actor,
                athlete_profile=src.athlete,
                planned_session=ps,
                request_key=req_key,
            )

        existing_by_key = WorkoutSession.objects.filter(athlete=src.athlete, request_key=req_key).first()
        if existing_by_key is not None:
            return existing_by_key

        source_flag = (
            WorkoutSession.Source.ATHLETE_MANUAL
            if actor.pk == src.athlete_id
            else WorkoutSession.Source.COACH_MANUAL
        )
        new_sess = WorkoutSession.objects.create(
            athlete=src.athlete,
            planned_session=None,
            title=src.display_title[:150],
            status=WorkoutSession.Status.IN_PROGRESS,
            started_at=timezone.now(),
            location=src.location,
            source=source_flag,
            created_by=actor,
            request_key=req_key,
        )
        for idx, src_ex in enumerate(src.exercises.order_by("position"), start=1):
            wex = WorkoutExercise.objects.create(
                workout_session=new_sess,
                planned_exercise=None,
                actual_exercise=src_ex.actual_exercise,
                position=idx,
                machine_setting_notes=src_ex.machine_setting_notes,
                status=WorkoutExercise.Status.PENDING,
            )
            src_sets = list(src_ex.sets.order_by("position"))
            if not src_sets:
                WorkoutSet.objects.create(
                    workout_exercise=wex,
                    position=1,
                    set_type=SetType.WORKING,
                    side=WorkoutSet.Side.LEFT if src_ex.actual_exercise.is_unilateral else WorkoutSet.Side.NOT_APPLICABLE,
                    status=WorkoutSet.Status.PENDING,
                )
            else:
                for s_idx, src_set in enumerate(src_sets, start=1):
                    WorkoutSet.objects.create(
                        workout_exercise=wex,
                        position=s_idx,
                        set_type=src_set.set_type,
                        side=src_set.side if src_ex.actual_exercise.is_unilateral else WorkoutSet.Side.NOT_APPLICABLE,
                        status=WorkoutSet.Status.PENDING,
                    )
        return new_sess


def compute_workout_metrics(workout_session):
    """Calcula volumen total (kg), series completadas, totales y duración en minutos."""
    volume = Decimal("0")
    completed_sets = 0
    total_sets = 0
    for wex in workout_session.exercises.all():
        for wset in wex.sets.all():
            total_sets += 1
            if wset.status == WorkoutSet.Status.COMPLETED:
                completed_sets += 1
                if wset.actual_load_kg is not None and wset.actual_reps is not None:
                    volume += wset.actual_load_kg * Decimal(wset.actual_reps)
    end_ref = workout_session.ended_at or timezone.now()
    duration_minutes = max(0, int((end_ref - workout_session.started_at).total_seconds() // 60))
    clean_vol = Decimal("0")
    if volume > 0:
        clean_vol = volume.to_integral_value() if volume == volume.to_integral_value() else volume.quantize(Decimal("0.1"))
    return {
        "volume_kg": clean_vol,
        "completed_sets": completed_sets,
        "total_sets": total_sets,
        "duration_minutes": duration_minutes,
    }


def _fmt_num(val):
    if val is None:
        return ""
    dec = Decimal(val)
    norm = dec.normalize()
    text = format(norm, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_prescribed_set_target(pset):
    """Formatea de forma compacta la prescripción objetivo de una serie planificada."""
    if pset is None:
        return "Serie extra"
    load_part = ""
    if pset.target_load_kg is not None:
        load_part = f"{_fmt_num(pset.target_load_kg)} kg"
    elif pset.load_adjustment_pct is not None:
        load_part = f"{_fmt_num(pset.load_adjustment_pct)}% TS"

    effort_part = ""
    if pset.target_reps_min and pset.target_reps_max:
        effort_part = (
            f"{pset.target_reps_min} reps"
            if pset.target_reps_min == pset.target_reps_max
            else f"{pset.target_reps_min}–{pset.target_reps_max} reps"
        )
    elif pset.target_reps_min:
        effort_part = f"{pset.target_reps_min}+ reps"
    elif pset.target_duration_seconds:
        effort_part = f"{pset.target_duration_seconds}s"
    elif pset.target_distance_meters:
        effort_part = f"{_fmt_num(pset.target_distance_meters)} m"

    head = " × ".join(p for p in (load_part, effort_part) if p)
    rir_part = ""
    if pset.target_rir is not None:
        rir_part = f"@ RIR {pset.target_rir}"
    elif pset.target_rpe is not None:
        rir_part = f"@ RPE {_fmt_num(pset.target_rpe)}"
    return " ".join(p for p in (head, rir_part) if p) or pset.get_set_type_display()


def format_actual_set_result(wset):
    """Formatea lo realizado realmente en una serie de entrenamiento."""
    if wset.status != WorkoutSet.Status.COMPLETED:
        return wset.get_status_display()
    load_part = f"{_fmt_num(wset.actual_load_kg)} kg" if wset.actual_load_kg is not None else ""
    effort_part = ""
    if wset.actual_reps is not None:
        effort_part = f"{wset.actual_reps} reps"
    elif wset.actual_duration_seconds is not None:
        effort_part = f"{wset.actual_duration_seconds}s"
    elif wset.actual_distance_meters is not None:
        effort_part = f"{_fmt_num(wset.actual_distance_meters)} m"

    head = " × ".join(p for p in (load_part, effort_part) if p)
    rir_part = ""
    if wset.actual_rir is not None:
        rir_part = f"@ RIR {wset.actual_rir}"
    elif wset.actual_rpe is not None:
        rir_part = f"@ RPE {_fmt_num(wset.actual_rpe)}"
    return " ".join(p for p in (head, rir_part) if p) or "Completada"


def _compute_set_comparison_badge(pset, wset):
    if wset.status != WorkoutSet.Status.COMPLETED:
        return "Pendiente" if wset.status == WorkoutSet.Status.PENDING else "Omitida", "is-muted"
    if pset is None:
        return "Extra", "is-info"

    notes = []
    tone = "is-ok"
    if pset.target_load_kg is not None and wset.actual_load_kg is not None:
        diff = Decimal(wset.actual_load_kg) - Decimal(pset.target_load_kg)
        if diff > 0:
            notes.append(f"+{_fmt_num(diff)} kg")
            tone = "is-up"
        elif diff < 0:
            notes.append(f"{_fmt_num(diff)} kg")
            tone = "is-down"
    if wset.actual_reps is not None and pset.target_reps_min is not None:
        max_r = pset.target_reps_max if pset.target_reps_max is not None else pset.target_reps_min
        if wset.actual_reps > max_r:
            notes.append(f"+{wset.actual_reps - max_r} reps")
            if tone == "is-ok":
                tone = "is-up"
        elif wset.actual_reps < pset.target_reps_min:
            notes.append(f"-{pset.target_reps_min - wset.actual_reps} reps")
            tone = "is-down"
    if not notes:
        return "Cumplida", "is-ok"
    return " · ".join(notes), tone


def build_workout_comparison_card(workout_session):
    """Construye la tarjeta comparativa Prescrito vs. Realizado para el seguimiento del entrenador."""
    metrics = compute_workout_metrics(workout_session)
    exercise_rows = []
    substituted_count = 0
    corrected_count = 0

    for wex in sorted(workout_session.exercises.all(), key=lambda item: item.position):
        is_substituted = bool(
            wex.planned_exercise_id and wex.planned_exercise.exercise_id != wex.actual_exercise_id
        )
        if is_substituted:
            substituted_count += 1

        set_rows = []
        for wset in sorted(wex.sets.all(), key=lambda s: s.position):
            if wset.correction_version > 1:
                corrected_count += 1
            badge_text, badge_tone = _compute_set_comparison_badge(wset.planned_set, wset)
            set_rows.append(
                {
                    "set": wset,
                    "prescribed_text": format_prescribed_set_target(wset.planned_set),
                    "actual_text": format_actual_set_result(wset),
                    "badge_text": badge_text,
                    "badge_tone": badge_tone,
                }
            )
        exercise_rows.append(
            {
                "workout_exercise": wex,
                "is_substituted": is_substituted,
                "set_rows": set_rows,
            }
        )

    return {
        "session": workout_session,
        "metrics": metrics,
        "substituted_count": substituted_count,
        "corrected_count": corrected_count,
        "exercise_rows": exercise_rows,
    }


def build_exercise_top_set_progression(athlete_profile, *, limit_exercises=15):
    """Agrupa evolución histórica de Top Set, Back-off y e1RM por ejercicio para un atleta."""
    sessions = list(
        WorkoutSession.objects.filter(
            athlete=athlete_profile,
            status=WorkoutSession.Status.COMPLETED,
            deleted_at__isnull=True,
        )
        .prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets")
        .order_by("started_at", "created_at")
    )

    by_exercise = {}
    for ws in sessions:
        local_day = timezone.localdate(ws.started_at) if timezone.is_aware(ws.started_at) else ws.started_at.date()
        for wex in ws.exercises.all():
            completed = [s for s in wex.sets.all() if s.status == WorkoutSet.Status.COMPLETED]
            if not completed:
                continue

            top_candidates = [s for s in completed if s.set_type == SetType.TOP_SET]
            if not top_candidates:
                top_candidates = [s for s in completed if s.set_type != SetType.WARMUP] or completed

            best_top = max(
                top_candidates,
                key=lambda s: (
                    Decimal(s.actual_load_kg) if s.actual_load_kg is not None else Decimal("0"),
                    s.actual_reps or 0,
                ),
            )
            backoff_sets = [s for s in completed if s.set_type == SetType.BACKOFF]
            best_backoff = (
                max(
                    backoff_sets,
                    key=lambda s: (
                        Decimal(s.actual_load_kg) if s.actual_load_kg is not None else Decimal("0"),
                        s.actual_reps or 0,
                    ),
                )
                if backoff_sets
                else None
            )

            e1rm = None
            if best_top.actual_load_kg is not None and best_top.actual_reps and best_top.actual_reps >= 1:
                load_val = Decimal(best_top.actual_load_kg)
                e1rm = (load_val * (Decimal("1") + (Decimal(best_top.actual_reps) / Decimal("30")))).quantize(
                    Decimal("0.1"),
                    rounding=ROUND_HALF_UP,
                )

            ex = wex.actual_exercise
            entry = by_exercise.setdefault(
                ex.pk,
                {
                    "exercise": ex,
                    "muscle_group": ex.primary_muscle_group.name if ex.primary_muscle_group else "Sin grupo",
                    "points": [],
                },
            )
            entry["points"].append(
                {
                    "date": local_day,
                    "session_id": ws.pk,
                    "session_title": ws.display_title,
                    "top_text": format_actual_set_result(best_top),
                    "backoff_text": format_actual_set_result(best_backoff) if best_backoff else "—",
                    "top_load_kg": best_top.actual_load_kg,
                    "top_reps": best_top.actual_reps,
                    "top_rir": best_top.actual_rir,
                    "e1rm_kg": e1rm,
                }
            )

    summary_rows = []
    for item in by_exercise.values():
        pts = item["points"]
        loads = [p["top_load_kg"] for p in pts if p["top_load_kg"] is not None]
        e1rms = [p["e1rm_kg"] for p in pts if p["e1rm_kg"] is not None]
        load_delta = (loads[-1] - loads[0]) if len(loads) >= 2 else None
        summary_rows.append(
            {
                "exercise": item["exercise"],
                "muscle_group": item["muscle_group"],
                "sessions_count": len(pts),
                "best_top_load_kg": max(loads) if loads else None,
                "best_e1rm_kg": max(e1rms) if e1rms else None,
                "load_delta_kg": load_delta,
                "latest_point": pts[-1],
                "recent_points": list(reversed(pts[-5:])),
            }
        )

    summary_rows.sort(key=lambda r: (-r["sessions_count"], r["latest_point"]["date"]), reverse=False)
    # Ordenar por más sesiones y más reciente primero
    summary_rows.sort(key=lambda r: (r["sessions_count"], r["latest_point"]["date"]), reverse=True)
    return summary_rows[:limit_exercises]


def _e1rm_value(load_kg, reps):
    if load_kg is None or load_kg <= 0 or not reps or reps < 1:
        return None
    return (Decimal(load_kg) * (Decimal("1") + (Decimal(reps) / Decimal("30")))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def detect_session_pr_set_ids(workout_session):
    """Detecta series completadas que superan el máximo histórico previo de carga o e1RM del atleta."""
    ex_ids = {wex.actual_exercise_id for wex in workout_session.exercises.all()}
    if not ex_ids:
        return {}

    prior_sets = (
        WorkoutSet.objects.filter(
            workout_exercise__workout_session__athlete=workout_session.athlete,
            workout_exercise__actual_exercise_id__in=ex_ids,
            workout_exercise__workout_session__started_at__lt=workout_session.started_at,
            status=WorkoutSet.Status.COMPLETED,
        )
        .select_related("workout_exercise")
        .values_list(
            "workout_exercise__actual_exercise_id",
            "actual_load_kg",
            "actual_reps",
        )
    )
    baseline_by_ex = {}
    for ex_id, load_kg, reps in prior_sets:
        entry = baseline_by_ex.setdefault(ex_id, {"max_load": Decimal("0"), "max_e1rm": Decimal("0"), "has_prior": False})
        entry["has_prior"] = True
        if load_kg is not None and Decimal(load_kg) > entry["max_load"]:
            entry["max_load"] = Decimal(load_kg)
        est = _e1rm_value(load_kg, reps)
        if est is not None and est > entry["max_e1rm"]:
            entry["max_e1rm"] = est

    pr_labels = {}
    for wex in sorted(workout_session.exercises.all(), key=lambda x: x.position):
        base = baseline_by_ex.get(wex.actual_exercise_id)
        if not base or not base["has_prior"]:
            continue
        for wset in sorted(wex.sets.all(), key=lambda s: s.position):
            if wset.status != WorkoutSet.Status.COMPLETED or wset.actual_load_kg is None:
                continue
            load_val = Decimal(wset.actual_load_kg)
            est = _e1rm_value(load_val, wset.actual_reps)
            load_pr = load_val > base["max_load"] and load_val > 0
            e1rm_pr = est is not None and est > base["max_e1rm"]
            if load_pr:
                base["max_load"] = load_val
                if est is not None and est > base["max_e1rm"]:
                    base["max_e1rm"] = est
                pr_labels[wset.pk] = "PR Carga"
            elif e1rm_pr:
                base["max_e1rm"] = est
                pr_labels[wset.pk] = "PR e1RM"
    return pr_labels


def soft_delete_workout_session(*, actor, workout_session):
    """Borrado lógico de una sesión de entrenamiento conservando auditoría y correcciones."""
    with transaction.atomic():
        locked = WorkoutSession.objects.select_for_update().select_related("athlete__user").get(pk=workout_session.pk)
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
            locked.save(update_fields=["deleted_at", "deleted_by", "updated_at"])
        return locked


def _two_phase_reposition(rows_in_order):
    """Reposiciona en dos fases para evitar colisiones con UniqueConstraint no diferibles."""
    for idx, row in enumerate(rows_in_order, start=1):
        type(row).objects.filter(pk=row.pk).update(position=10000 + idx)
    for idx, row in enumerate(rows_in_order, start=1):
        type(row).objects.filter(pk=row.pk).update(position=idx)


def reorder_workout_exercises(*, actor, workout_session, ordered_ids):
    """Reordena explícitamente todos los ejercicios de una sesión de entrenamiento."""
    with transaction.atomic():
        locked = (
            WorkoutSession.objects.select_for_update()
            .select_related("athlete__user")
            .get(pk=workout_session.pk)
        )
        require_athlete_access(
            actor,
            locked.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked.deleted_at is not None:
            raise ValidationError("La sesión fue eliminada.")
        rows = list(WorkoutExercise.objects.select_for_update().filter(workout_session=locked).order_by("position"))
        by_id = {str(r.pk): r for r in rows}
        clean = [str(x) for x in (ordered_ids or [])]
        if len(clean) != len(set(clean)) or set(clean) != set(by_id):
            raise ValidationError("El nuevo orden debe incluir exactamente todos los ejercicios de la sesión.")
        _two_phase_reposition([by_id[i] for i in clean])
        return locked


def reorder_workout_sets(*, actor, workout_exercise, ordered_ids):
    """Reordena explícitamente todas las series de un ejercicio dentro de la sesión."""
    with transaction.atomic():
        locked_ex = (
            WorkoutExercise.objects.select_for_update()
            .select_related("workout_session__athlete__user")
            .get(pk=workout_exercise.pk)
        )
        require_athlete_access(
            actor,
            locked_ex.workout_session.athlete,
            DataAccessGrant.Category.TRAINING,
            require_edit=True,
            lock=True,
        )
        if locked_ex.workout_session.deleted_at is not None:
            raise ValidationError("La sesión fue eliminada.")
        rows = list(WorkoutSet.objects.select_for_update().filter(workout_exercise=locked_ex).order_by("position"))
        by_id = {str(r.pk): r for r in rows}
        clean = [str(x) for x in (ordered_ids or [])]
        if len(clean) != len(set(clean)) or set(clean) != set(by_id):
            raise ValidationError("El nuevo orden debe incluir exactamente todas las series del ejercicio.")
        _two_phase_reposition([by_id[i] for i in clean])
        return locked_ex
