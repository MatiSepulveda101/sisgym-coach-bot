import uuid

from django.db import models


class MuscleGroup(models.Model):
    """Grupo muscular anatómico para clasificar ejercicios y equilibrar volumen."""

    class BodyRegion(models.TextChoices):
        UPPER_BODY = "upper_body", "Tren superior"
        LOWER_BODY = "lower_body", "Tren inferior"
        CORE = "core", "Zona media / Core"
        FULL_BODY = "full_body", "Cuerpo completo / Sistémico"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.SlugField("código", max_length=64, unique=True)
    name = models.CharField("nombre", max_length=100, unique=True)
    body_region = models.CharField("región corporal", max_length=24, choices=BodyRegion.choices)
    description = models.TextField("descripción anatómica (opcional)", blank=True)
    is_active = models.BooleanField("activo", default=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "grupo muscular"
        verbose_name_plural = "grupos musculares"
        ordering = ["body_region", "name"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(code=""), name="exercises_mg_code_not_blank"),
            models.CheckConstraint(
                condition=models.Q(body_region__in=["upper_body", "lower_body", "core", "full_body"]),
                name="exercises_mg_region_valid",
            ),
        ]

    def __str__(self):
        return self.name


class Equipment(models.Model):
    """Implemento o medio requerido para ejecutar un ejercicio o declarar disponibilidad."""

    class Category(models.TextChoices):
        FREE_WEIGHT = "free_weight", "Peso libre"
        MACHINE = "machine", "Máquina guiada"
        CABLE = "cable", "Polea / Cable"
        BODYWEIGHT = "bodyweight", "Peso corporal / Estructura"
        BAND_ACCESSORY = "band_accessory", "Banda o accesorio"
        CARDIO = "cardio", "Ergómetro / Cardio"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.SlugField("código", max_length=64, unique=True)
    name = models.CharField("nombre", max_length=120, unique=True)
    category = models.CharField("categoría", max_length=24, choices=Category.choices)
    requires_external_load = models.BooleanField("admite carga externa en kg", default=False)
    description = models.TextField("descripción (opcional)", blank=True)
    is_active = models.BooleanField("activo", default=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "equipamiento"
        verbose_name_plural = "equipamientos"
        ordering = ["category", "name"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(code=""), name="exercises_eq_code_not_blank"),
            models.CheckConstraint(
                condition=models.Q(
                    category__in=["free_weight", "machine", "cable", "bodyweight", "band_accessory", "cardio"]
                ),
                name="exercises_eq_category_valid",
            ),
        ]

    def __str__(self):
        return self.name


