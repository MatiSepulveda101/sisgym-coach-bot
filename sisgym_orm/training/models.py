import uuid

from django.db import models
from django.utils import timezone


class SetType(models.TextChoices):
    WARMUP = "warmup", "Aproximación / Calentamiento"
    TOP_SET = "top_set", "Top Set (Serie principal pesada)"
    BACKOFF = "backoff", "Back-off Set (Serie de descarga)"
    WORKING = "working", "Serie efectiva lineal"
    DROPSET = "dropset", "Dropset"
    REST_PAUSE = "rest_pause", "Rest-Pause / Myo-reps"
    OTHER = "other", "Otra"


class MesocyclePhase(models.TextChoices):
    ACCUMULATION = "accumulation", "Acumulación de volumen"
    INTENSIFICATION = "intensification", "Intensificación (Top Set + Back-off)"
    PEAKING = "peaking", "Puesta a punto / Fuerza máxima"
    DELOAD = "deload", "Descarga de fatiga (Deload)"
    GENERAL = "general", "Acondicionamiento general"


def _set_prescription_constraints(prefix):
    return [
        models.CheckConstraint(condition=models.Q(position__gte=1), name=f"{prefix}_pos_ge_1"),
        models.CheckConstraint(
            condition=models.Q(
                set_type__in=["warmup", "top_set", "backoff", "working", "dropset", "rest_pause", "other"]
            ),
            name=f"{prefix}_set_type_valid",
        ),
        models.CheckConstraint(
            condition=models.Q(target_reps_min__isnull=True) | models.Q(target_reps_min__gte=0),
            name=f"{prefix}_reps_min_nn",
        ),
        models.CheckConstraint(
            condition=models.Q(target_reps_max__isnull=True) | models.Q(target_reps_max__gte=0),
            name=f"{prefix}_reps_max_nn",
        ),
        models.CheckConstraint(
            condition=(
                models.Q(target_reps_min__isnull=True)
                | models.Q(target_reps_max__isnull=True)
                | models.Q(target_reps_min__lte=models.F("target_reps_max"))
            ),
            name=f"{prefix}_reps_range_ordered",
        ),
        models.CheckConstraint(
            condition=models.Q(target_load_kg__isnull=True) | models.Q(target_load_kg__gte=0),
            name=f"{prefix}_load_nn",
        ),
        models.CheckConstraint(
            condition=(
                models.Q(load_adjustment_pct__isnull=True)
                | (models.Q(load_adjustment_pct__gte=-95) & models.Q(load_adjustment_pct__lte=100))
            ),
            name=f"{prefix}_load_adj_range",
        ),
        models.CheckConstraint(
            condition=models.Q(target_duration_seconds__isnull=True) | models.Q(target_duration_seconds__gte=0),
            name=f"{prefix}_dur_nn",
        ),
        models.CheckConstraint(
            condition=models.Q(target_distance_meters__isnull=True) | models.Q(target_distance_meters__gte=0),
            name=f"{prefix}_dist_nn",
        ),
        models.CheckConstraint(
            condition=models.Q(rest_seconds__isnull=True) | models.Q(rest_seconds__gte=0),
            name=f"{prefix}_rest_nn",
        ),
        models.CheckConstraint(
            condition=models.Q(target_rir__isnull=True)
            | (models.Q(target_rir__gte=0) & models.Q(target_rir__lte=10)),
            name=f"{prefix}_rir_range",
        ),
        models.CheckConstraint(
            condition=models.Q(target_rpe__isnull=True)
            | (models.Q(target_rpe__gte=0) & models.Q(target_rpe__lte=10)),
            name=f"{prefix}_rpe_range",
        ),
    ]


