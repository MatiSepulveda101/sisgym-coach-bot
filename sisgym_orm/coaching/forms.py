from django import forms
from django.utils import timezone

from accounts.forms import CleanLabelsMixin
from accounts.models import User
from exercises.models import Equipment

from .models import AthleteContext, AthleteGoal, ContextAvailableDay, DataAccessGrant

ACCESS_LEVEL_CHOICES = [
    ("none", "Sin acceso"),
    ("view", "Solo lectura"),
    ("edit", "Lectura y edición"),
]


class RelationshipInviteForm(CleanLabelsMixin, forms.Form):
    email = forms.EmailField(
        label="Correo electrónico del atleta",
        widget=forms.EmailInput(attrs={"placeholder": "atleta@ejemplo.com", "autocomplete": "email"}),
    )
    invitation_note = forms.CharField(
        label="Mensaje o contexto (opcional)",
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ejemplo: objetivo, frecuencia o motivo del vínculo"}),
    )

    def clean_email(self):
        return User.objects.normalize_email(self.cleaned_data["email"])


class RelationshipReasonForm(CleanLabelsMixin, forms.Form):
    reason = forms.CharField(
        label="Motivo (opcional)",
        required=False,
        max_length=500,
    )


class AthletePermissionsForm(CleanLabelsMixin, forms.Form):
    training = forms.ChoiceField(label=DataAccessGrant.Category.TRAINING.label, choices=ACCESS_LEVEL_CHOICES)
    measurements = forms.ChoiceField(label=DataAccessGrant.Category.MEASUREMENTS.label, choices=ACCESS_LEVEL_CHOICES)
    nutrition = forms.ChoiceField(label=DataAccessGrant.Category.NUTRITION.label, choices=ACCESS_LEVEL_CHOICES)
    wellness = forms.ChoiceField(label=DataAccessGrant.Category.WELLNESS.label, choices=ACCESS_LEVEL_CHOICES)
    photos = forms.ChoiceField(label=DataAccessGrant.Category.PHOTOS.label, choices=ACCESS_LEVEL_CHOICES)
    reason = forms.CharField(
        label="Motivo del cambio (opcional)",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: inicio de preparación o cambio de etapa"}),
    )

    def cleaned_levels(self):
        return {category: self.cleaned_data[category] for category in DataAccessGrant.Category.values}


class AthleteGoalForm(CleanLabelsMixin, forms.Form):
    goal_type = forms.ChoiceField(label="Tipo de objetivo", choices=AthleteGoal.GoalType.choices)
    priority = forms.ChoiceField(label="Prioridad", choices=AthleteGoal.Priority.choices, initial=AthleteGoal.Priority.PRIMARY)
    title = forms.CharField(
        label="Título del objetivo",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Mejorar sentadilla trasera o completar 4 sesiones/sem"}),
    )
    target_metric = forms.CharField(
        label="Meta medible (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: 100 kg x 5 reps, 4 sesiones semanales"}),
    )
    starts_on = forms.DateField(
        label="Fecha de inicio",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    ends_on = forms.DateField(
        label="Fecha objetivo (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    description = forms.CharField(
        label="Detalle o contexto (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Contexto adicional del objetivo"}),
    )


class AthleteContextForm(CleanLabelsMixin, forms.Form):
    training_location = forms.ChoiceField(
        label="Lugar habitual de entrenamiento",
        choices=AthleteContext.TrainingLocation.choices,
    )
    target_sessions_per_week = forms.IntegerField(
        label="Sesiones objetivo por semana (opcional)",
        required=False,
        min_value=1,
        max_value=14,
        widget=forms.NumberInput(attrs={"placeholder": "Ejemplo: 4"}),
    )
    session_duration_minutes = forms.IntegerField(
        label="Duración por sesión en minutos (opcional)",
        required=False,
        min_value=10,
        max_value=300,
        widget=forms.NumberInput(attrs={"placeholder": "Ejemplo: 60"}),
    )
    preferred_time_of_day = forms.ChoiceField(
        label="Horario preferido",
        choices=AthleteContext.PreferredTime.choices,
        initial=AthleteContext.PreferredTime.FLEXIBLE,
    )
    daily_activity_level = forms.ChoiceField(
        label="Actividad diaria fuera del entrenamiento",
        choices=AthleteContext.DailyActivityLevel.choices,
        initial=AthleteContext.DailyActivityLevel.MODERATELY_ACTIVE,
    )
    available_weekdays = forms.MultipleChoiceField(
        label="Días disponibles de la semana",
        choices=ContextAvailableDay.Weekday.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    available_equipment = forms.ModelMultipleChoiceField(
        label="Equipamiento disponible",
        queryset=Equipment.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    valid_from = forms.DateField(
        label="Vigente desde",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    preferences = forms.CharField(
        label="Preferencias de entrenamiento (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ejercicios preferidos, formato de sesión, gustos"}),
    )
    declared_limitations = forms.CharField(
        label="Limitaciones o molestias declaradas (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Restricciones de movilidad o movimientos a evitar"}),
    )
    cardio_availability_notes = forms.CharField(
        label="Disponibilidad o preferencias de cardio (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Caminata, bicicleta, pasos diarios, tiempo disponible"}),
    )


class CoachObservationForm(CleanLabelsMixin, forms.Form):
    category = forms.ChoiceField(
        label="Categoría de acceso asociada",
        choices=DataAccessGrant.Category.choices,
        initial=DataAccessGrant.Category.TRAINING,
    )
    title = forms.CharField(
        label="Resumen breve",
        max_length=160,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Buena técnica en sentadilla / fatiga acumulada"}),
    )
    text = forms.CharField(
        label="Observación detallada",
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Detalles objetivos, ajustes acordados o seguimiento"}),
    )
