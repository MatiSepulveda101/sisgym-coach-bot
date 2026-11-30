from decimal import Decimal, ROUND_HALF_UP
import uuid

from django.db import models
from django.utils import timezone


def _compute_atwater_kcal(protein_g, carbohydrate_g, fat_g):
    """Estima energía con fórmula Atwater estándar 4P + 4C + 9G (sin sobrescribir lecturas directas)."""
    if protein_g is None or carbohydrate_g is None or fat_g is None:
        return None
    raw = (protein_g * Decimal("4")) + (carbohydrate_g * Decimal("4")) + (fat_g * Decimal("9"))
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class RecordingMode(models.TextChoices):
    DAILY_TOTAL = "daily_total", "Total diario"
    MEALS = "meals", "Por comidas"


class MealType(models.TextChoices):
    BREAKFAST = "breakfast", "Desayuno"
    LUNCH = "lunch", "Almuerzo"
    SNACK = "snack", "Merienda / colación"
    DINNER = "dinner", "Cena"
    PRE_WORKOUT = "pre_workout", "Pre-entreno"
    POST_WORKOUT = "post_workout", "Post-entreno"
    OTHER = "other", "Otra"


class ReferenceUnit(models.TextChoices):
    GRAMS_100 = "per_100g", "Por cada 100 g"
    ML_100 = "per_100ml", "Por cada 100 ml"
    SERVING = "per_serving", "Por porción"


class NutritionSource(models.TextChoices):
    ATHLETE_MANUAL = "athlete_manual", "Registrado por atleta"
    COACH_MANUAL = "coach_manual", "Registrado por entrenador"
    DEVICE_IMPORT = "device_import", "Importado desde dispositivo"
    SYSTEM_CALCULATED = "system_calculated", "Calculado por el sistema"


class NutritionGoal(models.Model):
    """Objetivo nutricional con vigencia diaria sin solapamientos por atleta."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="nutrition_goals",
        verbose_name="atleta",
    )
    valid_from = models.DateField("vigente desde", default=timezone.localdate)
    valid_to = models.DateField("vigente hasta (opcional)", null=True, blank=True)
    calories_kcal = models.DecimalField(
        "calorías objetivo kcal (opcional)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    protein_g = models.DecimalField("proteínas objetivo (g)", max_digits=12, decimal_places=3)
    carbohydrate_g = models.DecimalField("carbohidratos objetivo (g)", max_digits=12, decimal_places=3)
    fat_g = models.DecimalField("grasas objetivo (g)", max_digits=12, decimal_places=3)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_nutrition_goals",
        verbose_name="creado por",
    )
    notes = models.TextField("notas (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "objetivo nutricional"
        verbose_name_plural = "objetivos nutricionales"
        ordering = ["-valid_from", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "valid_from"], name="nutr_goal_ath_from_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(calories_kcal__isnull=True) | models.Q(calories_kcal__gte=0),
                name="nutr_goal_kcal_nn",
            ),
            models.CheckConstraint(condition=models.Q(protein_g__gte=0), name="nutr_goal_prot_nn"),
            models.CheckConstraint(condition=models.Q(carbohydrate_g__gte=0), name="nutr_goal_carb_nn"),
            models.CheckConstraint(condition=models.Q(fat_g__gte=0), name="nutr_goal_fat_nn"),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gte=models.F("valid_from")),
                name="nutr_goal_dates_ordered",
            ),
        ]

    @property
    def atwater_calories_kcal(self):
        return _compute_atwater_kcal(self.protein_g, self.carbohydrate_g, self.fat_g)

    @property
    def effective_calories_kcal(self):
        return self.calories_kcal if self.calories_kcal is not None else self.atwater_calories_kcal

    def __str__(self):
        end_txt = self.valid_to.strftime("%d/%m/%Y") if self.valid_to else "vigente"
        return f"{self.athlete} · {self.valid_from:%d/%m/%Y} → {end_txt}"


class DailyNutritionLog(models.Model):
    """Registro nutricional diario principal por atleta y fecha (NULL ≠ 0)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="daily_nutrition_logs",
        verbose_name="atleta",
    )
    date = models.DateField("fecha", default=timezone.localdate)
    recording_mode = models.CharField(
        "modo de registro",
        max_length=16,
        choices=RecordingMode.choices,
        default=RecordingMode.DAILY_TOTAL,
    )
    calories_kcal = models.DecimalField(
        "calorías medidas/ingresadas kcal (opcional)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    protein_g = models.DecimalField("proteínas g (opcional)", max_digits=12, decimal_places=3, null=True, blank=True)
    carbohydrate_g = models.DecimalField(
        "carbohidratos g (opcional)",
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    fat_g = models.DecimalField("grasas g (opcional)", max_digits=12, decimal_places=3, null=True, blank=True)
    water_ml = models.PositiveIntegerField("agua ml (opcional)", null=True, blank=True)
    notes = models.TextField("notas (opcional)", blank=True)
    source = models.CharField(
        "origen",
        max_length=24,
        choices=NutritionSource.choices,
        default=NutritionSource.ATHLETE_MANUAL,
    )
    recorded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="recorded_daily_nutrition_logs",
        verbose_name="registrado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "registro nutricional diario"
        verbose_name_plural = "registros nutricionales diarios"
        ordering = ["-date", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["athlete", "date"], name="nutr_log_ath_date_uniq"),
            models.CheckConstraint(
                condition=models.Q(recording_mode__in=["daily_total", "meals"]),
                name="nutr_log_mode_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source__in=["athlete_manual", "coach_manual", "device_import", "system_calculated"]
                ),
                name="nutr_log_source_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(calories_kcal__isnull=True) | models.Q(calories_kcal__gte=0),
                name="nutr_log_kcal_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(protein_g__isnull=True) | models.Q(protein_g__gte=0),
                name="nutr_log_prot_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(carbohydrate_g__isnull=True) | models.Q(carbohydrate_g__gte=0),
                name="nutr_log_carb_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(fat_g__isnull=True) | models.Q(fat_g__gte=0),
                name="nutr_log_fat_nn",
            ),
            models.CheckConstraint(
                condition=models.Q(water_ml__isnull=True) | models.Q(water_ml__gte=0),
                name="nutr_log_water_nn",
            ),
        ]

    @property
    def atwater_estimate_kcal(self):
        return _compute_atwater_kcal(self.protein_g, self.carbohydrate_g, self.fat_g)

    def __str__(self):
        return f"{self.athlete} · {self.date:%d/%m/%Y}"


