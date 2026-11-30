from decimal import Decimal

from django import forms
from django.utils import timezone

from accounts.forms import CleanLabelsMixin
from accounts.models import AthleteProfile
from coaching.services import get_authorized_athletes_for_coach
from coaching.models import DataAccessGrant
from exercises.models import Exercise

from .models import MesocyclePhase, RoutineTemplate, SetType


class RoutineTemplateForm(CleanLabelsMixin, forms.Form):
    name = forms.CharField(
        label="Nombre de la plantilla",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Torso / Pierna · Intensificación Top Set + Back-off"}),
    )
    objective = forms.CharField(
        label="Objetivo principal (opcional)",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Hipertrofia y fuerza base en 4 días"}),
    )
    mesocycle_phase = forms.ChoiceField(label="Fase del mesociclo", choices=MesocyclePhase.choices)
    target_days_per_week = forms.IntegerField(
        label="Días por semana sugeridos (opcional)",
        required=False,
        min_value=1,
        max_value=14,
    )
    description = forms.CharField(
        label="Descripción general (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    progression_guidelines = forms.CharField(
        label="Criterios de progresión y estandarización (opcional)",
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 2,
                "placeholder": "Ej.: Doble progresión en Top Set a RIR 0-1; subir carga al alcanzar techo de reps con técnica estricta.",
            }
        ),
    )