class RoutineTemplate(models.Model):
    """Plantilla reutilizable diseñada por el entrenador (independiente de los planes ya asignados)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        "accounts.CoachProfile",
        on_delete=models.PROTECT,
        related_name="routine_templates",
        verbose_name="entrenador propietario",
    )
    name = models.CharField("nombre de la plantilla", max_length=150)
    description = models.TextField("descripción general (opcional)", blank=True)
    objective = models.CharField("objetivo principal (opcional)", max_length=200, blank=True)
    mesocycle_phase = models.CharField(
        "fase del mesociclo",
        max_length=24,
        choices=MesocyclePhase.choices,
        default=MesocyclePhase.INTENSIFICATION,
    )
    progression_guidelines = models.TextField(
        "reglas de progresión y estandarización (opcional)",
        blank=True,
    )
    target_days_per_week = models.PositiveSmallIntegerField(
        "días por semana sugeridos (opcional)",
        null=True,
        blank=True,
    )
    is_active = models.BooleanField("activa", default=True)
    deleted_at = models.DateTimeField("eliminada el", null=True, blank=True)
    deleted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_routine_templates",
        verbose_name="eliminada por",
    )
    last_operation_key = models.UUIDField("última operación aplicada", null=True, blank=True)
    created_at = models.DateTimeField("creada el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizada el", auto_now=True)

    class Meta:
        verbose_name = "plantilla de rutina"
        verbose_name_plural = "plantillas de rutina"
        ordering = ["-updated_at", "name"]
        indexes = [
            models.Index(fields=["owner", "is_active"], name="training_tmpl_owner_act_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    mesocycle_phase__in=["accumulation", "intensification", "peaking", "deload", "general"]
                ),
                name="training_tmpl_phase_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(target_days_per_week__isnull=True)
                | (models.Q(target_days_per_week__gte=1) & models.Q(target_days_per_week__lte=14)),
                name="training_tmpl_days_range",
            ),
        ]

    def __str__(self):
        return self.name


class TemplateSession(models.Model):
    """Sesión modelo dentro de una plantilla."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    template = models.ForeignKey(
        RoutineTemplate,
        on_delete=models.CASCADE,
        related_name="sessions",
        verbose_name="plantilla",
    )
    name = models.CharField("nombre de la sesión", max_length=150)
    position = models.PositiveSmallIntegerField("orden")
    focus_note = models.CharField("enfoque de la sesión (opcional)", max_length=200, blank=True)
    estimated_duration_minutes = models.PositiveSmallIntegerField(
        "duración estimada en minutos (opcional)",
        null=True,
        blank=True,
    )
    instructions = models.TextField("indicaciones generales (opcional)", blank=True)
    edit_version = models.PositiveIntegerField("versión de edición", default=1)
    last_operation_key = models.UUIDField("última operación aplicada", null=True, blank=True)
    updated_at = models.DateTimeField("actualizada el", auto_now=True)

    class Meta:
        verbose_name = "sesión de plantilla"
        verbose_name_plural = "sesiones de plantilla"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["template", "position"], name="training_tsess_pos_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="training_tsess_pos_ge_1"),
            models.CheckConstraint(condition=models.Q(edit_version__gte=1), name="training_tsess_edit_ver_ge_1"),
            models.CheckConstraint(
                condition=models.Q(estimated_duration_minutes__isnull=True)
                | models.Q(estimated_duration_minutes__gt=0),
                name="training_tsess_dur_pos",
            ),
        ]

    def __str__(self):
        return f"{self.template} · {self.position}. {self.name}"


