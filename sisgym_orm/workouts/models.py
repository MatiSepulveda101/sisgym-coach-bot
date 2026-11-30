import uuid

from django.db import models
from django.utils import timezone

from training.models import SetType


class WorkoutSession(models.Model):
    """Sesión de entrenamiento realmente iniciada y registrada por el atleta (planificada o espontánea)."""

    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "En progreso"
        COMPLETED = "completed", "Completada"
        PARTIAL = "partial", "Parcial"
        ABANDONED = "abandoned", "Abandonada"

    class Source(models.TextChoices):
        ATHLETE_MANUAL = "athlete_manual", "Registro del atleta"
        COACH_MANUAL = "coach_manual", "Registro del entrenador"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="workout_sessions",
        verbose_name="atleta",
    )
    planned_session = models.ForeignKey(
        "training.PlannedSession",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workout_sessions",
        verbose_name="sesión planificada (opcional)",
    )
    title = models.CharField("título de la sesión (opcional)", max_length=150, blank=True)
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.IN_PROGRESS)
    started_at = models.DateTimeField("iniciada el", default=timezone.now)
    ended_at = models.DateTimeField("finalizada el", null=True, blank=True)
    session_rpe = models.DecimalField("RPE global de sesión (0-10, opcional)", max_digits=3, decimal_places=1, null=True, blank=True)
    pre_workout_readiness = models.PositiveSmallIntegerField("disposición previa (1-5, opcional)", null=True, blank=True)
    pump_sensation = models.PositiveSmallIntegerField("congestión / estímulo (1-5, opcional)", null=True, blank=True)
    joint_comfort = models.PositiveSmallIntegerField("comodidad articular (1-5, opcional)", null=True, blank=True)
    bodyweight_kg = models.DecimalField("peso corporal del día kg (opcional)", max_digits=12, decimal_places=3, null=True, blank=True)
    location = models.CharField("lugar de entrenamiento (opcional)", max_length=120, blank=True)
    notes = models.TextField("observaciones de la sesión (opcional)", blank=True)
    source = models.CharField("origen", max_length=24, choices=Source.choices, default=Source.ATHLETE_MANUAL)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_workout_sessions",
        verbose_name="registrada por",
    )
    request_key = models.UUIDField(default=uuid.uuid4)
    deleted_at = models.DateTimeField("eliminada el", null=True, blank=True)
    deleted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_workout_sessions",
        verbose_name="eliminada por",
    )
    created_at = models.DateTimeField("creada el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizada el", auto_now=True)

    class Meta:
        verbose_name = "sesión de entrenamiento"
        verbose_name_plural = "sesiones de entrenamiento"
        ordering = ["-started_at", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "started_at"], name="workouts_sess_ath_start_idx"),
            models.Index(fields=["athlete", "status"], name="workouts_sess_ath_stat_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["athlete", "request_key"], name="workouts_sess_req_unique"),
            models.UniqueConstraint(
                fields=["planned_session"],
                condition=models.Q(planned_session__isnull=False, status="in_progress"),
                name="workouts_sess_planned_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["in_progress", "completed", "partial", "abandoned"]),
                name="workouts_sess_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["athlete_manual", "coach_manual"]),
                name="workouts_sess_source_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(ended_at__isnull=True) | models.Q(ended_at__gte=models.F("started_at")),
                name="workouts_sess_dates_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(session_rpe__isnull=True)
                | (models.Q(session_rpe__gte=0) & models.Q(session_rpe__lte=10)),
                name="workouts_sess_rpe_range",
            ),
            models.CheckConstraint(
                condition=models.Q(pre_workout_readiness__isnull=True)
                | (models.Q(pre_workout_readiness__gte=1) & models.Q(pre_workout_readiness__lte=5)),
                name="workouts_sess_readiness_range",
            ),
            models.CheckConstraint(
                condition=models.Q(pump_sensation__isnull=True)
                | (models.Q(pump_sensation__gte=1) & models.Q(pump_sensation__lte=5)),
                name="workouts_sess_pump_range",
            ),
            models.CheckConstraint(
                condition=models.Q(joint_comfort__isnull=True)
                | (models.Q(joint_comfort__gte=1) & models.Q(joint_comfort__lte=5)),
                name="workouts_sess_joint_range",
            ),
            models.CheckConstraint(
                condition=models.Q(bodyweight_kg__isnull=True) | models.Q(bodyweight_kg__gt=0),
                name="workouts_sess_bw_pos",
            ),
        ]

    @property
    def display_title(self):
        if self.title:
            return self.title
        if self.planned_session_id:
            return self.planned_session.name
        return "Entrenamiento libre"

    def __str__(self):
        return f"{self.athlete} · {self.display_title} ({self.get_status_display()})"