class Exercise(models.Model):
    """Ejercicio estructurado con biomecánica, convenciones de carga, técnica y variantes."""

    class TrackingType(models.TextChoices):
        REPS_LOAD = "reps_load", "Repeticiones y carga (kg)"
        REPS_ONLY = "reps_only", "Solo repeticiones"
        DURATION = "duration", "Duración (segundos)"
        DISTANCE_DURATION = "distance_duration", "Distancia y duración"

    class LoadType(models.TextChoices):
        EXTERNAL_WEIGHT = "external_weight", "Carga externa (kg totales)"
        BODYWEIGHT = "bodyweight", "Peso corporal (+ lastre opcional)"
        ASSISTED = "assisted", "Asistido (kg de asistencia positivos)"
        NONE = "none", "Sin carga externa"

    class MovementPattern(models.TextChoices):
        HORIZONTAL_PUSH = "horizontal_push", "Empuje horizontal"
        VERTICAL_PUSH = "vertical_push", "Empuje vertical"
        HORIZONTAL_PULL = "horizontal_pull", "Tracción horizontal"
        VERTICAL_PULL = "vertical_pull", "Tracción vertical"
        SQUAT = "squat", "Dominante de rodilla / Sentadilla"
        HINGE = "hinge", "Bisagra de cadera"
        LUNGE_UNILATERAL = "lunge_unilateral", "Zancada / Unilateral de pierna"
        CORE_STABILITY = "core_stability", "Estabilidad / Anti-movimiento de core"
        CORE_FLEXION = "core_flexion", "Flexión o rotación de tronco"
        ISOLATION_ARM = "isolation_arm", "Aislamiento tren superior"
        ISOLATION_LEG = "isolation_leg", "Aislamiento tren inferior"
        CARRY = "carry", "Acarreo / Transporte"
        LOCOMOTION_CARDIO = "locomotion_cardio", "Locomoción / Acondicionamiento"
        MOBILITY_WARMUP = "mobility_warmup", "Movilidad / Activación"
        OTHER = "other", "Otro"

    class MechanicType(models.TextChoices):
        COMPOUND = "compound", "Multiarticular / Compuesto"
        ISOLATION = "isolation", "Monoarticular / Aislamiento"
        ISOMETRIC = "isometric", "Isométrico"
        DYNAMIC_CARDIO = "dynamic_cardio", "Cíclico / Metabólico"

    class ForceType(models.TextChoices):
        PUSH = "push", "Empuje"
        PULL = "pull", "Tracción"
        STATIC = "static", "Estático / Isométrico"
        DYNAMIC = "dynamic", "Mixto / Dinámico"

    class DifficultyLevel(models.TextChoices):
        BEGINNER = "beginner", "Principiante"
        INTERMEDIATE = "intermediate", "Intermedio"
        ADVANCED = "advanced", "Avanzado"

    class Visibility(models.TextChoices):
        GLOBAL = "global", "Global (catálogo del sistema)"
        PRIVATE = "private", "Privado (del creador)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre del ejercicio", max_length=150)
    parent_variant = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="variants",
        verbose_name="ejercicio base / variante padre (opcional)",
    )
    primary_muscle_group = models.ForeignKey(
        MuscleGroup,
        on_delete=models.PROTECT,
        related_name="primary_exercises",
        verbose_name="grupo muscular principal",
    )
    secondary_muscle_groups = models.ManyToManyField(
        MuscleGroup,
        through="ExerciseSecondaryMuscle",
        related_name="secondary_exercises",
        blank=True,
        verbose_name="grupos musculares secundarios",
    )
    equipment = models.ManyToManyField(
        Equipment,
        through="ExerciseEquipment",
        related_name="exercises",
        blank=True,
        verbose_name="equipamiento",
    )
    tracking_type = models.CharField(
        "tipo de registro",
        max_length=24,
        choices=TrackingType.choices,
        default=TrackingType.REPS_LOAD,
    )
    load_type = models.CharField(
        "tipo de carga",
        max_length=24,
        choices=LoadType.choices,
        default=LoadType.EXTERNAL_WEIGHT,
    )
    movement_pattern = models.CharField(
        "patrón de movimiento",
        max_length=32,
        choices=MovementPattern.choices,
        default=MovementPattern.OTHER,
    )
    mechanic_type = models.CharField(
        "mecánica articular",
        max_length=24,
        choices=MechanicType.choices,
        default=MechanicType.COMPOUND,
    )
    force_type = models.CharField(
        "dirección de fuerza",
        max_length=16,
        choices=ForceType.choices,
        default=ForceType.DYNAMIC,
    )
    difficulty_level = models.CharField(
        "complejidad técnica",
        max_length=16,
        choices=DifficultyLevel.choices,
        default=DifficultyLevel.INTERMEDIATE,
    )
    is_unilateral = models.BooleanField("ejercicio unilateral (por lado)", default=False)
    default_grip = models.CharField("agarre habitual (opcional)", max_length=120, blank=True)
    default_stance = models.CharField("postura / apoyo habitual (opcional)", max_length=120, blank=True)
    recommended_tempo = models.CharField("tempo recomendado (opcional)", max_length=32, blank=True)
    load_convention_note = models.TextField("convención de carga y registro (opcional)", blank=True)
    description = models.TextField("descripción general (opcional)", blank=True)
    setup_instructions = models.TextField("preparación e instalación (opcional)", blank=True)
    instructions = models.TextField("instrucciones de ejecución (opcional)", blank=True)
    coaching_cues = models.TextField("claves técnicas / cues (opcional)", blank=True)
    common_mistakes = models.TextField("errores frecuentes (opcional)", blank=True)
    safety_notes = models.TextField("precauciones y contraindicaciones (opcional)", blank=True)
    video_url = models.URLField("enlace a video demostrativo (opcional)", blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_exercises",
        verbose_name="creado por",
    )
    visibility = models.CharField(
        "visibilidad",
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.PRIVATE,
    )
    is_active = models.BooleanField("activo", default=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "ejercicio"
        verbose_name_plural = "ejercicios"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["visibility", "is_active", "name"], name="exercises_vis_act_name_idx"),
            models.Index(fields=["created_by", "is_active"], name="exercises_creator_act_idx"),
            models.Index(fields=["primary_muscle_group", "is_active"], name="exercises_pmg_act_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(visibility__in=["global", "private"]), name="exercises_ex_vis_valid"),
            models.CheckConstraint(
                condition=models.Q(tracking_type__in=["reps_load", "reps_only", "duration", "distance_duration"]),
                name="exercises_ex_track_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(load_type__in=["external_weight", "bodyweight", "assisted", "none"]),
                name="exercises_ex_load_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    movement_pattern__in=[
                        "horizontal_push",
                        "vertical_push",
                        "horizontal_pull",
                        "vertical_pull",
                        "squat",
                        "hinge",
                        "lunge_unilateral",
                        "core_stability",
                        "core_flexion",
                        "isolation_arm",
                        "isolation_leg",
                        "carry",
                        "locomotion_cardio",
                        "mobility_warmup",
                        "other",
                    ]
                ),
                name="exercises_ex_pattern_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(mechanic_type__in=["compound", "isolation", "isometric", "dynamic_cardio"]),
                name="exercises_ex_mechanic_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(force_type__in=["push", "pull", "static", "dynamic"]),
                name="exercises_ex_force_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(difficulty_level__in=["beginner", "intermediate", "advanced"]),
                name="exercises_ex_diff_valid",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(tracking_type="reps_load", load_type="none")
                    & ~models.Q(tracking_type="reps_only", load_type="external_weight")
                ),
                name="exercises_ex_track_load_compat",
            ),
            models.CheckConstraint(
                condition=models.Q(parent_variant__isnull=True) | ~models.Q(parent_variant_id=models.F("id")),
                name="exercises_ex_no_self_variant",
            ),
        ]

    def __str__(self):
        return self.name