class TemplateExercise(models.Model):
    """Ejercicio prescrito dentro de una sesión de plantilla."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    template_session = models.ForeignKey(
        TemplateSession,
        on_delete=models.CASCADE,
        related_name="exercises",
        verbose_name="sesión de plantilla",
    )
    exercise = models.ForeignKey(
        "exercises.Exercise",
        on_delete=models.PROTECT,
        related_name="template_usages",
        verbose_name="ejercicio",
    )
    position = models.PositiveSmallIntegerField("orden")
    block_label = models.CharField("bloque o agrupación (opcional)", max_length=64, blank=True)
    target_tempo = models.CharField("tempo prescrito (opcional)", max_length=32, blank=True)
    technical_standard = models.CharField("estándar técnico / recorrido (opcional)", max_length=255, blank=True)
    progression_rule = models.CharField("regla de progresión (opcional)", max_length=255, blank=True)
    instructions = models.TextField("notas para el ejercicio (opcional)", blank=True)

    class Meta:
        verbose_name = "ejercicio de plantilla"
        verbose_name_plural = "ejercicios de plantilla"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["template_session", "position"], name="training_tex_pos_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="training_tex_pos_ge_1"),
        ]

    def __str__(self):
        return f"{self.template_session} · {self.exercise}"


class TemplateSet(models.Model):
    """Serie prescrita dentro de una plantilla (soporta aproximaciones, Top Set y Back-off)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    template_exercise = models.ForeignKey(
        TemplateExercise,
        on_delete=models.CASCADE,
        related_name="sets",
        verbose_name="ejercicio de plantilla",
    )
    position = models.PositiveSmallIntegerField("serie #")
    set_type = models.CharField("tipo de serie", max_length=16, choices=SetType.choices, default=SetType.WORKING)
    target_reps_min = models.PositiveSmallIntegerField("reps mínimas (opcional)", null=True, blank=True)
    target_reps_max = models.PositiveSmallIntegerField("reps máximas (opcional)", null=True, blank=True)
    target_load_kg = models.DecimalField("carga objetivo kg (opcional)", max_digits=12, decimal_places=3, null=True, blank=True)
    load_adjustment_pct = models.DecimalField(
        "ajuste % respecto al Top Set (opcional)",
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )
    target_duration_seconds = models.PositiveIntegerField("duración objetivo seg (opcional)", null=True, blank=True)
    target_distance_meters = models.DecimalField(
        "distancia objetivo m (opcional)",
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    rest_seconds = models.PositiveIntegerField("descanso seg (opcional)", null=True, blank=True)
    target_rir = models.PositiveSmallIntegerField("RIR objetivo (0-10, opcional)", null=True, blank=True)
    target_rpe = models.DecimalField("RPE objetivo (0-10, opcional)", max_digits=3, decimal_places=1, null=True, blank=True)
    notes = models.CharField("notas de serie (opcional)", max_length=255, blank=True)

    class Meta:
        verbose_name = "serie de plantilla"
        verbose_name_plural = "series de plantilla"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["template_exercise", "position"], name="training_tset_pos_unique"),
            *_set_prescription_constraints("training_tset"),
        ]

    def __str__(self):
        return f"Serie {self.position} ({self.get_set_type_display()})"


class TrainingPlan(models.Model):
    """Plan personalizado asignado a un atleta."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Borrador"
        ACTIVE = "active", "Activo"
        COMPLETED = "completed", "Completado"
        ARCHIVED = "archived", "Archivado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="training_plans",
        verbose_name="atleta",
    )
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_training_plans",
        verbose_name="creado por",
    )
    source_template = models.ForeignKey(
        RoutineTemplate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="derived_plans",
        verbose_name="plantilla de origen (opcional)",
    )
    name = models.CharField("nombre del plan", max_length=150)
    objective = models.CharField("objetivo (opcional)", max_length=200, blank=True)
    mesocycle_phase = models.CharField(
        "fase del mesociclo",
        max_length=24,
        choices=MesocyclePhase.choices,
        default=MesocyclePhase.INTENSIFICATION,
    )
    progression_guidelines = models.TextField("criterios de progresión (opcional)", blank=True)
    starts_on = models.DateField("fecha de inicio", default=timezone.localdate)
    ends_on = models.DateField("fecha de término (opcional)", null=True, blank=True)
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.ACTIVE)
    deleted_at = models.DateTimeField("eliminado el", null=True, blank=True)
    deleted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_training_plans",
        verbose_name="eliminado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "plan de entrenamiento"
        verbose_name_plural = "planes de entrenamiento"
        ordering = ["-starts_on", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "status", "starts_on"], name="training_plan_ath_stat_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__isnull=True) | models.Q(ends_on__gte=models.F("starts_on")),
                name="training_plan_dates_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "active", "completed", "archived"]),
                name="training_plan_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    mesocycle_phase__in=["accumulation", "intensification", "peaking", "deload", "general"]
                ),
                name="training_plan_phase_valid",
            ),
        ]

    @property
    def current_published_revision(self):
        return self.revisions.filter(status=PlanRevision.Status.PUBLISHED).order_by("-version").first()

    def __str__(self):
        return f"{self.athlete} · {self.name}"


class PlanRevision(models.Model):
    """Versión del plan; una vez publicada su contenido es inmutable."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Borrador"
        PUBLISHED = "published", "Publicada"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(
        TrainingPlan,
        on_delete=models.PROTECT,
        related_name="revisions",
        verbose_name="plan",
    )
    version = models.PositiveIntegerField("versión")
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.DRAFT)
    change_reason = models.TextField("motivo de la revisión", blank=True)
    last_operation_key = models.UUIDField("última operación aplicada", null=True, blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_plan_revisions",
        verbose_name="creada por",
    )
    created_at = models.DateTimeField("creada el", auto_now_add=True)
    published_at = models.DateTimeField("publicada el", null=True, blank=True)

    class Meta:
        verbose_name = "revisión del plan"
        verbose_name_plural = "revisiones del plan"
        ordering = ["-version"]
        indexes = [
            models.Index(fields=["plan", "status"], name="training_rev_plan_stat_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["plan", "version"], name="training_rev_plan_ver_unique"),
            models.CheckConstraint(condition=models.Q(version__gte=1), name="training_rev_ver_ge_1"),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "published"]),
                name="training_rev_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status="draft") | models.Q(published_at__isnull=False),
                name="training_rev_pub_requires_ts",
            ),
        ]

    def __str__(self):
        return f"{self.plan.name} (v{self.version} · {self.get_status_display()})"