class WorkoutExercise(models.Model):
    """Ejercicio realizado o sustituido dentro de una sesión."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        COMPLETED = "completed", "Completado"
        PARTIAL = "partial", "Parcial"
        SKIPPED = "skipped", "Omitido"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workout_session = models.ForeignKey(
        WorkoutSession,
        on_delete=models.PROTECT,
        related_name="exercises",
        verbose_name="sesión realizada",
    )
    planned_exercise = models.ForeignKey(
        "training.PlannedExercise",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workout_executions",
        verbose_name="ejercicio planificado (opcional)",
    )
    actual_exercise = models.ForeignKey(
        "exercises.Exercise",
        on_delete=models.PROTECT,
        related_name="workout_performances",
        verbose_name="ejercicio realizado",
    )
    position = models.PositiveSmallIntegerField("orden")
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.PENDING)
    substitution_reason = models.CharField("motivo de sustitución (opcional)", max_length=255, blank=True)
    skip_reason = models.CharField("motivo de omisión (opcional)", max_length=255, blank=True)
    machine_setting_notes = models.CharField("ajustes de máquina/banco/agarre (opcional)", max_length=255, blank=True)
    notes = models.TextField("notas del ejercicio (opcional)", blank=True)

    class Meta:
        verbose_name = "ejercicio realizado"
        verbose_name_plural = "ejercicios realizados"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["workout_session", "position"], name="workouts_wex_pos_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="workouts_wex_pos_ge_1"),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "completed", "partial", "skipped"]),
                name="workouts_wex_status_valid",
            ),
        ]

    @property
    def is_substituted(self):
        return (
            self.planned_exercise_id is not None
            and self.planned_exercise.exercise_id != self.actual_exercise_id
        )

    def __str__(self):
        return f"{self.workout_session.display_title} · {self.actual_exercise.name}"


class WorkoutSet(models.Model):
    """Serie registrada en el cuaderno de entrenamiento, vinculada opcionalmente a su prescripción."""

    class Side(models.TextChoices):
        NOT_APPLICABLE = "not_applicable", "No aplica (bilateral)"
        LEFT = "left", "Lado izquierdo"
        RIGHT = "right", "Lado derecho"
        BOTH = "both", "Ambos lados por separado"

    class TechniqueQuality(models.TextChoices):
        STRICT = "strict", "Estricta / Estandarizada"
        SLIGHT_CHEAT = "slight_cheat", "Leve inercia en última(s) rep(s)"
        FAILED_FORM = "failed_form", "Fallo técnico"

    class RestSource(models.TextChoices):
        MANUAL = "manual", "Manual"
        TIMER = "timer", "Cronómetro"
        ESTIMATED = "estimated", "Estimado"

    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        COMPLETED = "completed", "Completada"
        SKIPPED = "skipped", "Omitida"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workout_exercise = models.ForeignKey(
        WorkoutExercise,
        on_delete=models.PROTECT,
        related_name="sets",
        verbose_name="ejercicio realizado",
    )
    planned_set = models.ForeignKey(
        "training.PlannedSet",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workout_executions",
        verbose_name="serie planificada (opcional)",
    )
    position = models.PositiveSmallIntegerField("serie #")
    set_type = models.CharField("tipo de serie", max_length=16, choices=SetType.choices, default=SetType.WORKING)
    actual_reps = models.PositiveSmallIntegerField("repeticiones realizadas", null=True, blank=True)
    actual_load_kg = models.DecimalField("carga realizada kg", max_digits=12, decimal_places=3, null=True, blank=True)
    actual_duration_seconds = models.PositiveIntegerField("duración realizada seg", null=True, blank=True)
    actual_distance_meters = models.DecimalField("distancia realizada m", max_digits=12, decimal_places=3, null=True, blank=True)
    actual_rir = models.PositiveSmallIntegerField("RIR real (0-10)", null=True, blank=True)
    actual_rpe = models.DecimalField("RPE real (0-10)", max_digits=3, decimal_places=1, null=True, blank=True)
    side = models.CharField("lado", max_length=16, choices=Side.choices, default=Side.NOT_APPLICABLE)
    technique_quality = models.CharField(
        "calidad técnica",
        max_length=16,
        choices=TechniqueQuality.choices,
        default=TechniqueQuality.STRICT,
    )
    rest_seconds_recorded = models.PositiveIntegerField("descanso real seg (opcional)", null=True, blank=True)
    rest_source = models.CharField("origen del descanso", max_length=16, choices=RestSource.choices, default=RestSource.MANUAL)
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.PENDING)
    completed_at = models.DateTimeField("completada el", null=True, blank=True)
    notes = models.CharField("observaciones de serie (opcional)", max_length=255, blank=True)
    request_key = models.UUIDField(default=uuid.uuid4)
    correction_version = models.PositiveIntegerField("versión de corrección", default=1)
    created_at = models.DateTimeField("creada el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizada el", auto_now=True)

    class Meta:
        verbose_name = "serie realizada"
        verbose_name_plural = "series realizadas"
        ordering = ["position"]
        indexes = [
            models.Index(fields=["workout_exercise", "status"], name="workouts_wset_ex_stat_idx"),
            models.Index(fields=["completed_at"], name="workouts_wset_comp_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["workout_exercise", "position"], name="workouts_wset_pos_unique"),
            models.UniqueConstraint(fields=["workout_exercise", "request_key"], name="workouts_wset_req_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="workouts_wset_pos_ge_1"),
            models.CheckConstraint(
                condition=models.Q(
                    set_type__in=["warmup", "top_set", "backoff", "working", "dropset", "rest_pause", "other"]
                ),
                name="workouts_wset_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(side__in=["not_applicable", "left", "right", "both"]),
                name="workouts_wset_side_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(technique_quality__in=["strict", "slight_cheat", "failed_form"]),
                name="workouts_wset_tech_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "completed", "skipped"]),
                name="workouts_wset_stat_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="completed") | models.Q(completed_at__isnull=False),
                name="workouts_wset_comp_ts_req",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_reps__isnull=True) | models.Q(actual_reps__gte=0),
                name="workouts_wset_reps_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_load_kg__isnull=True) | models.Q(actual_load_kg__gte=0),
                name="workouts_wset_load_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_duration_seconds__isnull=True) | models.Q(actual_duration_seconds__gte=0),
                name="workouts_wset_dur_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_distance_meters__isnull=True) | models.Q(actual_distance_meters__gte=0),
                name="workouts_wset_dist_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_rir__isnull=True)
                | (models.Q(actual_rir__gte=0) & models.Q(actual_rir__lte=10)),
                name="workouts_wset_rir_range",
            ),
            models.CheckConstraint(
                condition=models.Q(actual_rpe__isnull=True)
                | (models.Q(actual_rpe__gte=0) & models.Q(actual_rpe__lte=10)),
                name="workouts_wset_rpe_range",
            ),
        ]

    def __str__(self):
        return f"Serie {self.position} ({self.get_set_type_display()} · {self.get_status_display()})"


class WorkoutSetCorrection(models.Model):
    """Registro inmutable de correcciones sobre series ya registradas."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workout_set = models.ForeignKey(
        WorkoutSet,
        on_delete=models.PROTECT,
        related_name="corrections",
        verbose_name="serie corregida",
    )
    version = models.PositiveIntegerField("versión anterior")
    previous_reps = models.PositiveSmallIntegerField("reps previas", null=True, blank=True)
    previous_load_kg = models.DecimalField("carga previa kg", max_digits=12, decimal_places=3, null=True, blank=True)
    previous_duration_seconds = models.PositiveIntegerField("duración previa seg", null=True, blank=True)
    previous_distance_meters = models.DecimalField("distancia previa m", max_digits=12, decimal_places=3, null=True, blank=True)
    previous_rir = models.PositiveSmallIntegerField("RIR previo", null=True, blank=True)
    previous_side = models.CharField("lado previo", max_length=16, blank=True)
    previous_status = models.CharField("estado previo", max_length=16, blank=True)
    correction_reason = models.CharField("motivo de corrección", max_length=255)
    corrected_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="workout_set_corrections",
        verbose_name="corregido por",
    )
    corrected_at = models.DateTimeField("corregido el", default=timezone.now)

    class Meta:
        verbose_name = "corrección de serie"
        verbose_name_plural = "correcciones de series"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["workout_set", "version"], name="workouts_corr_ver_unique"),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="workouts_corr_ver_ge_1"),
            models.CheckConstraint(condition=~models.Q(correction_reason=""), name="workouts_corr_reason_req"),
        ]

    def __str__(self):
        return f"Corrección v{self.version} de {self.workout_set_id}"
