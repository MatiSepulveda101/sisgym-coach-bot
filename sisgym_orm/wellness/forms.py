from decimal import Decimal

from django import forms
from django.utils import timezone

from accounts.forms import CleanLabelsMixin
from workouts.models import WorkoutSession

from .models import BodyArea, BodySide

RATING_1_5_CHOICES = [
    ("", "Sin especificar"),
    ("1", "1 · Muy bajo"),
    ("2", "2 · Bajo"),
    ("3", "3 · Moderado / Normal"),
    ("4", "4 · Alto / Bueno"),
    ("5", "5 · Muy alto / Óptimo"),
]

STRESS_1_5_CHOICES = [
    ("", "Sin especificar"),
    ("1", "1 · Muy bajo (relajado)"),
    ("2", "2 · Bajo"),
    ("3", "3 · Moderado"),
    ("4", "4 · Alto"),
    ("5", "5 · Muy alto (saturado)"),
]


class DailyCheckInForm(CleanLabelsMixin, forms.Form):
    date = forms.DateField(
        label="Fecha",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    sleep_hours = forms.DecimalField(
        label="Horas de sueño (0–24, opcional)",
        required=False,
        min_value=Decimal("0"),
        max_value=Decimal("24"),
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.25", "min": "0", "max": "24", "placeholder": "Ej.: 7.5"}),
    )
    sleep_quality = forms.ChoiceField(label="Calidad de sueño (1–5)", required=False, choices=RATING_1_5_CHOICES)
    energy_level = forms.ChoiceField(label="Nivel de energía (1–5)", required=False, choices=RATING_1_5_CHOICES)
    stress_level = forms.ChoiceField(label="Nivel de estrés (1–5)", required=False, choices=STRESS_1_5_CHOICES)
    motivation_level = forms.ChoiceField(label="Motivación para entrenar (1–5)", required=False, choices=RATING_1_5_CHOICES)
    cardio_minutes = forms.IntegerField(
        label="Cardio (min, opcional)",
        required=False,
        min_value=0,
        max_value=600,
        widget=forms.NumberInput(attrs={"min": "0", "max": "600", "placeholder": "Ej.: 40"}),
    )
    cardio_modality = forms.CharField(
        label="Modalidad cardio (opcional)",
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Cinta inclinada / Bici"}),
    )
    steps_count = forms.IntegerField(
        label="Pasos del día (opcional)",
        required=False,
        min_value=0,
        max_value=150000,
        widget=forms.NumberInput(attrs={"min": "0", "max": "150000", "placeholder": "Ej.: 9500"}),
    )
    posing_minutes = forms.IntegerField(
        label="Posing / movilidad (min, opcional)",
        required=False,
        min_value=0,
        max_value=300,
        widget=forms.NumberInput(attrs={"min": "0", "max": "300", "placeholder": "Ej.: 15"}),
    )
    notes = forms.CharField(
        label="Notas de recuperación (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Sensaciones generales, viaje, descanso o fatiga percibida"}),
    )


class DiscomfortReportForm(CleanLabelsMixin, forms.Form):
    body_area = forms.ChoiceField(label="Zona anatómica", choices=BodyArea.choices)
    side = forms.ChoiceField(label="Lado", choices=BodySide.choices, initial=BodySide.NOT_APPLICABLE)
    intensity = forms.IntegerField(
        label="Intensidad percibida (0–10)",
        min_value=0,
        max_value=10,
        widget=forms.NumberInput(attrs={"min": "0", "max": "10", "placeholder": "0 = nada, 10 = máxima"}),
    )
    workout_session = forms.ModelChoiceField(
        label="Sesión de entrenamiento relacionada (opcional)",
        required=False,
        queryset=WorkoutSession.objects.none(),
    )
    description = forms.CharField(
        label="Descripción y contexto",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ej.: Molestia leve en tendón rotuliano tras sentadilla; sin irradiación."}),
    )

    def __init__(self, *args, athlete_profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        if athlete_profile is not None:
            self.fields["workout_session"].queryset = WorkoutSession.objects.filter(
                athlete=athlete_profile
            ).order_by("-started_at")[:25]