class Food(models.Model):
    """Catálogo base de alimentos con composición nutricional por unidad de referencia."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("nombre", max_length=160, unique=True)
    barcode = models.CharField("código de barras (opcional)", max_length=32, null=True, blank=True, unique=True)
    brand = models.CharField("marca (opcional)", max_length=120, blank=True, default="")
    reference_quantity = models.DecimalField(
        "cantidad de referencia",
        max_digits=10,
        decimal_places=2,
        default=Decimal("100.00"),
    )
    reference_unit = models.CharField(
        "unidad de referencia",
        max_length=20,
        choices=ReferenceUnit.choices,
        default=ReferenceUnit.GRAMS_100,
    )
    calories_kcal = models.DecimalField("calorías (kcal)", max_digits=10, decimal_places=2)
    protein_g = models.DecimalField("proteínas (g)", max_digits=10, decimal_places=3)
    carbohydrate_g = models.DecimalField("carbohidratos (g)", max_digits=10, decimal_places=3)
    fat_g = models.DecimalField("grasas (g)", max_digits=10, decimal_places=3)
    fiber_g = models.DecimalField(
        "fibra (g, opcional)",
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_foods",
        verbose_name="creado por",
    )
    is_active = models.BooleanField("activo", default=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "alimento"
        verbose_name_plural = "alimentos"
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(barcode__isnull=True) | ~models.Q(barcode=""),
                name="nutr_food_barcode_not_blank",
            ),
            models.CheckConstraint(condition=models.Q(reference_quantity__gt=0), name="nutr_food_ref_qty_gt_0"),
            models.CheckConstraint(
                condition=models.Q(reference_unit__in=["per_100g", "per_100ml", "per_serving"]),
                name="nutr_food_ref_unit_valid",
            ),
            models.CheckConstraint(condition=models.Q(calories_kcal__gte=0), name="nutr_food_kcal_nn"),
            models.CheckConstraint(condition=models.Q(protein_g__gte=0), name="nutr_food_prot_nn"),
            models.CheckConstraint(condition=models.Q(carbohydrate_g__gte=0), name="nutr_food_carb_nn"),
            models.CheckConstraint(condition=models.Q(fat_g__gte=0), name="nutr_food_fat_nn"),
            models.CheckConstraint(
                condition=models.Q(fiber_g__isnull=True) | models.Q(fiber_g__gte=0),
                name="nutr_food_fiber_nn",
            ),
        ]

    @property
    def input_unit_hint(self):
        if self.reference_unit == ReferenceUnit.GRAMS_100:
            return "g"
        if self.reference_unit == ReferenceUnit.ML_100:
            return "ml"
        return "porción(es)"

    def __str__(self):
        if self.barcode:
            return f"{self.name} · [{self.barcode}] ({self.get_reference_unit_display()})"
        return f"{self.name} ({self.get_reference_unit_display()})"


class PlannedMeal(models.Model):
    """Comida base del plan alimentario pautado para que el atleta la marque y adapte su hora real."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="planned_meals",
        verbose_name="atleta",
    )
    meal_type = models.CharField(
        "categoría de comida",
        max_length=20,
        choices=MealType.choices,
        default=MealType.LUNCH,
    )
    title = models.CharField("nombre de la comida", max_length=120)
    suggested_time = models.TimeField("hora orientativa (opcional)", null=True, blank=True)
    position = models.PositiveSmallIntegerField("orden", default=1)
    notes = models.TextField("indicaciones u opciones (opcional)", blank=True)
    is_active = models.BooleanField("activa", default=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_planned_meals",
        verbose_name="creado por",
    )
    created_at = models.DateTimeField("creada el", auto_now_add=True)

    class Meta:
        verbose_name = "comida del plan"
        verbose_name_plural = "comidas del plan"
        ordering = ["position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    meal_type__in=["breakfast", "lunch", "snack", "dinner", "pre_workout", "post_workout", "other"]
                ),
                name="nutr_pmeal_type_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.title}"


