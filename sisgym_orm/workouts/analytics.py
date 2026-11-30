from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from dashboard.charts import average, bundle, chart, known_sum, series
from exercises.models import Exercise
from training.models import SetType

from .models import WorkoutSession, WorkoutSet
from .services import _e1rm_value


def build_workout_charts(athlete_profile):
    sessions = list(WorkoutSession.objects.filter(
        athlete=athlete_profile, status__in=[WorkoutSession.Status.COMPLETED, WorkoutSession.Status.PARTIAL],
    ).prefetch_related("exercises__actual_exercise__primary_muscle_group", "exercises__sets__planned_set")
        .order_by("started_at", "created_at"))
    metrics = defaultdict(list)
    exercises = {}
    weeks = defaultdict(int)
    muscle_weeks = defaultdict(lambda: defaultdict(int))
    for session in sessions:
        when = session.started_at
        day = timezone.localdate(when)
        week = day - timedelta(days=day.weekday())
        weeks[week] += 1
        effective = []
        all_sets = []
        external_volume = []
        grouped_exercises = {}
        for entry in session.exercises.all():
            group = grouped_exercises.setdefault(entry.actual_exercise_id, {"exercise": entry.actual_exercise, "sets": []})
            group["sets"].extend(s for s in entry.sets.all() if s.status == WorkoutSet.Status.COMPLETED)
        for group in grouped_exercises.values():
            exercise = group["exercise"]
            completed = group["sets"]
            working = [s for s in completed if s.set_type != SetType.WARMUP]
            all_sets.extend(completed)
            effective.extend(working)
            if working:
                muscle_weeks[exercise.primary_muscle_group.name][week] += len(working)
            if exercise.load_type == Exercise.LoadType.EXTERNAL_WEIGHT:
                external_volume.extend(s.actual_load_kg * s.actual_reps for s in working
                                       if s.actual_load_kg is not None and s.actual_reps is not None)
            if not working:
                continue
            item = exercises.setdefault(exercise.pk, {"exercise": exercise, "load": [], "top": [], "backoff": [],
                                                      "e1rm": [], "reps": [], "rir": [], "duration": [], "distance": []})
            def maximum(field, subset):
                values = [getattr(s, field) for s in subset if getattr(s, field) is not None]
                return max(values) if values else None
            for key, subset in [("load", working), ("top", [s for s in working if s.set_type == SetType.TOP_SET]),
                                ("backoff", [s for s in working if s.set_type == SetType.BACKOFF])]:
                item[key].append((when, maximum("actual_load_kg", subset)))
            estimates = [_e1rm_value(s.actual_load_kg, s.actual_reps) for s in working
                         if exercise.load_type == Exercise.LoadType.EXTERNAL_WEIGHT and s.actual_reps and s.actual_reps <= 10]
            estimates = [v for v in estimates if v is not None]
            item["e1rm"].append((when, max(estimates) if estimates else None))
            for key, field, aggregate in [("reps", "actual_reps", known_sum), ("rir", "actual_rir", average),
                                           ("duration", "actual_duration_seconds", known_sum),
                                           ("distance", "actual_distance_meters", known_sum)]:
                item[key].append((when, aggregate([getattr(s, field) for s in working])))
        pairs = [s for s in all_sets if s.rest_seconds_recorded is not None and s.planned_set_id
                 and s.planned_set.rest_seconds is not None]
        values = {
            "volume": known_sum(external_volume), "sets": len(effective), "all-sets": len(all_sets),
            "duration": (session.ended_at - when).total_seconds() / 60 if session.ended_at else None,
            "rpe": session.session_rpe, "rir": average([s.actual_rir for s in effective]),
            "rest": average([s.rest_seconds_recorded for s in all_sets]),
            "rest-actual": average([s.rest_seconds_recorded for s in pairs]),
            "rest-target": average([s.planned_set.rest_seconds for s in pairs]),
            "readiness": session.pre_workout_readiness, "pump": session.pump_sensation, "comfort": session.joint_comfort,
            "distance": known_sum([s.actual_distance_meters for s in all_sets]),
            "effort-time": known_sum([s.actual_duration_seconds for s in all_sets]),
        }
        for key, value in values.items():
            metrics[key].append((when, value))
    def metric(key, label):
        return series(label, metrics[key])
    charts = [
        chart("workout-volume", "Volumen de carga externa", "kg × reps", [metric("volume", "Volumen")], minimum=0,
              description="Series completadas sin aproximaciones; solo carga externa. La asistencia y el peso corporal se excluyen."),
        chart("workout-sets", "Series realizadas por sesión", "series", [metric("sets", "Sin aproximaciones"), metric("all-sets", "Total completadas")], minimum=0, kind="bar"),
        chart("workout-duration", "Duración de las sesiones", "min", [metric("duration", "Duración")], minimum=0),
        chart("workout-rpe", "Esfuerzo percibido de la sesión", "RPE 0–10", [metric("rpe", "RPE")], minimum=0, maximum=10),
        chart("workout-rir", "Repeticiones en reserva", "RIR 0–10", [metric("rir", "RIR medio sin aproximaciones")], minimum=0, maximum=10),
        chart("workout-rest", "Descanso registrado entre series", "s", [metric("rest", "Descanso medio")], minimum=0,
              description="Promedio de valores registrados; puede incluir valores prellenados desde la prescripción."),
        chart("workout-rest-target", "Descanso registrado y prescrito", "s", [metric("rest-actual", "Registrado"), metric("rest-target", "Prescrito")], minimum=0,
              description="Se comparan exclusivamente series con ambos valores; no acredita cronometraje real."),
        chart("workout-feelings", "Sensaciones en el entrenamiento", "1–5", [metric("readiness", "Disposición previa"), metric("pump", "Congestión"), metric("comfort", "Comodidad articular")], minimum=1, maximum=5),
        chart("workout-distance", "Distancia registrada por sesión", "m", [metric("distance", "Distancia")], minimum=0),
        chart("workout-effort", "Tiempo de ejercicio registrado", "s", [metric("effort-time", "Duración de series")], minimum=0),
    ]
    week_dates = []
    if weeks:
        current = min(weeks)
        while current <= max(weeks):
            week_dates.append(current)
            current += timedelta(days=7)
    charts.append(chart("workout-frequency", "Sesiones por semana", "sesiones",
                        [series("Finalizadas o parciales", [(d, weeks[d]) for d in week_dates])], minimum=0, kind="bar",
                        description="Semana desde el lunes. Cero indica que no hay sesiones finalizadas registradas; no acredita descanso."))
    charts.append(chart("workout-muscles", "Series semanales por grupo muscular", "series",
                        [series(name, [(d, counts[d]) for d in week_dates]) for name, counts in sorted(muscle_weeks.items())],
                        minimum=0, kind="bar", description="Músculo principal del ejercicio; excluye aproximaciones. Las series unilaterales se cuentan tal como se registraron."))
    for item in sorted(exercises.values(), key=lambda item: item["exercise"].name):
        exercise = item["exercise"]
        prefix = f"exercise-{exercise.pk}"
        if exercise.tracking_type == Exercise.TrackingType.REPS_LOAD:
            label = "Asistencia" if exercise.load_type == Exercise.LoadType.ASSISTED else "Carga registrada"
            charts.append(chart(prefix + "-load", f"{exercise.name} · {label.lower()}", "kg",
                                [series(label + " máxima", item["load"]), series("Top Set", item["top"]), series("Back-off", item["backoff"])],
                                minimum=0, description=exercise.get_load_type_display() + ". Series completadas sin aproximaciones."))
            if exercise.load_type == Exercise.LoadType.EXTERNAL_WEIGHT:
                charts.append(chart(prefix + "-e1rm", f"{exercise.name} · e1RM estimado", "kg", [series("Mejor e1RM", item["e1rm"])],
                                    minimum=0, description="Epley: carga × (1 + reps/30). Solo carga externa, 1–10 reps, sin aproximaciones; no es una medición directa."))
        for key, title, unit in [("reps", "Repeticiones totales", "reps"), ("rir", "RIR medio", "RIR"),
                                  ("duration", "Tiempo registrado", "s"), ("distance", "Distancia registrada", "m")]:
            if any(value is not None for _, value in item[key]):
                charts.append(chart(prefix + "-" + key, f"{exercise.name} · {title.lower()}", unit,
                                    [series(title, item[key])], minimum=0, maximum=10 if key == "rir" else None,
                                    description="Series completadas sin aproximaciones; cada punto corresponde a una sesión."))
    return bundle(charts)