class ExerciseSecondaryMuscle(models.Model):
    """Músculo secundario involucrado en un ejercicio y su grado de participación."""

    class InvolvementLevel(models.TextChoices):
        HIGH = "high", "Sinergista principal"
        MEDIUM = "medium", "Sinergista moderado"
        STABILIZER = "stabilizer", "Estabilizador"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name="secondary_muscle_links")
    muscle_group = models.ForeignKey(MuscleGroup, on_delete=models.PROTECT, related_name="secondary_exercise_links")
    involvement_level = models.CharField(
        "grado de participación",
        max_length=16,
        choices=InvolvementLevel.choices,
        default=InvolvementLevel.MEDIUM,
    )

    class Meta:
        verbose_name = "músculo secundario de ejercicio"
        verbose_name_plural = "músculos secundarios de ejercicio"
        constraints = [
            models.UniqueConstraint(fields=["exercise", "muscle_group"], name="exercises_sec_muscle_unique"),
            models.CheckConstraint(
                condition=models.Q(involvement_level__in=["high", "medium", "stabilizer"]),
                name="exercises_sec_involvement_valid",
            ),
        ]

    def __str__(self):
        return f"{self.exercise} → {self.muscle_group} ({self.get_involvement_level_display()})"


class ExerciseEquipment(models.Model):
    """Equipamiento requerido u opcional para ejecutar un ejercicio."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name="equipment_links")
    equipment = models.ForeignKey(Equipment, on_delete=models.PROTECT, related_name="exercise_links")
    is_optional = models.BooleanField("opcional", default=False)
    quantity = models.PositiveSmallIntegerField("cantidad habitual", default=1)
    notes = models.CharField("detalle de uso (opcional)", max_length=255, blank=True)

    class Meta:
        verbose_name = "equipamiento de ejercicio"
        verbose_name_plural = "equipamientos de ejercicio"
        constraints = [
            models.UniqueConstraint(fields=["exercise", "equipment"], name="exercises_ex_eq_unique"),
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="exercises_ex_eq_qty_pos"),
        ]

    def __str__(self):
        return f"{self.exercise} · {self.equipment}"