class PlannedMealItem(models.Model):
    """Alimento sugerido dentro de una comida del plan alimentario."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    planned_meal = models.ForeignKey(
        PlannedMeal,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="comida pautada",
    )
    food = models.ForeignKey(
        Food,
        on_delete=models.PROTECT,
        related_name="planned_meal_items",
        verbose_name="alimento",
    )
    quantity = models.DecimalField("cantidad", max_digits=10, decimal_places=2)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "alimento de comida pautada"
        verbose_name_plural = "alimentos de comidas pautadas"
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="nutr_pitem_qty_gt_0"),
        ]

    @property
    def _ratio(self):
        return self.quantity / self.food.reference_quantity

    @property
    def estimated_calories_kcal(self):
        return (self.food.calories_kcal * self._ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def estimated_protein_g(self):
        return (self.food.protein_g * self._ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    @property
    def estimated_carbohydrate_g(self):
        return (self.food.carbohydrate_g * self._ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    @property
    def estimated_fat_g(self):
        return (self.food.fat_g * self._ratio).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    def __str__(self):
        return f"{self.food.name} × {self.quantity}"


class Meal(models.Model):
    """Comida registrada dentro de un DailyNutritionLog en modo meals."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    daily_log = models.ForeignKey(
        DailyNutritionLog,
        on_delete=models.PROTECT,
        related_name="meals",
        verbose_name="registro diario",
    )
    planned_meal = models.ForeignKey(
        PlannedMeal,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="logged_meals",
        verbose_name="comida del plan asociada",
    )
    meal_type = models.CharField(
        "tipo de comida",
        max_length=20,
        choices=MealType.choices,
        default=MealType.LUNCH,
    )
    title = models.CharField("nombre de la comida (opcional)", max_length=120, blank=True, default="")
    eaten_at = models.TimeField("hora aproximada (opcional)", null=True, blank=True)
    notes = models.TextField("notas (opcional)", blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_meals",
        verbose_name="creado por",
    )
    deleted_at = models.DateTimeField("eliminada el", null=True, blank=True)
    deleted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_meals",
        verbose_name="eliminada por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "comida"
        verbose_name_plural = "comidas"
        ordering = ["-daily_log__date", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    meal_type__in=["breakfast", "lunch", "snack", "dinner", "pre_workout", "post_workout", "other"]
                ),
                name="nutr_meal_type_valid",
            ),
        ]

    @property
    def display_title(self):
        return (self.title or "").strip() or self.get_meal_type_display()

    def __str__(self):
        return f"{self.daily_log.athlete} · {self.daily_log.date:%d/%m/%Y} · {self.display_title}"


class MealItem(models.Model):
    """Ítem de alimento con instantánea nutricional tipada e inmutable al momento del registro."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    meal = models.ForeignKey(
        Meal,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="comida",
    )
    food = models.ForeignKey(
        Food,
        on_delete=models.PROTECT,
        related_name="meal_items",
        verbose_name="alimento",
    )
    quantity = models.DecimalField("cantidad", max_digits=10, decimal_places=2)
    snapshot_food_name = models.CharField("alimento (instantánea)", max_length=160)
    snapshot_reference_unit = models.CharField(
        "unidad base (instantánea)",
        max_length=20,
        choices=ReferenceUnit.choices,
    )
    snapshot_reference_quantity = models.DecimalField("cantidad base (instantánea)", max_digits=10, decimal_places=2)
    snapshot_calories_kcal = models.DecimalField("calorías aportadas (kcal)", max_digits=12, decimal_places=2)
    snapshot_protein_g = models.DecimalField("proteínas aportadas (g)", max_digits=12, decimal_places=3)
    snapshot_carbohydrate_g = models.DecimalField("carbohidratos aportados (g)", max_digits=12, decimal_places=3)
    snapshot_fat_g = models.DecimalField("grasas aportadas (g)", max_digits=12, decimal_places=3)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "ítem de comida"
        verbose_name_plural = "ítems de comida"
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="nutr_item_qty_gt_0"),
            models.CheckConstraint(condition=models.Q(snapshot_calories_kcal__gte=0), name="nutr_item_kcal_nn"),
            models.CheckConstraint(condition=models.Q(snapshot_protein_g__gte=0), name="nutr_item_prot_nn"),
            models.CheckConstraint(condition=models.Q(snapshot_carbohydrate_g__gte=0), name="nutr_item_carb_nn"),
            models.CheckConstraint(condition=models.Q(snapshot_fat_g__gte=0), name="nutr_item_fat_nn"),
        ]

    def __str__(self):
        return f"{self.snapshot_food_name} × {self.quantity} ({self.snapshot_calories_kcal} kcal)"