class PlannedSession(models.Model):
    """Sesión planificada dentro de una revisión del plan."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan_revision = models.ForeignKey(
        PlanRevision,
        on_delete=models.PROTECT,
        related_name="sessions",
        verbose_name="revisión del plan",
    )
    logical_key = models.UUIDField(default=uuid.uuid4)
    name = models.CharField("nombre de la sesión", max_length=150)
    scheduled_date = models.DateField("fecha programada (opcional)", null=True, blank=True)
    position = models.PositiveSmallIntegerField("orden")
    focus_note = models.CharField("enfoque de la sesión (opcional)", max_length=200, blank=True)
    estimated_duration_minutes = models.PositiveSmallIntegerField(
        "duración estimada en minutos (opcional)",
        null=True,
        blank=True,
    )
    instructions = models.TextField("indicaciones para la sesión (opcional)", blank=True)
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="superseded_by_sessions",
        verbose_name="sustituye a (opcional)",
    )
    superseded_at = models.DateTimeField("sustituida el", null=True, blank=True)
    edit_version = models.PositiveIntegerField("versión de edición", default=1)
    last_operation_key = models.UUIDField("última operación aplicada", null=True, blank=True)
    updated_at = models.DateTimeField("actualizada el", auto_now=True)

    class Meta:
        verbose_name = "sesión planificada"
        verbose_name_plural = "sesiones planificadas"
        ordering = ["position"]
        indexes = [
            models.Index(fields=["scheduled_date"], name="training_psess_date_idx"),
            models.Index(fields=["plan_revision", "superseded_at"], name="training_psess_rev_sup_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["plan_revision", "position"], name="training_psess_pos_unique"),
            models.UniqueConstraint(fields=["plan_revision", "logical_key"], name="training_psess_lkey_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="training_psess_pos_ge_1"),
            models.CheckConstraint(condition=models.Q(edit_version__gte=1), name="training_psess_edit_ver_ge_1"),
            models.CheckConstraint(
                condition=models.Q(supersedes__isnull=True) | ~models.Q(supersedes_id=models.F("id")),
                name="training_psess_no_self_sup",
            ),
            models.CheckConstraint(
                condition=models.Q(estimated_duration_minutes__isnull=True)
                | models.Q(estimated_duration_minutes__gt=0),
                name="training_psess_dur_pos",
            ),
        ]

    @property
    def is_superseded(self):
        return self.superseded_at is not None

    def __str__(self):
        return f"{self.name} (v{self.plan_revision.version})"


class PlannedExercise(models.Model):
    """Ejercicio prescrito dentro de una sesión planificada."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    planned_session = models.ForeignKey(
        PlannedSession,
        on_delete=models.PROTECT,
        related_name="exercises",
        verbose_name="sesión planificada",
    )
    exercise = models.ForeignKey(
        "exercises.Exercise",
        on_delete=models.PROTECT,
        related_name="planned_usages",
        verbose_name="ejercicio",
    )
    position = models.PositiveSmallIntegerField("orden")
    block_label = models.CharField("bloque (opcional)", max_length=64, blank=True)
    target_tempo = models.CharField("tempo prescrito (opcional)", max_length=32, blank=True)
    technical_standard = models.CharField("estándar técnico / recorrido (opcional)", max_length=255, blank=True)
    progression_rule = models.CharField("regla de progresión (opcional)", max_length=255, blank=True)
    instructions = models.TextField("indicaciones específicas (opcional)", blank=True)

    class Meta:
        verbose_name = "ejercicio planificado"
        verbose_name_plural = "ejercicios planificados"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["planned_session", "position"], name="training_pex_pos_unique"),
            models.CheckConstraint(condition=models.Q(position__gte=1), name="training_pex_pos_ge_1"),
        ]

    def __str__(self):
        return f"{self.planned_session.name} · {self.exercise.name}"


