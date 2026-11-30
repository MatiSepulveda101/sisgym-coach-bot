from decimal import Decimal

from django import forms
from django.utils import timezone

from accounts.forms import CleanLabelsMixin

from .models import Food, MealType, ReferenceUnit


def _non_neg_decimal_field(label, *, required=False, step="1", decimal_places=3, placeholder=""):
    return forms.DecimalField(
        label=label,
        required=required,
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=decimal_places,
        widget=forms.NumberInput(attrs={"step": step, "min": "0", "placeholder": placeholder}),
    )


class NutritionGoalForm(CleanLabelsMixin, forms.Form):
    valid_from = forms.DateField(
        label="Vigente desde",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    valid_to = forms.DateField(
        label="Vigente hasta (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    calories_kcal = _non_neg_decimal_field(
        "Calorías objetivo (kcal, opcional)",
        required=False,
        step="1",
        decimal_places=2,
        placeholder="Opcional (se calcula automático con tus macros)",
    )
    protein_g = _non_neg_decimal_field("Proteínas objetivo (g)", required=True, step="1", placeholder="Ej.: 170")
    carbohydrate_g = _non_neg_decimal_field("Carbohidratos objetivo (g)", required=True, step="1", placeholder="Ej.: 260")
    fat_g = _non_neg_decimal_field("Grasas objetivo (g)", required=True, step="1", placeholder="Ej.: 70")
    notes = forms.CharField(
        label="Notas o criterios (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ej.: Fase de superávit controlado / ajuste de días altos"}),
    )


class DailyNutritionLogForm(CleanLabelsMixin, forms.Form):
    date = forms.DateField(
        label="Fecha del registro",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    calories_kcal = _non_neg_decimal_field(
        "Calorías ingeridas (kcal, opcional)",
        required=False,
        step="1",
        decimal_places=2,
        placeholder="Ej.: 2200",
    )
    protein_g = _non_neg_decimal_field("Proteínas (g, opcional)", required=False, step="0.5", placeholder="Ej.: 165")
    carbohydrate_g = _non_neg_decimal_field(
        "Carbohidratos (g, opcional)", required=False, step="0.5", placeholder="Ej.: 250"
    )
    fat_g = _non_neg_decimal_field("Grasas (g, opcional)", required=False, step="0.5", placeholder="Ej.: 68")
    water_ml = forms.IntegerField(
        label="Agua total (ml, opcional)",
        required=False,
        min_value=0,
        widget=forms.NumberInput(attrs={"step": "100", "min": "0", "placeholder": "Ej.: 2500"}),
    )
    notes = forms.CharField(
        label="Notas del día (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Saciedad, adherencia, comida social o digestión"}),
    )


class MealItemQuickForm(CleanLabelsMixin, forms.Form):
    date = forms.DateField(
        label="Fecha",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    meal_id = forms.UUIDField(required=False, widget=forms.HiddenInput())
    title = forms.CharField(
        label="Nombre de la comida (opcional)",
        required=False,
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Comida 1, Almuerzo tarde, Colación"}),
    )
    meal_type = forms.ChoiceField(label="Categoría", choices=MealType.choices, initial=MealType.LUNCH)
    eaten_at = forms.TimeField(
        label="Hora de consumo (flexible)",
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}),
    )
    food = forms.ModelChoiceField(
        label="Alimento",
        queryset=Food.objects.none(),
        widget=forms.HiddenInput(attrs={"data-picked-food-input": "1"}),
    )
    quantity = forms.DecimalField(
        label="Cantidad (g / ml / porción)",
        min_value=Decimal("0.01"),
        max_digits=10,
        decimal_places=2,
        initial=Decimal("100"),
        widget=forms.NumberInput(attrs={"step": "1", "min": "0.01", "placeholder": "Ej.: 150 g o 1 porción"}),
    )
    notes = forms.CharField(
        label="Notas de la comida (opcional)",
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Opcional"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["food"].queryset = Food.objects.filter(is_active=True).order_by("name")


class PlannedMealCreateForm(CleanLabelsMixin, forms.Form):
    title = forms.CharField(
        label="Nombre de la comida del plan",
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Comida 1 · Desayuno proteico"}),
    )
    meal_type = forms.ChoiceField(label="Categoría", choices=MealType.choices, initial=MealType.LUNCH)
    suggested_time = forms.TimeField(
        label="Hora orientativa (opcional)",
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}),
    )
    food = forms.ModelChoiceField(
        label="Alimento inicial (opcional)",
        required=False,
        queryset=Food.objects.none(),
        widget=forms.HiddenInput(attrs={"data-picked-food-input": "1"}),
    )
    quantity = forms.DecimalField(
        label="Cantidad",
        required=False,
        min_value=Decimal("0.01"),
        max_digits=10,
        decimal_places=2,
        initial=Decimal("100"),
        widget=forms.NumberInput(attrs={"step": "1", "min": "0.01"}),
    )
    notes = forms.CharField(
        label="Indicaciones o equivalencias (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ej.: Puede comerse entre 12:00 y 15:00"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["food"].queryset = Food.objects.filter(is_active=True).order_by("name")


class FoodCreateForm(CleanLabelsMixin, forms.Form):
    name = forms.CharField(
        label="Nombre del alimento",
        max_length=160,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Pan integral artesanal"}),
    )
    barcode = forms.CharField(
        label="Código de barras (opcional)",
        max_length=32,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: 7801620001234"}),
    )
    brand = forms.CharField(
        label="Marca (opcional)",
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Soprole, Carozzi..."}),
    )
    reference_quantity = forms.DecimalField(
        label="Cantidad base",
        min_value=Decimal("0.01"),
        max_digits=10,
        decimal_places=2,
        initial=Decimal("100"),
        widget=forms.NumberInput(attrs={"step": "1", "min": "0.01"}),
    )
    reference_unit = forms.ChoiceField(
        label="Unidad base",
        choices=ReferenceUnit.choices,
        initial=ReferenceUnit.GRAMS_100,
    )
    calories_kcal = _non_neg_decimal_field("Calorías (kcal)", required=True, step="1", decimal_places=2)
    protein_g = _non_neg_decimal_field("Proteínas (g)", required=True, step="0.1")
    carbohydrate_g = _non_neg_decimal_field("Carbohidratos (g)", required=True, step="0.1")
    fat_g = _non_neg_decimal_field("Grasas (g)", required=True, step="0.1")
    fiber_g = _non_neg_decimal_field("Fibra (g, opcional)", required=False, step="0.1")
