from decimal import Decimal

from django import forms

from accounts.forms import CleanLabelsMixin
from exercises.models import Exercise
from training.models import SetType

from .models import WorkoutSession, WorkoutSet


class StartSpontaneousWorkoutForm(CleanLabelsMixin, forms.Form):
    title = forms.CharField(
        label="Título de la sesión",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Sesión espontánea de torso o cardio"}),
    )
    location = forms.CharField(
        label="Lugar (opcional)",
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Gimnasio, casa, parque..."}),
    )
    bodyweight_kg = forms.DecimalField(
        label="Peso corporal del día kg (opcional)",
        required=False,
        min_value=Decimal("20"),
        max_digits=12,
        decimal_places=3,
    )
    pre_workout_readiness = forms.ChoiceField(
        label="Disposición previa (opcional)",
        required=False,
        choices=[
            ("", "Sin especificar"),
            ("1", "1 · Muy fatigado"),
            ("2", "2 · Algo bajo"),
            ("3", "3 · Normal"),
            ("4", "4 · Bueno"),
            ("5", "5 · Óptimo"),
        ],
    )


class WorkoutSetRecordForm(CleanLabelsMixin, forms.Form):
    set_type = forms.ChoiceField(label="Tipo de serie", choices=SetType.choices, initial=SetType.WORKING)
    actual_reps = forms.IntegerField(label="Reps", required=False, min_value=0, max_value=1000)
    actual_load_kg = forms.DecimalField(
        label="Carga (kg)",
        required=False,
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=3,
    )
    actual_duration_seconds = forms.IntegerField(label="Duración (seg)", required=False, min_value=0)
    actual_distance_meters = forms.DecimalField(
        label="Distancia (m)",
        required=False,
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=3,
    )
    actual_rir = forms.IntegerField(label="RIR (0-10)", required=False, min_value=0, max_value=10)
    side = forms.ChoiceField(label="Lado", choices=WorkoutSet.Side.choices, initial=WorkoutSet.Side.NOT_APPLICABLE)
    technique_quality = forms.ChoiceField(
        label="Calidad técnica",
        choices=WorkoutSet.TechniqueQuality.choices,
        initial=WorkoutSet.TechniqueQuality.STRICT,
    )
    rest_seconds_recorded = forms.IntegerField(label="Descanso (seg)", required=False, min_value=0)
    notes = forms.CharField(label="Notas (opcional)", max_length=255, required=False)


class SubstituteExerciseForm(CleanLabelsMixin, forms.Form):
    new_exercise = forms.ModelChoiceField(label="Ejercicio sustituto", queryset=Exercise.objects.none())
    substitution_reason = forms.CharField(
        label="Motivo de sustitución",
        max_length=255,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: máquina ocupada o molestia en hombro"}),
    )
    machine_setting_notes = forms.CharField(
        label="Ajustes de máquina / asiento (opcional)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: asiento nivel 4, agarre neutro"}),
    )

    def __init__(self, *args, visible_exercises=None, **kwargs):
        super().__init__(*args, **kwargs)
        if visible_exercises is not None:
            self.fields["new_exercise"].queryset = visible_exercises


class FinishWorkoutForm(CleanLabelsMixin, forms.Form):
    status = forms.ChoiceField(
        label="Estado final de la sesión",
        choices=[
            (WorkoutSession.Status.COMPLETED, "Completada"),
            (WorkoutSession.Status.PARTIAL, "Completada parcialmente"),
            (WorkoutSession.Status.ABANDONED, "Abandonada"),
        ],
    )
    session_rpe = forms.DecimalField(
        label="RPE global de sesión (0-10, opcional)",
        required=False,
        min_value=Decimal("0"),
        max_value=Decimal("10"),
        max_digits=3,
        decimal_places=1,
    )
    pump_sensation = forms.ChoiceField(
        label="Estímulo / congestión (1-5, opcional)",
        required=False,
        choices=[("", "Sin especificar"), ("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")],
    )
    joint_comfort = forms.ChoiceField(
        label="Comodidad articular (1-5, opcional)",
        required=False,
        choices=[("", "Sin especificar"), ("1", "1"), ("2", "2"), ("3", "3"), ("4", "4"), ("5", "5")],
    )
    notes = forms.CharField(label="Observaciones finales (opcional)", required=False, widget=forms.Textarea(attrs={"rows": 2}))