class PlannedSet(models.Model):
    """Serie prescrita con soporte completo de Aproximación, Top Set, Back-off y RIR."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    planned_exercise = models.ForeignKey(
        PlannedExercise,
        on_delete=models.PROTECT,
        related_name="sets",
        verbose_name="ejercicio planificado",
    )
    position = models.PositiveSmallIntegerField("serie #")
    set_type = models.CharField("tipo de serie", max_length=16, choices=SetType.choices, default=SetType.WORKING)
    target_reps_min = models.PositiveSmallIntegerField("reps mínimas (opcional)", null=True, blank=True)
    target_reps_max = models.PositiveSmallIntegerField("reps máximas (opcional)", null=True, blank=True)
    target_load_kg = models.DecimalField("carga objetivo kg (opcional)", max_digits=12, decimal_places=3, null=True, blank=True)
    load_adjustment_pct = models.DecimalField(
        "ajuste % respecto al Top Set (opcional)",
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )
    target_duration_seconds = models.PositiveIntegerField("duración objetivo seg (opcional)", null=True, blank=True)
    target_distance_meters = models.DecimalField(
        "distancia objetivo m (opcional)",
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    rest_seconds = models.PositiveIntegerField("descanso seg (opcional)", null=True, blank=True)
    target_rir = models.PositiveSmallIntegerField("RIR objetivo (0-10, opcional)", null=True, blank=True)
    target_rpe = models.DecimalField("RPE objetivo (0-10, opcional)", max_digits=3, decimal_places=1, null=True, blank=True)
    notes = models.CharField("notas de serie (opcional)", max_length=255, blank=True)

    class Meta:
        verbose_name = "serie planificada"
        verbose_name_plural = "series planificadas"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["planned_exercise", "position"], name="training_pset_pos_unique"),
            *_set_prescription_constraints("training_pset"),
        ]

    def __str__(self):
        return f"{self.planned_exercise.exercise.name} · Serie {self.position} ({self.get_set_type_display()})"


class MacrocycleBlock(models.Model):
    """Bloque o fase dentro del macrociclo de largo plazo de un atleta."""

    class PhaseType(models.TextChoices):
        DEFINITION = "definition", "Definición / Pérdida de grasa"
        STABILIZATION = "stabilization", "Estabilización / Mantenimiento"
        HYPERTROPHY = "hypertrophy", "Hipertrofia / Volumen"
        PEAKING = "peaking", "Fuerza máxima / Pico competitivo"
        TRANSITION = "transition", "Transición / Recuperación"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="macrocycle_blocks",
        verbose_name="atleta",
    )
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_macrocycle_blocks",
        verbose_name="creado por",
    )
    title = models.CharField("nombre de la fase", max_length=120)
    phase_type = models.CharField(
        "tipo de fase",
        max_length=24,
        choices=PhaseType.choices,
        default=PhaseType.HYPERTROPHY,
    )
    starts_on = models.DateField("inicio estimado")
    ends_on = models.DateField("fin estimado")
    linked_plan = models.ForeignKey(
        TrainingPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="macrocycle_blocks",
        verbose_name="plan asociado (opcional)",
    )
    target_calories_kcal = models.PositiveIntegerField("kcal objetivo orientativas (opcional)", null=True, blank=True)
    priority_focus = models.CharField("prioridad de entrenamiento (opcional)", max_length=160, blank=True)
    notes = models.TextField("criterios / notas (opcional)", blank=True)
    position = models.PositiveSmallIntegerField("orden", default=1)
    deleted_at = models.DateTimeField("eliminado el", null=True, blank=True)
    deleted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_macrocycle_blocks",
        verbose_name="eliminado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "bloque de macrociclo"
        verbose_name_plural = "bloques de macrociclo"
        ordering = ["starts_on", "position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__gte=models.F("starts_on")),
                name="training_macro_dates_ordered",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.title} ({self.starts_on:%d/%m/%Y} → {self.ends_on:%d/%m/%Y})"
