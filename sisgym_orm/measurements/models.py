import uuid

from django.db import models
from django.utils import timezone


class MeasurementCategory(models.TextChoices):
    WEIGHT = "weight", "Peso corporal"
    HEIGHT = "height", "Estatura"
    CIRCUMFERENCE = "circumference", "Circunferencia / Perímetro"
    SKINFOLD = "skinfold", "Pliegue cutáneo"
    OTHER = "other", "Otra medición"


class MeasurementUnit(models.TextChoices):
    KG = "kg", "kg"
    CM = "cm", "cm"
    MM = "mm", "mm"


class MeasurementSide(models.TextChoices):
    NOT_APPLICABLE = "not_applicable", "No aplica"
    LEFT = "left", "Izquierdo"
    RIGHT = "right", "Derecho"
    BOTH = "both", "Ambos"


class MeasurementSource(models.TextChoices):
    ATHLETE_MANUAL = "athlete_manual", "Registrado por atleta"
    COACH_MANUAL = "coach_manual", "Registrado por entrenador"
    DEVICE_IMPORT = "device_import", "Importado desde dispositivo"
    SYSTEM_CALCULATED = "system_calculated", "Calculado por el sistema"


class MeasurementType(models.Model):
    """Catálogo normalizado de sitios y magnitudes corporales con unidad canónica y lateralidad."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField("código", max_length=64, unique=True)
    name = models.CharField("nombre", max_length=150)
    category = models.CharField("categoría", max_length=24, choices=MeasurementCategory.choices)
    canonical_unit = models.CharField("unidad canónica", max_length=16, choices=MeasurementUnit.choices)
    supports_side = models.BooleanField("admite lado", default=False)
    protocol_hint = models.CharField("guía de protocolo / sitio anatómico", max_length=255, blank=True)
    display_order = models.PositiveSmallIntegerField("orden de visualización", default=100)
    is_active = models.BooleanField("activo", default=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "tipo de medición"
        verbose_name_plural = "tipos de medición"
        ordering = ["display_order", "name"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(code=""), name="meas_type_code_nonempty"),
            models.CheckConstraint(
                condition=models.Q(category__in=["weight", "height", "circumference", "skinfold", "other"]),
                name="meas_type_cat_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(canonical_unit__in=["kg", "cm", "mm"]),
                name="meas_type_unit_valid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.canonical_unit})"


class BodyAssessment(models.Model):
    """Sesión o instancia de evaluación corporal con contexto metodológico e instrumental."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="body_assessments",
        verbose_name="atleta",
    )
    measured_at = models.DateTimeField("fecha y hora de medición", default=timezone.now)
    recorded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="recorded_body_assessments",
        verbose_name="registrado por",
    )
    source = models.CharField(
        "origen",
        max_length=24,
        choices=MeasurementSource.choices,
        default=MeasurementSource.ATHLETE_MANUAL,
    )
    instrument = models.CharField("instrumento (opcional)", max_length=150, blank=True)
    protocol = models.CharField("protocolo (opcional)", max_length=100, blank=True)
    conditions = models.CharField("condiciones (opcional)", max_length=200, blank=True)
    notes = models.TextField("notas (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "evaluación corporal"
        verbose_name_plural = "evaluaciones corporales"
        ordering = ["-measured_at", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "measured_at"], name="meas_assess_ath_date_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    source__in=["athlete_manual", "coach_manual", "device_import", "system_calculated"]
                ),
                name="meas_assess_source_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {timezone.localtime(self.measured_at):%d/%m/%Y %H:%M}"


class MeasurementReading(models.Model):
    """Lectura directa inmutable perteneciente a una evaluación corporal, con repetición explícita."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assessment = models.ForeignKey(
        BodyAssessment,
        on_delete=models.PROTECT,
        related_name="readings",
        verbose_name="evaluación corporal",
    )
    measurement_type = models.ForeignKey(
        MeasurementType,
        on_delete=models.PROTECT,
        related_name="readings",
        verbose_name="tipo de medición",
    )
    value = models.DecimalField("valor", max_digits=12, decimal_places=3)
    unit = models.CharField("unidad", max_length=16, choices=MeasurementUnit.choices)
    side = models.CharField(
        "lado",
        max_length=16,
        choices=MeasurementSide.choices,
        default=MeasurementSide.NOT_APPLICABLE,
    )
    repetition_index = models.PositiveSmallIntegerField("lectura #", default=1)
    notes = models.CharField("observación de lectura (opcional)", max_length=255, blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "lectura corporal"
        verbose_name_plural = "lecturas corporales"
        ordering = ["measurement_type__display_order", "measurement_type__name", "side", "repetition_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["assessment", "measurement_type", "side", "repetition_index"],
                name="meas_read_assess_type_side_rep_uniq",
            ),
            models.CheckConstraint(condition=models.Q(value__gt=0), name="meas_read_value_gt_0"),
            models.CheckConstraint(condition=models.Q(repetition_index__gte=1), name="meas_read_rep_idx_ge_1"),
            models.CheckConstraint(condition=models.Q(unit__in=["kg", "cm", "mm"]), name="meas_read_unit_valid"),
            models.CheckConstraint(
                condition=models.Q(side__in=["not_applicable", "left", "right", "both"]),
                name="meas_read_side_valid",
            ),
        ]

    def __str__(self):
        side_part = f" ({self.get_side_display()})" if self.side != MeasurementSide.NOT_APPLICABLE else ""
        return f"{self.measurement_type.name}{side_part} #{self.repetition_index}: {self.value} {self.unit}"


class PhotoView(models.TextChoices):
    FRONT = "front", "Frente"
    SIDE = "side", "Perfil / Lateral"
    BACK = "back", "Espalda / Posterior"
    OTHER = "other", "Otra vista"


class ProgressPhoto(models.Model):
    """Foto de progreso corporal almacenada de forma privada (sin URLs públicas)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="progress_photos",
        verbose_name="atleta",
    )
    assessment = models.ForeignKey(
        BodyAssessment,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="progress_photos",
        verbose_name="evaluación corporal (opcional)",
    )
    taken_at = models.DateTimeField("fecha de la foto", default=timezone.now)
    view = models.CharField("plano / vista", max_length=16, choices=PhotoView.choices, default=PhotoView.FRONT)
    relative_path = models.CharField("ruta privada relativa", max_length=255, unique=True)
    content_type = models.CharField("tipo MIME", max_length=64)
    file_size_bytes = models.PositiveIntegerField("tamaño en bytes")
    notes = models.CharField("observación (opcional)", max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="uploaded_progress_photos",
        verbose_name="subida por",
    )
    created_at = models.DateTimeField("creada el", auto_now_add=True)

    class Meta:
        verbose_name = "foto privada de progreso"
        verbose_name_plural = "fotos privadas de progreso"
        ordering = ["-taken_at", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "taken_at"], name="meas_photo_ath_date_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(view__in=["front", "side", "back", "other"]),
                name="meas_photo_view_valid",
            ),
            models.CheckConstraint(condition=models.Q(file_size_bytes__gt=0), name="meas_photo_size_gt_0"),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.get_view_display()} ({timezone.localtime(self.taken_at):%d/%m/%Y})"
