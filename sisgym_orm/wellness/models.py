import uuid

from django.db import models
from django.utils import timezone


class WellnessSource(models.TextChoices):
    ATHLETE_MANUAL = "athlete_manual", "Registrado por atleta"
    COACH_MANUAL = "coach_manual", "Registrado por entrenador"
    DEVICE_IMPORT = "device_import", "Importado desde dispositivo"
    SYSTEM_CALCULATED = "system_calculated", "Calculado por el sistema"


class BodyArea(models.TextChoices):
    NECK = "neck", "Cuello / Cervical"
    SHOULDER = "shoulder", "Hombro"
    ELBOW = "elbow", "Codo"
    WRIST_HAND = "wrist_hand", "Muñeca / Mano"
    UPPER_BACK = "upper_back", "Espalda alta / Escápula"
    LOWER_BACK = "lower_back", "Zona lumbar"
    HIP_GLUTE = "hip_glute", "Cadera / Glúteo"
    KNEE = "knee", "Rodilla"
    ANKLE_FOOT = "ankle_foot", "Tobillo / Pie"
    CHEST = "chest", "Pectoral / Esternón"
    ABDOMEN = "abdomen", "Abdomen / Core"
    THIGH = "thigh", "Muslo (cuádriceps / isquio)"
    CALF = "calf", "Pantorrilla / Tendón de Aquiles"
    OTHER = "other", "Otra zona"


class BodySide(models.TextChoices):
    NOT_APPLICABLE = "not_applicable", "No aplica / Central"
    LEFT = "left", "Izquierdo"
    RIGHT = "right", "Derecho"
    BOTH = "both", "Bilateral (ambos)"


def _rating_1_to_5_constraint(field_name, constraint_name):
    return models.CheckConstraint(
        condition=models.Q(**{f"{field_name}__isnull": True})
        | (models.Q(**{f"{field_name}__gte": 1}) & models.Q(**{f"{field_name}__lte": 5})),
        name=constraint_name,
    )


class DailyCheckIn(models.Model):
    """Check-in diario subjetivo de recuperación y sueño (escalas 1-5, NULL = sin dato)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="daily_checkins",
        verbose_name="atleta",
    )
    date = models.DateField("fecha", default=timezone.localdate)
    sleep_hours = models.DecimalField(
        "horas de sueño (opcional)",
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
    )
    sleep_quality = models.PositiveSmallIntegerField("calidad de sueño (1-5, opcional)", null=True, blank=True)
    energy_level = models.PositiveSmallIntegerField("nivel de energía (1-5, opcional)", null=True, blank=True)
    stress_level = models.PositiveSmallIntegerField("nivel de estrés (1-5, opcional)", null=True, blank=True)
    motivation_level = models.PositiveSmallIntegerField("motivación para entrenar (1-5, opcional)", null=True, blank=True)
    cardio_minutes = models.PositiveSmallIntegerField("minutos de cardio (opcional)", null=True, blank=True)
    cardio_modality = models.CharField("modalidad de cardio (opcional)", max_length=80, blank=True)
    steps_count = models.PositiveIntegerField("pasos del día (opcional)", null=True, blank=True)
    posing_minutes = models.PositiveSmallIntegerField("minutos de posing/movilidad (opcional)", null=True, blank=True)
    notes = models.TextField("notas (opcional)", blank=True)
    source = models.CharField(
        "origen",
        max_length=24,
        choices=WellnessSource.choices,
        default=WellnessSource.ATHLETE_MANUAL,
    )
    recorded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="recorded_daily_checkins",
        verbose_name="registrado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "check-in diario de bienestar"
        verbose_name_plural = "check-ins diarios de bienestar"
        ordering = ["-date", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["athlete", "date"], name="well_checkin_ath_date_uniq"),
            models.CheckConstraint(
                condition=models.Q(sleep_hours__isnull=True)
                | (models.Q(sleep_hours__gte=0) & models.Q(sleep_hours__lte=24)),
                name="well_checkin_sleep_hrs_range",
            ),
            _rating_1_to_5_constraint("sleep_quality", "well_checkin_sleep_q_range"),
            _rating_1_to_5_constraint("energy_level", "well_checkin_energy_range"),
            _rating_1_to_5_constraint("stress_level", "well_checkin_stress_range"),
            _rating_1_to_5_constraint("motivation_level", "well_checkin_motiv_range"),
            models.CheckConstraint(
                condition=models.Q(cardio_minutes__isnull=True) | models.Q(cardio_minutes__lte=600),
                name="well_checkin_cardio_min_range",
            ),
            models.CheckConstraint(
                condition=models.Q(steps_count__isnull=True) | models.Q(steps_count__lte=150000),
                name="well_checkin_steps_range",
            ),
            models.CheckConstraint(
                condition=models.Q(posing_minutes__isnull=True) | models.Q(posing_minutes__lte=300),
                name="well_checkin_posing_min_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source__in=["athlete_manual", "coach_manual", "device_import", "system_calculated"]
                ),
                name="well_checkin_source_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.date:%d/%m/%Y}"


class DiscomfortReport(models.Model):
    """Reporte descriptivo de molestia o sobrecarga física (0-10), sin diagnósticos médicos."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="discomfort_reports",
        verbose_name="atleta",
    )
    workout_session = models.ForeignKey(
        "workouts.WorkoutSession",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="discomfort_reports",
        verbose_name="sesión relacionada (opcional)",
    )
    reported_at = models.DateTimeField("fecha y hora del reporte", default=timezone.now)
    body_area = models.CharField("zona anatómica", max_length=24, choices=BodyArea.choices)
    side = models.CharField("lado", max_length=16, choices=BodySide.choices, default=BodySide.NOT_APPLICABLE)
    intensity = models.PositiveSmallIntegerField("intensidad percibida (0-10)")
    description = models.TextField("descripción y contexto")
    source = models.CharField(
        "origen",
        max_length=24,
        choices=WellnessSource.choices,
        default=WellnessSource.ATHLETE_MANUAL,
    )
    recorded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="recorded_discomfort_reports",
        verbose_name="registrado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "reporte de molestia"
        verbose_name_plural = "reportes de molestias"
        ordering = ["-reported_at", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "reported_at"], name="well_disc_ath_rep_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(intensity__gte=0) & models.Q(intensity__lte=10),
                name="well_disc_intensity_range",
            ),
            models.CheckConstraint(
                condition=models.Q(body_area__in=BodyArea.values),
                name="well_disc_area_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(side__in=BodySide.values),
                name="well_disc_side_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source__in=["athlete_manual", "coach_manual", "device_import", "system_calculated"]
                ),
                name="well_disc_source_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.get_body_area_display()} ({self.intensity}/10)"