class SessionForm(CleanLabelsMixin, forms.Form):
    name = forms.CharField(
        label="Nombre de la sesión",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Torso A — Empuje y Tracción"}),
    )
    scheduled_date = forms.DateField(
        label="Fecha programada (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    focus_note = forms.CharField(
        label="Enfoque (opcional)",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Tensión mecánica en empuje horizontal"}),
    )
    estimated_duration_minutes = forms.IntegerField(
        label="Duración estimada en min (opcional)",
        required=False,
        min_value=10,
        max_value=240,
    )
    instructions = forms.CharField(
        label="Indicaciones para la sesión (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class IbonSuberbiolaExerciseForm(CleanLabelsMixin, forms.Form):
    MODE_CHOICES = [
        ("linear", "Series lineales / manuales"),
        ("ibon_top_backoff", "Método Top Set + Back-off + Aproximación (Ibon Suberbiola)"),
    ]

    exercise = forms.ModelChoiceField(label="Ejercicio del catálogo", queryset=Exercise.objects.none())
    prescription_mode = forms.ChoiceField(
        label="Estructura de series",
        choices=MODE_CHOICES,
        initial="linear",
        required=False,
    )
    block_label = forms.CharField(
        label="Bloque (opcional)",
        max_length=64,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Principal, Accesorio 1"}),
    )
    target_tempo = forms.CharField(
        label="Tempo prescrito (opcional)",
        max_length=32,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: 3-1-1-0"}),
    )
    technical_standard = forms.CharField(
        label="Estándar técnico y recorrido (opcional)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Pausa 1 s en pecho, sin despegar glúteos"}),
    )
    progression_rule = forms.CharField(
        label="Regla de sobrecarga progresiva (opcional)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Subir 2.5 kg al lograr 8 reps con RIR 1"}),
    )

    # Parámetros principales / Top Set o Series lineales
    working_sets = forms.IntegerField(label="N° de series de trabajo", min_value=1, max_value=30, initial=3, required=False)
    warmup_sets = forms.IntegerField(label="Series de aproximación", min_value=0, max_value=5, initial=2, required=False)
    top_reps_min = forms.IntegerField(label="Top Set: reps mín", min_value=1, max_value=50, initial=8, required=False)
    top_reps_max = forms.IntegerField(label="Top Set: reps máx", min_value=1, max_value=50, initial=12, required=False)
    top_load_kg = forms.DecimalField(
        label="Carga objetivo kg (opcional)",
        required=False,
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=3,
    )
    top_rir = forms.IntegerField(label="Top Set: RIR objetivo (0-10)", min_value=0, max_value=10, initial=2, required=False)
    top_rest_seconds = forms.IntegerField(label="Descanso (seg)", min_value=30, max_value=600, initial=180, required=False)

    # Parámetros exclusivos de Back-off
    backoff_count = forms.IntegerField(label="N° de Back-off Sets", min_value=0, max_value=6, initial=2, required=False)
    backoff_reps_min = forms.IntegerField(label="Back-off: reps mín", min_value=1, max_value=50, initial=9, required=False)
    backoff_reps_max = forms.IntegerField(label="Back-off: reps máx", min_value=1, max_value=50, initial=12, required=False)
    backoff_drop_pct = forms.DecimalField(
        label="Ajuste carga Back-off (%)",
        initial=Decimal("-12.50"),
        min_value=Decimal("-95"),
        max_value=Decimal("0"),
        max_digits=5,
        decimal_places=2,
        required=False,
    )
    backoff_rir = forms.IntegerField(label="Back-off: RIR objetivo (0-10)", min_value=0, max_value=10, initial=1, required=False)
    backoff_rest_seconds = forms.IntegerField(label="Descanso Back-off (seg)", min_value=30, max_value=600, initial=150, required=False)

    duration_seconds = forms.IntegerField(
        label="Duración objetivo en seg",
        required=False,
        min_value=5,
        max_value=7200,
        initial=45,
    )
    distance_meters = forms.DecimalField(
        label="Distancia objetivo en m (opcional)",
        required=False,
        min_value=Decimal("1"),
        max_digits=12,
        decimal_places=3,
    )
    instructions = forms.CharField(
        label="Notas para el atleta (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, visible_exercises=None, **kwargs):
        super().__init__(*args, **kwargs)
        if visible_exercises is not None:
            self.fields["exercise"].queryset = visible_exercises

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("prescription_mode"):
            cleaned["prescription_mode"] = "linear"
        is_ibon = cleaned.get("prescription_mode") != "linear"
        defaults = {
            "working_sets": 3,
            "warmup_sets": 2 if is_ibon else 0,
            "top_reps_min": 6 if is_ibon else 8,
            "top_reps_max": 8 if is_ibon else 10,
            "top_rir": 1 if is_ibon else 2,
            "top_rest_seconds": 210 if is_ibon else 150,
            "backoff_count": 2,
            "backoff_reps_min": 9,
            "backoff_reps_max": 12,
            "backoff_drop_pct": Decimal("-12.50"),
            "backoff_rir": 1,
            "backoff_rest_seconds": 150,
            "duration_seconds": 45,
        }
        for key, val in defaults.items():
            if cleaned.get(key) is None:
                cleaned[key] = val
        if cleaned["top_reps_min"] > cleaned["top_reps_max"]:
            self.add_error("top_reps_max", "El máximo de repeticiones debe ser mayor o igual al mínimo.")
        if is_ibon and cleaned["backoff_reps_min"] > cleaned["backoff_reps_max"]:
            self.add_error("backoff_reps_max", "El máximo de repeticiones Back-off debe ser mayor o igual al mínimo.")
        return cleaned


class AuthorizedAthleteChoiceField(forms.ModelChoiceField):
    def __init__(self, *args, coach_user_id=None, **kwargs):
        self.coach_user_id = coach_user_id
        super().__init__(*args, **kwargs)

    def label_from_instance(self, obj):
        label = super().label_from_instance(obj)
        if self.coach_user_id is not None and obj.pk == self.coach_user_id:
            return f"{label} (Yo mismo · Autoentrenamiento)"
        return label


def _configure_authorized_athlete_field(form, coach_user):
    field = form.fields["athlete"]
    field.coach_user_id = coach_user.pk
    qs = get_authorized_athletes_for_coach(
        coach_user,
        category=DataAccessGrant.Category.TRAINING,
        require_edit=True,
    )
    field.queryset = qs
    if not form.is_bound and not form.initial.get("athlete") and qs.filter(pk=coach_user.pk).exists():
        field.initial = coach_user.pk


class AssignTemplateForm(CleanLabelsMixin, forms.Form):
    athlete = AuthorizedAthleteChoiceField(label="Atleta autorizado", queryset=AthleteProfile.objects.none())
    name = forms.CharField(
        label="Nombre del plan asignado (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Si lo dejas vacío conservará el nombre de la plantilla"}),
    )
    starts_on = forms.DateField(
        label="Fecha de inicio",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    ends_on = forms.DateField(
        label="Fecha de término (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    publish_immediately = forms.BooleanField(
        label="Publicar plan inmediatamente para el atleta",
        required=False,
        initial=True,
    )

    def __init__(self, *args, coach_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if coach_user is not None:
            _configure_authorized_athlete_field(self, coach_user)


class BlankPlanForm(CleanLabelsMixin, forms.Form):
    athlete = AuthorizedAthleteChoiceField(label="Atleta autorizado", queryset=AthleteProfile.objects.none())
    name = forms.CharField(
        label="Nombre del plan",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Mesociclo Fuerza Base · Noviembre"}),
    )
    objective = forms.CharField(label="Objetivo (opcional)", max_length=200, required=False)
    mesocycle_phase = forms.ChoiceField(label="Fase del mesociclo", choices=MesocyclePhase.choices)
    starts_on = forms.DateField(label="Fecha de inicio", initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    ends_on = forms.DateField(label="Fecha de término (opcional)", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    progression_guidelines = forms.CharField(
        label="Criterios de progresión (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, coach_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if coach_user is not None:
            _configure_authorized_athlete_field(self, coach_user)
